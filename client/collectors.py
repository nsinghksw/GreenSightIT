# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""Read-only collectors used by the GreenSight agent.

Every function only READS information. None changes a power plan, deletes a file,
or reads file contents. Unsupported platforms return None rather than guessing.
"""
import collections
import csv
import io
import math
import os
import platform
import re
import shutil
import subprocess
import time
from pathlib import Path


def _run(cmd, timeout=3):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, check=True)
        return r.stdout
    except (OSError, subprocess.SubprocessError):
        return None


# ----------------------------------------------------------------------------- GPU
def gpus():
    """NVIDIA GPUs through nvidia-smi. Returns [] when unavailable (not 'zero use')."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    out = _run([exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total,power.draw",
                "--format=csv,noheader,nounits"])
    if out is None:
        return None

    def num(x):
        try:
            v = float(x.strip())
            return v if math.isfinite(v) and v >= 0 else None
        except ValueError:
            return None

    devices = []
    for row in csv.reader(io.StringIO(out)):
        if len(row) == 5:
            devices.append({"name": row[0].strip()[:100], "utilization_percent": num(row[1]),
                            "memory_used_mib": num(row[2]), "memory_total_mib": num(row[3]), "power_watts": num(row[4])})
    return devices[:16] or None


# ----------------------------------------------------------------------------- power policy
def power_policy():
    """Configured sleep timeout and plan name, read-only."""
    system = platform.system()
    if system == "Windows":
        plan = _run(["powercfg", "/getactivescheme"])
        q = _run(["powercfg", "/query", "SCHEME_CURRENT", "SUB_SLEEP", "STANDBYIDLE"])
        minutes = None
        if q:
            m = re.search(r"Current AC Power Setting Index:\s*0x([0-9a-fA-F]+)", q)
            if m:
                minutes = int(m.group(1), 16) / 60.0
        return {"plan": (plan or "unknown").strip()[:180] or "unknown", "sleep_after_minutes": minutes,
                "basis": "powercfg read-only query (AC)"}
    if system == "Darwin":
        out = _run(["pmset", "-g"])
        minutes = None
        if out:
            m = re.search(r"^\s*sleep\s+(\d+)", out, re.M)
            if m:
                minutes = float(m.group(1))
        return {"plan": "macOS pmset", "sleep_after_minutes": minutes, "basis": "pmset -g read-only query"}
    if system == "Linux" and shutil.which("powerprofilesctl"):
        out = _run(["powerprofilesctl", "get"])
        return {"plan": (out or "unknown").strip()[:180] or "unknown", "basis": "powerprofilesctl read-only query"}
    return None


# ----------------------------------------------------------------------------- user presence
def encryption_status():
    """Disk-encryption status of the system drive, read-only (never changes anything).
    Windows: manage-bde -status (needs an admin shell; otherwise 'unknown'). macOS: fdesetup status.
    Linux: a LUKS 'crypt' device in lsblk. Returns {'status': encrypted|not_encrypted|unknown, 'method', 'basis'}."""
    system = platform.system()
    if system == "Windows":
        out = _run(["manage-bde", "-status", os.environ.get("SystemDrive", "C:")])
        if out:
            if re.search(r"Protection Status:\s*Protection On", out) or re.search(r"Fully Encrypted", out):
                return {"status": "encrypted", "method": "BitLocker", "basis": "manage-bde -status (read-only)"}
            if re.search(r"Fully Decrypted|Protection Off", out):
                return {"status": "not_encrypted", "method": "BitLocker", "basis": "manage-bde -status (read-only)"}
        return {"status": "unknown", "method": "BitLocker", "basis": "manage-bde unavailable or not run as admin"}
    if system == "Darwin":
        out = _run(["fdesetup", "status"])
        if out and "FileVault is On" in out:
            return {"status": "encrypted", "method": "FileVault", "basis": "fdesetup status (read-only)"}
        if out and "FileVault is Off" in out:
            return {"status": "not_encrypted", "method": "FileVault", "basis": "fdesetup status (read-only)"}
        return {"status": "unknown", "method": "FileVault", "basis": "fdesetup unavailable"}
    if system == "Linux" and shutil.which("lsblk"):
        out = _run(["lsblk", "-rno", "TYPE"])
        if out is not None:
            if "crypt" in out.split():
                return {"status": "encrypted", "method": "LUKS", "basis": "lsblk shows a crypt device (read-only)"}
            return {"status": "not_encrypted", "method": "LUKS", "basis": "lsblk shows no crypt device (read-only)"}
    return {"status": "unknown", "method": None, "basis": "no supported check on this platform"}


