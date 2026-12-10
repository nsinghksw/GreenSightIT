# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""Agent settings that the dashboard may change at run time, and the rules that keep that safe.

Shared by the agent, the simulator and the server, so all three apply the same limits.

Safety model (see README section 2e):
  * Allow-list. Only the keys in SCHEMA exist. Anything else, including any attempt to run a command,
    change the computer's own settings, install software or change the server address or key, is rejected.
  * Limits are checked twice: by the server when a change is proposed, and again by every agent.
  * Signed. A change is applied only if it carries a valid Ed25519 signature from the approver key.
    The private key never lives on the GreenSight server; agents hold only the public key, pinned at
    install. A hacked server therefore cannot push settings.
  * No replay. Each change has a sequence number; an agent never applies a number it has already passed.
    Changes also expire if they are not picked up within 7 days.
  * Fail safe. If anything is wrong, the agent keeps its current settings (or the defaults) and keeps
    monitoring. Troubleshoot mode and pauses switch themselves off.
"""
import base64
import json
import time

KIND = "greensight-agent-settings"
MODES = {"normal": 60, "eco": 300, "troubleshoot": 15}   # default seconds between readings per mode
MIN_INTERVAL, MAX_INTERVAL = 15, 3600
MIN_UPLOAD, MAX_UPLOAD = 60, 900
MAX_PAUSE_S = 7 * 86400
MAX_TROUBLESHOOT_S = 24 * 3600
MAX_VALID_S = 7 * 86400
MAX_TARGETS = 5000
LARGE_CHANGE = 50            # changes to more agents need an explicit second confirmation
CHECKS = ("gpu", "sleep_settings", "encryption", "dark_data")

DEFAULTS = {"mode": "normal", "interval_seconds": 60, "upload_every_seconds": 300, "on_battery": "slow",
            "checks": {c: True for c in CHECKS}, "pause_until": None, "revert_at": None}

SCHEMA = ("mode", "interval_seconds", "upload_every_seconds", "on_battery", "checks", "pause_until", "revert_at")


class Rejected(ValueError):
    pass


def _int(v, lo, hi, name):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise Rejected(f"{name} must be between {lo} and {hi}")
    return int(v)


def validate(settings, issued):
    """Return a complete, checked settings dict, or raise Rejected. `issued` is the change's issue time."""
    if not isinstance(settings, dict):
        raise Rejected("settings must be an object")
    extra = set(settings) - set(SCHEMA)
    if extra:
        raise Rejected("not allowed: " + ", ".join(sorted(extra)))
    s = json.loads(json.dumps(DEFAULTS))
    mode = settings.get("mode", "normal")
    if mode not in MODES:
        raise Rejected("mode must be normal, eco or troubleshoot")
    s["mode"] = mode
    s["interval_seconds"] = MODES[mode] if mode == "troubleshoot" else _int(settings.get("interval_seconds", MODES[mode]), MIN_INTERVAL, MAX_INTERVAL, "interval_seconds")
    s["upload_every_seconds"] = _int(settings.get("upload_every_seconds", DEFAULTS["upload_every_seconds"]), MIN_UPLOAD, MAX_UPLOAD, "upload_every_seconds")
    if settings.get("on_battery", "slow") not in ("slow", "pause"):
        raise Rejected("on_battery must be slow or pause")
    s["on_battery"] = settings.get("on_battery", "slow")
    checks = settings.get("checks", {})
    if not isinstance(checks, dict) or set(checks) - set(CHECKS) or not all(isinstance(v, bool) for v in checks.values()):
        raise Rejected("checks must be on/off values for: " + ", ".join(CHECKS))
    s["checks"].update(checks)
    pu = settings.get("pause_until")
    if pu is not None:
        s["pause_until"] = _int(pu, issued, issued + MAX_PAUSE_S, "pause_until (at most 7 days)")
    if mode == "troubleshoot":
        ra = settings.get("revert_at")
        s["revert_at"] = _int(ra if ra is not None else issued + 3600, issued + 60, issued + MAX_TROUBLESHOOT_S, "revert_at (at most 24 h)")
    elif settings.get("revert_at") is not None:
        raise Rejected("revert_at is only used with troubleshoot mode")
    return s


def payload(seq, targets, settings, proposed_by, note, now=None):
    """Build the exact text the approver signs. The server cannot change it afterwards without breaking the signature."""
    now = int(now or time.time())
    if not isinstance(targets, list) or not 1 <= len(targets) <= MAX_TARGETS or not all(isinstance(t, str) and 0 < len(t) <= 100 for t in targets):
        raise Rejected(f"targets must list 1 to {MAX_TARGETS} device IDs")
    body = {"kind": KIND, "version": 1, "seq": int(seq), "issued": now, "valid_until": now + MAX_VALID_S,
            "targets": sorted(set(targets)), "settings": validate(settings, now),
            "proposed_by": str(proposed_by or "operator")[:40], "note": str(note or "")[:200]}
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


def crypto_available():
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: F401
        return True
    except ImportError:
        return False


def load_public_key(pem_bytes):
    from cryptography.hazmat.primitives import serialization
    return serialization.load_pem_public_key(pem_bytes)


def verify(bundle, public_key):
    """Check signature and shape. Returns the parsed change dict, or raises Rejected."""
    if not isinstance(bundle, dict) or not isinstance(bundle.get("payload"), str) or not isinstance(bundle.get("signature"), str):
        raise Rejected("malformed change")
    from cryptography.exceptions import InvalidSignature
    try:
        public_key.verify(base64.b64decode(bundle["signature"], validate=True), bundle["payload"].encode())
    except (InvalidSignature, ValueError):
        raise Rejected("signature not valid for the pinned approver key")
    ch = json.loads(bundle["payload"])
    if ch.get("kind") != KIND or ch.get("version") != 1 or not isinstance(ch.get("seq"), int):
        raise Rejected("not a GreenSight settings change")
    ch["settings"] = validate(ch.get("settings"), ch.get("issued", 0))   # agent re-checks every limit itself
    return ch


def pick(bundles, device, last_seq, public_key, now=None):
    """Agent side: choose the newest valid change for this device. Returns (change or None, error or None)."""
    now = now or time.time()
    best, err = None, None
    for b in bundles or []:
        try:
            ch = verify(b, public_key)
        except Rejected as e:
            err = str(e)
            continue
        if device not in ch["targets"] or ch["seq"] <= last_seq:
            continue
        if now > ch["valid_until"]:
            err = f"change {ch['seq']} expired before it was picked up"
            continue
        if best is None or ch["seq"] > best["seq"]:
            best = ch
    return best, err


def effective(s, now=None, on_battery=False, sensitive=False):
    """What the agent actually does right now: (seconds between readings, upload every, paused, checks, mode)."""
    now = now or time.time()
    mode, interval = s["mode"], s["interval_seconds"]
    if mode == "troubleshoot" and s.get("revert_at") and now >= s["revert_at"]:
        mode, interval = "normal", MODES["normal"]           # troubleshoot switches itself off
    paused = bool(s.get("pause_until") and now < s["pause_until"])
    if on_battery and not paused:
        if s["on_battery"] == "pause":
            paused = True
        else:
            interval = min(MAX_INTERVAL, interval * 4)
    checks = dict(s["checks"])
    if sensitive:
        checks["encryption"] = True                          # can never be switched off on sensitive devices
    upload = max(s["upload_every_seconds"], interval) if mode != "troubleshoot" else interval
    return interval, upload, paused, checks, mode
