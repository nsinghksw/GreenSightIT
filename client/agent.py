# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""GreenSight IT monitoring agent (Windows, Linux, macOS).

Pushes read-only system observations to the GreenSight server. Requires psutil.

Usually started through the launcher, which finds the write key and settings key for you:
    uv run --python 3.12 --with psutil --with cryptography python launch.py agent \
        --server https://<server address> --token <write key> --device-type laptop --purchase-year 2023
Direct use (write key in GS_WRITE_TOKEN):
    uv run --python 3.12 --with psutil python client/agent.py --server http://127.0.0.1:8765 --device MY-LAPTOP

What it sends: CPU, memory, disk and network counters; optional NVIDIA GPU readings;
configured sleep timeout; seconds since last input (Windows); optional inventory you
declare; optional metadata-only audit of one approved folder; optional assumed watts.
What it never does: read file contents, delete or move files, change the computer's settings,
run commands from the server, or claim the machine is asleep/off.

Run-time settings (README 2e): an administrator can change only this agent's own behaviour (mode,
seconds between readings, upload batch, battery behaviour, optional checks, a time-limited pause).
A change is applied only if it is signed by the approver key pinned with --settings-key, targets this
device, is newer than the last change applied, and passes every limit in settings_policy.py. Anything
else is ignored and reported. --no-remote-config makes the agent ignore remote settings completely.
"""
import argparse
import collections
import json
import os
import platform
import ssl
import sys
import time
import urllib.error
import urllib.request

import psutil

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collectors  # noqa: E402
import settings_policy as sp  # noqa: E402

AGENT_VERSION = "2.1"


def build_parser():
    p = argparse.ArgumentParser(description="GreenSight IT agent")
    p.add_argument("--server", required=True, help="https://host:port, or http://127.0.0.1:PORT for local demo")
    p.add_argument("--device", default=platform.node()[:100] or "device", help="Display name (avoid personal names)")
    p.add_argument("--device-type", choices=["auto", "laptop", "desktop", "server", "edge", "unknown"], default="auto")
    p.add_argument("--role", help="Workload persona, e.g. 'Office desktop'")
    p.add_argument("--interval", type=float, default=60, help="Seconds between readings (1-3600; default 60)")
    p.add_argument("--upload-every", type=float, default=300, help="Seconds between uploads; readings are batched (1-900; default 300)")
    p.add_argument("--settings-key", help="Approver public key (PEM). Enables signed run-time settings from the dashboard")
    p.add_argument("--no-remote-config", action="store_true", help="Ignore run-time settings from the dashboard completely")
    p.add_argument("--state-file", help="Where the last applied settings change is kept (default: next to this script)")
    p.add_argument("--ca", help="CA bundle for a private HTTPS certificate")
    p.add_argument("--once", action="store_true", help="Send one sample and exit (testing)")
    p.add_argument("--model", help="Declared hardware model")
    p.add_argument("--purchase-year", type=int, help="Declared purchase year (enables life-extension screening)")
    p.add_argument("--battery-health", type=float, help="Declared battery health percent from a vendor tool")
    p.add_argument("--idle-watts", type=float, help="Assumed idle watts (with --max-watts) for an energy estimate")
    p.add_argument("--max-watts", type=float, help="Assumed full-load watts")
    p.add_argument("--scan-root", help="Opt-in: one approved folder for metadata-only stale-data review")
    p.add_argument("--stale-days", type=int, default=90)
    p.add_argument("--scan-every", type=int, default=3600, help="Seconds between folder scans (>=60)")
    p.add_argument("--include-file-names", action="store_true", help="Also upload up to 10 relative candidate names")
    p.add_argument("--sensitive", action="store_true", help="Device holds sensitive data (set by the device admin at install; admins can also tag devices in the dashboard)")
    g = p.add_argument_group("location and hosting (region-wise reporting, grid carbon, external servers)")
    g.add_argument("--site", help="Your organisation's office that owns this system, e.g. 'Ellensburg headquarters'")
    g.add_argument("--region", help="Your organisation's region, e.g. 'Pacific Northwest' (not a cloud region)")
    g.add_argument("--hosting-location", help="Where an external server physically runs, e.g. 'Chicago colocation cage'")
    g.add_argument("--grid", help="EPA eGRID subregion code, e.g. NWPP, CAMX, RFCW, SRVC, ERCT, NYUP")
    g.add_argument("--hosting", choices=["on-prem", "colo", "cloud"], help="Where a server runs")
    g.add_argument("--provider", choices=["aws", "azure"], help="Cloud provider (sets PUE and grid from --cloud-region)")
    g.add_argument("--cloud-region", help="Provider region, e.g. us-west-2, eastus")
    g.add_argument("--monthly-cost", type=float, help="Monthly bill for this server in USD (cloud invoice or colo share)")
    g.add_argument("--vcpu", type=int, help="vCPUs of a cloud VM (CCF energy estimate)")
    g.add_argument("--pue", type=float, help="Override facility PUE (from the landlord or provider)")
    g.add_argument("--electricity-price", type=float, help="Local electricity price $/kWh (default EIA U.S. commercial)")
    return p


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        return int(st["seq"]), sp.validate(st["settings"], st.get("issued", 0)), st.get("issued", 0)
    except (OSError, ValueError, KeyError, TypeError):
        return 0, None, 0


def save_state(path, seq, settings, issued):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"seq": seq, "settings": settings, "issued": issued}, f)
    os.replace(tmp, path)


def main():
    a = build_parser().parse_args()
    if not 1 <= a.interval <= 3600:
        sys.exit("--interval must be between 1 and 3600 seconds")
    if not 1 <= a.upload_every <= 900:
        sys.exit("--upload-every must be between 1 and 900 seconds")
    if (a.idle_watts is None) != (a.max_watts is None):
        sys.exit("Supply both --idle-watts and --max-watts, or neither")
    if a.idle_watts is not None and not 0 <= a.idle_watts <= a.max_watts <= 10000:
        sys.exit("Invalid watt assumptions")
    if a.scan_every < 60:
        sys.exit("--scan-every must be at least 60 seconds")
    if not (a.server.startswith("https://") or a.server.startswith(("http://127.0.0.1:", "http://localhost:"))):
        sys.exit("HTTPS is required except for http://127.0.0.1 local demos")
    token = os.environ.get("GS_WRITE_TOKEN", "")
    if len(token) < 24:
        sys.exit("The write key is missing or incomplete. Copy the whole GS_WRITE_TOKEN value from the server's "
                 ".runtime/credentials.json (about 43 characters) and pass it with --token.")

    # ---- run-time settings: local defaults first, then the last signed change this agent applied
    key, remote = None, "off"
    if not a.no_remote_config:
        if not a.settings_key:
            remote = "no_key"
        elif not sp.crypto_available():
            remote = "no_crypto"
            print("Remote settings disabled: install the 'cryptography' package to verify signed changes.", flush=True)
        else:
            with open(a.settings_key, "rb") as f:
                key = sp.load_public_key(f.read())
            remote = "on"
    state_file = a.state_file or os.path.join(os.path.dirname(os.path.abspath(__file__)), f".settings_{a.device[:40]}.json")
    local = dict(sp.DEFAULTS, interval_seconds=a.interval, upload_every_seconds=a.upload_every)
    seq, applied, issued = load_state(state_file) if remote == "on" else (0, None, 0)
    settings = applied or local
    error = None

    try:
        battery = psutil.sensors_battery()
    except (AttributeError, NotImplementedError, OSError):
        battery = None
    dtype = a.device_type if a.device_type != "auto" else ("laptop" if battery is not None else "unknown")
    inventory = {k: v for k, v in {"model": a.model, "purchase_year": a.purchase_year,
                                   "battery_health_percent": a.battery_health}.items() if v is not None}
    ctx = ssl.create_default_context(cafile=a.ca)
    queue = collections.deque(maxlen=240)  # bounded, in memory
    audit, last_scan, policy, last_policy = None, 0.0, None, 0.0
    enc, last_enc = {}, 0.0
    last_upload, last_beat = 0.0, 0.0
    me = psutil.Process()
    me.cpu_percent(None)
    psutil.cpu_percent(interval=None)
    print(f"GreenSight agent '{a.device}' ({dtype}) -> {a.server}; reading every {settings['interval_seconds']:g}s, "
          f"upload every {settings['upload_every_seconds']:g}s; remote settings: {remote}"
          + (f" (change #{seq} applied)" if seq else "") + ". Ctrl+C to stop.", flush=True)

    while True:
        try:
            on_batt = battery is not None and psutil.sensors_battery() is not None and not psutil.sensors_battery().power_plugged
        except (AttributeError, NotImplementedError, OSError):
            on_batt = False
        interval, upload_every, paused, checks, mode = sp.effective(settings, on_battery=on_batt, sensitive=a.sensitive)
        cpu = psutil.cpu_percent(interval=1)
        now = time.time()
        if paused and now - last_beat < 900:          # paused: one small heartbeat every 15 min, nothing else
            time.sleep(min(60, interval))
            continue
        vm = psutil.virtual_memory()
        d = {
            "device_id": a.device, "os": platform.system() or "unknown", "source": "agent", "device_type": dtype,
            "timestamp": now, "interval_seconds": interval,
            "cpu_percent": round(cpu, 2), "memory_percent": round(vm.percent, 2),
        }
        if not paused:
            du = psutil.disk_usage(os.path.abspath(os.sep))
            net = psutil.net_io_counters()
            d.update({"disk_percent": round(du.percent, 2), "cpu_count": psutil.cpu_count() or 1, "memory_bytes": vm.total,
                      "disk_total_bytes": du.total, "disk_used_bytes": du.used, "net_bytes_sent": net.bytes_sent,
                      "net_bytes_recv": net.bytes_recv})
        if a.role:
            d["role"] = a.role[:80]
        for k, val in (("site", a.site), ("region", a.region), ("grid", a.grid and a.grid.upper()), ("hosting", a.hosting),
                       ("provider", a.provider), ("cloud_region", a.cloud_region), ("hosting_location", a.hosting_location), ("monthly_cost_usd", a.monthly_cost),
                       ("vcpu", a.vcpu), ("pue", a.pue), ("electricity_price", a.electricity_price)):
            if val is not None:
                d[k] = val[:80] if isinstance(val, str) else val
        if not paused:
            g = collectors.gpus() if checks["gpu"] else None
            if g:
                d["gpu"] = g
            idle = collectors.input_idle_seconds()
            if idle is not None:
                d["input_idle_seconds"] = round(idle)
                d["user_present"] = idle < 600   # input within the last 10 minutes
            if checks["sleep_settings"] and now - last_policy > 300:
                policy, last_policy = collectors.power_policy(), now
            if policy and checks["sleep_settings"]:
                d["power_policy"] = {k: v for k, v in policy.items() if v is not None}
            if inventory:
                d["inventory"] = inventory
            if checks["encryption"]:
                if now - last_enc > 3600:
                    enc, last_enc = collectors.encryption_status(), now
                d["encryption"] = {k: v for k, v in enc.items() if v is not None}
            if a.idle_watts is not None:
                d["power_watts"] = round(a.idle_watts + (a.max_watts - a.idle_watts) * cpu / 100, 1)
                d["power_basis"] = "assumed linear CPU model (not measured)"
            if checks["dark_data"] and a.scan_root and now - last_scan >= a.scan_every:
                audit, last_scan = collectors.file_audit(a.scan_root, a.stale_days, a.include_file_names), now
                d["file_audit"] = audit
        if a.sensitive:
            d["sensitive"] = True
        # the agent's own load on this computer (share of the whole machine), for GreenSight's own footprint
        d["agent_status"] = {"settings_seq": seq, "mode": mode, "interval_seconds": interval, "upload_every_seconds": upload_every,
                             "paused": paused, "remote_config": remote, "checks": checks, "version": AGENT_VERSION,
                             "cpu_percent": round(min(100, me.cpu_percent(None) / (psutil.cpu_count() or 1)), 3),
                             "rss_mb": round(me.memory_info().rss / 1e6, 1)}
        if error:
            d["agent_status"]["settings_error"] = error[:200]
        queue.append(d)
        last_beat = now

        if a.once or paused or now - last_upload >= upload_every or len(queue) >= 200:
            while queue:
                body = json.dumps(list(queue)[:50]).encode()
                req = urllib.request.Request(a.server.rstrip("/") + "/api/telemetry", data=body, method="POST",
                                             headers={"Content-Type": "application/json", "Authorization": "Bearer " + token, "User-Agent": "GreenSight-Agent/" + AGENT_VERSION})
                try:
                    with urllib.request.urlopen(req, context=ctx, timeout=10) as r:
                        reply = json.loads(r.read() or b"{}")
                    for _ in range(min(50, len(queue))):
                        queue.popleft()
                    last_upload = time.time()
                    if remote == "on" and reply.get("settings"):
                        ch, err = sp.pick(reply["settings"], a.device, seq, key)
                        error = err
                        if ch:
                            seq, settings, issued = ch["seq"], ch["settings"], ch["issued"]
                            save_state(state_file, seq, settings, issued)
                            error = None
                            print(f"Applied signed settings change #{seq}: {ch['settings']['mode']}, reading every "
                                  f"{ch['settings']['interval_seconds']}s (approved change from {ch['proposed_by']})", flush=True)
                        elif err:
                            print("Ignored a settings change: " + err, flush=True)
                except urllib.error.HTTPError as e:
                    if e.code == 401:
                        print("The server rejected the write key (401). Check that you copied GS_WRITE_TOKEN (not the read "
                              "or admin key) from the server you are connecting to; keys change after --rotate-tokens.", flush=True)
                    else:
                        print(f"Server rejected sample ({e.code}): {e.read()[:200]!r}", flush=True)
                    queue.clear()
                    break
                except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
                    if isinstance(getattr(e, "reason", None), ssl.SSLCertVerificationError):
                        print("Server certificate not trusted: copy the server's server.crt here and add --ca server.crt", flush=True)
                    else:
                        print(f"Waiting for the GreenSight server at {a.server} ({getattr(e, 'reason', e)}). "
                              f"Will keep retrying; {len(queue)} reading(s) saved and sent when it is back.", flush=True)
                    break
        if a.once:
            return 0 if not queue else 1
        time.sleep(max(0, interval - 1))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Agent stopped.")
