# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""Option generation for GreenSight IT findings.

For every flagged device this builds 2-5 alternative ways to act, each with:
  annual value ($), electricity (kWh), carbon (kg CO2e), one-off cost ($), payback (months),
  pros, cons, and the assumption behind the numbers. One option is recommended with a reason.

Recommendation rule (transparent, not a black box):
  1. drop options that break a service or governance constraint (marked feasible=False);
  2. prefer the largest verified carbon reduction;
  3. break ties on five-year net value (5 x annual value - one-off cost), then lower effort.
The machine-learning usage pattern adjusts feasibility (e.g. a night-batch device is not put to
sleep at night). People approve the final choice.

Confidence (transparent points, shown with every option):
  data coverage   >=95% of the observed span: +2 · >=80%: +1 · lower: 0
  power evidence  metered: +2 · modelled from a declared or simulated profile: +1 · estimate/none: 0
  usage pattern   known and typical: +1
  value basis     savings measured on the device (power, consolidation): 0
                  savings rest on price or purchase assumptions (extend, right-size, storage, replace): -1
  High >= 4 · Medium 2-3 · Low <= 1. Confidence says how far the evidence supports the numbers;
  it does not change the recommendation rule above.
"""
import grid

PRICE_US = 0.1341           # $/kWh, EIA 2025 U.S. commercial average (default)
EF_US = 770.884 / 2204.62   # kg CO2e per kWh, EPA eGRID2023 U.S. average (default; devices use their own grid)
RATE = 82                # $/h loaded labour (BLS median x ~1.3)
LICENCE_MAINT = 2000     # $/yr per removed server (ENERGY STAR: $500 licence + $1,500 maintenance)
MFG_KG = 81              # kg CO2e manufacturing, business laptop (Dell Latitude 5450 PCF)


def opt(name, kwh=0.0, usd=0.0, kg=0.0, one_off=0.0, pros=(), cons=(), basis="", feasible=True, effort="Low", carbon_claimed=True):
    return {"name": name, "kwh_yr": round(kwh), "usd_yr": round(usd), "kg_co2e_yr": round(kg) if carbon_claimed else None,
            "one_off": round(one_off), "payback_months": (round(one_off / (usd / 12), 1) if usd > 0 and one_off > 0 else (0 if usd > 0 else None)),
            "net_first_year": round(usd - one_off), "pros": list(pros), "cons": list(cons), "basis": basis,
            "feasible": feasible, "effort": effort, "recommended": False}


def recommend(options, why):
    rank = {"Low": 1, "Medium": 2, "High": 3}
    feas = [o for o in options if o["feasible"]]
    # carbon first; then five-year net value (annual value x 5 - one-off cost); then lower effort
    best = max(feas, key=lambda o: ((o["kg_co2e_yr"] or 0), o["usd_yr"] * 5 - o["one_off"], -rank.get(o["effort"], 9))) if feas else None
    if best:
        best["recommended"] = True
    return {"options": options, "recommended": best["name"] if best else None, "why": why(best) if best else "No feasible option"}


def _for_flag(f, dev, pattern=None, ctx=None):
    lever = f["lever"]
    pat = (pattern or {}).get("pattern", "")
    kwh = f.get("kwh_yr", 0) or 0
    loc = dev.get("location") or {}
    # per-device factors: the grid the device actually runs on, its site PUE and electricity price
    EF = loc.get("kg_per_kwh", EF_US)
    PRICE = loc.get("price", PRICE_US)
    pue = loc.get("pue", 1.54)
    cleanest = (ctx or {}).get("cleanest") or {}

    if lever == "power":
        night_work = "Night batch" in pat
        o = [
            opt("Sleep after 15 min + wake-on-LAN for patching", kwh, kwh * PRICE, kwh * EF, 18,
                ["Largest saving: removes all unattended idle time", "Patching still runs via wake-on-LAN", "Reversible in minutes by policy"],
                ["Users wait a few seconds on wake", "Wake-on-LAN must be enabled and tested"],
                "Measured idle watts minus 3 W sleep x observed unattended share; $18 = share of $27,306 rollout over 1,500 desktops",
                feasible=not night_work),
            opt("Scheduled shutdown 22:00-06:00", kwh * 0.7, kwh * 0.7 * PRICE, kwh * 0.7 * EF, 18,
                ["Simple to explain and audit", "No dependency on sleep drivers"],
                ["Misses daytime idle gaps (~30% of saving)", "Unsaved work and overnight updates at risk"],
                "Assumes 70% of unattended idle falls in the shutdown window", feasible=not night_work),
            opt("Display sleep only", kwh * 0.2, kwh * 0.2 * PRICE, kwh * 0.2 * EF, 0,
                ["Zero disruption to running work"], ["Small saving: the PC itself stays on"], "Monitor is ~20% of desktop idle draw (assumption)"),
            opt("Keep as is", pros=["No change effort"], cons=["Idle energy and emissions continue"]),
        ]
        return recommend(o, lambda b: f"Pattern '{pat or 'unknown'}': idle with no user at night, so sleep captures the most carbon at the lowest cost"
                         if not night_work else "Device works at night, so night-time sleep or shutdown would disrupt service")

    if lever == "consolidate" and loc.get("hosting") == "cloud":
        bill = (loc.get("monthly_cost_usd") or 0) * 12
        comatose = f["label"].startswith("Stop") or "Always idle" in pat
        d = dev["durations"]
        covered = sum(v for k, v in d.items() if k != "unknown") or 1
        idle = d["idle"] / covered
        part_time = f["label"].startswith("Schedule") or "Office hours" in pat or idle >= 0.4
        cpu95 = (dev["cpu"] or {}).get("p95") or 0
        # cleanest region this provider offers (location-based grid of each mapped region)
        prov = loc.get("provider") or ""
        regs = [(r.split(":", 1)[1], grid.classify(g)) for r, (g, _) in grid.CLOUD_REGIONS.items() if r.startswith(prov + ":")]
        best = min(regs, key=lambda x: x[1]["kg_per_kwh"], default=(None, {"kg_per_kwh": EF, "grid": loc.get("grid")}))
        cef, target = best[1]["kg_per_kwh"], f"{best[0]} / {best[1]['grid']}"
        greener = cef < EF - 0.05
        full = kwh / max(0.05, idle) if f["label"].startswith("Schedule") else kwh   # flag kWh is the idle part only
        o = [
            opt("Terminate after owner sign-off (snapshot first)", full, bill, full * EF, 2 * RATE,
                ["Removes the whole bill and its emissions", "Snapshot keeps a restore point"],
                ["Needs owner confirmation and dependency check", "Snapshot storage still costs a little"],
                f"Full bill ${bill:,.0f}/yr; CCF energy x provider PUE {pue} x {loc.get('grid')} grid", feasible=comatose),
            opt("Rightsize to the next smaller instance", full * 0.5, bill * 0.5, full * 0.5 * EF, 2 * RATE,
                ["Keeps the service", "Usually halves vCPU, memory and cost"],
                ["Brief restart window", "Re-check P95 after the change"],
                "One size down halves vCPU/memory and price (typical cloud pricing)", feasible=cpu95 < 40),
            opt("Schedule stop when idle (start on demand)", full * idle * 0.9, bill * idle * 0.9, full * idle * 0.9 * EF, 1 * RATE,
                ["No re-architecture", f"Removes the {round(idle * 100)}% of hours the VM sits idle"],
                ["Not for 24x7 services", "Attached storage still billed"],
                f"Idle share {idle:.0%} of observed time x 90% (storage remains)", feasible=part_time and not comatose),
            opt(f"Move to a cleaner region ({target})", 0, 0, full * max(0.0, EF - cef), 16 * RATE,
                ["Same service, lower grid carbon", "Provider PUE unchanged"],
                ["Data-residency and latency checks", "Migration and egress effort"],
                f"{loc.get('grid')} {EF:.3f} -> {best[1]['grid']} {cef:.3f} kg CO2e/kWh (location-based)", feasible=greener, effort="High"),
            opt("Keep as is", pros=["No change effort"], cons=["Pays for idle resources", "Estimated emissions continue"]),
        ]
        return recommend(o, lambda b: ("Always-idle VM: terminating removes the full bill and its emissions" if comatose
                                       else "Runs only part of the day: stopping it when idle removes most hours of cost and energy" if b["name"].startswith("Schedule")
                                       else "Light but real workload: a smaller instance keeps the service and halves cost and energy" if b["name"].startswith("Rightsize")
                                       else "Moving to the provider's cleanest-grid region avoids the most carbon"))

    if lever == "consolidate":
        is_gpu = bool(dev["specs"]["gpus"])
        cef = cleanest.get("kg_per_kwh", EF)
        dirty = loc.get("label") == "Coal/gas-heavy" and cef < EF - 0.05
        colo_bill = (loc.get("monthly_cost_usd") or 0) * 12 if loc.get("hosting") == "colo" else 0

        def e_usd(share):  # colocation: the rack/power fee is the cash saving; on-prem: the electricity bill
            return (colo_bill or kwh * PRICE) * share
        comatose = f["label"].startswith("Retire") or "Always idle" in pat
        office = "Office hours" in pat
        o = [
            opt("Retire and decommission", kwh, e_usd(1) + LICENCE_MAINT, kwh * EF, 8 * RATE,
                ["Largest carbon and cost saving", "Frees rack space, power and a licence"],
                ["Needs owner sign-off and a dependency check", "Data must be archived first"],
                f"Full server energy incl. PUE {pue} on the {loc.get('grid', 'US')} grid ({EF:.3f} kg/kWh) + $2,000/yr licence and maintenance; 8 h decommission",
                feasible=comatose, effort="Medium"),
            opt("Virtualize onto a shared host", kwh * 0.85, e_usd(0.85) + LICENCE_MAINT, kwh * 0.85 * EF, 36 * RATE,
                ["Keeps the service running", "Typically 6:1+ consolidation ratio", "Removes licence and maintenance cost"],
                ["Migration effort and test window", "Receiving host must stay below P95 80%"],
                "Receiving host adds ~15% of the original energy; 36 h migration", feasible=not is_gpu, effort="Medium"),
            opt("Pool GPU into a shared scheduling queue", kwh * 0.85, e_usd(0.85) + LICENCE_MAINT, kwh * 0.85 * EF, 24 * RATE,
                ["Expensive GPU resources shared across departments", "Busy GPU node absorbs light jobs"],
                ["Jobs may queue at peak times", "Needs a scheduler and usage policy"],
                "Light jobs move to an existing busy GPU node; 24 h setup", feasible=is_gpu, effort="Medium"),
            opt("Shut down outside working hours", kwh * 0.5, e_usd(0.5), kwh * 0.5 * EF, 4 * RATE,
                ["No migration needed", "Quick to trial"],
                ["Licence and maintenance costs unchanged", "Not possible if anything runs at night"],
                "About 50% of hours are outside the working day", feasible=office or comatose),
            opt(f"Move the workload to the cleaner-grid site ({cleanest.get('grid', '-')})", kwh * 0.85, e_usd(0.85) + LICENCE_MAINT,
                kwh * EF - kwh * 0.15 * cef, 30 * RATE,
                ["Removes this host and runs the load where the grid is cleaner", "Uses an existing site's spare resources"],
                ["Network latency and data-location checks", "Receiving site must stay below P95 80%", "Not for disaster-recovery copies that must stay geographically separate"],
                f"This site {EF:.3f} vs {cleanest.get('grid', '-')} {cef:.3f} kg CO2e/kWh; receiving host adds ~15% energy there",
                feasible=dirty and not is_gpu and "disaster" not in (dev.get("role") or "").lower(), effort="High"),
            opt("Move to a cloud instance", kwh, e_usd(1) + LICENCE_MAINT - 1800, 0, 40 * RATE,
                ["Elastic resources; no local hardware", "Provider may use cleaner electricity"],
                ["Ongoing ~$1,800/yr instance cost and egress", "Data-location rules may forbid it", "Provider emissions not verified, so carbon is not claimed"],
                "Small VM + storage ~$1,800/yr (assumption); provider emissions excluded", effort="High", carbon_claimed=False),
            opt("Keep as is", pros=["No change effort or risk"], cons=["Low-value energy, licence and maintenance continue"]),
        ]
        return recommend(o, lambda b: ("Always-idle pattern: no workload to preserve, so retirement gives the most carbon and value"
                                       if comatose else "Host sits on a coal/gas-heavy grid: moving its load to the cleaner-grid site avoids the most carbon"
                                       if b["name"].startswith("Move the workload") else "GPU host with light use: pooling keeps capability while removing idle power"
                                       if is_gpu else "Workload must keep running, so virtualizing removes the host with the best carbon/value balance"))

    if lever == "extend":
        o = [
            opt("Keep for a 5th year (battery/SSD refresh if needed)", 0, 1000, MFG_KG, 150,
                ["Avoids one new device and its manufacturing emissions", "Defers e-waste by a year", "User keeps a familiar device"],
                ["Slightly higher failure risk in year 5", "Needs spare parts and a health check"],
                "$1,000 purchase avoided; $150 refurbishment; 81 kg manufacturing avoided"),
            opt("Cascade to a lighter user or loaner pool", 0, 1000, MFG_KG, 210,
                ["Current user still gets a new device", "Loaner pool avoids a purchase"],
                ["Logistics and re-imaging effort", "Still buys one new device"],
                "Avoids a loaner purchase instead; $60 logistics + $150 refurbishment"),
            opt("Replace with a certified refurbished device", 0, 400, MFG_KG * 0.6, 0,
                ["Lower cost and embodied carbon than new"], ["Shorter warranty", "Availability varies"],
                "Refurbished ~$600 vs $1,000 new; ~60% of manufacturing avoided (assumption)"),
            opt("Replace on schedule with new", pros=["Newest hardware and warranty"], cons=["81 kg avoidable manufacturing", "Extra e-waste"]),
        ]
        return recommend(o, lambda b: "Device passes workload and health tests, so keeping it avoids the most manufacturing carbon")

    if lever == "rightsize":
        has_gpu = bool(dev["specs"]["gpus"])
        o = [
            opt("Standard configuration at next purchase", 0, 250, 0, 0,
                ["Lower purchase price", "Smaller embodied footprint (less RAM/no discrete GPU)", "No change for the current user now"],
                ["Must confirm specialist software needs first"], "$250 cheaper configuration; embodied reduction not claimed", carbon_claimed=False),
            opt("Standard device + shared GPU/VDI for occasional heavy work", 0, 400, 0, 100,
                ["Bigger saving; heavy work moves to shared resources", "Shared GPU is used more fully"],
                ["Needs VDI/GPU pool resources and good network", "Some latency for heavy tasks"],
                "$400 saving incl. GPU; $100 share of VDI setup (assumption)", feasible=has_gpu, effort="Medium", carbon_claimed=False),
            opt("Keep high specification", pros=["No risk for rare heavy tasks"], cons=["Higher cost and embodied footprint for little use"]),
        ]
        return recommend(o, lambda b: "Usage stays light, so a standard configuration meets the need; embodied savings not claimed to stay conservative")

    if lever == "storage":
        fa = dev.get("file_audit") or {}
        tb = (fa.get("candidate_bytes") or 0) / 1e12
        o = [
            opt("Archive to a cold tier after owner approval", 0, tb * 80, 0, 4 * RATE,
                ["Defers primary storage expansion", "Data stays retrievable", "Reversible"],
                ["Slower retrieval for archived files", "Owner time to review"],
                f"{tb:.2f} TB x ($100 primary - $20 cold) per TB-year (assumption)", effort="Medium", carbon_claimed=False),
            opt("Deduplicate / compress in place", 0, tb * 30, 0, 2 * RATE,
                ["No user-visible change"], ["Saving depends on data type", "CPU overhead on the storage system"],
                "~30% space saving on candidates (assumption)", carbon_claimed=False),
            opt("Delete after retention review", 0, tb * 100, 0, 6 * RATE,
                ["Largest saving"], ["Irreversible", "Legal holds and research retention rules apply", "Requires explicit owner sign-off"],
                "Full primary cost removed", feasible=False, effort="High", carbon_claimed=False),
            opt("Keep as is", pros=["No review effort"], cons=["Storage growth continues; expansion needed sooner"]),
        ]
        return recommend(o, lambda b: "Archiving is reversible and keeps data available, so it is preferred over deletion, which needs a separate retention decision")

    if lever == "replace":
        o = [
            opt("Right-sized EPEAT / ENERGY STAR replacement + certified recycling", 0, 250, 0, 0,
                ["Restores service quality", "Responsible end of life (NIST 800-88 wipe, R2v3/e-Stewards)"],
                ["New manufacturing emissions"], "Right-sizing saves ~$250", carbon_claimed=False),
            opt("Certified refurbished replacement", 0, 400, MFG_KG * 0.6, 0,
                ["Lower cost and embodied carbon"], ["Shorter warranty"], "~60% of manufacturing avoided (assumption)"),
            opt("Repair and extend anyway", 0, 850, MFG_KG, 150, ["Avoids a purchase"],
                ["Fails a workload, battery or support test: service risk"], "Not advised", feasible=False),
        ]
        return recommend(o, lambda b: "Device fails a test, so extending is not feasible; a refurbished unit gives the lowest carbon replacement")

    return None


MEASURED_LEVERS = {"power", "consolidate"}


def confidence(dev, pattern, lever):
    """Evidence-based confidence for a device's options: level, score and plain-language reasons."""
    score, why = 0, []
    cov = dev.get("coverage")
    if cov is not None and cov >= 0.95:
        score += 2; why.append(f"data covers {round(cov * 100)}% of the observed time")
    elif cov is not None and cov >= 0.8:
        score += 1; why.append(f"data covers {round(cov * 100)}% of the observed time (some gaps)")
    else:
        why.append("large gaps in the data")
    basis = (dev.get("power_basis") or "").lower()
    if "measured" in basis and "not measured" not in basis:
        score += 2; why.append("power is metered")
    elif basis and "estimate" not in basis:
        score += 1; why.append("power is modelled, not metered")
    else:
        why.append("power is estimated (no watt data)")
    if pattern and pattern.get("pattern") and not pattern.get("unusual"):
        score += 1; why.append(f"usage pattern is typical ('{pattern['pattern']}')")
    elif pattern and pattern.get("unusual"):
        why.append("usage is unusual for its pattern")
    if lever not in MEASURED_LEVERS:
        score -= 1; why.append("value depends on price or purchase assumptions")
    level = "High" if score >= 4 else "Medium" if score >= 2 else "Low"
    return {"level": level, "score": score, "reasons": why}


def for_flag(f, dev, pattern=None, ctx=None):
    res = _for_flag(f, dev, pattern, ctx)
    if not res:
        return None
    conf = confidence(dev, pattern, f["lever"])
    for o in res["options"]:
        o["confidence"] = conf
    res["confidence"] = conf
    return res
