# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""Agent controls and GreenSight's own footprint (server side).

What this module does
  * Stores proposed and approved settings changes, and the latest status each agent reports.
  * Hands each agent the newest approved, signed change that targets it (in the reply to its upload:
    agents only ever connect out, so computers need no open ports).
  * Keeps a hash-chained audit log: every proposal, approval and cancellation, who did it and when.
    Editing or deleting a past entry breaks the chain, which the dashboard shows.
  * Raises events for active pauses, large changes and agents that rejected a change.
  * Estimates the energy and carbon of GreenSight itself (agents, server, data), labelled as estimates.

What it never does: sign anything. The approver's private key is not on this server. Without it the
server can store a change but cannot make agents accept it.
"""
import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
import settings_policy as sp  # noqa: E402

AGENT_STATUS_KEYS = ("settings_seq", "mode", "interval_seconds", "upload_every_seconds", "paused", "remote_config",
                     "settings_error", "cpu_percent", "rss_mb", "version", "checks")
REMOTE = ("on", "off", "no_key", "no_crypto")

# Footprint assumptions (all labelled as estimates on the dashboard and in the proposal)
AWAKE_HOURS = 3000            # hours a year an average company PC is awake after the sleep policy
DYNAMIC_W = 40                # extra watts between idle and full CPU on a typical office PC
MIN_AGENT_W = 0.05            # floor: wake-ups, network and disk writes
SERVER_VCPU, SERVER_GB, SERVER_PUE = 4, 16, 1.15
VCPU_MIN_W, VCPU_MAX_W, MEM_W_PER_GB = 0.74, 3.5, 0.392   # Cloud Carbon Footprint coefficients (average cloud)
NET_KWH_PER_GB = 0.001        # Cloud Carbon Footprint network coefficient
SSD_WH_PER_TB_H = 1.2         # Cloud Carbon Footprint SSD coefficient
GRID_KG_PER_KWH = 0.350       # EPA eGRID2023 U.S. average (same constant as the business case)
SERVER_EMBODIED_T = 0.3       # share of one server's manufacturing carbon a year (estimate)
FLEET_AGENTS = 5000
SAVINGS_MWH, SAVINGS_T = 298, 115.1

_lock = threading.Lock()
_start_cpu, _start_wall = time.process_time(), time.time()


def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS agent_changes(
                   seq INTEGER PRIMARY KEY, created REAL, proposed_by TEXT, note TEXT, n_targets INTEGER,
                   payload TEXT NOT NULL, signature TEXT, status TEXT NOT NULL, approved_by TEXT, approved_ts REAL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS agent_status(
                   device TEXT PRIMARY KEY, ts REAL, source TEXT, device_type TEXT, site TEXT, region TEXT,
                   sensitive INTEGER, status TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS agent_audit(
                   id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, actor TEXT, action TEXT, seq INTEGER,
                   detail TEXT, prev TEXT, hash TEXT)""")


# ----------------------------------------------------------------------------- keys
def public_key_path(runtime):
    return Path(os.environ.get("GS_APPROVER_PUBKEY") or (Path(runtime) / "approver_public_key.pem"))


def load_public_key(runtime):
    p = public_key_path(runtime)
    if not sp.crypto_available() or not p.exists():
        return None
    try:
        return sp.load_public_key(p.read_bytes())
    except Exception:
        return None


def key_info(runtime):
    p = public_key_path(runtime)
    if not p.exists():
        return {"configured": False, "fingerprint": None, "server_can_verify": False}
    fp = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    return {"configured": True, "fingerprint": fp, "server_can_verify": load_public_key(runtime) is not None}


