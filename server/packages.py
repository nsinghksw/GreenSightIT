# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""Packages: combinations of options, built from the evidence (no fixed lists).

For every flagged device GreenSight picks ONE option per package rule, then adds them up:

  safe         Safe start       the recommended option, only if feasible, High confidence, low effort
                                (no service change) and payback within 12 months (or no one-off cost)
  recommended  Recommended      the recommended option, if feasible with High or Medium confidence
  impact       Maximum impact   the feasible option that avoids the most CO2e (High/Medium confidence)
  low_cost     Low upfront cost the feasible option that saves the most money with a one-off cost of $500 or
                                less per device (High/Medium confidence): what can start without a project budget

Never counted: options marked not feasible, options that save nothing ("keep as is"), and devices whose
evidence is Low confidence (listed separately as "needs more evidence first"). Carbon that is not claimed
(None) counts as zero. Each package is also grouped by the action itself (e.g. "Retire and decommission:
3 servers"), so leaders compare groups and open the device detail only when they want it.
"""
from collections import Counter, defaultdict

RULES = [
    ("safe", "Safe start", "Quick, low-risk changes with no service impact: recommended options with High confidence, low effort and payback within a year."),
    ("recommended", "Recommended", "GreenSight's recommended option for every device with enough evidence (High or Medium confidence)."),
    ("impact", "Maximum impact", "The option that avoids the most CO₂e on each device, where it is feasible and the evidence is good enough."),
    ("low_cost", "Low upfront cost", "What can start without a project budget: on each device, the option that saves the most with a one-off cost of $500 or less."),
]
OK_CONF = ("High", "Medium")
LOW_COST = 500
LEVER_FOR_MODEL = {"power": "on_power", "consolidate": "on_srv", "extend": "on_ext", "rightsize": "on_rs", "storage": "on_sto", "replace": "on_rs"}


def _conf(o, a):
    return (o.get("confidence") or a.get("confidence") or {}).get("level") or "Low"


def _saves(o):
    return (o.get("usd_yr") or 0) > 0 or (o.get("kg_co2e_yr") or 0) > 0


def _usable(a):
    return [o for o in (a.get("options") or []) if o.get("feasible") and _saves(o) and _conf(o, a) in OK_CONF]


def pick(a, rule):
    """The option this package chooses for action `a`, or None."""
    opts = _usable(a)
    if not opts:
        return None
    rec = next((o for o in opts if o.get("recommended")), None)
    if rule == "safe":
        if rec and _conf(rec, a) == "High" and rec.get("effort") == "Low" and \
                (not rec.get("one_off") or (rec.get("payback_months") is not None and rec["payback_months"] <= 12)):
            return rec
        return None
    if rule == "recommended":
        return rec
    if rule == "impact":
        return max(opts, key=lambda o: ((o.get("kg_co2e_yr") or 0), o.get("usd_yr") or 0))
    if rule == "low_cost":
        cheap = [o for o in opts if (o.get("one_off") or 0) <= LOW_COST and (o.get("usd_yr") or 0) > 0]
        if not cheap:
            return None
        return max(cheap, key=lambda o: ((o.get("usd_yr") or 0), o.get("kg_co2e_yr") or 0))
    raise ValueError(rule)


def build(actions):
    actions = actions or []
    needs_evidence = [a["device"] for a in actions
                      if a.get("options") and not any(_conf(o, a) in OK_CONF for o in a["options"])]
    out = []
    for key, name, why in RULES:
        items = []
        for a in actions:
            o = pick(a, key)
            if o is None:
                continue
            items.append({"key": a["device"] + "|" + a["lever"], "device": a["device"], "type": a.get("type"), "site": a.get("site"),
                          "lever": a["lever"], "option": o["name"], "kwh_yr": o.get("kwh_yr") or 0, "usd_yr": o.get("usd_yr") or 0,
                          "kg_co2e_yr": o.get("kg_co2e_yr") or 0, "one_off": o.get("one_off") or 0,
                          "payback_months": o.get("payback_months"), "confidence": _conf(o, a), "cons": o.get("cons") or []})
        groups = defaultdict(list)
        for it in items:
            groups[it["option"]].append(it)
        glist = []
        for opt, its in groups.items():
            usd, one = sum(i["usd_yr"] for i in its), sum(i["one_off"] for i in its)
            glist.append({"option": opt, "levers": sorted({i["lever"] for i in its}), "count": len(its),
                          "keys": [i["key"] for i in its], "devices": [i["device"] for i in its],
                          "types": dict(Counter(i["type"] or "other" for i in its)), "sites": dict(Counter(i["site"] or "-" for i in its)),
                          "usd_yr": round(usd), "kg_co2e_yr": round(sum(i["kg_co2e_yr"] for i in its)), "kwh_yr": round(sum(i["kwh_yr"] for i in its)),
                          "one_off": round(one), "payback_months": round(one / (usd / 12), 1) if usd > 0 and one > 0 else (0 if usd > 0 else None),
                          "confidence": dict(Counter(i["confidence"] for i in its)),
                          "risks": [c for c, _ in Counter(c for i in its for c in i["cons"]).most_common(3)]})
        glist.sort(key=lambda g: (-g["kg_co2e_yr"], -g["usd_yr"]))
        usd, one = sum(i["usd_yr"] for i in items), sum(i["one_off"] for i in items)
        conf = Counter(i["confidence"] for i in items)
        levers = sorted({i["lever"] for i in items})
        # organization scale: each business-case lever is scaled by the share of its flagged devices this package covers
        # (storage is one deferred expansion, so any archiving counts it in full)
        flagged = Counter(a["lever"] for a in actions)
        covered = Counter(i["lever"] for i in items)
        flags = sorted({LEVER_FOR_MODEL[l] for l in covered if l in LEVER_FOR_MODEL and covered[l] >= 0.25 * flagged[l]})
        out.append({"id": key, "name": name, "why": why, "devices": len(items), "levers": levers,
                    "model_flags": flags,
                    "lever_share": {l: round(covered[l] / flagged[l], 3) for l in flagged},
                    "usd_yr": round(usd), "kg_co2e_yr": round(sum(i["kg_co2e_yr"] for i in items)), "kwh_yr": round(sum(i["kwh_yr"] for i in items)),
                    "one_off": round(one), "payback_months": round(one / (usd / 12), 1) if usd > 0 and one > 0 else (0 if usd > 0 else None),
                    "confidence": dict(conf), "high_share": round(100 * conf.get("High", 0) / len(items)) if items else 0,
                    "risks": [c for c, _ in Counter(c for i in items for c in i["cons"]).most_common(3)],
                    "groups": glist, "items": items})
    return {"packages": out, "default": "recommended", "needs_evidence": needs_evidence,
            "flagged": dict(Counter(a["lever"] for a in actions))}
