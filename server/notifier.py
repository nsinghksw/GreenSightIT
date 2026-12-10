# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""Notification channels for GreenSight IT critical events (standard library only).

Channels an administrator can enable in the dashboard (Alerts tab, admin token required):
  * email   - SMTP (STARTTLS on 587, implicit TLS on 465). Works with Microsoft 365, Gmail
              (app password), SendGrid, Amazon SES or an internal relay. Admin and extra recipients.
  * sms     - Twilio Programmable Messaging REST API to one or more phone numbers (E.164).
  * push    - ntfy (ntfy.sh or self-hosted): free phone push notifications via the ntfy app.
  * webhook - JSON POST to Microsoft Teams (Workflows), Slack incoming webhook or any endpoint.

Settings live in .runtime/alert_settings.json (private file, never shipped, never returned with
secrets to the browser). Messages contain device names, sites and finding text only: no user
names, no file contents, no tokens.
"""
import base64
import json
import re
import smtplib
import ssl
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

EMAIL_RE = re.compile(r"^[^@\s,;<>]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")
PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")
SEVERITIES = ("critical", "high", "warn", "info")
CATEGORIES = {
    "offline": "Server / edge / cloud host stopped reporting",
    "capacity": "Resource pressure or saturation",
    "cloud_waste": "Idle cloud VM still billing",
    "comatose": "Comatose server (no useful work)",
    "dirty_grid_idle": "Idle host on a coal/gas-heavy grid",
    "unsupported": "Device out of vendor/OS support",
    "gpu_idle": "Idle GPU accelerator",
    "telemetry_gap": "Telemetry gaps",
    "battery": "Weak battery",
    "unusual_pattern": "Unusual usage pattern",
    "dark_data": "Dark data for owner review",
    "sensitive": "Sensitive device unencrypted, unknown or missing",
    "agent_control": "Agent controls: pauses, large changes, rejected changes",
}
SECRET_FIELDS = {"email": ["password"], "sms": ["auth_token"], "push": ["token"], "webhook": ["url"]}

DEFAULTS = {
    "enabled": False,
    "min_severity": "critical",
    "categories": {k: k in ("offline", "capacity", "cloud_waste", "comatose", "unsupported", "sensitive", "agent_control") for k in CATEGORIES},
    "regions": [],                      # empty = all regions
    "sensitive_devices": [],            # admin-tagged device IDs that hold sensitive data
    "cooldown_minutes": 60,             # do not repeat the same event key within this time
    "max_per_hour": 20,                 # flood guard across all events
    "evaluate_seconds": 30,
    "notify_resolved": False,
    "dashboard_url": "",
    "channels": {
        "email": {"enabled": False, "smtp_host": "", "smtp_port": 587, "security": "starttls", "username": "", "password": "",
                  "from_addr": "", "admin_emails": [], "other_emails": []},
        "sms": {"enabled": False, "provider": "twilio", "account_sid": "", "auth_token": "", "from_number": "", "to_numbers": [],
                "api_base": "https://api.twilio.com"},
        "push": {"enabled": False, "server": "https://ntfy.sh", "topic": "", "token": ""},
        "webhook": {"enabled": False, "url": "", "format": "teams"},
    },
}


# ----------------------------------------------------------------------------- settings
def merge(base, new):
    out = json.loads(json.dumps(base))
    for k, v in (new or {}).items():
        if isinstance(out.get(k), dict) and isinstance(v, dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = v
    return out


def _url_ok(url, allow_local_http=True):
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if u.scheme == "https" and u.hostname:
        return True
    return allow_local_http and u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1")


def validate(cfg, current):
    """Validate an admin's settings update and merge it with the current settings.
    Secret fields left blank keep their stored value; list them in clear_secrets to remove them."""
    if not isinstance(cfg, dict):
        raise ValueError("Settings object required")
    clear = set(cfg.pop("clear_secrets", []) or [])
    for ch, fields in SECRET_FIELDS.items():
        c = (cfg.get("channels") or {}).get(ch)
        if isinstance(c, dict):
            for f in fields:
                if not c.get(f):
                    c.pop(f, None)
                    if f"{ch}.{f}" in clear:
                        c[f] = ""
    s = merge(current, cfg)
    if s["min_severity"] not in SEVERITIES:
        raise ValueError("min_severity must be one of " + ", ".join(SEVERITIES))
    s["categories"] = {k: bool(s["categories"].get(k, False)) for k in CATEGORIES}
    if not isinstance(s["regions"], list) or len(s["regions"]) > 50 or not all(isinstance(r, str) and 0 < len(r) <= 80 for r in s["regions"]):
        raise ValueError("Invalid regions")
    sd = s.get("sensitive_devices", [])
    if not isinstance(sd, list) or len(sd) > 1000 or not all(isinstance(x, str) and 0 < len(x) <= 100 for x in sd):
        raise ValueError("Invalid sensitive_devices")
    s["sensitive_devices"] = sorted(set(sd))
    for key, lo, hi in (("cooldown_minutes", 1, 1440), ("max_per_hour", 1, 500), ("evaluate_seconds", 10, 3600)):
        v = s[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ValueError(f"{key} must be {lo}-{hi}")
    if s["dashboard_url"] and not _url_ok(s["dashboard_url"]):
        raise ValueError("dashboard_url must be https")
    e = s["channels"]["email"]
    for k in ("admin_emails", "other_emails"):
        if not isinstance(e[k], list) or len(e[k]) > 25 or not all(isinstance(x, str) and EMAIL_RE.match(x) for x in e[k]):
            raise ValueError(f"Invalid address in {k}")
    if e["from_addr"] and not EMAIL_RE.match(e["from_addr"]):
        raise ValueError("Invalid from address")
    if e["security"] not in ("starttls", "ssl", "none"):
        raise ValueError("security must be starttls, ssl or none")
    if e["security"] == "none" and e["smtp_host"] not in ("", "127.0.0.1", "localhost"):
        raise ValueError("Unencrypted SMTP is allowed only to a local relay (127.0.0.1)")
    if not isinstance(e["smtp_port"], int) or not 1 <= e["smtp_port"] <= 65535:
        raise ValueError("Invalid SMTP port")
    sm = s["channels"]["sms"]
    if not isinstance(sm["to_numbers"], list) or len(sm["to_numbers"]) > 10 or not all(isinstance(x, str) and PHONE_RE.match(x) for x in sm["to_numbers"]):
        raise ValueError("Phone numbers must be E.164, e.g. +15095551234")
    if sm["from_number"] and not PHONE_RE.match(sm["from_number"]):
        raise ValueError("SMS sender must be E.164")
    if not _url_ok(sm["api_base"]):
        raise ValueError("Invalid SMS API base")
    p = s["channels"]["push"]
    if p["server"] and not _url_ok(p["server"]):
        raise ValueError("ntfy server must be https")
    if p["topic"] and not re.match(r"^[A-Za-z0-9_-]{1,64}$", p["topic"]):
        raise ValueError("ntfy topic: letters, digits, - and _ only")
    w = s["channels"]["webhook"]
    if w["url"] and not _url_ok(w["url"]):
        raise ValueError("Webhook URL must be https")
    if w["format"] not in ("teams", "slack", "generic"):
        raise ValueError("Webhook format must be teams, slack or generic")
    for ch in s["channels"].values():
        ch["enabled"] = bool(ch.get("enabled"))
    s["enabled"] = bool(s["enabled"])
    s["notify_resolved"] = bool(s["notify_resolved"])
    return s


def masked(s):
    """Copy safe to send to the browser: secrets replaced by a 'set' flag."""
    out = json.loads(json.dumps(s))
    for ch, fields in SECRET_FIELDS.items():
        for f in fields:
            out["channels"][ch][f + "_set"] = bool(s["channels"][ch].get(f))
            out["channels"][ch][f] = ""
    return out


# ----------------------------------------------------------------------------- message
def compose(events, settings, resolved=False):
    n = len(events)
    worst = min((SEVERITIES.index(e["severity"]) for e in events), default=0)
    head = f"GreenSight IT: {'resolved' if resolved else SEVERITIES[worst].upper()} - {n} event{'s' if n != 1 else ''}"
    lines = []
    for e in events[:15]:
        where = " · ".join(x for x in (e.get("site"), e.get("region")) if x)
        lines.append(f"[{e['severity'].upper()}] {e['device']} ({where}): {e['text']}")
    if n > 15:
        lines.append(f"... and {n - 15} more")
    url = settings.get("dashboard_url")
    if url:
        lines.append("Dashboard: " + url)
    lines.append("Read-only decision support: GreenSight changes nothing on any device.")
    short = f"{head}. " + "; ".join(f"{e['device']}: {e['category']}" for e in events[:4]) + (" ..." if n > 4 else "")
    return head, "\n".join(lines), short[:300], SEVERITIES[worst]


# ----------------------------------------------------------------------------- channels
def _http(url, data, headers, timeout=10):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "GreenSight-Notifier/2.1", **headers}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status


def send_email(c, subject, body):
    to = list(dict.fromkeys(c["admin_emails"] + c["other_emails"]))
    if not (c["smtp_host"] and c["from_addr"] and to):
        raise ValueError("SMTP host, sender and at least one recipient are required")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, c["from_addr"], ", ".join(to)
    msg.set_content(body)
    ctx = ssl.create_default_context()
    if c["security"] == "ssl":
        smtp = smtplib.SMTP_SSL(c["smtp_host"], c["smtp_port"], timeout=15, context=ctx)
    else:
        smtp = smtplib.SMTP(c["smtp_host"], c["smtp_port"], timeout=15)
    with smtp:
        if c["security"] == "starttls":
            smtp.starttls(context=ctx)
        if c["username"]:
            smtp.login(c["username"], c["password"])
        smtp.send_message(msg)
    return f"sent to {len(to)} address(es)"


def send_sms(c, text):
    if not (c["account_sid"] and c["auth_token"] and c["from_number"] and c["to_numbers"]):
        raise ValueError("Twilio account SID, auth token, sender and at least one number are required")
    auth = base64.b64encode(f"{c['account_sid']}:{c['auth_token']}".encode()).decode()
    url = f"{c['api_base'].rstrip('/')}/2010-04-01/Accounts/{urllib.parse.quote(c['account_sid'])}/Messages.json"
    for n in c["to_numbers"]:
        data = urllib.parse.urlencode({"To": n, "From": c["from_number"], "Body": text[:320]}).encode()
        _http(url, data, {"Authorization": "Basic " + auth, "Content-Type": "application/x-www-form-urlencoded"})
    return f"sent to {len(c['to_numbers'])} number(s)"


def send_push(c, title, text, severity):
    if not (c["server"] and c["topic"]):
        raise ValueError("ntfy server and topic are required")
    prio = {"critical": "5", "high": "4", "warn": "3", "info": "2"}[severity]
    headers = {"Title": title.encode("ascii", "replace").decode(), "Priority": prio, "Tags": "warning" if prio >= "4" else "information_source"}
    if c.get("token"):
        headers["Authorization"] = "Bearer " + c["token"]
    _http(c["server"].rstrip("/") + "/" + c["topic"], text.encode(), headers)
    return "push sent"


def send_webhook(c, title, text, events):
    if not c["url"]:
        raise ValueError("Webhook URL is required")
    if c["format"] == "generic":
        body = {"title": title, "text": text, "events": events}
    else:  # Slack incoming webhooks and Teams Workflows both accept a 'text' field
        body = {"text": f"*{title}*\n{text}" if c["format"] == "slack" else f"**{title}**\n\n" + text.replace("\n", "\n\n")}
    _http(c["url"], json.dumps(body).encode(), {"Content-Type": "application/json"})
    return "webhook delivered"


def dispatch(settings, events, resolved=False, only=None):
    """Send one combined message for a batch of events on every enabled channel.
    Returns {channel: 'ok: ...' | 'error: ...'}. Never raises."""
    title, body, short, sev = compose(events, settings, resolved)
    results = {}
    ch = settings["channels"]
    jobs = {
        "email": lambda: send_email(ch["email"], title, body),
        "sms": lambda: send_sms(ch["sms"], short),
        "push": lambda: send_push(ch["push"], title, body, sev),
        "webhook": lambda: send_webhook(ch["webhook"], title, body, events),
    }
    for name, job in jobs.items():
        if (only and name != only) or (not only and not ch[name]["enabled"]):
            continue
        try:
            results[name] = "ok: " + job()
        except (OSError, ValueError, smtplib.SMTPException, urllib.error.URLError) as e:
            results[name] = "error: " + str(e)[:160]
    return results