# ----------------------------------------------------------------------------- validation of agent reports
def validate_status(st, num, text):
    if not isinstance(st, dict) or set(st) - set(AGENT_STATUS_KEYS):
        raise ValueError("Invalid agent_status")
    num(st, "settings_seq", 0, 1e12)
    num(st, "interval_seconds", 1, 3600)
    num(st, "upload_every_seconds", 0, 3600)
    num(st, "cpu_percent", 0, 100)
    num(st, "rss_mb", 0, 1e6)
    text(st, "settings_error", 200)
    text(st, "version", 20)
    if st.get("mode") is not None and st["mode"] not in sp.MODES:
        raise ValueError("Invalid agent_status mode")
    if st.get("remote_config") is not None and st["remote_config"] not in REMOTE:
        raise ValueError("Invalid agent_status remote_config")
    if "paused" in st and not isinstance(st["paused"], bool):
        raise ValueError("Invalid agent_status paused")
    ch = st.get("checks")
    if ch is not None and (not isinstance(ch, dict) or set(ch) - set(sp.CHECKS) or not all(isinstance(v, bool) for v in ch.values())):
        raise ValueError("Invalid agent_status checks")


def record_status(c, items):
    latest = {}
    for d in items:
        if isinstance(d.get("agent_status"), dict):
            if d["device_id"] not in latest or d["timestamp"] >= latest[d["device_id"]]["timestamp"]:
                latest[d["device_id"]] = d
    c.executemany("INSERT OR REPLACE INTO agent_status VALUES(?,?,?,?,?,?,?,?)",
                  [(k, d["timestamp"], d["source"], d.get("device_type", "unknown"), d.get("site"), d.get("region"),
                    int(bool(d.get("sensitive"))), json.dumps(d["agent_status"])) for k, d in latest.items()])


# ----------------------------------------------------------------------------- delivery to agents
_approved = {"v": None}


def _approved_changes(c):
    with _lock:
        if _approved["v"] is None:
            rows = c.execute("SELECT seq, payload, signature FROM agent_changes WHERE status = 'approved' ORDER BY seq").fetchall()
            _approved["v"] = [(s, set(json.loads(p)["targets"]), {"payload": p, "signature": sig}) for s, p, sig in rows]
        return _approved["v"]


def bundles_for(c, items):
    """The newest approved change per device in this upload, if newer than what the agent already applied."""
    changes = _approved_changes(c)
    if not changes:
        return []
    out = {}
    for d in items:
        st = d.get("agent_status") or {}
        if st.get("remote_config") != "on":
            continue
        have = st.get("settings_seq") or 0
        for seq, targets, b in reversed(changes):
            if d["device_id"] in targets:
                if seq > have:
                    out[seq] = b
                break
    return [out[k] for k in sorted(out)]


# ----------------------------------------------------------------------------- audit log (hash chain)
def audit(c, actor, action, seq, detail):
    prev = (c.execute("SELECT hash FROM agent_audit ORDER BY id DESC LIMIT 1").fetchone() or ["genesis"])[0]
    ts = time.time()
    h = hashlib.sha256(json.dumps([prev, ts, actor, action, seq, detail], separators=(",", ":")).encode()).hexdigest()
    c.execute("INSERT INTO agent_audit(ts, actor, action, seq, detail, prev, hash) VALUES(?,?,?,?,?,?,?)",
              (ts, actor, action, seq, detail, prev, h))


def audit_log(c, limit=200):
    rows = c.execute("SELECT id, ts, actor, action, seq, detail, prev, hash FROM agent_audit ORDER BY id").fetchall()
    ok, prev = True, "genesis"
    for _, ts, actor, action, seq, detail, p, h in rows:
        expect = hashlib.sha256(json.dumps([prev, ts, actor, action, seq, detail], separators=(",", ":")).encode()).hexdigest()
        if p != prev or h != expect:
            ok = False
            break
        prev = h
    return {"chain_ok": ok, "entries": [{"id": r[0], "ts": r[1], "actor": r[2], "action": r[3], "seq": r[4], "detail": r[5]}
                                        for r in rows[-limit:]][::-1]}


