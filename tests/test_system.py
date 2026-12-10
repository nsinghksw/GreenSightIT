# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""End-to-end checks for GreenSight IT. Uses a temporary port and database.

    uv run --python 3.12 --with psutil --with cryptography python tests/test_system.py

Covers: authentication, validation guards, simulator backfill, evidence gate, each lever
rule, unknown-gap handling, file audit, regions and grid labels, cloud/colo cost, energy
and carbon, exceptions and the event log, admin-only alert settings, email / SMS /
push / webhook notifications (against local stub servers), Excel and CSV reports,
real-agent ingestion (if psutil is present), signed agent controls (if cryptography is present),
GreenSight's own footprint and the business-case figures in the proposal.
"""
import io
import json
import os
import socketserver
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PORT = 8799
URL = f"http://127.0.0.1:{PORT}"
READ, WRITE, ADMIN = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(32)
results = []
MAIL, HOOKS = [], []


class SMTPStub(socketserver.StreamRequestHandler):
    """Minimal SMTP server: accepts one message per session and stores it."""
    def handle(self):
        w = lambda s: self.wfile.write((s + "\r\n").encode())  # noqa: E731
        w("220 stub")
        data, in_data = [], False
        for raw in self.rfile:
            line = raw.decode(errors="replace").rstrip("\r\n")
            if in_data:
                if line == ".":
                    MAIL.append("\n".join(data))
                    in_data = False
                    w("250 ok")
                else:
                    data.append(line)
                continue
            cmd = line[:4].upper()
            if cmd in ("EHLO", "HELO"):
                w("250 stub")
            elif cmd == "DATA":
                in_data = True
                w("354 go")
            elif cmd == "QUIT":
                w("221 bye")
                return
            else:
                w("250 ok")


class HookStub(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        HOOKS.append((self.path, dict(self.headers), body.decode(errors="replace")))
        self.send_response(201 if "Messages.json" in self.path else 200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


def admin(path, body=None, token=None):
    req = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode(),
                                 method="GET" if body is None else "POST",
                                 headers={"Authorization": "Bearer " + (token or ADMIN), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None


def raw(path, token=READ):
    req = urllib.request.Request(URL + path, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.headers.get("Content-Type"), r.read()


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""), flush=True)


def call(path, body=None, token=READ):
    req = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode(),
                                 method="GET" if body is None else "POST",
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None


def main():
    tmp = tempfile.mkdtemp()
    env = dict(os.environ, GS_READ_TOKEN=READ, GS_WRITE_TOKEN=WRITE, GS_ADMIN_TOKEN=ADMIN, GS_DB=os.path.join(tmp, "t.sqlite3"),
               GS_RUNTIME=os.path.join(tmp, "runtime"))
    smtp = socketserver.ThreadingTCPServer(("127.0.0.1", 0), SMTPStub)
    hook = ThreadingHTTPServer(("127.0.0.1", 0), HookStub)
    for s in (smtp, hook):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    srv = subprocess.Popen([sys.executable, str(ROOT / "server" / "server.py"), "--dev-http", "--port", str(PORT)], env=env, cwd=ROOT)
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(URL + "/api/health", timeout=0.5)
                break
            except OSError:
                time.sleep(0.1)
        # ---- security and validation
        base = {"device_id": "T1", "os": "Linux", "source": "agent", "timestamp": time.time(), "cpu_percent": 5, "memory_percent": 5}
        check("read API rejects missing token", call("/api/fleet", token="x" * 30)[0] == 401)
        check("write API rejects read token", call("/api/telemetry", base, token=READ)[0] == 401)
        check("valid agent sample accepted", call("/api/telemetry", base, token=WRITE)[0] == 200)
        check("agent cannot claim sleep", call("/api/telemetry", {**base, "operating_state": "sleep"}, WRITE)[0] == 400)
        check("cpu > 100 rejected", call("/api/telemetry", {**base, "cpu_percent": 101}, WRITE)[0] == 400)
        check("timestamp > 24 h old rejected", call("/api/telemetry", {**base, "timestamp": time.time() - 90000}, WRITE)[0] == 400)
        check("candidate bytes > scanned rejected", call("/api/telemetry", {**base, "file_audit": {"scanned_files": 1, "scanned_bytes": 1, "candidate_files": 1, "candidate_bytes": 5}}, WRITE)[0] == 400)
        check("static dashboard served", urllib.request.urlopen(URL + "/").status == 200)

        # ---- simulator backfill then a few live cycles
        sim = subprocess.run([sys.executable, str(ROOT / "simulator" / "simulator.py"), "--server", URL, "--backfill", "20", "--cycles", "2",
                              "--interval", "5", "--day-seconds", "300"], env=env, cwd=ROOT, capture_output=True, text=True, timeout=120)
        check("simulator ran", sim.returncode == 0, sim.stderr[-300:])
        st, fleet = call("/api/fleet?window=3600")
        devs = {d["id"]: d for d in fleet["devices"]}
        check("61 simulated systems present", sum(1 for d in devs.values() if d["source"] == "simulated") == 61)
        check("evidence gate satisfied for simulated fleet", fleet["totals"]["evidence_ok"] >= 58)
        flags = lambda i: {f["lever"] for f in devs[i]["flags"]}
        check("unmanaged desktop flagged for power management", "power" in flags("OFFICE-DT-01"))
        check("managed desktop NOT flagged for power", "power" not in flags("OFFICE-DT-07"))
        check("comatose server flagged", any(f["label"].startswith("Retire") for f in devs["LEGACY-SRV-04"]["flags"]))
        check("busy GPU server NOT flagged for consolidation", "consolidate" not in flags("GPU-SRV-07"))
        check("backup server with nightly peak NOT consolidated", "consolidate" not in flags("BACKUP-SRV-06"))
        check("ageing healthy laptop -> extend", "extend" in flags("STAFF-LT-07"))
        check("weak battery laptop -> replace", "replace" in flags("STAFF-LT-09"))
        check("over-specified exec laptop -> right-size", "rightsize" in flags("EXEC-LT-10"))
        check("file server -> storage review", "storage" in flags("FILE-SRV-03"))
        check("sleep and off states recorded", fleet["totals"]["states_now"] is not None and
              any(d["durations"]["sleep"] > 0 for d in devs.values()) and any(d["durations"]["off"] > 0 for d in devs.values()))
        check("flaky device shows unknown time (not off)", devs["LOANER-LT-04"]["durations"]["unknown"] > 0)
        check("single real sample is 'insufficient evidence'", "evidence" in {f["lever"] for f in devs["T1"]["flags"]})
        acts = fleet.get("actions", [])
        check("prioritised action plan returned", len(acts) > 0 and acts[0]["priority"] == 1)
        check("every action has owner, verification and carbon scope", all(a.get("owner") and a.get("verify") and a.get("scope") for a in acts))
        check("actions ranked by carbon avoided", all(acts[i]["tco2_yr"] >= acts[i + 1]["tco2_yr"] for i in range(len(acts) - 1)))
        check("power action targets the unmanaged desktop", any(a["device"] == "OFFICE-DT-01" and a["lever"] == "power" and "sleep" in a["action"].lower() for a in acts))
        b = fleet.get("baseline", {})
        check("carbon baseline has Scope 2 and Scope 3", b.get("scope2_t", 0) > 0 and b.get("scope3_t", 0) > 0 and abs(b["total_t"] - b["scope2_t"] - b["scope3_t"]) < 0.02)
        check("servers are the largest baseline class", b["by_class"][0]["class"] == "server")
        check("baseline scaled to the organisation", b["org_estimate"]["total_t"] > b["total_t"])
        pats = {d["id"]: (d.get("pattern") or {}).get("pattern", "") for d in devs.values()}
        check("ML finds unmanaged desktops idle at night", "no sleep" in pats["OFFICE-DT-01"])
        check("ML finds managed desktops sleep at night", "sleeps" in pats["OFFICE-DT-07"])
        check("ML finds the night batch server", "Night batch" in pats["BACKUP-SRV-06"])
        a4 = next(a for a in acts if a["device"] == "LEGACY-SRV-04")
        check("comatose server: options with pros/cons, retire recommended", len(a4["options"]) >= 4 and a4["recommended"].startswith("Retire") and all(o["pros"] and o["cons"] for o in a4["options"] if o["name"] != "Keep as is"))
        st_opts = next(a for a in acts if a["device"] == "FILE-SRV-03" and a["lever"] == "storage")["options"]
        check("deletion option marked not feasible", any(o["name"].startswith("Delete") and not o["feasible"] for o in st_opts))
        check("every option carries an evidence confidence (High/Medium/Low with reasons)",
              all(o.get("confidence", {}).get("level") in ("High", "Medium", "Low") and o["confidence"]["reasons"]
                  for a in acts for o in a.get("options") or []))
        st_conf = next(a for a in acts if a["device"] == "FILE-SRV-03" and a["lever"] == "storage")["confidence"]
        check("assumption-based levers score lower confidence than measured ones",
              st_conf["score"] < a4["confidence"]["score"] and any("assumption" in r for r in st_conf["reasons"]))
        check("cloud option does not claim unverified carbon", all(o["kg_co2e_yr"] is None for o in a4["options"] if "cloud" in o["name"].lower()))
        st, files = call("/api/files")
        check("file audits listed with synthetic names", any(f["device"] == "FILE-SRV-03" and f.get("candidates") for f in files))
        check("dark data age buckets reported", any(len(f.get("age_buckets") or []) == 4 for f in files))
        check("dark data exception raised for FILE-SRV-03", any(e["category"] == "dark_data" and e["device"] == "FILE-SRV-03" for e in fleet["exceptions"]))
        st, hist = call("/api/history?window=3600")
        check("history series returned", len(hist["points"]) > 10)

        # ---- real agent (optional)
        try:
            import psutil  # noqa: F401
            scan = Path(tmp, "scan")
            scan.mkdir()
            old = scan / "old.csv"
            old.write_text("x" * 1000)
            os.utime(old, (time.time() - 200 * 86400, time.time() - 200 * 86400))
            ag = subprocess.run([sys.executable, str(ROOT / "client" / "agent.py"), "--server", URL, "--device", "AGENT-T",
                                 "--device-type", "desktop", "--scan-root", str(scan), "--once"], env=env, capture_output=True, text=True, timeout=60)
            check("real agent posts a sample", ag.returncode == 0, ag.stdout[-300:])
            time.sleep(6)  # API responses are cached for a few seconds
            st, files = call("/api/files")
            check("real agent folder audit finds stale file", any(f["device"] == "AGENT-T" and f["candidate_files"] == 1 for f in files))
            st, fa = call("/api/fleet?window=3600")
            ag_dev = next((d for d in fa["devices"] if d["id"] == "AGENT-T"), {})
            check("real agent reports a read-only encryption status",
                  (ag_dev.get("encryption") or {}).get("status") in ("encrypted", "not_encrypted", "unknown"))
            check("old file left untouched", old.exists() and old.read_text() == "x" * 1000)
        except ImportError:
            print("SKIP real agent checks (psutil not installed)")

        # ---- business case figures used in the proposal (mirrors dashboard/app.js)
        price, factor, pue, r = 0.1341, 0.3497, 1.54, 0.07
        gross = 1500 * 240 * 0.75 * price + (7 * 300 * 8.76 * pue * price + 7 * 2000) + 133 * 850 + 200 * 250 + 2000
        init, opex = 45000 + 7000 + 27306 + 20664, 25400
        cf = [-init] + [gross * (0.5 if y == 1 else 1) - opex for y in range(1, 6)]
        npv = sum(c / (1 + r) ** t for t, c in enumerate(cf))
        payback = 1 + (init - cf[1]) / cf[2]
        check("gross benefit = $219,056", round(gross) == 219056, gross)
        check("NPV = $591,695", round(npv) == 591695, npv)
        check("payback = 1.08 years", round(payback, 2) == 1.08, payback)
        # sustainability-adjusted ROSI: avoided tonnes x carbon price, same ramp and discounting
        tonnes = (1500 * 240 * 0.75 + 7 * 300 * 8.76 * pue) * factor / 1000 + 133 * 81 / 1000
        pvb = sum(gross * (0.5 if y == 1 else 1) / (1 + r) ** y for y in range(1, 6))
        pvc = init + sum(opex / (1 + r) ** y for y in range(1, 6))
        pvt = sum(tonnes * (0.5 if y == 1 else 1) / (1 + r) ** y for y in range(1, 6))
        adj = lambda p: (pvb + pvt * p - pvc) / pvc  # noqa: E731
        check("ROSI = 290% with carbon not monetised", round(adj(0) * 100) == 290, adj(0))
        sys.path.insert(0, str(ROOT / "server"))
        import montecarlo
        mc = montecarlo.run()
        check("Monte Carlo reproducible: P50 NPV $561.5k, P10-P90 $423k-$717k", round(mc["npv"]["p50"], -2) == 561500 and
              round(mc["npv"]["p10"], -3) == 423000 and round(mc["npv"]["p90"], -3) == 717000, mc["npv"])
        check("Monte Carlo: NPV positive in >99% of runs; top driver is life extension", mc["prob_npv_positive"] > 0.99 and mc["tornado"][0]["key"] == "ext_units")
        check("adjusted ROSI = 300% at $51/t and 329% at $190/t", round(adj(51) * 100) == 300 and round(adj(190) * 100) == 329, (adj(51), adj(190)))
        # ---- regions, grid and external servers
        loc = lambda d: devs[d]["location"]  # noqa: E731
        check("device carries site, region and eGRID subregion", loc("COL-SRV-01")["site"] == "Columbus branch" and loc("COL-SRV-01")["grid"] == "RFCW")
        check("RFCW labelled coal/gas-heavy, NYUP clean, NWPP mixed",
              loc("COL-SRV-01")["label"] == "Coal/gas-heavy" and loc("ALB-DT-01")["label"] == "Clean" and loc("APP-SRV-01")["label"] == "Mixed")
        check("cloud region mapped to its grid (us-east-1 -> SRVC)", loc("AWS-TEST-05")["grid"] == "SRVC" and loc("AWS-WEB-01")["grid"] == "NWPP")
        check("provider PUE applied (AWS 1.15, Azure 1.12)", loc("AWS-TEST-05")["pue"] == 1.15 and loc("AZ-IDSYNC-06")["pue"] == 1.12)
        fp = devs["AWS-TEST-05"]["footprint"]
        check("cloud VM without watts gets a CCF energy estimate", "CCF" in (devs["AWS-TEST-05"]["power_basis"] or "") and fp["it_kwh_yr"] > 0)
        check("cloud cost = monthly bill x 12; carbon = kWh x PUE x grid", fp["bill_usd_yr"] == 6720 and
              abs(fp["kg_co2e_yr"] - fp["it_kwh_yr"] * 1.15 * loc("AWS-TEST-05")["kg_per_kwh"]) < 2)
        check("no water metric in footprints (simplified scope)", "water_l_yr" not in fp and "wue" not in loc("AWS-TEST-05"))
        check("endpoints carry no facility overhead", loc("ALB-DT-01")["pue"] == 1.0)
        check("forgotten cloud VM -> terminate recommended", any(f["recommended"].startswith("Terminate") for f in devs["AWS-TEST-05"]["flags"] if f.get("recommended")))
        check("part-time cloud VM -> schedule stop when idle", any(f["label"].startswith("Schedule") for f in devs["AWS-DEV-03"]["flags"]))
        check("busy public web VM not flagged", "consolidate" not in flags("AWS-WEB-01"))
        check("colo and cloud carbon reported as Scope 3 services", fleet["baseline"]["services_t"] > 0 and
              all("Scope 3" in a["scope"] for a in fleet["actions"] if a["hosting"] in ("cloud", "colo")))
        regs = {r["region"]: r for r in fleet["regions"]}
        check("regions are the organisation's own (no cloud regions as regions)", set(regs) - {"Unassigned"} == {"Pacific Northwest", "California", "Midwest", "Texas", "Northeast"}, sorted(regs))
        check("cloud VM owned by an org site, hosted elsewhere, carbon on the host grid",
              loc("AWS-TEST-05")["region"] == "Pacific Northwest" and loc("AWS-TEST-05")["site"] == "Ellensburg headquarters"
              and loc("AWS-TEST-05")["hosting_location"] == "AWS us-east-1 (N. Virginia)" and loc("AWS-TEST-05")["grid"] == "SRVC")
        check("colocation server owned by Columbus, hosted in Chicago (RFCW)", loc("COLO-DWH-02")["site"] == "Columbus branch" and
              loc("COLO-DWH-02")["hosting_location"] == "Chicago colocation cage" and loc("COLO-DWH-02")["grid"] == "RFCW")
        check("office grid of a region ignores its cloud servers", regs["Pacific Northwest"]["grid"] == "NWPP" and regs["Pacific Northwest"]["external_kg_yr"] > 0)
        check("hosting locations summarised", {h["hosting_location"] for h in fleet["external"]["locations"]} ==
              {"Chicago colocation cage", "AWS us-west-2 (Oregon)", "AWS us-east-1 (N. Virginia)", "Azure East US (Virginia)"})
        check("region roll-up with grid, carbon and cost", {"Midwest", "California"} <= set(regs) and
              regs["Midwest"]["label"] == "Coal/gas-heavy" and regs["Midwest"]["cost_usd_yr"] > 0)
        check("external servers listed with bills", fleet["external"]["totals"]["count"] == 9 and fleet["external"]["totals"]["bill_usd_yr"] > 0)
        st, mid = call("/api/fleet?window=3600&region=Midwest")
        check("region filter limits the fleet", st == 200 and mid["totals"]["systems"] == 10 and all(d["location"]["region"] == "Midwest" for d in mid["devices"]))
        exc = {e["key"]: e for e in fleet["exceptions"]}
        check("exceptions: idle cloud VM, comatose, dirty-grid idle, unsupported",
              "cloud_waste:AWS-TEST-05" in exc and "comatose:LEGACY-SRV-04" in exc and "dirty_grid_idle:COL-SRV-01" in exc and "unsupported:COL-LT-06" in exc)
        check("location fields validated", call("/api/telemetry", {**base, "hosting": "space"}, WRITE)[0] == 400 and
              call("/api/telemetry", {**base, "monthly_cost_usd": -5}, WRITE)[0] == 400)
        # ---- sensitive devices: read-only encryption status and admin-controlled extra checks
        devs = {d["id"]: d for d in fleet["devices"]}
        check("sensitive devices carry encryption status and who tagged them",
              devs["EXEC-LT-10"]["sensitive"] and devs["EXEC-LT-10"]["sensitive_by"] == "agent" and
              devs["EXEC-LT-10"]["encryption"]["status"] == "encrypted" and not devs["STAFF-LT-07"]["sensitive"])
        check("unencrypted sensitive HR laptop -> critical exception",
              exc.get("sensitive:SAC-LT-04", {}).get("severity") == "critical" and "not encrypted" in exc["sensitive:SAC-LT-04"]["text"])
        check("encrypted sensitive devices raise no security exception",
              not any(k in exc for k in ("sensitive:EXEC-LT-10", "sensitive:DB-SRV-02", "sensitive:OFFICE-DT-05")))
        check("non-sensitive unencrypted servers raise no security exception", "sensitive:FILE-SRV-03" not in exc)
        check("totals count sensitive devices and unprotected ones", fleet["totals"]["sensitive"] == 4 and fleet["totals"]["sensitive_unencrypted"] == 1)
        check("invalid encryption status or sensitive flag rejected",
              call("/api/telemetry", {**base, "encryption": {"status": "maybe"}}, WRITE)[0] == 400 and
              call("/api/telemetry", {**base, "sensitive": "yes"}, WRITE)[0] == 400)

        # ---- admin-only settings, notifications and the event log
        check("settings refuse the read token", admin("/api/settings/alerts", token=READ)[0] == 401)
        check("settings refuse the write token", admin("/api/settings/alerts", {"enabled": True}, token=WRITE)[0] == 401)
        check("invalid email rejected", admin("/api/settings/alerts", {"channels": {"email": {"admin_emails": ["not-an-email"]}}})[0] == 400)
        check("non-E.164 phone rejected", admin("/api/settings/alerts", {"channels": {"sms": {"to_numbers": ["5095551234"]}}})[0] == 400)
        hp = f"http://127.0.0.1:{hook.server_address[1]}"
        cfg = {"enabled": True, "min_severity": "critical", "cooldown_minutes": 60,
               "channels": {"email": {"enabled": True, "smtp_host": "127.0.0.1", "smtp_port": smtp.server_address[1], "security": "none",
                                      "from_addr": "greensight@example.edu", "admin_emails": ["it-admin@example.edu"], "other_emails": ["facilities@example.edu"],
                                      "password": "smtp-secret"},
                            "sms": {"enabled": True, "account_sid": "AC123", "auth_token": "tw-secret", "from_number": "+15095550100",
                                    "to_numbers": ["+15095551234"], "api_base": hp},
                            "push": {"enabled": True, "server": hp, "topic": "greensight-test"},
                            "webhook": {"enabled": True, "url": hp + "/hook", "format": "teams"}}}
        st, saved = admin("/api/settings/alerts", cfg)
        check("admin saves notification settings", st == 200 and saved["settings"]["enabled"])
        st, got = admin("/api/settings/alerts")
        check("secrets never returned to the browser", st == 200 and got["settings"]["channels"]["sms"]["auth_token"] == "" and
              got["settings"]["channels"]["sms"]["auth_token_set"] and "tw-secret" not in json.dumps(got))
        admin("/api/settings/alerts", {"channels": {"sms": {"auth_token": ""}}})
        stored = json.loads(Path(tmp, "runtime", "alert_settings.json").read_text())
        check("blank secret keeps the stored value", stored["channels"]["sms"]["auth_token"] == "tw-secret")
        st, _ = admin("/api/settings/alerts", {"sensitive_devices": ["DEV-LT-06"]})
        check("only the admin key can tag sensitive devices", st == 200 and
              admin("/api/settings/alerts", {"sensitive_devices": ["X"]}, token=WRITE)[0] == 401 and
              admin("/api/settings/alerts", {"sensitive_devices": "DEV-LT-06"})[0] == 400)
        time.sleep(2)
        st, f2 = call("/api/fleet?window=3600")
        d2 = {d["id"]: d for d in f2["devices"]}; e2 = {e["key"]: e for e in f2["exceptions"]}
        check("admin-tagged device gets the extra checks (encryption unknown -> high)",
              d2["DEV-LT-06"]["sensitive"] and d2["DEV-LT-06"]["sensitive_by"] == "admin" and e2.get("sensitive:DEV-LT-06", {}).get("severity") == "high")
        st, test = admin("/api/settings/alerts/test", {})
        check("test send reaches email, SMS, push and webhook", st == 200 and all(v.startswith("ok") for v in test["results"].values()) and len(test["results"]) == 4,
              test)
        check("test email delivered to admin and extra recipients", MAIL and "it-admin@example.edu" in MAIL[-1] and "facilities@example.edu" in MAIL[-1])
        check("Twilio SMS request formed", any("Messages.json" in p and "To=%2B15095551234" in b for p, h, b in HOOKS))
        check("ntfy push sent with high priority", any(p == "/greensight-test" and h.get("Priority") == "5" for p, h, b in HOOKS))
        # incident: a saturated database must open a critical event and notify once
        MAIL.clear()
        HOOKS.clear()
        inc = subprocess.run([sys.executable, str(ROOT / "simulator" / "simulator.py"), "--server", URL, "--backfill", "12", "--cycles", "1", "--scenario", "incident",
                              "--prefix", "I-"], env=env, cwd=ROOT, capture_output=True, text=True, timeout=120)
        check("incident scenario ran", inc.returncode == 0, inc.stderr[-300:])
        time.sleep(2)
        st, ev = admin("/api/events/evaluate", {})
        check("critical event notified on all channels", st == 200 and ev["new"] > 0 and ev["notified"] and all(v.startswith("ok") for v in ev["notified"].values()), ev)
        check("notification names the saturated database", any("I-DB-SRV-02" in m for m in MAIL))
        st, ev2 = admin("/api/events/evaluate", {})
        check("same event not re-sent within the cooldown", st == 200 and ev2["new"] == 0 and not ev2["notified"])
        st, evs = call("/api/events")
        crit = [e for e in evs["events"] if e["key"] == "capacity:I-DB-SRV-02"]
        check("event log records the critical event", crit and crit[0]["severity"] == "critical" and crit[0]["notified"])
        check("viewer cannot acknowledge", admin("/api/events/ack", {"ids": [crit[0]["id"]]}, token=READ)[0] == 401)
        st, _ = admin("/api/events/ack", {"ids": [crit[0]["id"]], "by": "tester"})
        st2, evs = call("/api/events")
        check("admin acknowledges an event", st == 200 and any(e["id"] == crit[0]["id"] and e["ack_by"] == "tester" for e in evs["events"]))

        # ---- agent controls: allow-listed, limited, two-person, signed run-time settings; GreenSight's own footprint
        sys.path.insert(0, str(ROOT / "client"))
        import settings_policy as sp
        check("agents view needs the read token", call("/api/agents", token="x" * 30)[0] == 401)
        st, av = call("/api/agents")
        known = [a["device"] for a in av["agents"]] if av else []
        check("agents report their own load and settings", st == 200 and len(known) >= 60 and
              all(a["status"].get("rss_mb") and a["status"].get("cpu_percent") is not None for a in av["agents"] if a["source"] == "simulated"))
        fp = av["footprint"]
        check("own footprint is estimated, labelled and under 2% of savings", fp["total_kwh"] > 0 and fp["share_of_savings_carbon"] < 2
              and all("estimate" in r["basis"] for r in fp["rows"]))
        two = ["EXEC-LT-10", "STAFF-LT-07"]
        okset = {"mode": "eco", "checks": {"encryption": False}}
        check("viewer and agent keys cannot propose changes",
              call("/api/agents/changes", {"targets": two, "settings": okset, "proposed_by": "op"}, READ)[0] == 401 and
              call("/api/agents/changes", {"targets": two, "settings": okset, "proposed_by": "op"}, WRITE)[0] == 401)
        bad = [{"command": "shutdown /s"}, {"server": "https://evil.example"}, {"interval_seconds": 5}, {"upload_every_seconds": 5000},
               {"mode": "turbo"}, {"pause_until": time.time() + 8 * 86400}, {"mode": "troubleshoot", "revert_at": time.time() + 3 * 86400},
               {"checks": {"wipe_disk": True}}]
        check("anything outside the allow-list or limits is rejected", all(
            admin("/api/agents/changes", {"targets": two, "settings": b, "proposed_by": "op"})[0] == 400 for b in bad))
        check("unknown agents rejected", admin("/api/agents/changes", {"targets": ["NOPE-1"], "settings": okset, "proposed_by": "op"})[0] == 400)
        check("changes to more than 50 agents need confirmation",
              admin("/api/agents/changes", {"targets": known, "settings": okset, "proposed_by": "op"})[0] == 400)
        st, pr = admin("/api/agents/changes", {"targets": two, "settings": okset, "proposed_by": "Olivia", "note": "test"})
        check("operator proposes a change (pending, not delivered)", st == 200 and json.loads(pr["payload"])["targets"] == sorted(two))
        try:
            import base64
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            key = Ed25519PrivateKey.generate()
            pub = os.path.join(env["GS_RUNTIME"], "approver_public_key.pem")
            Path(pub).write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
            sig = base64.b64encode(key.sign(pr["payload"].encode())).decode()
            check("two-person rule: proposer cannot approve", admin("/api/agents/changes/approve", {"seq": pr["seq"], "signature": sig, "approved_by": "olivia"})[0] == 400)
            wrong = base64.b64encode(Ed25519PrivateKey.generate().sign(pr["payload"].encode())).decode()
            check("signature from another key rejected by the server", admin("/api/agents/changes/approve", {"seq": pr["seq"], "signature": wrong, "approved_by": "Arjun"})[0] == 400)
            check("viewer cannot approve", admin("/api/agents/changes/approve", {"seq": pr["seq"], "signature": sig, "approved_by": "Arjun"}, token=READ)[0] == 401)
            st, apv = admin("/api/agents/changes/approve", {"seq": pr["seq"], "signature": sig, "approved_by": "Arjun"})
            check("approver signs; server checks the signature", st == 200 and apv["server_verified"])
            sim = subprocess.run([sys.executable, str(ROOT / "simulator" / "simulator.py"), "--server", URL, "--backfill", "0", "--cycles", "2",
                                  "--interval", "1", "--settings-key", pub], env=env, cwd=ROOT, capture_output=True, text=True, timeout=120)
            time.sleep(2)
            st, av = call("/api/agents")
            got = {a["device"]: a for a in av["agents"]}
            check("targeted agents verify and apply the signed change; others do not",
                  all(got[d]["status"]["settings_seq"] == pr["seq"] and got[d]["status"]["mode"] == "eco" for d in two) and
                  got["OFFICE-DT-05"]["status"]["settings_seq"] == 0, sim.stdout[-300:])
            check("encryption check stays on for sensitive devices",
                  got["EXEC-LT-10"]["status"]["checks"]["encryption"] and not got["STAFF-LT-07"]["status"]["checks"]["encryption"])
            bundle = {"payload": pr["payload"], "signature": sig}
            tampered = {"payload": pr["payload"].replace('"eco"', '"troubleshoot"'), "signature": sig}
            pk = sp.load_public_key(Path(pub).read_bytes())
            check("agent rejects a tampered change", sp.pick([tampered], "EXEC-LT-10", 0, pk)[0] is None and "signature" in sp.pick([tampered], "EXEC-LT-10", 0, pk)[1])
            check("agent ignores replayed (old) changes", sp.pick([bundle], "EXEC-LT-10", pr["seq"], pk)[0] is None)
            check("agent ignores expired changes", sp.pick([bundle], "EXEC-LT-10", 0, pk, now=time.time() + 8 * 86400)[0] is None)
            check("agent ignores changes for other devices", sp.pick([bundle], "OFFICE-DT-05", 0, pk)[0] is None)
            ch = sp.verify(bundle, pk)
            s_tr = sp.validate({"mode": "troubleshoot", "revert_at": ch["issued"] + 3600}, ch["issued"])
            check("troubleshoot mode switches itself off", sp.effective(s_tr, ch["issued"] + 60)[4] == "troubleshoot" and
                  sp.effective(s_tr, ch["issued"] + 3700)[4] == "normal")
            # a pause opens an event that says readings are unknown
            st, pz = admin("/api/agents/changes", {"targets": ["STAFF-LT-07"], "settings": {"pause_until": int(time.time()) + 3600}, "proposed_by": "Olivia"})
            admin("/api/agents/changes/approve", {"seq": pz["seq"], "signature": base64.b64encode(key.sign(pz["payload"].encode())).decode(), "approved_by": "Arjun"})
            time.sleep(2)
            _, fz = call("/api/fleet?window=3600")
            check("an approved pause opens an agent-control event", any(e["key"] == f"agent_control:pause:{pz['seq']}" and e["severity"] == "warn" for e in fz["exceptions"]))
            # real agent applies a signed change and remembers it
            try:
                import psutil  # noqa: F401
                state = os.path.join(tmp, "agent_state.json")
                argv = [sys.executable, str(ROOT / "client" / "agent.py"), "--server", URL, "--device", "AGENT-T", "--once", "--settings-key", pub, "--state-file", state]
                subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
                st, pa = admin("/api/agents/changes", {"targets": ["AGENT-T"], "settings": {"mode": "eco"}, "proposed_by": "Olivia"})
                admin("/api/agents/changes/approve", {"seq": pa["seq"], "signature": base64.b64encode(key.sign(pa["payload"].encode())).decode(), "approved_by": "Arjun"})
                r1 = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
                saved = json.loads(Path(state).read_text()) if Path(state).exists() else {}
                check("real agent verifies, applies and stores a signed change", f"#{pa['seq']}" in r1.stdout and saved.get("seq") == pa["seq"], r1.stdout[-300:])
                r2 = subprocess.run(argv[:-4] + ["--no-remote-config"], env=env, capture_output=True, text=True, timeout=60)
                check("--no-remote-config agent ignores dashboard settings", "remote settings: off" in r2.stdout, r2.stdout[-200:])
            except ImportError:
                print("SKIP real agent settings checks (psutil not installed)")
        except ImportError:
            print("SKIP signed settings checks (cryptography not installed)")
        st, av = call("/api/agents")
        check("audit log records proposals and approvals in an intact hash chain", av["audit"]["chain_ok"] and
              {"proposed", "approved and signed"} <= {e["action"] for e in av["audit"]["entries"]})
        import sqlite3
        with sqlite3.connect(env["GS_DB"]) as c:
            c.execute("UPDATE agent_audit SET actor = 'someone else' WHERE id = 1")
        check("editing a past audit entry breaks the chain", not call("/api/agents")[1]["audit"]["chain_ok"])
        check("invalid agent status rejected", call("/api/telemetry", {**base, "timestamp": time.time(), "agent_status": {"remote_config": "root"}}, WRITE)[0] == 400
              and call("/api/telemetry", {**base, "timestamp": time.time(), "agent_status": {"run": "x"}}, WRITE)[0] == 400)

        # ---- options: packages built from the evidence, grouped by action
        st, fp = call("/api/fleet?window=3600")
        P = fp.get("packages") or {}
        pk = {p["id"]: p for p in P.get("packages", [])}
        check("four packages are built from the evidence", set(pk) == {"safe", "recommended", "impact", "low_cost"} and P.get("default") == "recommended")
        acts = {a["device"] + "|" + a["lever"]: a for a in fp["actions"]}
        def opt_of(it):
            return next(o for o in acts[it["key"]]["options"] if o["name"] == it["option"])
        allit = [it for p in pk.values() for it in p["items"]]
        check("packages never count not-feasible or zero-saving options", allit and all(opt_of(i)["feasible"] and ((opt_of(i)["usd_yr"] or 0) > 0 or (opt_of(i)["kg_co2e_yr"] or 0) > 0) for i in allit))
        check("packages never count weak evidence (only High or Medium confidence)", all(i["confidence"] in ("High", "Medium") for i in allit))
        check("Safe start: recommended, High confidence, low effort, payback within a year",
              all(opt_of(i).get("recommended") and i["confidence"] == "High" and opt_of(i)["effort"] == "Low" and (not i["one_off"] or i["payback_months"] <= 12) for i in pk["safe"]["items"]))
        check("Recommended uses each device's recommended option", all(opt_of(i).get("recommended") for i in pk["recommended"]["items"]))
        check("Maximum impact picks the most CO2e on each device", all(
            (opt_of(i)["kg_co2e_yr"] or 0) >= max((o["kg_co2e_yr"] or 0) for o in acts[i["key"]]["options"] if o["feasible"] and ((o["usd_yr"] or 0) > 0 or (o["kg_co2e_yr"] or 0) > 0)) for i in pk["impact"]["items"]))
        check("Low upfront cost keeps one-off costs at $500 or less per device", all(i["one_off"] <= 500 for i in pk["low_cost"]["items"]))
        check("groups add up to the package totals and open the right devices", all(
            sum(g["usd_yr"] for g in p["groups"]) == p["usd_yr"] or abs(sum(g["usd_yr"] for g in p["groups"]) - p["usd_yr"]) <= len(p["groups"])
            for p in pk.values()) and all(set(g["keys"]) <= set(acts) and g["count"] == len(g["keys"]) for p in pk.values() for g in p["groups"]))
        check("not-feasible options stay visible in the device detail", any(not o["feasible"] for a in fp["actions"] for o in a["options"]))

        # ---- share QR code: read-only viewer link, decodable
        check("share QR needs the read token", call("/api/share-qr", token="x" * 30)[0] == 401)
        st, sq = call("/api/share-qr")
        check("share QR carries the read token only and is a valid SVG", st == 200 and sq["link"].endswith("#token=" + READ)
              and WRITE not in sq["link"] and sq["svg"].startswith("<svg") and sq["local"] is True)
        import qr as _qr
        mat = _qr.encode("https://abc-def-ghi-jkl.trycloudflare.com/#token=" + "R" * 43, "M")
        check("QR encoder picks a small version for a viewer link", len(mat) in (41, 45))
        try:
            import cv2, numpy as np
            def _img(m, k=10, b=4):
                a = np.full(((len(m) + 2 * b) * k,) * 2, 255, np.uint8)
                for y, row in enumerate(m):
                    for x, v in enumerate(row):
                        if v:
                            a[(y + b) * k:(y + b + 1) * k, (x + b) * k:(x + b + 1) * k] = 0
                return a
            txt = "https://abc-def-ghi-jkl.trycloudflare.com/#token=" + "R" * 43
            check("QR code decodes back to the exact link (OpenCV)", cv2.QRCodeDetector().detectAndDecode(_img(_qr.encode(txt, "M")))[0] == txt)
        except ImportError:
            print("SKIP QR decode check (opencv not installed)")

        # ---- progress: baseline snapshots and shared action statuses
        check("snapshots need the read token", call("/api/snapshots", token="x" * 30)[0] == 401)
        check("viewer cannot take a snapshot", admin("/api/snapshots", {"label": "x"}, token=READ)[0] == 401)
        st, sn = admin("/api/snapshots", {"label": "before pilot ring 1", "by": "Olivia"})
        st2, hist_s = call("/api/snapshots")
        mine = next((x for x in hist_s["snapshots"] if x["id"] == (sn or {}).get("id")), None) if st2 == 200 else None
        check("admin takes a labelled snapshot; history shows it with coverage", st == 200 and mine is not None and mine["label"] == "before pilot ring 1"
              and isinstance(mine["low_coverage"], bool) and mine["total_t"] > 0 and hist_s["baseline_id"] is not None)
        check("first snapshot is the official baseline", hist_s["baseline_id"] == min(x["id"] for x in hist_s["snapshots"]))
        check("later snapshots show the change since the baseline", mine is not None and (mine["id"] == hist_s["baseline_id"] or "vs_baseline" in mine))
        check("baseline can be moved to another snapshot (admin)", admin("/api/snapshots/baseline", {"id": sn["id"]})[0] == 200
              and call("/api/snapshots")[1]["baseline_id"] == sn["id"] and admin("/api/snapshots/baseline", {"id": 99999})[0] == 400)
        k = next(iter(a["device"] + "|" + a["lever"] for a in call("/api/fleet?window=3600")[1]["actions"]))
        check("viewer cannot change an action status", admin("/api/actions/status", {"key": k, "status": "Approved"}, token=READ)[0] == 401)
        check("invalid status, key or date rejected",
              admin("/api/actions/status", {"key": k, "status": "Deleted"})[0] == 400 and admin("/api/actions/status", {"key": "no-bar", "status": "Done"})[0] == 400
              and admin("/api/actions/status", {"key": k, "status": "Done", "due": "next week"})[0] == 400)
        st, _ = admin("/api/actions/status", {"key": k, "status": "Approved", "owner": "Infrastructure", "due": "2027-01-15", "note": "Retire", "by": "Olivia"})
        shared = call("/api/actions/status")[1]["statuses"].get(k, {})
        check("action status is shared through the server (not one browser)", st == 200 and shared.get("status") == "Approved" and shared.get("due") == "2027-01-15")
        acts = {e["action"] for e in call("/api/agents")[1]["audit"]["entries"]}
        check("snapshots, baseline changes and statuses are in the audit log", {"snapshot taken (manual)", "official baseline set", "action status"} <= acts)

        # durations: a slow reading interval (agent on battery in Eco mode) is not turned into unknown time
        t0 = time.time() - 3 * 1200
        slow = [{**base, "device_id": "BATTERY-ECO", "timestamp": t0 + k * 1200, "interval_seconds": 1200, "cpu_percent": 3} for k in range(3)]
        call("/api/telemetry", slow, WRITE)
        time.sleep(2)
        st, fl = call("/api/fleet?window=3600")
        dv = {d["id"]: d for d in fl["devices"]}.get("BATTERY-ECO") if st == 200 else None
        check("slow readings (1,200 s, battery + Eco) are credited, not counted as unknown",
              dv is not None and dv["durations"]["unknown"] < 600 and sum(v for k, v in dv["durations"].items() if k != "unknown") >= 2000,
              dv and dv["durations"])

        # ---- reports
        ctype, xb = raw("/api/report.xlsx?window=3600")
        z = zipfile.ZipFile(io.BytesIO(xb))
        sheets = z.read("xl/workbook.xml").decode()
        check("Excel report is a valid workbook with the key sheets", "spreadsheetml" in ctype and z.testzip() is None and
              all(f'name="{n}"' in sheets for n in ("Summary", "Exceptions", "Events", "Regions", "Sites", "External", "Hosting locations", "Fleet", "Actions", "Baseline", "Grid factors")))
        try:
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(xb))
            check("workbook opens in openpyxl with data rows", wb["Fleet"].max_row > 60 and wb["External"].max_row >= 10)
        except ImportError:
            print("SKIP openpyxl check")
        ctype, cb = raw("/api/report.csv?table=regions&window=3600")
        text = cb.decode("utf-8-sig")
        check("CSV report per table", "text/csv" in ctype and text.splitlines()[0].startswith("Region,") and "Midwest" in text)
        call("/api/telemetry", {**base, "device_id": "=HYPERLINK(1)", "timestamp": time.time()}, WRITE)
        time.sleep(2)
        _, cb = raw("/api/report.csv?table=fleet&window=3600")
        check("CSV formula injection neutralised", "'=HYPERLINK" in cb.decode("utf-8-sig"))
        check("reports need the read token", call("/api/report.csv?table=fleet", token="x" * 30)[0] == 401)
        _, w24 = call("/api/fleet?window=86400")
        check("24-hour window served with a longer cache", w24["cache_s"] == 60 and w24["window"] == 86400)
    finally:
        srv.terminate()
        srv.wait(timeout=5)
        smtp.shutdown()
        hook.shutdown()
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
