# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""Progress: baseline snapshots and shared action statuses (server side).

Snapshots
  * The first snapshot is the official baseline (taken automatically once data arrives).
  * One snapshot is taken automatically each month (the first evaluation in a new calendar month),
    and an administrator can take one at any time with a label ("before pilot ring 1").
  * Snapshots are append-only: they cannot be edited or deleted. An administrator may choose a later
    snapshot as the official baseline (for example once coverage reaches 95%); that is logged.
  * A snapshot with coverage under 95% is flagged "low coverage" so nobody claims savings from
    missing data.

Action statuses
  * Proposed -> Approved -> Done -> Verified (or Rejected), with owner, due date and a note.
  * Stored on the server so leaders, engineers and admins all see the same status, not one browser's.

Every snapshot, baseline change and status change is written to the hash-chained audit log
(agentctl.audit), so editing history afterwards is detectable.
"""
import json
import re
import time

import agentctl

STATUSES = ("Proposed", "Approved", "Done", "Verified", "Rejected")
LOW_COVERAGE = 95.0
SNAPSHOT_WINDOW = 86400
_KEY = re.compile(r"^[^|]{1,100}\|[a-z_]{1,30}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS snapshots(
                   id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, kind TEXT NOT NULL, label TEXT,
                   taken_by TEXT, month TEXT, data TEXT NOT NULL)""")
    c.execute("CREATE TABLE IF NOT EXISTS progress_meta(k TEXT PRIMARY KEY, v TEXT)")
    c.execute("""CREATE TABLE IF NOT EXISTS action_status(
                   key TEXT PRIMARY KEY, status TEXT NOT NULL, owner TEXT, due TEXT, note TEXT, ts REAL, by TEXT)""")


# ----------------------------------------------------------------------------- snapshots
def _summary(fleet, statuses):
    b, t = fleet.get("baseline") or {}, fleet.get("totals") or {}
    q = b.get("data_quality") or {}
    systems = t.get("systems") or 0
    coverage = round(100 * (t.get("fresh") or 0) / systems, 1) if systems else 0.0
    done = sum(1 for s in statuses.values() if s["status"] in ("Done", "Verified"))
    return {"devices": b.get("devices", systems), "systems": systems, "coverage_pct": coverage,
            "low_coverage": coverage < LOW_COVERAGE,
            "total_t": round(b.get("total_t") or 0, 3), "scope2_t": round(b.get("scope2_t") or 0, 3),
            "scope3_t": round(b.get("scope3_t") or 0, 3), "kwh_yr": round(b.get("kwh_yr") or 0),
            "cost_usd": round(b.get("cost_usd") or 0), "power_measured": q.get("power_measured", 0),
            "power_modelled": q.get("power_modelled", 0), "power_missing": q.get("power_missing", 0),
            "actions_done": done, "actions_open": len(fleet.get("actions") or []),
            "window_s": SNAPSHOT_WINDOW}


def take(c, fleet, kind, label, by):
    data = _summary(fleet, statuses(c))
    now = time.time()
    month = time.strftime("%Y-%m", time.localtime(now))
    cur = c.execute("INSERT INTO snapshots(ts, kind, label, taken_by, month, data) VALUES(?,?,?,?,?,?)",
                    (now, kind, (label or "")[:80], (by or "")[:40], month, json.dumps(data)))
    sid = cur.lastrowid
    if not c.execute("SELECT v FROM progress_meta WHERE k = 'baseline'").fetchone():
        c.execute("INSERT INTO progress_meta VALUES('baseline', ?)", (str(sid),))
    agentctl.audit(c, by or "system", f"snapshot taken ({kind})", None,
                   f"#{sid} {label or ''}: {data['total_t']} t CO2e, {data['kwh_yr']} kWh, ${data['cost_usd']}, coverage {data['coverage_pct']}%")
    return sid


def auto(c, fleet, now=None):
    """Called by the background watcher: first baseline once data exists, then one snapshot per calendar month."""
    if not fleet or not (fleet.get("totals") or {}).get("systems"):
        return None
    now = now or time.time()
    month = time.strftime("%Y-%m", time.localtime(now))
    if not c.execute("SELECT 1 FROM snapshots LIMIT 1").fetchone():
        return take(c, fleet, "baseline", "Baseline (first snapshot)", "system")
    if not c.execute("SELECT 1 FROM snapshots WHERE month = ? AND kind IN ('baseline', 'monthly')", (month,)).fetchone():
        return take(c, fleet, "monthly", time.strftime("Monthly %B %Y", time.localtime(now)), "system")
    return None


def set_baseline(c, sid, by):
    if not c.execute("SELECT 1 FROM snapshots WHERE id = ?", (sid,)).fetchone():
        raise ValueError("No snapshot with that number")
    c.execute("INSERT OR REPLACE INTO progress_meta VALUES('baseline', ?)", (str(sid),))
    agentctl.audit(c, by or "admin", "official baseline set", None, f"snapshot #{sid}")
    return {"baseline": sid}


def history(c):
    row = c.execute("SELECT v FROM progress_meta WHERE k = 'baseline'").fetchone()
    base_id = int(row[0]) if row else None
    snaps = [{"id": i, "ts": ts, "kind": k, "label": l, "taken_by": by, **json.loads(d)}
             for i, ts, k, l, by, _, d in c.execute("SELECT * FROM snapshots ORDER BY id")]
    base = next((s for s in snaps if s["id"] == base_id), None)
    prev = None
    for s in snaps:
        for ref, name in ((base, "vs_baseline"), (prev, "vs_previous")):
            if ref and ref is not s:
                s[name] = {k: round(s[k] - ref[k], 3) for k in ("total_t", "scope2_t", "scope3_t", "kwh_yr", "cost_usd")}
        prev = s
    return {"baseline_id": base_id, "low_coverage_pct": LOW_COVERAGE, "snapshots": snaps[::-1]}


# ----------------------------------------------------------------------------- action statuses
def statuses(c):
    return {k: {"status": s, "owner": o, "due": d, "note": n, "ts": ts, "by": by}
            for k, s, o, d, n, ts, by in c.execute("SELECT * FROM action_status")}


def set_status(c, body):
    key, st = body.get("key"), body.get("status")
    if not isinstance(key, str) or not _KEY.match(key):
        raise ValueError("Invalid action key")
    if st not in STATUSES:
        raise ValueError("Status must be one of: " + ", ".join(STATUSES))
    due = body.get("due") or None
    if due is not None and (not isinstance(due, str) or not _DATE.match(due)):
        raise ValueError("Due date must be YYYY-MM-DD")
    owner = str(body.get("owner") or "")[:60] or None
    note = str(body.get("note") or "")[:200] or None
    by = str(body.get("by") or "admin")[:40]
    old = c.execute("SELECT status FROM action_status WHERE key = ?", (key,)).fetchone()
    c.execute("INSERT OR REPLACE INTO action_status VALUES(?,?,?,?,?,?,?)", (key, st, owner, due, note, time.time(), by))
    agentctl.audit(c, by, "action status", None, f"{key}: {old[0] if old else 'Proposed'} -> {st}" + (f" (owner {owner}, due {due})" if owner or due else ""))
    return {"key": key, "status": st}