# ----------------------------------------------------------------------------- operator and approver actions
def propose(c, body):
    targets = body.get("targets")
    if isinstance(targets, list) and len(targets) > sp.LARGE_CHANGE and body.get("confirm_large") is not True:
        raise ValueError(f"This change affects {len(targets)} agents (over {sp.LARGE_CHANGE}). Confirm the large change to continue.")
    by = str(body.get("proposed_by") or "").strip()[:40]
    if not by:
        raise ValueError("Enter your name as the person proposing the change")
    known = {r[0] for r in c.execute("SELECT device FROM agent_status")}
    unknown = [t for t in targets if t not in known] if isinstance(targets, list) else []
    if unknown:
        raise ValueError("Unknown agent(s): " + ", ".join(map(str, unknown[:5])) + (" ..." if len(unknown) > 5 else ""))
    seq = (c.execute("SELECT MAX(seq) FROM agent_changes").fetchone()[0] or 0) + 1
    payload = sp.payload(seq, targets, body.get("settings") or {}, by, body.get("note"))
    ch = json.loads(payload)
    c.execute("INSERT INTO agent_changes(seq, created, proposed_by, note, n_targets, payload, status) VALUES(?,?,?,?,?,?,'pending')",
              (seq, time.time(), by, ch["note"], len(ch["targets"]), payload))
    audit(c, by, "proposed", seq, f"{len(ch['targets'])} agent(s): {describe(ch['settings'])}")
    return {"seq": seq, "payload": payload}


def approve(c, body, runtime):
    seq, sig = body.get("seq"), body.get("signature")
    by = str(body.get("approved_by") or "").strip()[:40]
    if not isinstance(seq, int) or not isinstance(sig, str) or not by:
        raise ValueError("seq, signature and approver name are required")
    row = c.execute("SELECT payload, status, proposed_by FROM agent_changes WHERE seq = ?", (seq,)).fetchone()
    if not row or row[1] != "pending":
        raise ValueError("No pending change with that number")
    if by.lower() == (row[2] or "").lower():
        raise ValueError("Two-person rule: the approver must be a different person from the proposer")
    if seq < (c.execute("SELECT MAX(seq) FROM agent_changes WHERE status = 'approved'").fetchone()[0] or 0):
        raise ValueError("A newer change is already approved; propose this change again")
    key = load_public_key(runtime)
    verified = False
    if key is not None:
        try:
            sp.verify({"payload": row[0], "signature": sig}, key)
            verified = True
        except sp.Rejected as e:
            audit(c, by, "approval rejected", seq, str(e))
            raise ValueError("Signature rejected: " + str(e))
    c.execute("UPDATE agent_changes SET status = 'approved', signature = ?, approved_by = ?, approved_ts = ? WHERE seq = ?",
              (sig, by, time.time(), seq))
    audit(c, by, "approved and signed", seq, "signature checked by server" if verified else "server cannot check signatures; agents check it")
    with _lock:
        _approved["v"] = None
    return {"approved": seq, "server_verified": verified}


def cancel(c, body):
    seq, by = body.get("seq"), str(body.get("by") or "admin")[:40]
    n = c.execute("UPDATE agent_changes SET status = 'cancelled' WHERE seq = ? AND status = 'pending'", (seq,)).rowcount
    if not n:
        raise ValueError("No pending change with that number")
    audit(c, by, "cancelled", seq, "")
    return {"cancelled": seq}


def describe(s):
    parts = [s["mode"], f"reading every {s['interval_seconds']} s", f"upload every {s['upload_every_seconds']} s",
             "on battery: " + s["on_battery"]]
    off = [k for k, v in s["checks"].items() if not v]
    if off:
        parts.append("checks off: " + ", ".join(off))
    if s.get("pause_until"):
        parts.append("paused until " + time.strftime("%Y-%m-%d %H:%M", time.localtime(s["pause_until"])))
    if s.get("revert_at"):
        parts.append("back to normal at " + time.strftime("%H:%M", time.localtime(s["revert_at"])))
    return "; ".join(parts)


