# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""GreenSight IT receiving server.

Responsibilities
  * Accept telemetry from agents or the simulator (POST /api/telemetry, write token).
  * Validate every payload and store it in SQLite (30-day retention).
  * Serve rolling assessments, regions, exceptions and events to the dashboard (read token).
  * Excel (.xlsx) and CSV report downloads (read token).
  * Evaluate critical events in the background and notify admins by email, SMS, phone push or
    webhook according to admin-selected settings (settings and acknowledgements: admin token).
  * Serve the static web dashboard from ./web.

Security model (pilot): three separate bearer tokens (read, write, admin), constant-time
comparison, HTTPS required except explicit loopback development mode, no remote commands,
no deletion of anything on monitored devices. Standard library only.

Agent controls (agentctl.py): the dashboard can change only an allow-listed set of agent settings
(how often they read, upload and which checks run). Every change is proposed by one person and signed
by a different approver with a key that is not on this server; agents verify the signature themselves.
"""
import argparse
import hmac
import json
import math
import os
import sqlite3
import re
import ssl
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import agentctl
import packages
import progress
import qr
import assessment
import notifier
import reports

ROOT = Path(__file__).resolve().parents[1]   # project folder (this file is in server/)
DB_PATH = Path(os.environ.get("GS_DB", str(ROOT / "data" / "telemetry.sqlite3")))
RETENTION_SECONDS = 30 * 86400
MAX_BODY = 512 * 1024
SERVICE = "GreenSight-IT"
VERSION = "2.1"
RUNTIME = Path(os.environ.get("GS_RUNTIME", str(ROOT / ".runtime")))
SETTINGS_PATH = RUNTIME / "alert_settings.json"
HOSTING = ("on-prem", "colo", "cloud")
ENC_STATUS = ("encrypted", "not_encrypted", "unknown")

DEVICE_TYPES = ("laptop", "desktop", "server", "edge", "unknown")
STATES = ("busy", "active", "idle", "sleep", "off")


# ----------------------------------------------------------------------------- storage
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    with connect() as c:
        c.execute(
            """CREATE TABLE IF NOT EXISTS samples(
                 device TEXT NOT NULL, ts REAL NOT NULL, received REAL NOT NULL,
                 source TEXT, device_type TEXT, state TEXT,
                 cpu REAL, mem REAL, gpu REAL, watts REAL, interval REAL, user INTEGER,
                 payload TEXT NOT NULL, hour REAL, PRIMARY KEY(device, ts))"""
        )
        cols = {r[1] for r in c.execute("PRAGMA table_info(samples)")}
        for col, typ in (("hour", "REAL"), ("region", "TEXT"), ("site", "TEXT")):  # upgrade older databases
            if col not in cols:
                c.execute(f"ALTER TABLE samples ADD COLUMN {col} {typ}")
        c.execute("CREATE TABLE IF NOT EXISTS audits(device TEXT PRIMARY KEY, ts REAL, audit TEXT NOT NULL)")
        c.execute("""CREATE TABLE IF NOT EXISTS events(
                       id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, device TEXT, site TEXT, region TEXT,
                       severity TEXT, category TEXT, text TEXT, opened REAL, last_seen REAL, resolved REAL,
                       ack_by TEXT, ack_ts REAL, ack_note TEXT, notified TEXT, notified_ts REAL)""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_ev_open ON events(resolved, key)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_region ON samples(region, ts)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_ts ON samples(ts)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_received ON samples(received)")
        agentctl.init(c)
        progress.init(c)


# ----------------------------------------------------------------------------- validation
def _num(d, key, lo, hi, required=False):
    v = d.get(key)
    if v is None:
        if required:
            raise ValueError(f"Missing {key}")
        return
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError(f"Invalid {key}")


def _text(d, key, maxlen, required=False):
    v = d.get(key)
    if v is None:
        if required:
            raise ValueError(f"Missing {key}")
        return
    if not isinstance(v, str) or not 1 <= len(v) <= maxlen:
        raise ValueError(f"Invalid {key}")


