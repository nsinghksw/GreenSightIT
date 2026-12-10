# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""GreenSight IT assessment engine.

Turns stored samples into auditable evidence and lever flags. Rules are deliberately
simple and visible; every flag carries a plain-language reason. Nothing here changes
a device. Principles carried over from the pilot:
  * A missing heartbeat is UNKNOWN time, never 'off' and never a saving.
  * Each sample's state is credited until the next sample, capped at 2.5 x its
    declared interval (max 3,600 s, the longest interval agents allow). The remainder of a gap is unknown.
  * Low CPU is a screening signal only; memory, GPU and evidence coverage are checked.
"""
import json
import math
import time

import grid
import options as option_engine
import patterns as pattern_engine

STATES = ("busy", "active", "idle", "sleep", "off")
GRID_KG_PER_KWH = 770.884 / 2204.62   # EPA eGRID2023 U.S. average (default when a device declares no grid)
PUE = 1.54                             # Uptime Institute 2025 global average (default on-prem PUE)
SEVERITY_RANK = {"critical": 0, "high": 1, "warn": 2, "info": 3}
SLEEP_WATTS = 3.0                      # typical desktop sleep draw
FEMP_DESKTOP_SAVING_KWH = 240.0        # 294 - 54 kWh/yr, FEMP ENERGY STAR desktop table
SERVER_NON_ENERGY_SAVING = 2000.0      # ENERGY STAR: $500 licence + $1,500 maintenance per removed server

# Evidence thresholds. The simulator compresses a day into a few minutes, so its
# minimum span is shorter; real agents need at least 8 observed hours.
MIN_SAMPLES = 30
MIN_COVERAGE = 0.8
MIN_SPAN = {"simulated": 600, "agent": 8 * 3600}


# ----------------------------------------------------------------------------- action playbook
# Each lever maps a data signal to a concrete action, an owner, the carbon mechanism and how
# the result is verified with the same telemetry (closed loop: measure -> act -> re-measure).
PLAYBOOK = {
    "power": {
        "action": "Apply a 15-minute sleep policy (Intune/Group Policy) with wake-on-LAN for overnight patching",
        "owner": "Endpoint / desktop team", "effort": "Low", "scope": "Scope 2 (purchased electricity)",
        "verify": "Sleep state appears within 48 h; overnight watts fall to ~3 W; kWh vs baseline",
    },
    "consolidate": {
        "action": "Confirm owner and dependencies, carry out the recommended option (retire, virtualize or pool), then power off freed hardware",
        "owner": "Infrastructure team + service owner", "effort": "Medium", "scope": "Scope 2 (server + cooling via PUE)",
        "verify": "Host stops reporting after sign-off; receiving host stays below P95 80%; rack meter drop",
    },
    "extend": {
        "action": "Keep for a 5th year: battery/SSD/RAM refresh if needed; remove from this year's purchase order",
        "owner": "Asset management + purchasing", "effort": "Low", "scope": "Scope 3 (avoided manufacturing)",
        "verify": "Purchase order reduced; device keeps passing workload and health tests next quarter",
    },
    "rightsize": {
        "action": "Specify the lower configuration at next refresh (workload persona catalogue); no change for current user",
        "owner": "Purchasing + service owner", "effort": "Low", "scope": "Scope 3 (smaller embodied footprint; not claimed)",
        "verify": "Next purchase matches persona; post-refresh P95 still below 70%",
    },
    "storage": {
        "action": "Send candidate list to the data owner; archive approved data to a cold tier; defer storage expansion",
        "owner": "Data owner + storage team", "effort": "Medium", "scope": "Scope 3 (deferred drives; not claimed)",
        "verify": "Owner decision logged; storage forecast pushed out; nothing deleted without approval",
    },
    "replace": {
        "action": "Replace at refresh with a right-sized EPEAT / ENERGY STAR model; wipe (NIST 800-88) and recycle via R2v3/e-Stewards",
        "owner": "Asset management", "effort": "Low", "scope": "Responsible end of life",
        "verify": "Certificate of sanitisation and recycling on file",
    },
}
EFFORT_RANK = {"Low": 1, "Medium": 2, "High": 3}


# ----------------------------------------------------------------------------- carbon baseline factors
# Embodied (manufacturing) kg CO2e per device and service life used to annualise it.
# Laptop value is sourced (Dell Latitude 5450 PCF, manufacturing stage). Others are planning
# assumptions to replace with supplier product carbon footprints during the pilot.
EMBODIED = {
    "laptop": {"kg": 81, "life": 4, "basis": "Dell Latitude 5450 PCF (manufacturing)"},
    "desktop": {"kg": 200, "life": 4, "basis": "assumption - replace with supplier PCF"},
    "server": {"kg": 1300, "life": 5, "basis": "assumption - replace with supplier PCF"},
    "edge": {"kg": 40, "life": 5, "basis": "assumption - replace with supplier PCF"},
    "unknown": {"kg": 100, "life": 4, "basis": "assumption"},
}
GPU_EMBODIED_KG = 150   # per discrete GPU card (assumption)
ORG_COUNTS = {"desktop": 3000, "laptop": 2000, "server": 80}   # composite organisation in the proposal


def baseline_class(s):
    loc = s.get("location") or {}
    if loc.get("hosting") == "cloud":
        return "cloud VM"
    if loc.get("hosting") == "colo":
        return "colo server"
    return s["type"] if s["type"] in EMBODIED else "unknown"


def baseline(devices):
    """Annual IT carbon footprint baseline from telemetry.

    Scope 2: on-prem electricity (device kWh x site PUE x the device's own grid factor).
    Scope 3 services: colocation and cloud electricity, location-based estimate (Cat. 1 purchased services).
    Scope 3 embodied: manufacturing / service life for owned hardware (cloud hardware is the provider's).
    """
    rows = {}
    measured = modelled = missing = 0
    for s in devices:
        c = baseline_class(s)
        t = s["type"] if s["type"] in EMBODIED else "unknown"
        loc, fp = s.get("location") or {}, s.get("footprint")
        r = rows.setdefault(c, {"class": c, "devices": 0, "kwh_yr": 0.0, "scope2_t": 0.0, "scope3_t": 0.0, "services_t": 0.0,
                                "embodied_t": 0.0, "cost_usd": 0.0, "power_known": 0})
        r["devices"] += 1
        if fp:
            r["power_known"] += 1
            r["kwh_yr"] += fp["facility_kwh_yr"]
            if loc.get("external"):
                r["services_t"] += fp["kg_co2e_yr"] / 1000
            else:
                r["scope2_t"] += fp["kg_co2e_yr"] / 1000
            r["cost_usd"] += fp["total_cost_usd_yr"]
            basis = (s.get("power_basis") or "").lower()
            is_measured = "measured" in basis and "not measured" not in basis
            measured += is_measured
            modelled += not is_measured
        else:
            missing += 1
        if loc.get("hosting") != "cloud":
            e = EMBODIED[t]
            kg = e["kg"] + GPU_EMBODIED_KG * len(s["specs"]["gpus"])
            r["embodied_t"] += kg / e["life"] / 1000
    out = []
    for c, r in rows.items():
        r["scope3_t"] = r["services_t"] + r["embodied_t"]
        tot = r["scope2_t"] + r["scope3_t"]
        basis = EMBODIED.get(c, {}).get("basis") or ("provider hardware (not counted)" if c == "cloud VM" else EMBODIED["server"]["basis"])
        out.append({**{k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items()}, "total_t": round(tot, 3),
                    "kg_per_device": round(tot * 1000 / r["devices"]), "embodied_basis": basis})
    out.sort(key=lambda x: -x["total_t"])
    total2 = sum(r["scope2_t"] for r in out)
    total3 = sum(r["scope3_t"] for r in out)
    org = []
    for t, n in ORG_COUNTS.items():
        r = next((x for x in out if x["class"] == t), None)
        if r and r["devices"]:
            s2 = r["scope2_t"] / max(1, r["power_known"]) * n if r["power_known"] else 0.0
            s3 = r["scope3_t"] / r["devices"] * n
            org.append({"class": t, "devices": n, "scope2_t": round(s2, 1), "scope3_t": round(s3, 1), "total_t": round(s2 + s3, 1),
                        "kwh_yr": round(r["kwh_yr"] / max(1, r["power_known"]) * n)})
    kwh = sum(r["kwh_yr"] for r in out)
    kg = sum((s.get("footprint") or {}).get("kg_co2e_yr", 0) for s in devices)
    return {
        "by_class": out, "scope2_t": round(total2, 2), "scope3_t": round(total3, 2), "total_t": round(total2 + total3, 2),
        "services_t": round(sum(r["services_t"] for r in out), 2), "embodied_t": round(sum(r["embodied_t"] for r in out), 2),
        "kwh_yr": round(kwh), "cost_usd": round(sum(r["cost_usd"] for r in out)),
        "devices": sum(r["devices"] for r in out),
        "data_quality": {"power_measured": measured, "power_modelled": modelled, "power_missing": missing},
        "org_estimate": {"rows": org, "total_t": round(sum(x["total_t"] for x in org), 1),
                         "scope2_t": round(sum(x["scope2_t"] for x in org), 1), "scope3_t": round(sum(x["scope3_t"] for x in org), 1),
                         "kwh_yr": sum(x["kwh_yr"] for x in org), "counts": ORG_COUNTS},
        "factors": {"grid_kg_per_kwh": round(kg / kwh, 4) if kwh else round(GRID_KG_PER_KWH, 4), "grid_basis": "energy-weighted average of each device's own eGRID subregion",
                    "pue": PUE, "price": grid.PRICE, "embodied": EMBODIED, "gpu_embodied_kg": GPU_EMBODIED_KG,
                    "facility": grid.FACILITY},
    }


def pct(values, q):
    if not values:
        return None
    v = sorted(values)
    return v[max(0, math.ceil(q * len(v)) - 1)]


def stats(values):
    if not values:
        return None
    return {"min": round(min(values), 1), "mean": round(sum(values) / len(values), 1),
            "p95": round(pct(values, 0.95), 1), "peak": round(max(values), 1)}


def current_year():
    t = time.gmtime()
    return t.tm_year + t.tm_yday / 366.0


def summarize(dev_rows, now, window, audit=None, latest=None):
    """dev_rows: ordered tuples (device, ts, source, type, state, cpu, mem, gpu, watts, interval, user, payload|None, hour).
    latest: the device's most recent full payload (loaded once, not per row, to keep 24-hour windows fast)."""
    if not dev_rows:
        return None
    latest = latest or json.loads(dev_rows[-1][11])
    source = latest.get("source", "agent")
    dur = {s: 0.0 for s in STATES}
    unknown = 0.0
    idle_no_user = 0.0
    user_known = False
    energy_wh = 0.0
    watt_seconds = 0.0
    idle_watt_sum = 0.0
    idle_watt_secs = 0.0
    start = max(now - window, dev_rows[0][1])
    for i, r in enumerate(dev_rows):
        ts, state, cpu, watts, interval = r[1], r[4], r[5], r[8], r[9] or 15
        end = dev_rows[i + 1][1] if i + 1 < len(dev_rows) else now
        gap = max(0.0, min(end, now) - ts)
        cap = min(3600.0, max(2.0, 2.5 * interval))
        covered = min(gap, cap)
        unknown += gap - covered
        if state not in STATES:
            state = "idle" if cpu < 10 else "busy" if cpu >= 80 else "active"
        dur[state] += covered
        if watts is not None:
            energy_wh += watts * covered / 3600.0
            watt_seconds += covered
            if state == "idle":
                idle_watt_sum += watts * covered
                idle_watt_secs += covered
        if state == "idle":
            if r[10] is not None:
                user_known = True
                if r[10] == 0:
                    idle_no_user += covered
    covered_total = sum(dur.values())
    span = max(1.0, now - start)
    cpu = [r[5] for r in dev_rows]
    mem = [r[6] for r in dev_rows]
    gpu = [r[7] for r in dev_rows if r[7] is not None]
    interval = dev_rows[-1][9] or 15
    age = now - dev_rows[-1][1]
    fresh = age <= max(60.0, 3 * interval)
    avg_watts = (energy_wh * 3600.0 / watt_seconds) if watt_seconds else None
    loc = grid.resolve(latest, latest.get("device_type", "unknown"))
    power_basis = latest.get("power_basis")
    if avg_watts is None and loc["hosting"] == "cloud" and latest.get("vcpu"):
        # cloud VM without a watt model: Cloud Carbon Footprint estimate from mean vCPU utilisation
        avg_watts = grid.cloud_watts(loc["provider"], latest["vcpu"], (latest.get("memory_bytes") or 0) / 2**30, sum(cpu) / len(cpu))
        power_basis = "CCF vCPU estimate (not measured)"
    coverage = covered_total / span
    evidence_ok = (len(dev_rows) >= MIN_SAMPLES and coverage >= MIN_COVERAGE
                   and span >= MIN_SPAN.get(source, MIN_SPAN["agent"]))
    inv = latest.get("inventory") or {}
    pol = latest.get("power_policy") or {}
    s = {
        "id": dev_rows[-1][0], "type": latest.get("device_type", "unknown"), "os": latest.get("os"),
        "source": source, "role": latest.get("role"), "last_seen": dev_rows[-1][1], "age_s": round(age, 1),
        "fresh": fresh, "state_now": (latest.get("operating_state") or ("idle" if latest["cpu_percent"] < 10 else "busy" if latest["cpu_percent"] >= 80 else "active")) if fresh else "unknown",
        "cpu_now": latest["cpu_percent"], "mem_now": latest["memory_percent"],
        "gpu_now": dev_rows[-1][7], "watts_now": latest.get("power_watts"), "power_basis": power_basis,
        "cpu": stats(cpu), "mem": stats(mem), "gpu": stats(gpu),
        "samples": len(dev_rows), "span_s": round(span), "coverage": round(coverage, 3), "evidence_ok": evidence_ok,
        "durations": {**{k: round(v) for k, v in dur.items()}, "unknown": round(unknown + max(0.0, span - covered_total - unknown))},
        "idle_no_user_s": round(idle_no_user) if user_known else None,
        "energy_kwh": round(energy_wh / 1000.0, 4), "avg_watts": round(avg_watts, 1) if avg_watts is not None else None,
        "annual_kwh_est": round(avg_watts * 8.76, 0) if avg_watts is not None else None,
        "specs": {"cpu_count": latest.get("cpu_count"), "memory_gb": round((latest.get("memory_bytes") or 0) / 2**30),
                  "disk_gb": round((latest.get("disk_total_bytes") or 0) / 1e9),
                  "gpus": [g.get("name") for g in latest.get("gpu") or []]},
        "inventory": inv, "power_policy": pol, "sim_hour": latest.get("sim_hour"),
        "encryption": latest.get("encryption"), "sensitive_declared": bool(latest.get("sensitive")),
        "location": loc, "vcpu": latest.get("vcpu"),
        "file_audit": summarize_audit(audit),
        "flags": [], "alerts": [],
    }
    s["footprint"] = grid.footprint(loc, s["annual_kwh_est"], s["type"])
    avg_idle_watts = idle_watt_sum / idle_watt_secs if idle_watt_secs else None
    apply_rules(s, covered_total, avg_idle_watts)
    s["_profile"] = pattern_engine.profile(dev_rows, s["durations"]) if evidence_ok and len(dev_rows[0]) > 12 else None
    return s


def summarize_audit(fa):
    if not fa:
        return None
    return {k: fa.get(k) for k in ("scanned_files", "scanned_bytes", "candidate_files", "candidate_bytes", "stale_days")}


def flag(s, lever, label, reason, kwh=0.0, usd=0.0, tco2=0.0, **override):
    pb = {**PLAYBOOK.get(lever, {}), **override}
    s["flags"].append({"lever": lever, "label": label, "reason": reason,
                       "kwh_yr": round(kwh), "usd_yr": round(usd), "tco2_yr": round(tco2, 3),
                       "action": pb.get("action"), "owner": pb.get("owner"), "effort": pb.get("effort"),
                       "scope": pb.get("scope"), "verify": pb.get("verify")})


def apply_rules(s, covered, avg_idle_watts):
    t = s["type"]
    cpu95 = (s["cpu"] or {}).get("p95")
    mem95 = (s["mem"] or {}).get("p95")
    gpu95 = (s["gpu"] or {}).get("p95") if s["gpu"] else None
    d = s["durations"]
    # ---- alerts (service protection and data quality)
    if not s["fresh"]:
        s["alerts"].append({"level": "warn", "text": "No recent heartbeat: latest values are stale (time counted as unknown, not off)"})
    if cpu95 is not None and (cpu95 >= 80 or (mem95 or 0) >= 85):
        s["alerts"].append({"level": "high", "text": f"Resource pressure: P95 CPU {cpu95}% / memory {mem95}%; do not consolidate onto this host"})
    span = max(1, s["span_s"])
    if d["unknown"] / span > 0.2:
        s["alerts"].append({"level": "warn", "text": f"Telemetry gaps: {round(100 * d['unknown'] / span)}% of window unknown"})
    if not s["evidence_ok"]:
        s["flags"].append({"lever": "evidence", "label": "Insufficient evidence", "reason": "Needs more samples, coverage or observed span before screening", "kwh_yr": 0, "usd_yr": 0, "tco2_yr": 0})
        return
    loc = s["location"]
    price, ef, pue = loc["price"], loc["kg_per_kwh"], loc["pue"]
    # ---- 1 power management (desktops)
    if t == "desktop" and covered > 0 and d["sleep"] == 0 and d["off"] == 0:
        share = None
        basis = ""
        if s["idle_no_user_s"] is not None:
            share = s["idle_no_user_s"] / covered
            basis = "idle with no user present"
        elif not s["power_policy"].get("sleep_after_minutes"):
            share = d["idle"] / covered * 0.6
            basis = "idle (user presence unknown, 60% assumed unattended)"
        if share is not None and share >= 0.25:
            if avg_idle_watts:
                kwh = max(0.0, avg_idle_watts - SLEEP_WATTS) * share * 8760 / 1000
            else:
                kwh = FEMP_DESKTOP_SAVING_KWH
            flag(s, "power", "Enable verified sleep", f"Never slept; {round(100 * share)}% of time {basis}", kwh, kwh * price, kwh * ef / 1000)
    # ---- 2 server consolidation (on-prem, colocation) and cloud VM waste
    bill = (loc["monthly_cost_usd"] or 0) * 12
    cloud = loc["hosting"] == "cloud"
    idle_share = d["idle"] / covered if covered else 0
    cloud_ops = dict(action="Owner confirms need; rightsize the instance, schedule stop when idle or terminate; delete orphaned disks",
                     owner="Cloud / FinOps team + service owner", scope=loc["scope"],
                     verify="Instance size/schedule changed; next invoice lower; CPU P95 stays below 80%")
    if t == "server" and cpu95 is not None and cpu95 < 20 and (mem95 or 0) < 50 and (gpu95 is None or gpu95 < 10):
        kwh = (s["avg_watts"] or 300) * 8.76 * pue
        why = f"P95 CPU {cpu95}%, memory {mem95}%" + (f", GPU {gpu95}%" if gpu95 is not None else "")
        if cloud:
            label = "Stop / terminate idle cloud VM" if cpu95 < 5 else "Rightsize / schedule cloud VM"
            flag(s, "consolidate", label, why + (f"; bill ${bill:,.0f}/yr" if bill else ""), kwh, bill * 0.5, kwh * ef / 1000, **cloud_ops)
        else:
            label = "Retire (comatose)" if cpu95 < 5 else "Consolidate / virtualize"
            usd = (bill if loc["hosting"] == "colo" and bill else kwh * price) + SERVER_NON_ENERGY_SAVING
            flag(s, "consolidate", label, why, kwh, usd, kwh * ef / 1000, scope=loc["scope"])
    elif cloud and t == "server" and idle_share >= 0.4 and (cpu95 or 0) < 80:
        # busy part of the day only (sandbox, nightly batch): pay-per-hour cloud should not run idle
        kwh = (s["avg_watts"] or 0) * 8.76 * pue * idle_share
        flag(s, "consolidate", "Schedule cloud VM off when idle",
             f"Idle {round(100 * idle_share)}% of covered time; P95 CPU {cpu95}%" + (f"; bill ${bill:,.0f}/yr" if bill else ""),
             kwh, bill * idle_share * 0.9, kwh * ef / 1000, **cloud_ops)
    # ---- 3 useful-life extension
    inv = s["inventory"]
    if t in ("laptop", "desktop") and inv.get("purchase_year"):
        age = current_year() - inv["purchase_year"]
        s["inventory"] = {**inv, "age_years": round(age, 1)}
        if age >= 3.5:
            problems = []
            if cpu95 is not None and cpu95 >= 70:
                problems.append(f"P95 CPU {cpu95}%")
            if mem95 is not None and mem95 >= 80:
                problems.append(f"P95 memory {mem95}%")
            if inv.get("battery_health_percent") is not None and inv["battery_health_percent"] < 70:
                problems.append(f"battery {inv['battery_health_percent']}%")
            if inv.get("support_ok") is False:
                problems.append("vendor/OS support ending")
            if problems:
                flag(s, "replace", "Replace at refresh", "Due for refresh and fails: " + ", ".join(problems))
            else:
                flag(s, "extend", "Extend life 1 year", f"{age:.1f} years old; workload and health tests pass", 0, 850, 0.081)
    # ---- 4 right-size next purchase
    if t in ("laptop", "desktop"):
        high_spec = s["specs"]["memory_gb"] >= 32 or bool(s["specs"]["gpus"])
        if high_spec and cpu95 is not None and cpu95 < 40 and (mem95 or 0) < 40 and (gpu95 is None or gpu95 < 10):
            flag(s, "rightsize", "Lower spec at next purchase",
                 f"{s['specs']['memory_gb']} GB" + (" + GPU" if s["specs"]["gpus"] else "") + f" but P95 CPU {cpu95}%, memory {mem95}%" + (f", GPU {gpu95}%" if gpu95 is not None else ""), 0, 250, 0)
    # ---- 5 storage review
    fa = s["file_audit"]
    if fa and fa.get("candidate_bytes"):
        flag(s, "storage", "Owner review of stale data", f"{fa['candidate_bytes'] / 2**30:.1f} GiB not accessed or modified in {fa.get('stale_days', 90)} days")


def group(rows):
    out = {}
    for r in rows:
        out.setdefault(r[0], []).append(r)
    return out


def exceptions(devices):
    """Critical findings and exceptions: what needs attention now, with a severity and a stable key.
    The key (category:device) lets the event log open, de-duplicate and resolve events over time."""
    out = []

    def add(s, sev, cat, text):
        loc = s.get("location") or {}
        out.append({"key": f"{cat}:{s['id']}", "device": s["id"], "type": s["type"], "role": s.get("role"), "severity": sev,
                    "category": cat, "text": text, "site": loc.get("site"), "region": loc.get("region"),
                    "grid": loc.get("grid"), "grid_label": loc.get("label"), "hosting": loc.get("hosting"),
                    "hosting_location": loc.get("hosting_location")})

    for s in devices:
        loc = s.get("location") or {}
        infra = s["type"] in ("server", "edge") or loc.get("external")
        cpu95 = (s["cpu"] or {}).get("p95")
        mem95 = (s["mem"] or {}).get("p95")
        if not s["fresh"]:
            if infra:
                add(s, "critical", "offline", f"No heartbeat for {round(s['age_s'] / 60, 1)} min: service host may be down (time counted as unknown)")
            else:
                add(s, "info", "offline", "Endpoint not reporting (normal when taken home or switched off)")
        if s["fresh"] and cpu95 is not None:
            if infra and (cpu95 >= 90 or (mem95 or 0) >= 92):
                add(s, "critical", "capacity", f"Saturated: P95 CPU {cpu95}% / memory {mem95}%. Add resources or move load; never consolidate onto it")
            elif cpu95 >= 80 or (mem95 or 0) >= 85:
                add(s, "high", "capacity", f"Resource pressure: P95 CPU {cpu95}% / memory {mem95}%")
        span = max(1, s["span_s"])
        if s["durations"]["unknown"] / span > 0.2:
            add(s, "warn", "telemetry_gap", f"{round(100 * s['durations']['unknown'] / span)}% of the window has no data")
        inv = s.get("inventory") or {}
        if inv.get("support_ok") is False:
            add(s, "high", "unsupported", "Vendor/OS support ending: security patching at risk")
        if inv.get("battery_health_percent") is not None and inv["battery_health_percent"] < 60:
            add(s, "warn", "battery", f"Battery health {inv['battery_health_percent']}%: replace battery or device")
        gpu95 = (s["gpu"] or {}).get("p95") if s["gpu"] else None
        if s["evidence_ok"] and gpu95 is not None and gpu95 < 10 and s["type"] == "server":
            add(s, "warn", "gpu_idle", f"GPU P95 {gpu95}%: expensive accelerator idle")
        fa = s.get("file_audit") or {}
        if fa.get("scanned_bytes") and fa.get("candidate_bytes", 0) >= 50 * 2**30 and fa["candidate_bytes"] / fa["scanned_bytes"] >= 0.25:
            add(s, "warn", "dark_data", f"Dark data: {fa['candidate_bytes'] / 2**30:,.0f} GiB ({100 * fa['candidate_bytes'] / fa['scanned_bytes']:.0f}%) not used in {fa.get('stale_days', 90)} days; send the list to the data owner (never auto-deleted)")
        for f in s["flags"]:
            if f["lever"] == "consolidate":
                if loc.get("hosting") == "cloud":
                    bill = loc.get("monthly_cost_usd")
                    idle_pct = round(100 * s["durations"]["idle"] / max(1, sum(v for k, v in s["durations"].items() if k != "unknown")))
                    what = f"Cloud VM idle {idle_pct}% of the time" if f["label"].startswith("Schedule") else f"Idle cloud VM (P95 CPU {cpu95}%)"
                    add(s, "high", "cloud_waste", what + (f", costing ${bill:,.0f}/month" if bill else ""))
                elif f["label"].startswith("Retire"):
                    add(s, "high", "comatose", f"Comatose server: {f['reason']}")
                if loc.get("label") == "Coal/gas-heavy" and loc.get("hosting") != "cloud":
                    add(s, "high", "dirty_grid_idle", f"Idle host on a coal/gas-heavy grid ({loc.get('grid')}, {loc.get('kg_per_kwh')} kg CO2e/kWh)")
        if s.get("sensitive"):
            enc = s.get("encryption") or {}
            st = enc.get("status", "unknown")
            if st == "not_encrypted":
                add(s, "critical", "sensitive", f"Sensitive device not encrypted ({enc.get('method') or 'disk encryption'} off): turn on encryption through the device-management tool (e.g. Intune or Jamf)")
            elif st == "unknown":
                add(s, "high", "sensitive", "Sensitive device: encryption status unknown; confirm in the device-management tool")
            if not s["fresh"] and s["type"] in ("laptop", "desktop"):
                add(s, "high", "sensitive", f"Sensitive device silent for {round(s['age_s'] / 60, 1)} min: confirm it is not lost; lock or wipe through the device-management tool if missing")
        if s.get("pattern") and s["pattern"].get("unusual"):
            add(s, "info", "unusual_pattern", f"Unusual for its usage pattern ('{s['pattern']['pattern']}')")
    out.sort(key=lambda e: (SEVERITY_RANK.get(e["severity"], 9), e["category"], e["device"]))
    return out


def movable(s):
    loc = s.get("location") or {}
    return s["type"] == "server" and loc.get("hosting") in ("on-prem", "colo")


def cleanest_server_grid(devices):
    """Cleanest grid among sites that already host servers: the realistic destination for movable workloads."""
    used = {s["location"]["grid"] for s in devices if movable(s)} or {s["location"]["grid"] for s in devices}
    return min((grid.classify(g) for g in used), key=lambda g: g["kg_per_kwh"], default=grid.classify("US"))


def regions(devices, exc, cleanest):
    """Region / site roll-up with grid, energy, carbon and cost, plus clean-grid shift potential
    (movable on-prem/colo server load re-hosted at the cleanest server site already in the estate)."""
    reg = {}
    for s in devices:
        loc, fp = s.get("location") or {}, s.get("footprint") or {}
        r = reg.setdefault(loc.get("region", "Unassigned"), {"region": loc.get("region", "Unassigned"), "sites": {}, "devices": 0, "fresh": 0,
                                                              "kwh_yr": 0, "kg_co2e_yr": 0.0, "cost_usd_yr": 0,
                                                              "external": 0, "flags": 0, "save_usd_yr": 0, "save_kg_yr": 0.0,
                                                              "critical": 0, "high": 0, "grids": {}, "shift_kg_yr": 0.0,
                                                              "external_kwh_yr": 0, "external_kg_yr": 0.0, "external_cost_usd_yr": 0, "ext_grids": {}})
        if movable(s) and fp:
            r["shift_kg_yr"] += max(0.0, fp["facility_kwh_yr"] * (loc["kg_per_kwh"] - cleanest["kg_per_kwh"]))
        r["devices"] += 1
        r["fresh"] += s["fresh"]
        r["external"] += bool(loc.get("external"))
        r["kwh_yr"] += fp.get("facility_kwh_yr", 0)
        r["kg_co2e_yr"] += fp.get("kg_co2e_yr", 0)
        r["cost_usd_yr"] += fp.get("total_cost_usd_yr", 0)
        site = r["sites"].setdefault(loc.get("site", "Unassigned"), {"site": loc.get("site"), "grid": None, "label": None, "kg_per_kwh": None,
                                                                     "devices": 0, "external": 0, "kwh_yr": 0, "kg_co2e_yr": 0.0,
                                                                     "cost_usd_yr": 0, "external_kg_yr": 0.0, "hosted_at": []})
        site["devices"] += 1
        if loc.get("external"):
            site["external"] += 1
            site["external_kg_yr"] = round(site["external_kg_yr"] + fp.get("kg_co2e_yr", 0), 1)
            if loc.get("hosting_location") not in site["hosted_at"]:
                site["hosted_at"].append(loc.get("hosting_location"))
            r["external_kwh_yr"] += fp.get("facility_kwh_yr", 0)
            r["external_kg_yr"] += fp.get("kg_co2e_yr", 0)
            r["external_cost_usd_yr"] += fp.get("total_cost_usd_yr", 0)
            r["ext_grids"][loc.get("grid")] = r["ext_grids"].get(loc.get("grid"), 0) + fp.get("facility_kwh_yr", 0)
        elif site["grid"] is None:
            site["grid"], site["label"], site["kg_per_kwh"] = loc.get("grid"), loc.get("label"), loc.get("kg_per_kwh")
        site["kwh_yr"] += fp.get("facility_kwh_yr", 0)
        site["kg_co2e_yr"] = round(site["kg_co2e_yr"] + fp.get("kg_co2e_yr", 0), 1)
        site["cost_usd_yr"] += fp.get("total_cost_usd_yr", 0)
        if not loc.get("external"):   # the region's own grid = where its offices draw power
            r["grids"][loc.get("grid")] = r["grids"].get(loc.get("grid"), 0) + fp.get("facility_kwh_yr", 0) + 1e-9
        for f in s["flags"]:
            if f.get("action"):
                r["flags"] += 1
                r["save_usd_yr"] += f["usd_yr"]
                r["save_kg_yr"] += f["tco2_yr"] * 1000
    for e in exc:
        r = reg.get(e.get("region") or "Unassigned")
        if r and e["severity"] in ("critical", "high"):
            r[e["severity"]] += 1
    out = []
    for r in reg.values():
        main = max(r["grids"].items(), key=lambda kv: kv[1])[0] if r["grids"] else "US"
        gi = grid.classify(main)
        shift = r["shift_kg_yr"]
        out.append({**{k: v for k, v in r.items() if k not in ("sites", "grids", "shift_kg_yr", "ext_grids")}, "kg_co2e_yr": round(r["kg_co2e_yr"], 1),
                    "external_kg_yr": round(r["external_kg_yr"], 1), "external_grids": sorted(g for g in r["ext_grids"] if g),
                    "save_kg_yr": round(r["save_kg_yr"], 1), "grid": main, "grid_name": gi["grid_name"], "label": gi["label"],
                    "kg_per_kwh": gi["kg_per_kwh"], "clean_pct": gi["clean_pct"], "coal_pct": gi["coal_pct"], "mix": gi["mix"],
                    "kg_per_device": round(r["kg_co2e_yr"] / r["devices"]) if r["devices"] else 0,
                    "shift_kg_yr": round(shift, 1), "sites": sorted(r["sites"].values(), key=lambda x: -x["kg_co2e_yr"])})
    out.sort(key=lambda x: -x["kg_co2e_yr"])
    return out, cleanest


def external(devices):
    """Colocation and cloud servers: bill, energy (incl. provider PUE) and location-based carbon."""
    rows = []
    for s in devices:
        loc, fp = s.get("location") or {}, s.get("footprint") or {}
        if not loc.get("external"):
            continue
        f = next((x for x in s["flags"] if x["lever"] == "consolidate"), None)
        rows.append({"device": s["id"], "role": s.get("role"), "hosting": loc["hosting"], "provider": loc.get("provider") or "colo",
                     "cloud_region": loc.get("cloud_region"), "site": loc.get("site"), "region": loc.get("region"),
                     "hosting_location": loc.get("hosting_location"),
                     "grid": loc["grid"], "grid_label": loc["label"], "kg_per_kwh": loc["kg_per_kwh"], "pue": loc["pue"],
                     "vcpu": s.get("vcpu") or s["specs"].get("cpu_count"), "cpu_p95": (s["cpu"] or {}).get("p95"), "cpu_mean": (s["cpu"] or {}).get("mean"),
                     "avg_watts": s.get("avg_watts"), "power_basis": s.get("power_basis"),
                     "it_kwh_yr": fp.get("it_kwh_yr"), "facility_kwh_yr": fp.get("facility_kwh_yr"), "kg_co2e_yr": fp.get("kg_co2e_yr"),
                     "monthly_cost_usd": loc.get("monthly_cost_usd"), "bill_usd_yr": fp.get("bill_usd_yr"),
                     "usd_per_kwh": round(fp["bill_usd_yr"] / fp["facility_kwh_yr"], 2) if fp.get("bill_usd_yr") and fp.get("facility_kwh_yr") else None,
                     "finding": f["label"] if f else "No action", "recommended": (f or {}).get("recommended"),
                     "save_usd_yr": (f or {}).get("usd_yr", 0), "save_kg_yr": round((f or {}).get("tco2_yr", 0) * 1000, 1)})
    rows.sort(key=lambda r: -(r["bill_usd_yr"] or 0))
    tot = {k: round(sum(r[k] or 0 for r in rows), 1) for k in ("bill_usd_yr", "facility_kwh_yr", "kg_co2e_yr", "save_usd_yr", "save_kg_yr")}
    tot["count"] = len(rows)
    hl = {}
    for r in rows:
        h = hl.setdefault(r["hosting_location"], {"hosting_location": r["hosting_location"], "hosting": r["hosting"], "provider": r["provider"],
                                                   "grid": r["grid"], "grid_label": r["grid_label"], "kg_per_kwh": r["kg_per_kwh"], "pue": r["pue"],
                                                   "servers": 0, "owners": [], "facility_kwh_yr": 0, "kg_co2e_yr": 0.0,
                                                   "bill_usd_yr": 0})
        h["servers"] += 1
        own = f"{r['site']} ({r['region']})"
        if own not in h["owners"]:
            h["owners"].append(own)
        for k in ("facility_kwh_yr", "kg_co2e_yr", "bill_usd_yr"):
            h[k] = round(h[k] + (r[k] or 0), 1)
    locations = sorted(hl.values(), key=lambda x: -x["bill_usd_yr"])
    tot["cloud"] = sum(1 for r in rows if r["hosting"] == "cloud")
    tot["colo"] = sum(1 for r in rows if r["hosting"] == "colo")
    return {"rows": rows, "totals": tot, "locations": locations}


def fleet(rows, window, audits=None, latest=None, sensitive=None):
    now = time.time()
    sensitive = sensitive or set()
    audits = audits or {}
    latest = latest or {}
    devices = [s for s in (summarize(v, now, window, audits.get(k), latest.get(k)) for k, v in group(rows).items()) if s]
    devices.sort(key=lambda s: ({"server": 0, "desktop": 1, "laptop": 2, "edge": 3}.get(s["type"], 4), s["id"]))
    for s in devices:   # sensitive = declared by the device admin at install, or tagged by an admin in the dashboard
        s["sensitive"] = s["sensitive_declared"] or s["id"] in sensitive
        s["sensitive_by"] = ("agent" if s["sensitive_declared"] else "admin") if s["sensitive"] else None
    # ---- machine-learning pattern discovery (k-means on 24-h usage profiles)
    # cluster servers/edge and endpoints separately: their normal patterns differ
    pats, clusters = {}, []
    for gname, types in (("Servers and edge", ("server", "edge", "unknown")), ("Endpoints", ("desktop", "laptop"))):
        p, c = pattern_engine.discover({s["id"]: s["_profile"] for s in devices if s.get("_profile") and s["type"] in types})
        pats.update(p)
        clusters += [{**x, "group": gname, "id": f"{gname[:3]}-{x['id']}"} for x in c]
    cleanest = cleanest_server_grid(devices)
    for s in devices:
        s.pop("_profile", None)
        s["pattern"] = pats.get(s["id"])
        if s["pattern"] and s["pattern"]["unusual"]:
            s["alerts"].append({"level": "info", "text": f"Unusual for its pattern ('{s['pattern']['pattern']}'): review workload or data quality"})
        # ---- options with pros/cons; the recommended option sets the flag's value
        for f in s["flags"]:
            res = option_engine.for_flag(f, s, s["pattern"], {"cleanest": cleanest})
            if not res:
                continue
            f["options"], f["recommended"], f["why"] = res["options"], res["recommended"], res["why"]
            f["confidence"] = res["confidence"]
            best = next((o for o in res["options"] if o["recommended"]), None)
            if best:
                f["kwh_yr"], f["usd_yr"] = best["kwh_yr"], best["usd_yr"]
                f["tco2_yr"] = round((best["kg_co2e_yr"] or 0) / 1000, 3)
                f["one_off"], f["payback_months"] = best["one_off"], best["payback_months"]
    fresh = [s for s in devices if s["fresh"]]
    by_type = {}
    for s in devices:
        by_type[s["type"]] = by_type.get(s["type"], 0) + 1
    states = {k: 0 for k in STATES + ("unknown",)}
    for s in devices:
        states[s["state_now"]] = states.get(s["state_now"], 0) + 1
    fps = [s["footprint"] for s in devices if s.get("footprint")]
    levers = {k: {"count": 0, "kwh_yr": 0, "usd_yr": 0, "tco2_yr": 0.0, "devices": []}
              for k in ("power", "consolidate", "extend", "rightsize", "storage", "replace")}
    for s in devices:
        for f in s["flags"]:
            if f["lever"] in levers:
                L = levers[f["lever"]]
                L["count"] += 1
                L["kwh_yr"] += f["kwh_yr"]
                L["usd_yr"] += f["usd_yr"]
                L["tco2_yr"] = round(L["tco2_yr"] + f["tco2_yr"], 3)
                L["devices"].append({"id": s["id"], "label": f["label"], "reason": f["reason"], "role": s["role"]})
    # prioritised action list: carbon first, then value, then lowest effort
    actions = []
    for s in devices:
        for f in s["flags"]:
            if f.get("action"):
                loc = s["location"]
                actions.append({"device": s["id"], "role": s["role"], "type": s["type"], "source": s["source"],
                                "site": loc["site"], "region": loc["region"], "grid": loc["grid"], "hosting": loc["hosting"],
                                "hosting_location": loc["hosting_location"], **f})
    actions.sort(key=lambda a: (-a["tco2_yr"], -a["usd_yr"], EFFORT_RANK.get(a["effort"], 9)))
    for i, a in enumerate(actions, 1):
        a["priority"] = i
    due = [s for s in devices if (s["inventory"] or {}).get("age_years", 0) >= 3.5]
    evid = [s for s in devices if s["evidence_ok"]]
    onprem = [s for s in evid if not s["location"]["external"]]
    rates = {
        "desktops": sum(1 for s in onprem if s["type"] == "desktop"),
        "servers": sum(1 for s in onprem if s["type"] == "server"),
        "endpoints": sum(1 for s in onprem if s["type"] in ("laptop", "desktop")),
        "due": len([s for s in due if s["evidence_ok"]]),
    }
    sim_hours = [s["sim_hour"] for s in fresh if s["sim_hour"] is not None]
    fa_scanned = sum((s["file_audit"] or {}).get("scanned_bytes") or 0 for s in devices)
    fa_cand = sum((s["file_audit"] or {}).get("candidate_bytes") or 0 for s in devices)
    alerts = [{"device": s["id"], **a} for s in devices for a in s["alerts"]]
    alerts.sort(key=lambda a: {"high": 0, "warn": 1}.get(a["level"], 2))
    exc = exceptions(devices)
    reg, _ = regions(devices, exc, cleanest)
    ext = external(devices)
    sev = {k: sum(1 for e in exc if e["severity"] == k) for k in SEVERITY_RANK}
    return {
        "generated": now, "window": window, "devices": devices, "alerts": alerts, "levers": levers, "rates": rates,
        "actions": actions, "playbook": PLAYBOOK, "patterns": clusters, "baseline": baseline(devices),
        "exceptions": exc, "exception_counts": sev, "regions": reg, "external": ext, "grids": grid.table(),
        "cleanest_grid": cleanest,
        "totals": {
            "systems": len(devices), "fresh": len(fresh), "stale": len(devices) - len(fresh), "by_type": by_type,
            "sensitive": sum(1 for s in devices if s["sensitive"]),
            "sensitive_unencrypted": sum(1 for s in devices if s["sensitive"] and (s.get("encryption") or {}).get("status") != "encrypted"),
            "sources": sorted({s["source"] for s in devices}),
            "cpu_mean_now": round(sum(s["cpu_now"] for s in fresh) / len(fresh), 1) if fresh else None,
            "watts_now": round(sum(s["watts_now"] or 0 for s in fresh), 0),
            "annual_kwh_est": round(sum(f["facility_kwh_yr"] for f in fps)),
            "annual_tco2_est": round(sum(f["kg_co2e_yr"] for f in fps) / 1000, 2),
            "annual_cost_usd": round(sum(f["total_cost_usd_yr"] for f in fps)),
            "external": ext["totals"]["count"], "regions": len(reg), "sites": sum(len(r["sites"]) for r in reg),
            "states_now": states, "scanned_bytes": fa_scanned, "candidate_bytes": fa_cand,
            "sim_hour": round(sum(sim_hours) / len(sim_hours), 2) if sim_hours else None,
            "evidence_ok": len(evid),
        },
        "constants": {"grid_kg_per_kwh": round(GRID_KG_PER_KWH, 4), "pue": PUE, "price": grid.PRICE},
    }


def history(rows, window, buckets=90):
    now = time.time()
    size = max(5.0, window / buckets)
    start = now - window
    series = {}
    for r in rows:
        b = int((r[1] - start) // size)
        if b < 0:
            continue
        e = series.setdefault(b, {"cpu": [], "mem": [], "gpu": [], "w": {}})
        e["cpu"].append(r[5])
        e["mem"].append(r[6])
        if r[7] is not None:
            e["gpu"].append(r[7])
        if r[8] is not None:
            e["w"].setdefault(r[0], []).append(r[8])
    out = []
    for b in sorted(series):
        e = series[b]
        out.append({"t": round(start + (b + 0.5) * size, 1),
                    "cpu": round(sum(e["cpu"]) / len(e["cpu"]), 1),
                    "mem": round(sum(e["mem"]) / len(e["mem"]), 1),
                    "gpu": round(sum(e["gpu"]) / len(e["gpu"]), 1) if e["gpu"] else None,
                    "watts": round(sum(sum(v) / len(v) for v in e["w"].values()), 1) if e["w"] else None})
    return {"bucket_s": size, "points": out}


def files(audits):
    out = [{"device": dev, **fa} for dev, fa in audits.items()]
    out.sort(key=lambda x: -x.get("candidate_bytes", 0))
    return out