# ----------------------------------------------------------------------------- events
def exceptions(c, now=None):
    now = now or time.time()
    out = []

    def add(key, device, sev, text, site=None, region=None):
        out.append({"key": "agent_control:" + key, "device": device, "type": "control", "role": None, "severity": sev,
                    "category": "agent_control", "text": text, "site": site, "region": region, "grid": None,
                    "grid_label": None, "hosting": None, "hosting_location": None})

    for seq, payload, by, ats, n in c.execute("SELECT seq, payload, approved_by, approved_ts, n_targets FROM agent_changes WHERE status = 'approved'"):
        ch = json.loads(payload)
        pu = ch["settings"].get("pause_until")
        if pu and now < pu:
            add(f"pause:{seq}", f"{n} agent(s)", "warn",
                f"Monitoring paused until {time.strftime('%Y-%m-%d %H:%M', time.localtime(pu))} by change #{seq} "
                f"(proposed by {ch['proposed_by']}, approved by {by}); readings on these devices are unknown, not savings")
        if n > sp.LARGE_CHANGE and ats and now - ats < 86400:
            add(f"large:{seq}", f"{n} agent(s)", "high", f"Large settings change #{seq} approved by {by} for {n} agents in the last 24 h: confirm it was expected")
    for dev, site, region, st in c.execute("SELECT device, site, region, status FROM agent_status WHERE ts >= ?", (now - 3600,)):
        err = json.loads(st).get("settings_error")
        if err:
            sev = "high" if "signature" in err else "warn"
            add(f"rejected:{dev}", dev, sev, "Agent rejected a settings change: " + err + (" (possible tampering: check the audit log)" if sev == "high" else ""), site, region)
    return out


# ----------------------------------------------------------------------------- dashboard data
def _server_usage():
    wall = max(1.0, time.time() - _start_wall)
    share = (time.process_time() - _start_cpu) / wall          # share of one CPU core since start
    rss = None
    try:
        import psutil
        rss = psutil.Process().memory_info().rss / 1e6
    except Exception:
        try:
            import resource
            r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            rss = r / 1e3 if sys.platform != "darwin" else r / 1e6
        except Exception:
            rss = None
    return round(100 * share, 3), (round(rss, 1) if rss else None)


def footprint(agents, db_path):
    """GreenSight's own energy and carbon: measured where we can, modelled where we must, always labelled."""
    live = [a for a in agents if a["fresh"] and a["status"].get("cpu_percent") is not None]
    real = [a for a in live if a["source"] == "agent"]
    basis = real or live
    cpu = sum(a["status"]["cpu_percent"] for a in basis) / len(basis) if basis else None
    rss = [a["status"]["rss_mb"] for a in basis if a["status"].get("rss_mb")]
    rss = sum(rss) / len(rss) if rss else None
    agent_w = max(MIN_AGENT_W, (cpu or 0) / 100 * DYNAMIC_W)
    agents_kwh = agent_w * AWAKE_HOURS / 1000 * FLEET_AGENTS
    srv_cpu, srv_rss = _server_usage()
    vm_w = (SERVER_VCPU * (VCPU_MIN_W + (VCPU_MAX_W - VCPU_MIN_W) * min(1, srv_cpu / 100 / SERVER_VCPU)) + SERVER_GB * MEM_W_PER_GB) * SERVER_PUE
    server_kwh = vm_w * 8.76
    # data volume: average stored reading size and readings per day at the current reading intervals
    ints = [a["status"].get("interval_seconds") or sp.DEFAULTS["interval_seconds"] for a in live] or [sp.DEFAULTS["interval_seconds"]]
    per_day = sum(86400 / i for i in ints) / len(ints) * FLEET_AGENTS
    try:
        import sqlite3
        with sqlite3.connect(db_path) as c:
            avg = c.execute("SELECT AVG(LENGTH(payload)) FROM (SELECT payload FROM samples ORDER BY received DESC LIMIT 2000)").fetchone()[0] or 500
    except Exception:
        avg = 500
    gb_day = per_day * avg / 1e9
    stored_gb = gb_day * 30 * 1.5          # 30-day raw retention plus indexes
    data_kwh = gb_day * 365 * NET_KWH_PER_GB + stored_gb / 1000 * SSD_WH_PER_TB_H * 8760 / 1000 * 2   # two copies
    total = agents_kwh + server_kwh + data_kwh
    t = total * GRID_KG_PER_KWH / 1000 + SERVER_EMBODIED_T
    return {
        "measured": {"agents_reporting": len(live), "real_agents": len(real), "agent_cpu_percent": None if cpu is None else round(cpu, 3),
                     "agent_rss_mb": None if rss is None else round(rss, 1), "server_cpu_percent_of_core": srv_cpu, "server_rss_mb": srv_rss,
                     "avg_reading_bytes": round(avg)},
        "basis": "real agents" if real else ("simulated agents" if live else "no agents yet"),
        "fleet_agents": FLEET_AGENTS,
        "rows": [
            {"part": f"Agents ({FLEET_AGENTS:,})", "use": f"{'~' + str(round(rss)) + ' MB' if rss else '-'} each, {'%.2f' % cpu if cpu is not None else '-'}% CPU",
             "kwh": round(agents_kwh), "basis": f"estimate: {agent_w:.2f} W per agent x {AWAKE_HOURS:,} awake h (CPU share x {DYNAMIC_W} W, floor {MIN_AGENT_W} W)"},
            {"part": "Server", "use": f"{SERVER_VCPU} vCPU, {SERVER_GB} GB VM; GreenSight uses {srv_cpu:.2f}% of one core" + (f", {srv_rss:.0f} MB" if srv_rss else ""),
             "kwh": round(server_kwh), "basis": f"estimate: Cloud Carbon Footprint coefficients, PUE {SERVER_PUE}"},
            {"part": "Network and storage", "use": f"{gb_day:.1f} GB a day; ~{stored_gb:.0f} GB stored", "kwh": round(data_kwh, 1),
             "basis": "estimate: 0.001 kWh/GB network, 1.2 Wh per TB-hour SSD, two copies"},
            {"part": "Making the server", "use": "share of one server", "kwh": None, "basis": f"estimate: {SERVER_EMBODIED_T} t CO2e a year"},
        ],
        "total_kwh": round(total), "total_t": round(t, 2),
        "share_of_savings_energy": round(100 * total / 1000 / SAVINGS_MWH, 2), "share_of_savings_carbon": round(100 * t / SAVINGS_T, 2),
        "target_percent": 2, "grid_kg_per_kwh": GRID_KG_PER_KWH,
    }


