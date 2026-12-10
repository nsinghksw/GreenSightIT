# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""Machine-learning pattern discovery for GreenSight IT (standard library only).

What it does
  1. Builds a 24-hour usage profile for every device with enough evidence
     (mean CPU per hour of day, GPU use, share of time asleep/off).
  2. Turns each profile into seven interpretable features (day, evening and night load,
     overall mean, P95, variability, GPU, sleep share) and standardises them.
  3. Groups devices with k-means clustering (unsupervised learning, k-means++ seeding,
     fixed random seed so results are reproducible).
  4. Names each cluster from its centroid in plain language, e.g. "Office hours, idle at
     night (no sleep)", and scores how confidently each device fits.
  5. Flags devices that are far from their cluster centre as 'unusual for their pattern'.

Why this design: the model finds patterns nobody wrote a rule for, while every output
stays explainable (named features, visible centroids, a confidence score). It never
decides anything; patterns only inform which option is recommended, and a person approves.
"""
import math
import random

FEATURES = ["day_cpu", "evening_cpu", "night_cpu", "mean_cpu", "p95_cpu", "variability", "gpu", "sleep_share"]


def profile(dev_rows, durations):
    """dev_rows include hour at index 12. Returns feature dict or None."""
    bins = [[] for _ in range(24)]
    gpu = []
    for r in dev_rows:
        h = r[12]
        if h is None:
            continue
        cpu = 0.0 if r[4] in ("sleep", "off") else r[5]
        bins[int(h) % 24].append(cpu)
        if r[7] is not None:
            gpu.append(r[7])
    hourly = [sum(b) / len(b) if b else None for b in bins]
    have = [v for v in hourly if v is not None]
    if len(have) < 16:  # need most of a day covered
        return None

    def band(hours):
        vals = [hourly[h] for h in hours if hourly[h] is not None]
        return sum(vals) / len(vals) if vals else 0.0

    allv = [r[5] if r[4] not in ("sleep", "off") else 0.0 for r in dev_rows]
    mean = sum(allv) / len(allv)
    sd = math.sqrt(sum((v - mean) ** 2 for v in allv) / len(allv))
    covered = sum(v for k, v in durations.items() if k != "unknown") or 1
    srt = sorted(allv)
    return {
        "hourly": [round(v, 1) if v is not None else None for v in hourly],
        "day_cpu": band(range(8, 18)), "evening_cpu": band(range(18, 24)), "night_cpu": band(range(0, 6)),
        "mean_cpu": mean, "p95_cpu": srt[max(0, math.ceil(0.95 * len(srt)) - 1)],
        "variability": sd / (mean + 1.0), "gpu": sum(gpu) / len(gpu) if gpu else 0.0,
        "sleep_share": (durations.get("sleep", 0) + durations.get("off", 0)) / covered,
    }


def _dist(a, b):
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def kmeans(points, k, seed=42, iters=60):
    rnd = random.Random(seed)
    centers = [points[rnd.randrange(len(points))]]
    while len(centers) < k:  # k-means++ seeding
        d2 = [min(_dist(p, c) ** 2 for c in centers) for p in points]
        total = sum(d2)
        if total == 0:
            break
        r, acc = rnd.random() * total, 0.0
        for p, w in zip(points, d2):
            acc += w
            if acc >= r:
                centers.append(p)
                break
    assign = [0] * len(points)
    for _ in range(iters):
        new = [min(range(len(centers)), key=lambda j: _dist(p, centers[j])) for p in points]
        if new == assign and _ > 0:
            break
        assign = new
        for j in range(len(centers)):
            members = [p for p, a in zip(points, assign) if a == j]
            if members:
                centers[j] = [sum(col) / len(members) for col in zip(*members)]
    return centers, assign


def name_cluster(c):
    """Plain-language label from a centroid expressed in original units."""
    if c["gpu"] >= 40:
        return "GPU-intensive (sustained)"
    if c["p95_cpu"] < 6 and c["sleep_share"] < 0.2:
        return "Always idle (possible comatose)"
    if c["night_cpu"] > max(20, 1.5 * c["day_cpu"]):
        return "Night batch workload"
    if c["day_cpu"] > 2.5 * max(c["night_cpu"], 1) and c["day_cpu"] >= 8:
        return "Office hours, sleeps at night" if c["sleep_share"] >= 0.2 else "Office hours, idle at night (no sleep)"
    if c["sleep_share"] >= 0.3:
        return "Intermittent use, sleeps when idle"
    if c["variability"] < 0.35 and c["mean_cpu"] >= 12:
        return "24x7 steady load"
    if c["mean_cpu"] < 10:
        return "Low steady load"
    return "Variable / bursty"


def discover(profiles, k=None):
    """profiles: {device_id: feature dict}. Returns {device: pattern info} and cluster summaries."""
    ids = list(profiles)
    if len(ids) < 3:
        return {}, []
    k = k or max(2, min(6, round(math.sqrt(len(ids))) + 1))
    raw = [[profiles[i][f] for f in FEATURES] for i in ids]
    means = [sum(col) / len(col) for col in zip(*raw)]
    sds = [math.sqrt(sum((v - m) ** 2 for v in col) / len(col)) or 1.0 for col, m in zip(zip(*raw), means)]
    pts = [[(v - m) / s for v, m, s in zip(row, means, sds)] for row in raw]
    centers, assign = kmeans(pts, k)
    clusters = []
    for j, c in enumerate(centers):
        members = [i for i, a in zip(ids, assign) if a == j]
        if not members:
            continue
        orig = {f: sum(profiles[m][f] for m in members) / len(members) for f in FEATURES}
        clusters.append({"id": j, "label": name_cluster(orig), "members": members,
                         "centroid": {f: round(v, 2 if f == "sleep_share" else 1) for f, v in orig.items()},
                         "hourly": [round(sum((profiles[m]["hourly"][h] or 0) for m in members) / len(members), 1) for h in range(24)]})
    # disambiguate clusters that received the same plain-language name
    by_label = {}
    for c in clusters:
        by_label.setdefault(c["label"], []).append(c)
    for same in by_label.values():
        if len(same) > 1:
            heavy = max(same, key=lambda c: c["centroid"]["p95_cpu"])
            for c in same:
                c["label"] += " · heavy use" if c is heavy else " · evening use" if c["centroid"]["evening_cpu"] >= 5 else " · light use"
    label = {c["id"]: c["label"] for c in clusters}
    dists = [_dist(p, centers[a]) for p, a in zip(pts, assign)]
    med = sorted(dists)[len(dists) // 2] or 1.0
    out = {}
    for i, p, a, d in zip(ids, pts, assign, dists):
        others = sorted(_dist(p, c) for j, c in enumerate(centers) if j != a)
        d2 = others[0] if others else d + 1
        out[i] = {"cluster": a, "pattern": label[a], "confidence": round(max(0.0, min(1.0, (d2 - d) / (d2 + 1e-9))), 2),
                  "unusual": d > max(2.5 * med, 2.0), "features": {f: round(profiles[i][f], 2) for f in FEATURES},
                  "hourly": profiles[i]["hourly"]}
    return out, clusters