def validate(d):
    """Reject anything malformed. Returns the payload unchanged when valid."""
    if not isinstance(d, dict):
        raise ValueError("Object required")
    _text(d, "device_id", 100, True)
    _text(d, "os", 60, True)
    if d.get("source") not in ("agent", "simulated"):
        raise ValueError("Invalid source")
    _num(d, "timestamp", 0, 1e11, True)
    if abs(d["timestamp"] - time.time()) > 86400:
        raise ValueError("Timestamp outside 24 h of server time")
    for k in ("cpu_percent", "memory_percent"):
        _num(d, k, 0, 100, True)
    _num(d, "disk_percent", 0, 100)
    _num(d, "interval_seconds", 1, 3600)
    for k in ("cpu_count",):
        _num(d, k, 1, 4096)
    for k in ("memory_bytes", "disk_total_bytes", "disk_used_bytes", "net_bytes_sent", "net_bytes_recv"):
        _num(d, k, 0, 1e18)
    _num(d, "power_watts", 0, 100000)
    _num(d, "sim_hour", 0, 24)
    _text(d, "role", 80)
    _text(d, "power_basis", 120)
    if d.get("device_type", "unknown") not in DEVICE_TYPES:
        raise ValueError("Invalid device_type")
    state = d.get("operating_state")
    if state is not None:
        if state not in STATES:
            raise ValueError("Invalid operating_state")
        # A running agent cannot prove that its own machine is asleep or off.
        if d["source"] == "agent" and state in ("sleep", "off"):
            raise ValueError("Agent cannot report sleep/off")
    if "user_present" in d and d["user_present"] is not None and not isinstance(d["user_present"], bool):
        raise ValueError("Invalid user_present")
    _num(d, "input_idle_seconds", 0, 1e9)
    # location and hosting (all optional): where the resource runs and who bills for it
    for k in ("site", "region", "provider", "cloud_region", "hosting_location"):
        _text(d, k, 80)
    _text(d, "grid", 8)
    if d.get("hosting") is not None and d["hosting"] not in HOSTING:
        raise ValueError("Invalid hosting")
    _num(d, "monthly_cost_usd", 0, 1e7)
    _num(d, "electricity_price", 0, 5)
    _num(d, "pue", 1, 4)
    _num(d, "vcpu", 1, 1024)
    # security (optional): device declared sensitive at install; read-only disk-encryption status
    if "sensitive" in d and not isinstance(d["sensitive"], bool):
        raise ValueError("Invalid sensitive")
    enc = d.get("encryption")
    if enc is not None:
        if not isinstance(enc, dict) or enc.get("status") not in ENC_STATUS:
            raise ValueError("Invalid encryption")
        _text(enc, "method", 60)
        _text(enc, "basis", 120)
    if d.get("agent_status") is not None:
        agentctl.validate_status(d["agent_status"], _num, _text)

    gpus = d.get("gpu")
    if gpus is not None:
        if not isinstance(gpus, list) or len(gpus) > 16:
            raise ValueError("Invalid gpu list")
        for g in gpus:
            if not isinstance(g, dict):
                raise ValueError("Invalid gpu")
            _text(g, "name", 100)
            _num(g, "utilization_percent", 0, 100)
            for k in ("memory_used_mib", "memory_total_mib", "power_watts"):
                _num(g, k, 0, 1e9)

    inv = d.get("inventory")
    if inv is not None:
        if not isinstance(inv, dict):
            raise ValueError("Invalid inventory")
        _text(inv, "model", 100)
        _num(inv, "purchase_year", 1990, 2100)
        _num(inv, "battery_health_percent", 0, 100)
        _num(inv, "warranty_end_year", 1990, 2100)
        if "support_ok" in inv and not isinstance(inv["support_ok"], bool):
            raise ValueError("Invalid support_ok")

    pol = d.get("power_policy")
    if pol is not None:
        if not isinstance(pol, dict):
            raise ValueError("Invalid power_policy")
        _num(pol, "sleep_after_minutes", 0, 100000)
        _text(pol, "plan", 180)
        _text(pol, "basis", 120)

    fa = d.get("file_audit")
    if fa is not None:
        if not isinstance(fa, dict):
            raise ValueError("Invalid file_audit")
        for k in ("scanned_files", "scanned_bytes", "candidate_files", "candidate_bytes"):
            _num(fa, k, 0, 1e18, True)
        if fa["candidate_files"] > fa["scanned_files"] or fa["candidate_bytes"] > fa["scanned_bytes"]:
            raise ValueError("Candidate totals exceed scanned totals")
        _num(fa, "stale_days", 1, 36500)
        for k in ("categories", "candidates", "age_buckets"):
            if k in fa and (not isinstance(fa[k], list) or len(fa[k]) > 20):
                raise ValueError("Invalid audit list")
        for c in fa.get("candidates", []):
            if not isinstance(c, dict):
                raise ValueError("Invalid candidate")
            _text(c, "name", 240, True)
            _num(c, "bytes", 0, 1e18, True)
            _num(c, "last_accessed", 0, 1e11)
            _num(c, "last_modified", 0, 1e11)
            _text(c, "reason", 240)
        for c in fa.get("categories", []):
            if not isinstance(c, dict):
                raise ValueError("Invalid category")
            _text(c, "extension", 40, True)
            _num(c, "files", 0, 1e18)
            _num(c, "bytes", 0, 1e18)
    return d