def agents_view(c, runtime, db_path, now=None):
    now = now or time.time()
    agents = []
    latest_seq = {}
    for seq, targets, _ in _approved_changes(c):
        for t in targets:
            latest_seq[t] = seq
    for dev, ts, source, dtype, site, region, sens, st in c.execute("SELECT * FROM agent_status ORDER BY device"):
        s = json.loads(st)
        agents.append({"device": dev, "last_seen": ts, "fresh": now - ts < 900, "source": source, "type": dtype, "site": site,
                       "region": region, "sensitive": bool(sens), "status": s, "desired_seq": latest_seq.get(dev, 0),
                       "in_sync": (s.get("settings_seq") or 0) >= latest_seq.get(dev, 0)})
    changes = []
    for seq, created, pby, note, n, payload, sig, status, aby, ats in c.execute("SELECT * FROM agent_changes ORDER BY seq DESC LIMIT 50"):
        ch = json.loads(payload)
        changes.append({"seq": seq, "created": created, "proposed_by": pby, "note": note, "n_targets": n, "status": status,
                        "approved_by": aby, "approved_ts": ats, "payload": payload, "summary": describe(ch["settings"]),
                        "targets_preview": ch["targets"][:8], "valid_until": ch["valid_until"],
                        "applied": sum(1 for a in agents if a["device"] in set(ch["targets"]) and (a["status"].get("settings_seq") or 0) >= seq)})
    return {"agents": agents, "changes": changes, "key": key_info(runtime), "limits": {
        "modes": sp.MODES, "interval": [sp.MIN_INTERVAL, sp.MAX_INTERVAL], "upload": [sp.MIN_UPLOAD, sp.MAX_UPLOAD],
        "max_pause_days": sp.MAX_PAUSE_S // 86400, "max_troubleshoot_h": sp.MAX_TROUBLESHOOT_S // 3600,
        "large_change": sp.LARGE_CHANGE, "checks": sp.CHECKS, "defaults": sp.DEFAULTS},
        "footprint": footprint(agents, db_path), "audit": audit_log(c, 100)}