def input_idle_seconds():
    """Seconds since last keyboard/mouse input (Windows only; None elsewhere)."""
    if platform.system() != "Windows":
        return None
    try:
        import ctypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        return max(0.0, (ctypes.windll.kernel32.GetTickCount() - info.dwTime) / 1000.0)
    except Exception:
        return None


# ----------------------------------------------------------------------------- file audit
def file_audit(root, stale_days=90, include_names=False, max_files=20000, budget_seconds=10):
    """Bounded metadata-only inventory of ONE approved folder.

    Never opens, hashes, moves or deletes files. The root path itself is not reported.
    A file is a review candidate only if BOTH access and modification times are older
    than stale_days. Candidate does not mean safe to delete.
    """
    root = Path(root).resolve()
    t0 = time.monotonic()
    cutoff = time.time() - stale_days * 86400
    res = {"scanned_files": 0, "scanned_bytes": 0, "candidate_files": 0, "candidate_bytes": 0,
           "stale_days": stale_days, "partial": False, "categories": [], "candidates": [], "age_buckets": []}
    now = time.time()
    edges = [("Used in last 90 days", 90), ("90 days to 1 year", 365), ("1 to 3 years", 1095), ("Over 3 years", None)]
    ages = collections.OrderedDict((b[0], [0, 0]) for b in edges)
    if not root.is_dir():
        res["partial"] = True
        return res
    cats = collections.defaultdict(lambda: [0, 0])
    seen = set()
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not Path(folder, d).is_symlink()]
        for name in names:
            if res["scanned_files"] >= max_files or time.monotonic() - t0 > budget_seconds:
                res["partial"] = True
                break
            p = Path(folder, name)
            try:
                if p.is_symlink():
                    continue
                st = p.stat()
                key = (st.st_dev, st.st_ino)
                if key in seen:
                    continue
                seen.add(key)
                ext = (p.suffix.lower() or "(none)")[:20]
                cats[ext][0] += 1
                cats[ext][1] += st.st_size
                res["scanned_files"] += 1
                res["scanned_bytes"] += st.st_size
                age_d = (now - max(st.st_atime, st.st_mtime)) / 86400
                for label, lim in edges:
                    if lim is None or age_d < lim:
                        ages[label][0] += 1
                        ages[label][1] += st.st_size
                        break
                if st.st_mtime < cutoff and st.st_atime < cutoff:
                    res["candidate_files"] += 1
                    res["candidate_bytes"] += st.st_size
                    if include_names and len(res["candidates"]) < 10:
                        rel = p.relative_to(root).as_posix()[:200]
                        res["candidates"].append({"name": rel, "bytes": st.st_size, "last_accessed": st.st_atime,
                                                  "last_modified": st.st_mtime,
                                                  "reason": f"Not accessed or modified in {stale_days} days"})
            except OSError:
                res["partial"] = True
        if res["partial"] and time.monotonic() - t0 > budget_seconds:
            break
    res["age_buckets"] = [{"label": k, "files": v[0], "bytes": v[1]} for k, v in ages.items()]
    res["categories"] = [{"extension": k, "files": v[0], "bytes": v[1]}
                         for k, v in sorted(cats.items(), key=lambda kv: -kv[1][1])[:10]]
    return res