def local_hour(ts):
    t = time.localtime(ts)
    return t.tm_hour + t.tm_min / 60.0


def gpu_peak(d):
    vals = [g.get("utilization_percent") for g in d.get("gpu") or [] if isinstance(g.get("utilization_percent"), (int, float))]
    return max(vals) if vals else None


# ----------------------------------------------------------------------------- cache
_cache = {}
_cache_lock = threading.Lock()


def cached(key, seconds, fn):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < seconds:
            return hit[1]
    value = fn()
    with _cache_lock:
        _cache[key] = (now, value)
    return value


def load_audits():
    with connect() as c:
        return {d: json.loads(a) for d, a in c.execute("SELECT device, audit FROM audits")}


def load_rows(window, device=None, region=None):
    """Numeric columns only (payload is NULL here): full JSON is loaded once per device by load_latest."""
    since = time.time() - window
    q = "SELECT device, ts, source, device_type, state, cpu, mem, gpu, watts, interval, user, NULL, hour FROM samples WHERE ts >= ?"
    args = [since]
    if device:
        q += " AND device = ?"
        args.append(device)
    if region:
        q += " AND region = ?"
        args.append(region)
    q += " ORDER BY device, ts"
    with connect() as c:
        return c.execute(q, args).fetchall()


def load_latest(window, region=None):
    since = time.time() - window
    q = ("SELECT s.device, s.payload FROM samples s JOIN (SELECT device, MAX(ts) m FROM samples WHERE ts >= ?"
         + (" AND region = ?" if region else "") + " GROUP BY device) l ON s.device = l.device AND s.ts = l.m")
    with connect() as c:
        return {d: json.loads(p) for d, p in c.execute(q, [since, region] if region else [since])}


def ttl(window):
    """Seconds a computed assessment is reused: short windows stay live, 24-hour windows stay fast."""
    return 1.5 if window <= 3600 else 10 if window <= 4 * 3600 else 20 if window <= 8 * 3600 else 30 if window <= 12 * 3600 else 60


def get_fleet(window, region=None):
    def build():
        f = assessment.fleet(load_rows(window, region=region), window, load_audits(), load_latest(window, region),
                             sensitive=set(load_settings().get("sensitive_devices") or []))
        f["cache_s"] = ttl(window)
        f["region_filter"] = region
        f["all_regions"] = all_regions()
        f["packages"] = packages.build(f.get("actions"))
        return f
    f = cached(("fleet", window, region), ttl(window), build)
    with connect() as c:
        extra = [e for e in agentctl.exceptions(c) if not region or e.get("region") in (None, region)]
    if not extra:
        return f
    exc = f["exceptions"] + extra
    return {**f, "exceptions": exc, "exception_counts": {k: sum(1 for e in exc if e["severity"] == k) for k in f["exception_counts"]}}


def all_regions():
    with connect() as c:
        return [r[0] for r in c.execute("SELECT DISTINCT region FROM samples WHERE region IS NOT NULL AND ts >= ? ORDER BY region",
                                        (time.time() - 86400,))]


# ----------------------------------------------------------------------------- alert settings and events
_settings_lock = threading.Lock()
_agent_lock = threading.Lock()


def load_settings():
    try:
        return notifier.merge(notifier.DEFAULTS, json.loads(SETTINGS_PATH.read_text()))
    except (OSError, ValueError):
        return notifier.merge(notifier.DEFAULTS, {})


