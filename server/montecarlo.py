# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""Monte Carlo uncertainty analysis for the GreenSight IT organisation business case.

Each uncertain input is drawn from a triangular distribution (low, most likely = base case, high).
Ranges are relative to the base value so the same analysis runs on any edited inputs (the dashboard's
Business case tab uses an identical JavaScript port with the same seeded generator, so results match).
Costs are skewed upward (planning-fallacy allowance); benefit ranges reflect what the pilot must confirm.

Usage:  python server/montecarlo.py          -> prints P10/P50/P90, probability NPV > 0 and the tornado ranking
"""
import math

BASE = {
    "price": 0.1341, "factor": 0.3497, "pue": 1.54, "discount": 7, "years": 5, "ramp": 50,
    "pm_units": 1500, "pm_kwh": 240, "pm_comp": 75, "rollout": 27306,
    "srv_units": 7, "srv_watts": 300, "srv_other": 2000, "migration": 20664,
    "ext_units": 133, "ext_price": 1000, "ext_refurb": 150, "ext_kg": 81,
    "rs_units": 200, "rs_saving": 250, "storage": 2000,
    "platform": 45000, "meters": 7000, "opex": 25400,
}

# key: (low factor, high factor, label, basis)
RANGES = {
    "pm_units": (0.67, 1.22, "Desktops without verified sleep", "1,000-1,830: inventory not yet measured"),
    "pm_kwh": (0.75, 1.10, "kWh saved per desktop", "FEMP 240; newer desktops idle lower"),
    "pm_comp": (0.73, 1.20, "Sleep-policy compliance", "55-90%: user exemptions, wake timers"),
    "srv_units": (0.60, 1.40, "Servers retired or virtualised", "4-10: depends on owner sign-off"),
    "srv_watts": (0.67, 1.50, "Average watts per server", "200-450 W"),
    "srv_other": (0.50, 1.50, "Licence + maintenance per server", "ENERGY STAR $2,000 +/- 50%"),
    "ext_units": (0.50, 1.50, "Devices kept one extra year", "67-200 a year"),
    "ext_price": (0.80, 1.30, "New device price", "$800-1,300"),
    "ext_refurb": (0.67, 1.67, "Refurbishment per device", "$100-250 (battery, SSD)"),
    "ext_kg": (0.75, 1.35, "Manufacturing kg CO2e per device", "Dell PCF uncertainty band"),
    "rs_units": (0.50, 1.33, "Right-sized purchases", "100-265 a year"),
    "rs_saving": (0.60, 1.40, "Saving per right-sized purchase", "$150-350"),
    "storage": (0.50, 1.33, "Deferred storage expansion", "$1,000-2,700 a year"),
    "price": (0.90, 1.20, "Electricity price", "$0.121-0.161/kWh; upward escalation risk"),
    "factor": (0.72, 1.20, "Grid emission factor", "0.25-0.42 kg/kWh: regional eGRID spread"),
    "pue": (0.85, 1.10, "Server-room PUE", "1.31-1.69"),
    "ramp": (0.60, 1.40, "Year-1 benefit realisation", "30-70%"),
    "platform": (0.90, 1.35, "GreenSight build cost", "$40.5-60.8k: cost overrun skew"),
    "migration": (0.85, 1.35, "Server migration cost", "$17.6-27.9k"),
    "rollout": (0.85, 1.35, "Power-policy rollout cost", "$23.2-36.9k"),
    "meters": (0.90, 1.20, "Validation meters", "$6.3-8.4k"),
    "opex": (0.85, 1.35, "Annual operating cost", "$21.6-34.3k"),
}
ORDER = list(RANGES)   # fixed sampling order (must match dashboard/app.js)
SEED, N = 20261129, 5000


def mulberry32(seed):
    a = seed & 0xFFFFFFFF

    def rnd():
        nonlocal a
        a = (a + 0x6D2B79F5) & 0xFFFFFFFF
        t = a
        t = ((t ^ (t >> 15)) * (t | 1)) & 0xFFFFFFFF
        t ^= (t + (((t ^ (t >> 7)) * (t | 61)) & 0xFFFFFFFF)) & 0xFFFFFFFF
        return ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4294967296
    return rnd


def triangular(u, lo, mode, hi):
    if hi <= lo:
        return mode
    c = (mode - lo) / (hi - lo)
    return lo + math.sqrt(u * (hi - lo) * (mode - lo)) if u < c else hi - math.sqrt((1 - u) * (hi - lo) * (hi - mode))


def model(m):
    pm_k = m["pm_units"] * m["pm_kwh"] * m["pm_comp"] / 100
    srv_k = m["srv_units"] * m["srv_watts"] * 8.76 * m["pue"]
    gross = (pm_k * m["price"] + srv_k * m["price"] + m["srv_units"] * m["srv_other"]
             + m["ext_units"] * (m["ext_price"] - m["ext_refurb"]) + m["rs_units"] * m["rs_saving"] + m["storage"])
    tonnes = (pm_k + srv_k) * m["factor"] / 1000 + m["ext_units"] * m["ext_kg"] / 1000
    init = m["platform"] + m["meters"] + m["rollout"] + m["migration"]
    r, n = m["discount"] / 100, max(1, round(m["years"]))
    cf = [-init] + [gross * (m["ramp"] / 100 if y == 1 else 1) - m["opex"] for y in range(1, n + 1)]
    npv = sum(c / (1 + r) ** t for t, c in enumerate(cf))
    cum, pb = cf[0], None
    for t in range(1, len(cf)):
        if cum + cf[t] >= 0 and cf[t] > 0:
            pb = t - 1 + (-cum) / cf[t]
            break
        cum += cf[t]
    pvc = init + sum(m["opex"] / (1 + r) ** y for y in range(1, n + 1))
    pvb = sum(gross * (m["ramp"] / 100 if y == 1 else 1) / (1 + r) ** y for y in range(1, n + 1))
    return {"npv": npv, "pb": pb, "rosi": (pvb - pvc) / pvc, "t": tonnes, "gross": gross}


def pct(xs, q):
    s = sorted(xs)
    k = (len(s) - 1) * q
    f = math.floor(k)
    return s[f] + (s[min(f + 1, len(s) - 1)] - s[f]) * (k - f)


def run(base=BASE, n=N, seed=SEED):
    rnd = mulberry32(seed)
    out = {"npv": [], "pb": [], "rosi": [], "t": []}
    for _ in range(n):
        m = dict(base)
        for k in ORDER:
            lo, hi = RANGES[k][0], RANGES[k][1]
            m[k] = triangular(rnd(), base[k] * lo, base[k], base[k] * hi)
        r = model(m)
        out["npv"].append(r["npv"])
        out["pb"].append(r["pb"] if r["pb"] is not None else 99)
        out["rosi"].append(r["rosi"])
        out["t"].append(r["t"])
    summary = {k: {"p10": pct(v, 0.1), "p50": pct(v, 0.5), "p90": pct(v, 0.9), "mean": sum(v) / len(v)} for k, v in out.items()}
    summary["prob_npv_positive"] = sum(1 for x in out["npv"] if x > 0) / n
    summary["prob_payback_3y"] = sum(1 for x in out["pb"] if x <= 3) / n
    base_npv = model(base)["npv"]
    tornado = []
    for k in ORDER:
        lo_m, hi_m = dict(base), dict(base)
        lo_m[k], hi_m[k] = base[k] * RANGES[k][0], base[k] * RANGES[k][1]
        a, b = model(lo_m)["npv"], model(hi_m)["npv"]
        tornado.append({"key": k, "label": RANGES[k][2], "low_npv": a, "high_npv": b, "swing": abs(b - a), "basis": RANGES[k][3]})
    tornado.sort(key=lambda x: -x["swing"])
    summary["tornado"] = tornado
    summary["base_npv"] = base_npv
    summary["n"], summary["seed"] = n, seed
    return summary


if __name__ == "__main__":
    s = run()
    print(f"Monte Carlo: {s['n']} runs, seed {s['seed']}")
    for k, lab, f in (("npv", "NPV $", "{:,.0f}"), ("pb", "Payback yrs", "{:.2f}"), ("rosi", "ROSI", "{:.0%}"), ("t", "t CO2e/yr", "{:.1f}")):
        print(f"  {lab:12s} P10 {f.format(s[k]['p10'])}  P50 {f.format(s[k]['p50'])}  P90 {f.format(s[k]['p90'])}  mean {f.format(s[k]['mean'])}")
    print(f"  P(NPV > 0) = {s['prob_npv_positive']:.2%}   P(payback <= 3 yrs) = {s['prob_payback_3y']:.2%}")
    print("Tornado (NPV swing, low -> high):")
    for t in s["tornado"][:10]:
        print(f"  {t['label']:36s} {t['low_npv']:>10,.0f} -> {t['high_npv']:>10,.0f}  swing {t['swing']:,.0f}")
