# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
r"""GreenSight IT launcher: one entry point for every part of the system.

    python launch.py demo       [options]   # TEST: server + dashboard + simulator (61 labelled systems)
    python launch.py server     [options]   # REAL PILOT: server + dashboard, real agents only
    python launch.py agent      [options]   # REAL PILOT: the agent (client) on a monitored computer
    python launch.py dashboard  [options]   # print / open the dashboard link (local, public, QR code)

Run with uv so Python 3.12 and the packages are provided, e.g.
    uv run --python 3.12 --with psutil --with cryptography python launch.py demo --with-agent
    uv run --python 3.12 --with cryptography python launch.py server --tunnel
    uv run --python 3.12 --with psutil --with cryptography python launch.py agent --server https://<address> --token <write key>

Common options for demo and server:
    --tunnel           public HTTPS link + QR code through Cloudflare (needs cloudflared)
    --lan              accept agents on your network over HTTPS (port 8443; creates certs/ if missing)
    --with-agent       also run an agent on this computer (needs psutil)
    --port N, --fresh, --rotate-tokens, --no-browser
Demo only: --scenario normal|peak|dropout|incident, --day-seconds, --backfill
Without a command, "demo" is used (so older commands such as  launch.py --tunnel  keep working).

Works from any folder: every file is found relative to this script. Does not install services,
open firewall ports or change system settings. Ctrl+C stops everything this launcher started.
"""
import argparse
import importlib.util
import json
import os
import re
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / ".runtime"
TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def write_private(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def tokens(rotate=False):
    RUNTIME.mkdir(exist_ok=True)
    path = RUNTIME / "credentials.json"
    if path.exists() and not rotate:
        t = json.loads(path.read_text())
        if "GS_ADMIN_TOKEN" not in t:   # upgrade from v2.0: add the admin token, keep shared links working
            t["GS_ADMIN_TOKEN"] = secrets.token_urlsafe(32)
            write_private(path, json.dumps(t))
        return t
    t = {"GS_READ_TOKEN": secrets.token_urlsafe(32), "GS_WRITE_TOKEN": secrets.token_urlsafe(32),
         "GS_ADMIN_TOKEN": secrets.token_urlsafe(32)}
    write_private(path, json.dumps(t))
    return t


def approver_keys():
    """Demo approver key pair for signed agent settings.
    The PUBLIC key goes to .runtime (the server and agents read it). The PRIVATE key goes to ./approver/,
    which the server never reads: in a real deployment it lives only on the approver's own machine or a
    hardware security key. Returns the public key path, or None if 'cryptography' is not installed."""
    pub = RUNTIME / "approver_public_key.pem"
    if pub.exists():
        return pub
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError:
        print("Note: 'cryptography' is not installed, so dashboard agent controls stay off (agents keep their local settings).", flush=True)
        return None
    k = Ed25519PrivateKey.generate()
    (ROOT / "approver").mkdir(exist_ok=True)
    write_private(ROOT / "approver" / "approver_private_key.pem", k.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode())
    write_private(pub, k.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode())
    print("Created the approver signing key: approver/approver_private_key.pem (keep it OFF the server in real use).", flush=True)
    return pub


def start_tunnel(local_url):
    """Start a Cloudflare quick tunnel to the local server and return (process, public_url)."""
    exe = shutil.which("cloudflared")
    if not exe:
        raise RuntimeError("cloudflared is not installed.\n"
                           "  Windows: winget install --id Cloudflare.cloudflared   (then open a NEW terminal)\n"
                           "  macOS:   brew install cloudflared\n"
                           "  Linux:   see https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/")
    proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", local_url],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    found = {}

    def reader():
        for line in proc.stdout:
            m = TUNNEL_RE.search(line)
            if m and "url" not in found:
                found["url"] = m.group(0)
            if line.strip() and "url" not in found:
                found.setdefault("last", []).append(line.strip()[:200])
                if "err" in line.lower():
                    found.setdefault("errors", []).append(line.strip()[:200])

    threading.Thread(target=reader, daemon=True).start()
    for _ in range(600):  # up to 60 s
        if "url" in found:
            return proc, found["url"]
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    proc.terminate()
    detail = " | ".join((found.get("errors") or found.get("last") or ["no output from cloudflared within 60 s"])[-2:])
    raise RuntimeError("Cloudflare tunnel did not start: " + detail)


def wait_public(url, attempts=40):
    """Quick-tunnel DNS can take a few seconds to propagate; poll the health endpoint."""
    req = urllib.request.Request(url + "/api/health", headers={"User-Agent": "GreenSight-Launcher/2.0"})
    for _ in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                if json.load(r).get("service") == "GreenSight-IT":
                    return True
        except (urllib.error.URLError, OSError, ValueError):
            time.sleep(1.5)
    return False


def write_qr(link, public):
    """Save the viewer link as a QR code: .runtime/share_qr.svg and a full-screen share_qr.html for the projector."""
    try:
        import qr
        code = qr.svg(link, "M", scale=10)
    except Exception as e:  # never stop the launch because of the QR code
        print("QR code not created:", e, flush=True)
        return None
    write_private(RUNTIME / "share_qr.svg", code)
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>GreenSight IT - scan to open the dashboard</title>
<style>body{{margin:0;font-family:Segoe UI,Arial,sans-serif;background:#F4F7F5;color:#123B36;display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:100vh;text-align:center}}
.q svg{{width:min(70vh,80vw);height:auto;background:#fff;padding:12px;border-radius:12px}}h1{{margin:0 0 6px}}p{{margin:6px 0;color:#4C615B}}</style></head>
<body><h1>GreenSight IT: scan to open the live dashboard</h1><p>Read-only view &middot; {public} &middot; works while the presenter's session is running</p>
<div class="q">{code}</div><p>Viewers can look, not change anything.</p></body></html>"""
    write_private(RUNTIME / "share_qr.html", page)
    return RUNTIME / "share_qr.html"


def write_status(**info):
    """.runtime/launch_status.json tells the one-click scripts that start-up (including the share step) is finished."""
    try:
        write_private(RUNTIME / "launch_status.json", json.dumps(dict(info, time=time.time())))
    except OSError:
        pass


def clear_share_files():
    """Remove links and QR codes from an earlier session so nobody scans an address that no longer works."""
    for f in ("share_links.txt", "share_qr.svg", "share_qr.html"):
        (RUNTIME / f).unlink(missing_ok=True)


def open_tunnel(url, t, attempts=3):
    """Try the Cloudflare quick tunnel a few times. Never raises: on failure the local dashboard keeps running.
    Returns (process, public_url) or (None, None)."""
    clear_share_files()
    reasons = []
    for n in range(1, attempts + 1):
        print(f"Starting Cloudflare tunnel (attempt {n} of {attempts})...", flush=True)
        try:
            tproc, public = start_tunnel(url)
        except RuntimeError as e:
            reasons.append(str(e).splitlines()[0])
            if not shutil.which("cloudflared"):
                print(str(e), flush=True)
                break                      # not installed: retrying will not help
            time.sleep(5)
            continue
        ready = wait_public(public)
        text = share_text(public, t)
        write_private(RUNTIME / "share_links.txt", text)
        print(text, flush=True)
        qr_page = write_qr(f"{public}/#token={t['GS_READ_TOKEN']}", public)
        if qr_page:
            print(f" QR code for viewers (read-only link): {qr_page}  (also .runtime/share_qr.svg;"
                  " the dashboard's Share button shows it too)", flush=True)
        if not ready:
            print("Note: the public address is still propagating; it normally works within a minute.", flush=True)
        print("These links are also saved in .runtime/share_links.txt (keep that file private).", flush=True)
        return tproc, public
    print("\nWARNING: the public Cloudflare link could not be created" + (f" ({reasons[-1]})" if reasons else "") + ".\n"
          "GreenSight keeps running LOCALLY on this computer (dashboard, simulator and agents all work).\n"
          "Usual causes: no internet, a firewall/antivirus or company network blocking cloudflared, or a Cloudflare hiccup.\n"
          "To try again later: close this window and run the share script again.\n", flush=True)
    return None, None


def share_text(public, t):
    return f"""
==================================================================================
 GreenSight IT is shared securely through Cloudflare (HTTPS, valid certificate)
==================================================================================
 Public address : {public}

 1) DASHBOARD VIEWERS (read-only) - send this link:
    {public}/#token={t['GS_READ_TOKEN']}
    (The token after # stays in the viewer's browser; it is not sent in the URL request.)
    Or send the address alone and give the READ token separately:
    {t['GS_READ_TOKEN']}

 2) REMOTE AGENT COMPUTERS (send telemetry) - WRITE token, share only with device admins:
    Windows     : double-click pilot\\client\\START_AGENT_WINDOWS.cmd and paste the address and write key
    macOS/Linux : sh pilot/client/start_agent_mac_linux.sh --server={public} --token=<write key>
    Any system  : uv run --python 3.12 --with psutil --with cryptography python launch.py agent --server {public} --token {t['GS_WRITE_TOKEN']}

 3) REMOTE SYNTHETIC DATA (optional, another PC runs the simulator):
      GS_WRITE_TOKEN={t['GS_WRITE_TOKEN']} uv run --python 3.12 python simulator/simulator.py --server {public} --prefix R1- --backfill 15

 4) ADMIN (alert settings, acknowledging events): the admin token stays with you.
    It is in .runtime/credentials.json and is never included in links.

 The link works only while this window stays open. Ctrl+C ends it. Run with
 --rotate-tokens next time to revoke every link and agent token shared today.
==================================================================================
"""


COMMANDS = ("demo", "server", "agent", "dashboard")
DEFAULT_URL = "http://127.0.0.1:8765"


def this_device():
    """A safe default device name for this computer (letters, digits, - and _)."""
    name = re.sub(r"[^A-Za-z0-9_-]", "", socket.gethostname().split(".")[0])[:40]
    return name or "THIS-COMPUTER"


def read_status():
    try:
        return json.loads((RUNTIME / "launch_status.json").read_text())
    except (OSError, ValueError):
        return {}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv.pop(0) if argv and argv[0] in COMMANDS else "demo"
    if cmd == "agent":
        return run_agent(argv)
    if cmd == "dashboard":
        return run_dashboard(argv)
    return run_stack(cmd, argv)


def run_agent(argv):
    """REAL PILOT client: run the read-only agent on this computer and send readings to a server."""
    p = argparse.ArgumentParser(prog="launch.py agent", description="Run the GreenSight agent (client) on this computer. "
                                "Any other agent option (e.g. --device-type laptop --site ... --region ... --grid ...) is passed through.")
    p.add_argument("--server", default=os.environ.get("GS_SERVER", DEFAULT_URL), help="server address, e.g. https://<name>.trycloudflare.com")
    p.add_argument("--token", default=os.environ.get("GS_WRITE_TOKEN", ""), help="WRITE key from the server's .runtime/credentials.json")
    p.add_argument("--device", default=this_device(), help="device name shown on the dashboard (default: this computer's name)")
    p.add_argument("--fast", action="store_true", help="demo speed: read and upload every 15 s")
    a, rest = p.parse_known_args(argv)
    if importlib.util.find_spec("psutil") is None:
        print("The agent needs the 'psutil' package. Start it with:\n"
              "  uv run --python 3.12 --with psutil --with cryptography python launch.py agent ...\n"
              "or use pilot/client/START_AGENT_WINDOWS.cmd / start_agent_mac_linux.sh, which add it for you.")
        return 1
    token = a.token
    if not token and (RUNTIME / "credentials.json").exists():   # same computer as the server
        token = json.loads((RUNTIME / "credentials.json").read_text()).get("GS_WRITE_TOKEN", "")
    if not token:
        p.error("no write key: pass --token <write key> (from the server's .runtime/credentials.json)")
    args = [sys.executable, str(ROOT / "client" / "agent.py"), "--server", a.server.rstrip("/"), "--device", a.device, *rest]
    pub = RUNTIME / "approver_public_key.pem"
    if pub.exists() and "--settings-key" not in rest and "--no-remote-config" not in rest:
        args += ["--settings-key", str(pub)]
    if a.fast:
        args += ["--interval", "15", "--upload-every", "15"]
    try:
        return subprocess.call(args, cwd=ROOT, env=dict(os.environ, GS_WRITE_TOKEN=token, PYTHONUNBUFFERED="1"))
    except KeyboardInterrupt:
        print("Agent stopped.")
        return 0


def run_dashboard(argv):
    """Print (and open) the dashboard link: on this computer, on the network and through Cloudflare."""
    p = argparse.ArgumentParser(prog="launch.py dashboard", description="Show and open the dashboard link.")
    p.add_argument("--server", help="server address (default: the server started from this folder)")
    p.add_argument("--token", help="READ key (default: from .runtime/credentials.json)")
    p.add_argument("--qr", action="store_true", help="also open the QR code page for the audience (Cloudflare only)")
    p.add_argument("--no-browser", action="store_true")
    a = p.parse_args(argv)
    st = read_status()
    local = a.server or st.get("local") or DEFAULT_URL
    token = a.token
    if not token and (RUNTIME / "credentials.json").exists():
        token = json.loads((RUNTIME / "credentials.json").read_text()).get("GS_READ_TOKEN")
    if not token:
        p.error("no read key: pass --token <read key>")
    try:
        ctx = ssl._create_unverified_context() if local.startswith("https") else None   # self-signed LAN certificate
        with urllib.request.urlopen(local.rstrip("/") + "/api/health", timeout=3, context=ctx) as r:
            ok = json.load(r).get("service") == "GreenSight-IT"
    except (urllib.error.URLError, OSError, ValueError):
        ok = False
    print(f"\nGreenSight IT dashboard ({'server is running' if ok else 'server NOT reachable - start it first'})")
    print(f"  This computer : {local.rstrip('/')}/#token={token}")
    if st.get("lan_port"):
        print(f"  Your network  : https://<this-computer-IP>:{st['lan_port']}/#token={token}   (accept the self-signed certificate)")
    public = st.get("public") if not a.server else None
    if public:
        print(f"  Anywhere      : {public}/#token={token}")
        if (RUNTIME / "share_qr.html").exists():
            print(f"  QR code page  : {RUNTIME / 'share_qr.html'}")
    print("  The link holds the READ key only: viewers can look, not change anything.\n")
    if not a.no_browser:
        webbrowser.open((public or local.rstrip("/")) + "/#token=" + token)
        if a.qr and public and (RUNTIME / "share_qr.html").exists():
            webbrowser.open((RUNTIME / "share_qr.html").resolve().as_uri())
    return 0 if ok else 1


def run_stack(cmd, argv):
    """demo = server + dashboard + simulator (testing); server = server + dashboard for real agents (pilot)."""
    demo = cmd == "demo"
    p = argparse.ArgumentParser(prog=f"launch.py {cmd}", description=(
        "TEST: server + dashboard + simulator (61 labelled simulated systems)" if demo else
        "REAL PILOT: server + dashboard for real agents (no simulator)"))
    p.add_argument("--port", type=int, default=None, help="default 8765 (8443 with --lan)")
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--fresh", action="store_true", help="Delete this mode's database (data/demo.sqlite3 or data/pilot.sqlite3) before starting")
    p.add_argument("--tunnel", action="store_true", help="Share through a Cloudflare quick tunnel (needs cloudflared)")
    p.add_argument("--lan", action="store_true", help="Accept agents on your network over HTTPS (creates certs/ if missing)")
    p.add_argument("--with-agent", action="store_true", help="Also run an agent on this computer (needs psutil)")
    p.add_argument("--rotate-tokens", action="store_true", help="Create new keys, revoking every link and token shared before")
    p.add_argument("--host", default="127.0.0.1", help=argparse.SUPPRESS)
    p.add_argument("--cert", help="LAN mode: HTTPS certificate (default certs/server.crt)")
    p.add_argument("--key", help="LAN mode: HTTPS private key (default certs/server.key)")
    if demo:
        p.add_argument("--scenario", choices=["normal", "peak", "dropout", "incident"], default="normal")
        p.add_argument("--day-seconds", type=float, default=300)
        p.add_argument("--backfill", type=float, default=30)
        p.add_argument("--no-simulator", action="store_true", help=argparse.SUPPRESS)   # older command lines
    a = p.parse_args(argv)
    simulate = demo and not a.no_simulator
    if a.lan:
        a.host = "0.0.0.0"
        a.cert = a.cert or str(ROOT / "certs" / "server.crt")
        a.key = a.key or str(ROOT / "certs" / "server.key")
        if not (Path(a.cert).exists() and Path(a.key).exists()):
            print("Creating a self-signed HTTPS certificate for LAN mode (certs/)...", flush=True)
            if subprocess.call([sys.executable, str(ROOT / "server" / "make_cert.py")], cwd=ROOT) != 0:
                p.error("could not create the certificate (needs the 'cryptography' package: add --with cryptography)")
    a.port = a.port or (8443 if a.lan else 8765)
    network = bool(a.cert and a.key)
    if a.host not in ("127.0.0.1", "localhost") and not network:
        p.error("Listening on the network requires --cert and --key (HTTPS); use --lan")
    if a.tunnel and network:
        p.error("Use either --tunnel (Cloudflare provides HTTPS) or --lan, not both")
    # Separate databases, so simulated test data never mixes with a real pilot.
    db = Path(os.environ.get("GS_DB") or ROOT / "data" / ("demo.sqlite3" if demo else "pilot.sqlite3"))
    if a.fresh:
        for f in (db, Path(f"{db}-wal"), Path(f"{db}-shm")):
            f.unlink(missing_ok=True)
    t = tokens(a.rotate_tokens)
    (RUNTIME / "launch_status.json").unlink(missing_ok=True)
    pubkey = approver_keys()
    env = dict(os.environ, **t, PYTHONUNBUFFERED="1", GS_DB=str(db))
    url = f"{'https' if network else 'http'}://127.0.0.1:{a.port}"
    server_args = (["--host", a.host, "--port", str(a.port), "--cert", a.cert, "--key", a.key] if network
                   else ["--dev-http", "--port", str(a.port)])
    ctx = ssl.create_default_context(cafile=a.cert) if network else None
    # Refuse to start if the port is taken (otherwise we would talk to whatever already listens there).
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", a.port)) == 0:
            print(f"Error: port {a.port} is already in use - GreenSight (or another program) is probably already running.\n"
                  f"Close the other GreenSight window first, or start this one with --port {a.port + 10}.", flush=True)
            write_status(state="error", error=f"Port {a.port} is already in use: close the other GreenSight window, or use another port.")
            return 1
    procs, failed = [], None
    if hasattr(signal, "SIGTERM"):   # stopped by a closing terminal or service manager: clean up like Ctrl+C
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        server = subprocess.Popen([sys.executable, str(ROOT / "server" / "server.py"), *server_args], cwd=ROOT, env=env)
        procs.append(server)
        for _ in range(100):
            if server.poll() is not None:
                raise RuntimeError("Server exited - is the port already in use? Try --port 8770")
            try:
                with urllib.request.urlopen(url + "/api/health", timeout=0.5, context=ctx) as r:
                    if json.load(r).get("service") == "GreenSight-IT":
                        break
            except (urllib.error.URLError, OSError):
                time.sleep(0.1)
        else:
            raise RuntimeError("Server did not start")
        if simulate:
            procs.append(subprocess.Popen([sys.executable, str(ROOT / "simulator" / "simulator.py"), "--server", url,
                                           "--scenario", a.scenario, "--day-seconds", str(a.day_seconds),
                                           "--backfill", str(a.backfill), *(["--ca", a.cert] if network else []),
                                           *(["--settings-key", str(pubkey)] if pubkey else [])], cwd=ROOT, env=env))
        public, tproc, reopens = None, None, 0
        if a.tunnel:
            tproc, public = open_tunnel(url, t)
            if tproc:
                procs.append(tproc)
        if a.with_agent:
            if importlib.util.find_spec("psutil") is None:
                print("Note: --with-agent needs the 'psutil' package (add --with psutil to the uv command); no local agent started.", flush=True)
            else:
                procs.insert(1, subprocess.Popen(
                    [sys.executable, str(ROOT / "client" / "agent.py"), "--server", url, "--device", this_device(),
                     "--interval", "15", "--upload-every", "15", *(["--ca", a.cert] if network else []),
                     *(["--settings-key", str(pubkey)] if pubkey else [])],
                    cwd=ROOT, env=dict(env, GS_WRITE_TOKEN=t["GS_WRITE_TOKEN"])))
                print(f"Agent on this computer started as '{this_device()}' (shows as a real device within about 30 s).", flush=True)
        write_status(state="running", mode=cmd, local=url, lan_port=a.port if network else None,
                     tunnel=("ok" if tproc else "failed") if a.tunnel else "off", public=public)
        if network:
            print(f"\nLAN mode: agents on other computers use  launch.py agent --server https://<this-computer-IP>:{a.port} "
                  f"--token <write key> --ca server.crt  (copy {a.cert} to them)")
        print(f"\nGreenSight IT is running locally at {url}  [{'DEMO / TEST' if demo else 'REAL PILOT'}]\n"
              f"{'Simulator: 61 labelled simulated systems (6 sites, colocation, AWS, Azure), scenario ' + a.scenario if simulate else 'Real agents only (no simulator). Add agents with: launch.py agent --server <address> --token <write key>'}\n"
              "Keys are in .runtime/credentials.json. Never share the write or admin key with dashboard viewers.\n"
              "Dashboard link again at any time: launch.py dashboard\n"
              "Alert settings (email / SMS / phone push / webhook): Admin > Notifications, using the ADMIN key from the same file.\n"
              "Agent controls: Admin > Agents. Changes are proposed with the ADMIN key and signed by a second person with approver/approver_private_key.pem.\n"
              "Press Ctrl+C to stop everything.\n", flush=True)
        if not a.no_browser:
            time.sleep(2 if simulate else 0)
            webbrowser.open((public or url) + "/#token=" + t["GS_READ_TOKEN"])
            if public and (RUNTIME / "share_qr.html").exists():
                webbrowser.open((RUNTIME / "share_qr.html").resolve().as_uri())
        while server.poll() is None:
            if tproc is not None and tproc.poll() is not None:
                # The tunnel dropped: keep the local server running; reopen the link (at most 3 times per session).
                procs.remove(tproc)
                reopens += 1
                if reopens > 3:
                    print("\nWARNING: the Cloudflare tunnel keeps dropping; giving up on the public link for this session. "
                          "The local dashboard keeps running.", flush=True)
                    clear_share_files()
                    tproc, public = None, None
                    write_status(state="running", local=url, tunnel="failed", public=None)
                    continue
                print("\nWARNING: the Cloudflare tunnel stopped; the public link no longer works. "
                      "The local dashboard keeps running. Trying to reopen the link...", flush=True)
                old_public = public
                tproc, public = open_tunnel(url, t)
                if tproc:
                    procs.append(tproc)
                    if public != old_public:
                        print("NOTE: the public address CHANGED - share the new link / QR code above.", flush=True)
                write_status(state="running", local=url, tunnel="ok" if tproc else "failed", public=public)
            time.sleep(0.5)
        raise RuntimeError("Server stopped unexpectedly")
    except KeyboardInterrupt:
        print("\nStopping GreenSight (server, simulator and tunnel)...")
    except RuntimeError as e:
        print("Error:", e)
        failed = str(e)
        return 1
    finally:
        if failed:   # leave the reason for the setup window to show
            write_status(state="error", error=failed)
        else:
            (RUNTIME / "launch_status.json").unlink(missing_ok=True)
        for proc in reversed(procs):
            if proc.poll() is None:
                proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