def save_settings(s):
    RUNTIME.mkdir(exist_ok=True)
    fd = os.open(SETTINGS_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(s, f, indent=1)


def list_events(state="open", limit=500, region=None):
    q = "SELECT id, key, device, site, region, severity, category, text, opened, last_seen, resolved, ack_by, ack_ts, ack_note, notified FROM events"
    where, args = [], []
    if state == "open":
        where.append("resolved IS NULL")
    if region:
        where.append("region = ?")
        args.append(region)
    if where:
        q += " WHERE " + " AND ".join(where)
    q += " ORDER BY (resolved IS NOT NULL), CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'warn' THEN 2 ELSE 3 END, opened DESC LIMIT ?"
    args.append(limit)
    keys = ("id", "key", "device", "site", "region", "severity", "category", "text", "opened", "last_seen", "resolved", "ack_by", "ack_ts", "ack_note", "notified")
    with connect() as c:
        return [dict(zip(keys, r)) for r in c.execute(q, args)]


_notify_log = []   # timestamps of sent batches (flood guard)


def evaluate_events(now=None):
    """Open new events for new exceptions, refresh open ones, resolve the ones that cleared, and notify."""
    now = now or time.time()
    s = load_settings()
    f = get_fleet(3600)
    current = {e["key"]: e for e in f["exceptions"]}
    new, cleared = [], []
    with connect() as c:
        open_ev = {r[1]: r for r in c.execute("SELECT id, key, severity FROM events WHERE resolved IS NULL")}
        for k, e in current.items():
            if k in open_ev:
                c.execute("UPDATE events SET last_seen = ?, severity = ?, text = ? WHERE id = ?", (now, e["severity"], e["text"], open_ev[k][0]))
            else:
                cur = c.execute("INSERT INTO events(key, device, site, region, severity, category, text, opened, last_seen) VALUES(?,?,?,?,?,?,?,?,?)",
                                (k, e["device"], e["site"], e["region"], e["severity"], e["category"], e["text"], now, now))
                new.append({**e, "id": cur.lastrowid})
        grace = 2.5 * s["evaluate_seconds"]
        for k, r in open_ev.items():
            if k not in current:
                row = c.execute("SELECT last_seen, device, site, region, severity, category, text, id FROM events WHERE id = ?", (r[0],)).fetchone()
                if now - row[0] >= grace:
                    c.execute("UPDATE events SET resolved = ? WHERE id = ?", (now, r[0]))
                    cleared.append({"id": row[7], "device": row[1], "site": row[2], "region": row[3], "severity": row[4], "category": row[5], "text": row[6]})
    if not s["enabled"]:
        return {"new": len(new), "resolved": len(cleared), "notified": {}}
    floor = notifier.SEVERITIES.index(s["min_severity"])

    def wanted(e):
        return (notifier.SEVERITIES.index(e["severity"]) <= floor and s["categories"].get(e["category"])
                and (not s["regions"] or e.get("region") in s["regions"]))

    send = []
    with connect() as c:
        for e in filter(wanted, new):
            last = c.execute("SELECT MAX(notified_ts) FROM events WHERE key = ?", (e["key"],)).fetchone()[0]
            if not last or now - last >= s["cooldown_minutes"] * 60:
                send.append(e)
    result = {}
    _notify_log[:] = [t for t in _notify_log if now - t < 3600]
    if send and len(_notify_log) < s["max_per_hour"]:
        _notify_log.append(now)
        result = notifier.dispatch(s, send)
        with connect() as c:
            c.executemany("UPDATE events SET notified = ?, notified_ts = ? WHERE id = ?",
                          [(json.dumps(result), now, e["id"]) for e in send])
    rs = [e for e in cleared if wanted(e)] if s["notify_resolved"] else []
    if rs and len(_notify_log) < s["max_per_hour"]:
        _notify_log.append(now)
        notifier.dispatch(s, rs, resolved=True)
    return {"new": len(new), "resolved": len(cleared), "notified": result}


def watcher(stop):
    """Background evaluator. Runs even when nobody has the dashboard open."""
    time.sleep(5)
    while not stop.is_set():
        try:
            evaluate_events()
        except Exception as e:  # keep the watcher alive; report and retry next cycle
            print("Event evaluation error:", type(e).__name__, str(e)[:200], flush=True)
        try:
            with _agent_lock, connect() as c:
                if progress.auto(c, get_fleet(progress.SNAPSHOT_WINDOW)):
                    print("Baseline snapshot taken (automatic)", flush=True)
        except Exception as e:
            print("Snapshot error:", type(e).__name__, str(e)[:200], flush=True)
        stop.wait(load_settings()["evaluate_seconds"])


# ----------------------------------------------------------------------------- HTTP
class Handler(SimpleHTTPRequestHandler):
    server_version = "GreenSight/" + VERSION
    # Pin MIME types: some Windows registries map .js to text/plain, which browsers refuse with nosniff.
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".js": "application/javascript",
                      ".css": "text/css", ".html": "text/html", ".json": "application/json", "": "application/octet-stream"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / "dashboard"), **kwargs)

    def log_message(self, fmt, *args):  # keep the console readable
        pass

    def end_headers(self):
        if not self.path.startswith("/api/"):
            # dashboard files: always check for a newer version, so an updated app.js never runs against an old page
            self.send_header("Cache-Control", "no-cache, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'")
        super().end_headers()

    def list_directory(self, path):
        self.send_json(403, {"error": "Directory listing disabled"})

    def authorized(self, env_key):
        secret = os.environ.get(env_key, "")
        if len(secret) < 24:
            return False
        return hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + secret)

    def send_file(self, body, ctype, name):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body_json(self):
        n = int(self.headers.get("Content-Length", "0"))
        if not 0 < n <= MAX_BODY:
            raise ValueError("Payload empty or too large")
        return json.loads(self.rfile.read(n))

    def region(self):
        r = self.params().get("region") or None
        return r[:80] if r else None

    def send_json(self, status, value):
        body = json.dumps(value, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def params(self):
        q = parse_qs(urlsplit(self.path).query)
        return {k: v[0] for k, v in q.items()}

    def window(self):
        try:
            w = int(self.params().get("window", 3600))
        except ValueError:
            w = 3600
        return max(300, min(86400, w))

    def report_tables(self, w, region):
        return reports.tables(get_fleet(w, region), list_events("all", 2000, region), w, region)

    # ---- GET
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/health":
            return self.send_json(200, {"service": SERVICE, "version": VERSION, "status": "ok", "time": time.time()})
        if path == "/api/settings/alerts":
            if not self.authorized("GS_ADMIN_TOKEN"):
                return self.send_json(401, {"error": "Admin token required"})
            return self.send_json(200, {"settings": notifier.masked(load_settings()), "categories": notifier.CATEGORIES,
                                        "severities": notifier.SEVERITIES, "regions": all_regions()})
        if path.startswith("/api/"):
            if not self.authorized("GS_READ_TOKEN"):
                return self.send_json(401, {"error": "Unauthorized"})
            w, region = self.window(), self.region()
            if path == "/api/fleet":
                return self.send_json(200, get_fleet(w, region))
            if path == "/api/history":
                dev = self.params().get("device")
                return self.send_json(200, cached(("hist", w, dev, region), ttl(w), lambda: assessment.history(load_rows(w, dev, region), w)))
            if path == "/api/files":
                return self.send_json(200, cached(("files",), 5, lambda: assessment.files(load_audits())))
            if path == "/api/events":
                state = "all" if self.params().get("state") == "all" else "open"
                return self.send_json(200, {"events": list_events(state, 500, region), "admin_configured": len(os.environ.get("GS_ADMIN_TOKEN", "")) >= 24,
                                            "notifications_enabled": load_settings()["enabled"]})
            if path == "/api/share-qr":
                # QR code of the read-only viewer link for the address this page was opened on
                host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").split(",")[0].strip()
                if not re.fullmatch(r"[A-Za-z0-9.\-]+(:\d{1,5})?|\[[0-9a-fA-F:]+\](:\d{1,5})?", host or "-"):
                    return self.send_json(400, {"error": "Invalid host"})
                proto = (self.headers.get("X-Forwarded-Proto") or ("https" if isinstance(self.connection, ssl.SSLSocket) else "http")).split(",")[0].strip()
                proto = "https" if proto == "https" else "http"
                link = f"{proto}://{host}/#token={os.environ['GS_READ_TOKEN']}"
                local = host.split(":")[0] in ("127.0.0.1", "localhost", "[::1]")
                return self.send_json(200, {"link": link, "svg": qr.svg(link, "M", scale=6), "local": local})
            if path == "/api/snapshots":
                with connect() as c:
                    return self.send_json(200, progress.history(c))
            if path == "/api/actions/status":
                with connect() as c:
                    return self.send_json(200, {"statuses": progress.statuses(c), "allowed": progress.STATUSES})
            if path == "/api/agents":
                with connect() as c:
                    return self.send_json(200, agentctl.agents_view(c, RUNTIME, DB_PATH))
            if path == "/api/report.xlsx":
                stamp = time.strftime("%Y%m%d-%H%M")
                return self.send_file(reports.xlsx_bytes(self.report_tables(w, region)),
                                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"greensight-report-{stamp}.xlsx")
            if path == "/api/report.csv":
                name = (self.params().get("table") or "Fleet").lower()
                t = next((t for t in self.report_tables(w, region) if t[0].lower().replace(" ", "_") == name), None)
                if not t:
                    return self.send_json(404, {"error": "Unknown table"})
                return self.send_file(reports.csv_bytes(t), "text/csv; charset=utf-8",
                                      f"greensight-{name}-{time.strftime('%Y%m%d-%H%M')}.csv")
            return self.send_json(404, {"error": "Not found"})
        if path == "/":
            self.path = "/index.html"
        return super().do_GET()

    # ---- POST
    def do_POST(self):
        path = urlsplit(self.path).path
        if path in ("/api/settings/alerts", "/api/settings/alerts/test", "/api/events/ack", "/api/events/evaluate",
                    "/api/agents/changes", "/api/agents/changes/approve", "/api/agents/changes/cancel",
                    "/api/snapshots", "/api/snapshots/baseline", "/api/actions/status"):
            return self.admin_post(path)
        if path != "/api/telemetry":
            return self.send_json(404, {"error": "Not found"})
        if not self.authorized("GS_WRITE_TOKEN"):
            return self.send_json(401, {"error": "Unauthorized"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= MAX_BODY:
                return self.send_json(413, {"error": "Payload empty or too large"})
            data = json.loads(self.rfile.read(n))
            items = data if isinstance(data, list) else [data]
            if len(items) > 200:
                return self.send_json(413, {"error": "Too many samples in one request"})
            now = time.time()
            rows, audits = [], []
            for d in items:
                validate(d)
                rows.append((d["device_id"], d["timestamp"], now, d["source"], d.get("device_type", "unknown"),
                             d.get("operating_state"), d["cpu_percent"], d["memory_percent"], gpu_peak(d),
                             d.get("power_watts"), d.get("interval_seconds", 15),
                             None if d.get("user_present") is None else int(d["user_present"]),
                             json.dumps({k: v for k, v in d.items() if k != "file_audit"}, allow_nan=False),
                             d["sim_hour"] if d.get("sim_hour") is not None else local_hour(d["timestamp"]),
                             d.get("region"), d.get("site")))
                if d.get("file_audit"):
                    audits.append((d["device_id"], d["timestamp"], json.dumps(d["file_audit"], allow_nan=False)))
            with connect() as c:
                c.executemany("INSERT OR IGNORE INTO samples(device, ts, received, source, device_type, state, cpu, mem, gpu, watts, interval, user, payload, hour, region, site) "
                              "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                c.executemany("INSERT OR REPLACE INTO audits VALUES(?,?,?)", audits)
                c.execute("DELETE FROM samples WHERE received < ?", (now - RETENTION_SECONDS,))
                agentctl.record_status(c, items)
                bundles = agentctl.bundles_for(c, items)
            return self.send_json(200, {"accepted": len(rows), **({"settings": bundles} if bundles else {})})
        except (ValueError, TypeError, json.JSONDecodeError) as e:
            return self.send_json(400, {"error": "Invalid telemetry: " + str(e)[:120]})

    def admin_post(self, path):
        if len(os.environ.get("GS_ADMIN_TOKEN", "")) < 24:
            return self.send_json(503, {"error": "Admin token not configured on the server (launch.py creates GS_ADMIN_TOKEN)"})
        if not self.authorized("GS_ADMIN_TOKEN"):
            return self.send_json(401, {"error": "Admin token required"})
        try:
            body = self.body_json() if int(self.headers.get("Content-Length", "0")) else {}
            if path == "/api/settings/alerts":
                with _settings_lock:
                    s = notifier.validate(body, load_settings())
                    save_settings(s)
                return self.send_json(200, {"saved": True, "settings": notifier.masked(s)})
            if path == "/api/settings/alerts/test":
                only = body.get("channel")
                if only is not None and only not in notifier.SECRET_FIELDS:
                    raise ValueError("Unknown channel")
                sample = [{"device": "TEST-EVENT", "site": "GreenSight", "region": "Test", "severity": "critical",
                           "category": "test", "text": "Test notification from GreenSight IT. No action needed."}]
                return self.send_json(200, {"results": notifier.dispatch(load_settings(), sample, only=only) or {"none": "no channel enabled"}})
            if path == "/api/events/ack":
                ids = body.get("ids") or ([body["id"]] if "id" in body else [])
                if not ids or not all(isinstance(i, int) for i in ids) or len(ids) > 500:
                    raise ValueError("ids must be a list of event numbers")
                by = str(body.get("by") or "admin")[:40]
                note = str(body.get("note") or "")[:200]
                with connect() as c:
                    c.executemany("UPDATE events SET ack_by = ?, ack_ts = ?, ack_note = ? WHERE id = ? AND ack_ts IS NULL",
                                  [(by, time.time(), note, i) for i in ids])
                return self.send_json(200, {"acknowledged": len(ids)})
            if path == "/api/events/evaluate":
                return self.send_json(200, evaluate_events())
            if path in ("/api/snapshots", "/api/snapshots/baseline", "/api/actions/status"):
                fleet = get_fleet(progress.SNAPSHOT_WINDOW) if path == "/api/snapshots" else None
                with _agent_lock, connect() as c:
                    if path == "/api/snapshots":
                        out = {"id": progress.take(c, fleet, "manual", str(body.get("label") or "Manual snapshot"), str(body.get("by") or "admin"))}
                    elif path == "/api/snapshots/baseline":
                        out = progress.set_baseline(c, body.get("id"), str(body.get("by") or "admin"))
                    else:
                        out = progress.set_status(c, body)
                return self.send_json(200, out)
            if path.startswith("/api/agents/changes"):
                with _agent_lock, connect() as c:
                    if path == "/api/agents/changes":
                        out = agentctl.propose(c, body)
                    elif path == "/api/agents/changes/approve":
                        out = agentctl.approve(c, body, RUNTIME)
                    else:
                        out = agentctl.cancel(c, body)
                with _cache_lock:
                    _cache.clear()
                return self.send_json(200, out)
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as e:
            return self.send_json(400, {"error": str(e)[:200]})
        return self.send_json(404, {"error": "Not found"})


def main():
    p = argparse.ArgumentParser(description="GreenSight IT receiving server")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8443)
    p.add_argument("--cert")
    p.add_argument("--key")
    p.add_argument("--dev-http", action="store_true", help="Plain HTTP, loopback only, for local demos")
    a = p.parse_args()
    for k in ("GS_READ_TOKEN", "GS_WRITE_TOKEN"):
        if len(os.environ.get(k, "")) < 24:
            p.error(k + " must be set (24+ characters). launch.py creates them.")
    toks = [os.environ.get(k) for k in ("GS_READ_TOKEN", "GS_WRITE_TOKEN", "GS_ADMIN_TOKEN") if os.environ.get(k)]
    if len(set(toks)) != len(toks):
        p.error("Read, write and admin tokens must all differ")
    if a.dev_http and a.host not in ("127.0.0.1", "localhost", "::1"):
        p.error("--dev-http is allowed on loopback only; use --cert/--key for network access")
    if not a.dev_http and not (a.cert and a.key):
        p.error("Provide --cert and --key for HTTPS, or --dev-http on loopback")
    init_db()
    httpd = ThreadingHTTPServer((a.host, a.port), Handler)
    if not a.dev_http:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(a.cert, a.key)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    print(f"GreenSight server listening on {'http' if a.dev_http else 'https'}://{a.host}:{a.port}", flush=True)
    stop = threading.Event()
    threading.Thread(target=watcher, args=(stop,), daemon=True).start()
    httpd.serve_forever()


if __name__ == "__main__":
    main()
