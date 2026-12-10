# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""GreenSight IT demonstration simulator.

Sends realistic, clearly labelled SIMULATED telemetry for a 61-system, multi-region estate to
the real GreenSight server, exactly as real agents do (same API, same validation). The
dashboard then reads everything back from the server.

Demo case: a hypothetical company with 10,000 users (not a real organization).
Estate: the 30-device headquarters (Pacific Northwest, NWPP grid) plus offices in California
(CAMX), the Midwest (RFCW, coal/gas-heavy), Texas (ERCOT) and upstate New York (NYUP, clean).
Region and site always mean the organization's own regions and offices. External servers belong
to the office that owns them and add a separate hosting location: two in a Chicago colocation
cage and seven AWS (us-west-2, us-east-1) and Azure (East US) cloud VMs with monthly bills. Cloud VMs mostly send no watts, so the server estimates energy with the Cloud
Carbon Footprint vCPU method and the provider's PUE.

What it simulates
  * A compressed working day (default: 1 simulated day = 5 real minutes) so day/night
    behaviour is visible during a short demo. Each sample carries `sim_hour`.
  * Ten workload personas: managed and unmanaged office desktops, GPU lab desktops,
    shared loaner, developer and executive laptops, ageing laptops, web/database/file/backup/
    test servers, a busy and an idle GPU server, a comatose legacy server, edge nodes.
  * Sleep and off states (simulated only: real agents can never claim them), user presence,
    configured sleep timeouts, inventory age and battery health, NVIDIA-style GPU metrics,
    modelled watts, and metadata-only file audits with synthetic file names.
  * Scenarios: normal, peak (quarter-end load surge), dropout (devices stop reporting -> unknown),
    incident (database saturates, web server goes silent, Columbus branch link flaps, public
    web VM spikes) to demonstrate critical events and notifications.
  * Backfill: on start it sends the last N minutes of history so evidence exists immediately.

Usage
    python simulator/simulator.py --server http://127.0.0.1:8765               # token from GS_WRITE_TOKEN
    python simulator/simulator.py --scenario peak --day-seconds 180 --backfill 20
"""
import argparse
import json
import math
import os
import random
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
import settings_policy as sp  # noqa: E402

GB = 2 ** 30

# id, type, os, role, behaviour, cores, mem_gb, disk_gb, gpu(name, mem_mib, max_w) | None,
# purchase_year, battery_health, support_ok, sleep_after_min (None = never), idle_w, max_w
FLEET = [
    ("APP-SRV-01", "server", "Linux", "Web / LMS application server", "web", 32, 128, 2000, None, 2024, None, True, None, 160, 420),
    ("DB-SRV-02", "server", "Linux", "Customer records database", "db", 32, 256, 4000, None, 2023, None, True, None, 180, 450),
    ("FILE-SRV-03", "server", "Linux", "Departmental file share", "file", 16, 64, 24000, None, 2021, None, True, None, 140, 300),
    ("LEGACY-SRV-04", "server", "Windows", "Legacy reporting app (unowned)", "comatose", 16, 64, 1000, None, 2019, None, False, None, 120, 280),
    ("TEST-SRV-05", "server", "Linux", "Shared test environment", "test", 16, 64, 1000, None, 2022, None, True, None, 120, 300),
    ("BACKUP-SRV-06", "server", "Linux", "Nightly backup server", "backup", 16, 64, 30000, None, 2022, None, True, None, 150, 340),
    ("GPU-SRV-07", "server", "Linux", "Research AI training node", "gpu_busy", 64, 512, 8000, ("NVIDIA A100 80GB (sim)", 81920, 300), 2024, None, True, None, 250, 600),
    ("GPU-SRV-08", "server", "Linux", "Departmental GPU node (rarely used)", "gpu_idle", 32, 256, 4000, ("NVIDIA L40S (sim)", 46068, 350), 2023, None, True, None, 200, 500),
    ("OFFICE-DT-01", "desktop", "Windows", "Office desktop - no sleep policy", "office", 8, 16, 512, None, 2022, None, True, None, 42, 110),
    ("OFFICE-DT-02", "desktop", "Windows", "Office desktop - no sleep policy", "office", 8, 16, 512, None, 2022, None, True, None, 45, 115),
    ("OFFICE-DT-03", "desktop", "Windows", "Office desktop - no sleep policy", "office", 8, 16, 512, None, 2024, None, True, None, 38, 105),
    ("OFFICE-DT-04", "desktop", "Windows", "Office desktop - no sleep policy", "office", 8, 16, 512, None, 2025, None, True, None, 36, 100),
    ("OFFICE-DT-05", "desktop", "Windows", "Finance desktop - no sleep policy", "office", 8, 16, 512, None, 2024, None, True, None, 40, 110),
    ("OFFICE-DT-06", "desktop", "Windows", "Office desktop - managed sleep", "office", 8, 16, 512, None, 2022, None, False, 15, 44, 112),
    ("OFFICE-DT-07", "desktop", "Windows", "Office desktop - managed sleep", "office", 8, 16, 512, None, 2025, None, True, 15, 36, 100),
    ("OFFICE-DT-08", "desktop", "Windows", "Library desktop - managed sleep", "office", 8, 16, 512, None, 2024, None, True, 20, 38, 104),
    ("LAB-GPU-DT-09", "desktop", "Windows", "Teaching lab GPU desktop", "lab", 16, 32, 1000, ("NVIDIA RTX 4070 (sim)", 12282, 200), 2024, None, True, None, 65, 380),
    ("LAB-GPU-DT-10", "desktop", "Windows", "Teaching lab GPU desktop - managed", "lab", 16, 32, 1000, ("NVIDIA RTX 4070 (sim)", 12282, 200), 2025, None, True, 30, 65, 380),
    ("LOANER-LT-01", "laptop", "Windows", "Shared loaner laptop", "student", 8, 16, 512, None, 2025, 96, True, 10, 6, 45),
    ("LOANER-LT-02", "laptop", "Windows", "Shared loaner laptop", "student", 8, 16, 512, None, 2024, 91, True, 10, 6, 45),
    ("LOANER-LT-03", "laptop", "macOS", "Shared loaner laptop", "student", 8, 16, 512, None, 2025, 97, True, 10, 5, 40),
    ("LOANER-LT-04", "laptop", "Windows", "Shared loaner laptop (flaky Wi-Fi)", "student", 8, 16, 512, None, 2024, 88, True, 10, 6, 45),
    ("DEV-LT-05", "laptop", "Windows", "Developer laptop", "dev", 12, 32, 1000, None, 2022, 79, True, 30, 9, 65),
    ("DEV-LT-06", "laptop", "Linux", "Developer laptop", "dev", 12, 32, 1000, None, 2025, 95, True, 30, 9, 65),
    ("STAFF-LT-07", "laptop", "Windows", "Staff laptop (ageing)", "office_lt", 8, 16, 512, None, 2022, 84, True, 15, 6, 40),
    ("STAFF-LT-08", "laptop", "Windows", "Staff laptop (ageing)", "office_lt", 8, 16, 512, None, 2022, 76, True, 15, 6, 40),
    ("STAFF-LT-09", "laptop", "Windows", "Staff laptop (ageing, weak battery)", "office_lt", 8, 16, 512, None, 2022, 58, True, 15, 6, 40),
    ("EXEC-LT-10", "laptop", "macOS", "Executive laptop (high spec)", "office_lt", 12, 32, 1000, None, 2025, 98, True, 15, 7, 50),
    ("EDGE-KIOSK-01", "edge", "Linux", "Library self-service kiosk", "kiosk", 4, 8, 128, None, 2023, None, True, None, 12, 35),
    ("EDGE-GW-02", "edge", "Linux", "Building sensor gateway", "gateway", 4, 8, 128, None, 2024, None, True, None, 10, 30),
]

# ---- security demo: devices declared sensitive at install, and simulated disk-encryption status
SENSITIVE = {"DB-SRV-02", "OFFICE-DT-05", "EXEC-LT-10", "SAC-LT-04"}
NOT_ENCRYPTED = {"SAC-LT-04"}                                  # the sensitive HR laptop left unencrypted
UNKNOWN_ENC = {"DEV-LT-06", "EDGE-KIOSK-01", "EDGE-GW-02", "COL-EDGE-07"}


def encryption_for(dev_id, os_name, dtype, cloud):
    method = {"Windows": "BitLocker", "macOS": "FileVault", "Linux": "LUKS"}.get(os_name, "disk encryption")
    if cloud:
        return {"status": "encrypted", "method": "provider-managed disk encryption", "basis": "simulated"}
    if dev_id in UNKNOWN_ENC:
        return {"status": "unknown", "method": method, "basis": "simulated: check unavailable"}
    if dev_id in NOT_ENCRYPTED or (dtype == "server" and os_name == "Linux" and dev_id not in SENSITIVE):
        return {"status": "not_encrypted", "method": method, "basis": "simulated"}
    return {"status": "encrypted", "method": method, "basis": "simulated"}


# ---- additional sites, colocation and cloud (same tuple layout)
FLEET += [
    ("SAC-DT-01", "desktop", "Windows", "Sacramento office desktop - no sleep policy", "office", 8, 16, 512, None, 2023, None, True, None, 40, 108),
    ("SAC-DT-02", "desktop", "Windows", "Sacramento office desktop - no sleep policy", "office", 8, 16, 512, None, 2024, None, True, None, 38, 104),
    ("SAC-DT-03", "desktop", "Windows", "Sacramento office desktop - managed sleep", "office", 8, 16, 512, None, 2025, None, True, 15, 36, 100),
    ("SAC-LT-04", "laptop", "Windows", "Sacramento HR laptop", "office_lt", 8, 16, 512, None, 2022, 81, True, 15, 6, 40),
    ("SAC-LT-05", "laptop", "macOS", "Sacramento staff laptop", "office_lt", 8, 16, 512, None, 2024, 93, True, 15, 6, 40),
    ("COL-SRV-01", "server", "Windows", "Columbus branch file & print server", "file", 8, 32, 4000, None, 2020, None, True, None, 110, 240),
    ("COL-DT-01", "desktop", "Windows", "Columbus office desktop - no sleep policy", "office", 8, 16, 512, None, 2021, None, True, None, 46, 118),
    ("COL-DT-02", "desktop", "Windows", "Columbus office desktop - no sleep policy", "office", 8, 16, 512, None, 2022, None, True, None, 44, 112),
    ("COL-DT-03", "desktop", "Windows", "Columbus office desktop - no sleep policy", "office", 8, 16, 512, None, 2023, None, True, None, 41, 110),
    ("COL-DT-04", "desktop", "Windows", "Columbus office desktop - managed sleep", "office", 8, 16, 512, None, 2024, None, True, 15, 38, 104),
    ("COL-LT-05", "laptop", "Windows", "Columbus staff laptop", "office_lt", 8, 16, 512, None, 2022, 80, True, 15, 6, 40),
    ("COL-LT-06", "laptop", "Windows", "Columbus staff laptop (old OS)", "office_lt", 8, 16, 512, None, 2020, 71, False, 15, 7, 42),
    ("COL-EDGE-07", "edge", "Linux", "Columbus building controller", "gateway", 4, 8, 128, None, 2022, None, True, None, 10, 30),
    ("AUS-GPU-SRV-01", "server", "Linux", "Austin research inference node", "gpu_busy", 48, 384, 4000, ("NVIDIA L4 x2 (sim)", 23034, 144), 2024, None, True, None, 210, 480),
    ("AUS-LAB-DT-02", "desktop", "Windows", "Austin lab GPU desktop", "lab", 16, 32, 1000, ("NVIDIA RTX 4070 (sim)", 12282, 200), 2024, None, True, None, 65, 380),
    ("AUS-LAB-DT-03", "desktop", "Windows", "Austin lab GPU desktop - managed", "lab", 16, 32, 1000, ("NVIDIA RTX 4070 (sim)", 12282, 200), 2025, None, True, 30, 65, 380),
    ("AUS-LT-04", "laptop", "Linux", "Austin developer laptop", "dev", 12, 32, 1000, None, 2023, 90, True, 30, 9, 65),
    ("AUS-LT-05", "laptop", "Windows", "Austin shared loaner laptop", "student", 8, 16, 512, None, 2025, 97, True, 10, 6, 45),
    ("ALB-DT-01", "desktop", "Windows", "Albany office desktop - no sleep policy", "office", 8, 16, 512, None, 2023, None, True, None, 40, 108),
    ("ALB-DT-02", "desktop", "Windows", "Albany office desktop - managed sleep", "office", 8, 16, 512, None, 2024, None, True, 15, 37, 102),
    ("ALB-LT-03", "laptop", "Windows", "Albany staff laptop", "office_lt", 8, 16, 512, None, 2021, 82, True, 15, 6, 40),
    ("ALB-LT-04", "laptop", "macOS", "Albany staff laptop", "office_lt", 8, 16, 512, None, 2025, 98, True, 15, 6, 40),
    ("COLO-DR-01", "server", "Linux", "Disaster-recovery replica (colocation)", "dr", 16, 128, 8000, None, 2021, None, True, None, 170, 380),
    ("COLO-DWH-02", "server", "Linux", "Analytics data warehouse (colocation)", "db", 32, 256, 16000, None, 2023, None, True, None, 210, 480),
    ("AWS-WEB-01", "server", "Linux", "Public website VM (AWS us-west-2)", "web", 4, 16, 100, None, 2025, None, True, None, 0, 0),
    ("AWS-ETL-02", "server", "Linux", "Nightly ETL worker (AWS us-west-2)", "backup", 8, 32, 200, None, 2025, None, True, None, 0, 0),
    ("AWS-DEV-03", "server", "Linux", "Developer sandbox left running (AWS us-west-2)", "devbox", 4, 16, 100, None, 2025, None, True, None, 0, 0),
    ("AWS-RPT-04", "server", "Linux", "Reporting service (AWS us-east-1)", "db", 8, 64, 500, None, 2025, None, True, None, 0, 0),
    ("AWS-TEST-05", "server", "Linux", "Forgotten load-test VM (AWS us-east-1)", "comatose", 16, 64, 200, None, 2025, None, True, None, 0, 0),
    ("AZ-IDSYNC-06", "server", "Windows", "Identity sync VM (Azure East US)", "gateway", 2, 8, 128, None, 2025, None, True, None, 0, 0),
    ("AZ-ML-07", "server", "Linux", "ML experiment GPU VM (Azure East US)", "gpu_idle", 6, 56, 400, ("NVIDIA T4 (sim)", 15360, 70), 2025, None, True, None, 0, 0),
]

# Organisational region and site = the organization's own offices (who owns and pays for the system).
# Hosting location is separate: where an external server physically runs (colocation facility or cloud provider region).
# Grid = EPA eGRID2023 subregion of the electricity actually consumed (cloud: mapped from the provider region on the server).
SITES = {
    "ELL": {"site": "Ellensburg headquarters", "region": "Pacific Northwest", "grid": "NWPP"},
    "SAC": {"site": "Sacramento office", "region": "California", "grid": "CAMX"},
    "COL": {"site": "Columbus branch", "region": "Midwest", "grid": "RFCW"},
    "AUS": {"site": "Austin research lab", "region": "Texas", "grid": "ERCT"},
    "ALB": {"site": "Albany office", "region": "Northeast", "grid": "NYUP"},
}
HOSTED = {   # external servers: owning site + where they are hosted
    "COLO-DR-01": ("ELL", {"hosting": "colo", "hosting_location": "Chicago colocation cage", "grid": "RFCW"}),
    "COLO-DWH-02": ("COL", {"hosting": "colo", "hosting_location": "Chicago colocation cage", "grid": "RFCW"}),
    "AWS-WEB-01": ("ELL", {"hosting": "cloud", "provider": "aws", "cloud_region": "us-west-2", "hosting_location": "AWS us-west-2 (Oregon)"}),
    "AWS-ETL-02": ("ELL", {"hosting": "cloud", "provider": "aws", "cloud_region": "us-west-2", "hosting_location": "AWS us-west-2 (Oregon)"}),
    "AWS-DEV-03": ("ELL", {"hosting": "cloud", "provider": "aws", "cloud_region": "us-west-2", "hosting_location": "AWS us-west-2 (Oregon)"}),
    "AWS-RPT-04": ("COL", {"hosting": "cloud", "provider": "aws", "cloud_region": "us-east-1", "hosting_location": "AWS us-east-1 (N. Virginia)"}),
    "AWS-TEST-05": ("ELL", {"hosting": "cloud", "provider": "aws", "cloud_region": "us-east-1", "hosting_location": "AWS us-east-1 (N. Virginia)"}),
    "AZ-IDSYNC-06": ("ALB", {"hosting": "cloud", "provider": "azure", "cloud_region": "eastus", "hosting_location": "Azure East US (Virginia)"}),
    "AZ-ML-07": ("AUS", {"hosting": "cloud", "provider": "azure", "cloud_region": "eastus", "hosting_location": "Azure East US (Virginia)"}),
}
SITE_OF = {"SAC-": "SAC", "COL-": "COL", "AUS-": "AUS", "ALB-": "ALB"}
# monthly bill (USD) and vCPU for external servers: colocation share of rack + power, cloud on-demand list price (approx.)
BILLING = {"COLO-DR-01": (700, None), "COLO-DWH-02": (950, None), "AWS-WEB-01": (140, 4), "AWS-ETL-02": (280, 8),
           "AWS-DEV-03": (150, 4), "AWS-RPT-04": (310, 8), "AWS-TEST-05": (560, 16), "AZ-IDSYNC-06": (70, 2), "AZ-ML-07": (380, 6)}


def site_of(base):
    if base in HOSTED:
        owner, host = HOSTED[base]
        org = {k: v for k, v in SITES[owner].items() if k != "grid"}   # the org site owns it; the host's grid applies
        return {**org, **host}
    for prefix, key in SITE_OF.items():
        if base.startswith(prefix):
            return SITES[key]
    return SITES["ELL"]


FILE_PROFILES = {  # device: (scanned_files, scanned_bytes, candidate_share)
    "FILE-SRV-03": (1_850_000, 2.1e12, 0.39),
    "BACKUP-SRV-06": (420_000, 9.5e12, 0.12),
    "OFFICE-DT-01": (61_000, 1.8e11, 0.46),
    "OFFICE-DT-05": (48_000, 1.2e11, 0.52),
    "LAB-GPU-DT-09": (95_000, 4.1e11, 0.33),
    "DEV-LT-05": (210_000, 3.6e11, 0.28),
    "COL-SRV-01": (640_000, 1.4e12, 0.44),
}


def clamp(v, lo=0.0, hi=100.0):
    return max(lo, min(hi, v))


class Device:
    def __init__(self, spec, seed, prefix=""):
        (self.base, self.type, self.os, self.role, self.kind, self.cores, self.mem_gb, self.disk_gb, self.gpu,
         self.year, self.battery, self.support, self.sleep_after, self.idle_w, self.max_w) = spec
        self.id = (prefix + self.base)[:100]
        self.rng = random.Random(f"{seed}-{self.id}")
        self.absent_since = None
        self.net_s = self.rng.randint(10**8, 10**9)
        self.net_r = self.net_s * 3
        self.loc = site_of(self.base)
        self.bill = BILLING.get(self.base)
        self.seq, self.settings, self.err = 0, dict(sp.DEFAULTS), None   # simulated agent run-time settings

    def status(self, ts, remote):
        interval, upload, paused, checks, mode = sp.effective(self.settings, ts, sensitive=self.base in SENSITIVE)
        load = {"troubleshoot": 3.0, "eco": 0.4}.get(mode, 1.0)
        st = {"settings_seq": self.seq, "mode": mode, "interval_seconds": interval, "upload_every_seconds": upload, "paused": paused,
              "remote_config": remote, "checks": checks, "version": "2.1",
              "cpu_percent": round(self.rng.uniform(0.02, 0.12) * load, 3), "rss_mb": round(self.rng.uniform(26, 33), 1)}
        if self.err:
            st["settings_error"] = self.err[:200]
        return st, paused

    # ---------------------------------------------------------------- behaviour
    def present(self, h, day):
        k, r = self.kind, self.rng
        if self.type in ("server", "edge"):
            return None
        if k in ("office", "office_lt"):
            return 8 <= h < 17.5 and not 12.0 <= h < 12.5 and r.random() > 0.05
        if k == "dev":
            return 9 <= h < 19 and r.random() > 0.05
        if k == "lab":
            return 10 <= h < 16 and r.random() > 0.35
        if k == "student":
            return (9 <= h < 12 or 13 <= h < 16 or 19 <= h < 22) and r.random() > 0.15
        return False

    def load(self, h, day, user, scenario):
        """Return (cpu, mem, gpu_util) for the hour of the simulated day."""
        k, r = self.kind, self.rng
        noon = math.exp(-((h - 13) / 3.5) ** 2)
        peak = scenario == "peak"
        gpu = None
        if k == "web":
            cpu, mem = 20 + 40 * noon + r.gauss(0, 5), 58 + 8 * noon + r.gauss(0, 2)
            if peak:
                cpu *= 1.6
        elif k == "db":
            cpu, mem = 12 + 28 * noon + r.gauss(0, 4), 71 + r.gauss(0, 2)
        elif k == "file":
            cpu, mem = 4 + 8 * noon + r.gauss(0, 2), 31 + r.gauss(0, 2)
        elif k == "comatose":
            cpu, mem = 1.2 + abs(r.gauss(0, 0.6)), 12 + r.gauss(0, 0.5)
        elif k == "test":
            cpu, mem = 9 + 16 * noon + abs(r.gauss(0, 6)), 34 + r.gauss(0, 3)
        elif k == "backup":
            night = 1 <= h < 4
            cpu, mem = (72 + r.gauss(0, 8), 55 + r.gauss(0, 3)) if night else (4 + abs(r.gauss(0, 2)), 22 + r.gauss(0, 2))
        elif k == "gpu_busy":
            cpu, mem, gpu = 38 + r.gauss(0, 8), 64 + r.gauss(0, 4), clamp(88 + r.gauss(0, 6))
        elif k == "gpu_idle":
            cpu, mem = 3 + abs(r.gauss(0, 1.5)), 14 + r.gauss(0, 1)
            gpu = clamp(abs(r.gauss(0, 2.5)) + (35 if r.random() < 0.01 else 0))
        elif k == "kiosk":
            cpu, mem = 6 + 10 * noon + r.gauss(0, 2), 41 + r.gauss(0, 2)
        elif k == "gateway":
            cpu, mem = 14 + r.gauss(0, 4), 37 + r.gauss(0, 2)
        elif k == "dr":
            cpu, mem = 3 + abs(r.gauss(0, 1.2)), 18 + r.gauss(0, 1)
        elif k == "devbox":
            work = 9 <= h < 18
            cpu, mem = (22 + abs(r.gauss(0, 12)), 40 + r.gauss(0, 4)) if work else (1.2 + abs(r.gauss(0, 0.5)), 18 + r.gauss(0, 1))
        elif k in ("office", "office_lt"):
            cpu = (12 + abs(r.gauss(0, 10))) if user else (1.5 + abs(r.gauss(0, 1)))
            mem = (34 + r.gauss(0, 5)) if user else 24 + r.gauss(0, 2)
            if self.mem_gb >= 32:
                mem *= 0.55
        elif k == "dev":
            cpu = (45 + abs(r.gauss(0, 22))) if user else 3 + abs(r.gauss(0, 2))
            mem = (61 + r.gauss(0, 9)) if user else 38 + r.gauss(0, 3)
        elif k == "lab":
            cpu = (11 + abs(r.gauss(0, 8))) if user else 2 + abs(r.gauss(0, 1))
            mem = (19 + r.gauss(0, 4)) if user else 13 + r.gauss(0, 1)
            gpu = clamp((3 + abs(r.gauss(0, 3))) if user else abs(r.gauss(0, 0.8)))
            if peak and user:
                cpu, gpu = cpu * 2.2, clamp(gpu * 6)
        elif k == "student":
            cpu = (16 + abs(r.gauss(0, 12))) if user else 2 + abs(r.gauss(0, 1))
            mem = (45 + r.gauss(0, 7)) if user else 30 + r.gauss(0, 3)
            if peak and user:
                cpu *= 1.7
        else:
            cpu, mem = 5, 20
        if scenario == "incident" and self.base in ("DB-SRV-02", "AWS-WEB-01"):
            cpu, mem = 94 + abs(r.gauss(0, 3)), max(mem, 88 + r.gauss(0, 2))
        return clamp(cpu), clamp(mem), gpu

    def sample(self, ts, h, day, scenario, interval):
        user = self.present(h, day)
        cpu, mem, gpu_util = self.load(h, day, user, scenario)
        state = "idle" if cpu < 10 else "busy" if cpu >= 80 else "active"
        # sleep/off behaviour (simulated, explicit)
        if user is False:
            if self.absent_since is None:
                self.absent_since = h
            away_min = ((h - self.absent_since) % 24) * 60
            if self.type == "laptop" and away_min > (self.sleep_after or 10):
                state = "off" if (self.kind == "student" and (h >= 23 or h < 6) and self.base.endswith("03")) else "sleep"
            elif self.sleep_after is not None and away_min > self.sleep_after:
                state = "sleep"
        else:
            self.absent_since = None
        if state in ("sleep", "off"):
            cpu, mem, gpu_util = 0.0, mem * 0.6, (0.0 if gpu_util is not None else None)
            watts = 1.0 if state == "off" else (1.5 if self.type == "laptop" else 3.0)
        else:
            watts = self.idle_w + (self.max_w - self.idle_w) * cpu / 100
            if self.gpu and gpu_util is not None:
                watts += 15 + (self.gpu[2] - 15) * gpu_util / 100
        cloud = self.loc.get("hosting") == "cloud"
        if cloud:
            # CPU-only cloud VMs send no watts: the server estimates them (CCF). The GPU VM sends a model incl. its GPU.
            watts = (self.cores * (0.78 + 2.98 * cpu / 100) + 0.392 * self.mem_gb + 15 + (self.gpu[2] - 15) * (gpu_util or 0) / 100) if self.gpu else None
        self.net_s += int(self.rng.uniform(1e5, 5e6) * (cpu / 50 + 0.05) * interval)
        self.net_r += int(self.rng.uniform(1e5, 9e6) * (cpu / 50 + 0.05) * interval)
        disk_pct = clamp(35 + (sum(map(ord, self.base)) % 45))
        d = {
            "device_id": self.id, "os": self.os, "source": "simulated", "device_type": self.type, "role": self.role,
            "timestamp": ts, "interval_seconds": interval, "sim_hour": round(h, 3),
            "cpu_percent": round(cpu, 2), "memory_percent": round(clamp(mem), 2), "disk_percent": disk_pct,
            "cpu_count": self.cores, "memory_bytes": self.mem_gb * GB, "disk_total_bytes": self.disk_gb * 10**9,
            "disk_used_bytes": int(self.disk_gb * 10**9 * disk_pct / 100),
            "net_bytes_sent": self.net_s, "net_bytes_recv": self.net_r,
            "operating_state": state,
            "inventory": {"model": f"{self.type.title()} model (sim)", "purchase_year": self.year, "support_ok": self.support,
                          **({"battery_health_percent": self.battery} if self.battery is not None else {})},
            "power_policy": {"plan": "Balanced", "basis": "simulated configuration",
                             **({"sleep_after_minutes": self.sleep_after} if self.sleep_after is not None else {})},
        }
        if watts is not None:
            d["power_watts"] = round(watts, 1)
            d["power_basis"] = "CCF vCPU + GPU model (simulated)" if cloud else "simulated profile model"
        d["encryption"] = encryption_for(self.id, self.os, self.type, cloud)
        if self.id in SENSITIVE:
            d["sensitive"] = True
        d.update({k: v for k, v in self.loc.items()})
        if self.bill:
            d["monthly_cost_usd"] = self.bill[0]
            if self.bill[1]:
                d["vcpu"] = self.bill[1]
        if user is not None:
            d["user_present"] = bool(user)
        if self.gpu:
            mem_used = 0 if state in ("sleep", "off") else self.gpu[1] * (0.05 + 0.9 * (gpu_util or 0) / 100)
            d["gpu"] = [{"name": self.gpu[0], "utilization_percent": round(gpu_util or 0, 1),
                         "memory_used_mib": round(mem_used), "memory_total_mib": self.gpu[1],
                         "power_watts": 0 if state in ("sleep", "off") else round(15 + (self.gpu[2] - 15) * (gpu_util or 0) / 100, 1)}]
        return d

    def file_audit(self, ts):
        prof = FILE_PROFILES.get(self.base)
        if not prof:
            return None
        files, size, share = prof
        exts = [(".csv", 0.30), (".mp4", 0.22), (".pdf", 0.18), (".zip", 0.15), (".log", 0.10), (".docx", 0.05)]
        names = ["archive/2019_survey_raw", "projects/old_grant/data_extract", "media/lecture_capture_2021",
                 "exports/finance_q2_2020", "scratch/model_checkpoint", "shared/backup_copy_of_backup",
                 "logs/app_2020", "reports/draft_v7_final_FINAL", "datasets/duplicate_census", "temp/install_media"]
        cands = []
        for i, n in enumerate(names):
            ext = exts[i % len(exts)][0]
            cands.append({"name": f"{n}{ext}", "bytes": int(size * share / 40 * (1 + i % 4)),
                          "last_accessed": ts - (200 + 37 * i) * 86400, "last_modified": ts - (420 + 51 * i) * 86400,
                          "reason": "Not accessed or modified in 90 days (synthetic)"})
        return {"scanned_files": files, "scanned_bytes": int(size), "candidate_files": int(files * share),
                "candidate_bytes": int(size * share), "stale_days": 90, "partial": False,
                "categories": [{"extension": e, "files": int(files * s), "bytes": int(size * s)} for e, s in exts],
                "candidates": cands,
                "age_buckets": [{"label": lbl, "files": int(files * f), "bytes": int(size * f)} for lbl, f in
                                (("Used in last 90 days", 1 - share), ("90 days to 1 year", share * 0.35),
                                 ("1 to 3 years", share * 0.40), ("Over 3 years", share * 0.25))]}


CTX = None


def post(server, token, batch):
    req = urllib.request.Request(server.rstrip("/") + "/api/telemetry", data=json.dumps(batch).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + token, "User-Agent": "GreenSight-Simulator/2.0"})
    with urllib.request.urlopen(req, timeout=15, context=CTX) as r:
        return json.load(r)


def main():
    p = argparse.ArgumentParser(description="GreenSight IT demonstration simulator (clearly labelled simulated data)")
    p.add_argument("--server", default="http://127.0.0.1:8765")
    p.add_argument("--ca", help="Certificate file to trust when the server uses a self-signed HTTPS certificate")
    p.add_argument("--interval", type=float, default=5, help="Real seconds between samples per device")
    p.add_argument("--day-seconds", type=float, default=300, help="Real seconds per simulated 24-hour day")
    p.add_argument("--start-hour", type=float, default=9.0, help="Simulated clock hour at launch")
    p.add_argument("--scenario", choices=["normal", "peak", "dropout", "incident"], default="normal")
    p.add_argument("--backfill", type=float, default=30, help="Minutes of history to send at start (0 = none)")
    p.add_argument("--seed", default="greensight")
    p.add_argument("--prefix", default="", help="Prefix for device names, e.g. R1- when a second PC also runs the simulator")
    p.add_argument("--cycles", type=int, default=0, help="Stop after N live cycles (0 = run until Ctrl+C)")
    p.add_argument("--settings-key", help="Approver public key (PEM): simulated agents then apply signed settings changes")
    a = p.parse_args()
    global CTX
    if a.server.startswith("https://"):
        CTX = ssl.create_default_context(cafile=a.ca)
    token = os.environ.get("GS_WRITE_TOKEN", "")
    if len(token) < 24:
        sys.exit("Set GS_WRITE_TOKEN (launch.py does this automatically)")
    devices = [Device(s, a.seed, a.prefix) for s in FLEET]
    key, remote = None, "no_key"
    if a.settings_key:
        if sp.crypto_available():
            key, remote = sp.load_public_key(Path(a.settings_key).read_bytes()), "on"
        else:
            remote = "no_crypto"
    by_id = {d.id: d for d in devices}

    def apply(reply):
        """Simulated agents verify and apply signed changes exactly like real agents (same settings_policy code)."""
        if remote != "on" or not reply or not reply.get("settings"):
            return
        for dev in by_id.values():
            ch, err = sp.pick(reply["settings"], dev.id, dev.seq, key)
            if ch:
                dev.seq, dev.settings, dev.err = ch["seq"], ch["settings"], None
                print(f"{dev.id}: applied signed settings change #{ch['seq']} ({ch['settings']['mode']})", flush=True)
            elif err:
                dev.err = err
    t0 = time.time()

    def hour_at(ts):
        return (a.start_hour + (ts - t0) / a.day_seconds * 24) % 24

    def day_at(ts):
        return int((a.start_hour / 24) + (ts - t0) / a.day_seconds)

    def dropped(dev, ts):
        # LOANER-LT-04 has flaky Wi-Fi in every scenario; 'dropout' adds two more devices.
        flaky = {"LOANER-LT-04"} | ({"OFFICE-DT-03", "TEST-SRV-05"} if a.scenario == "dropout" else set())
        if a.scenario == "incident":
            if dev.base == "APP-SRV-01" and ts > t0 + 30:      # web/LMS server goes silent 30 s into the demo
                return True
            if dev.base.startswith("COL-") and ts > t0 and (ts // 90) % 3 == 0:   # Columbus WAN link flaps
                return True
        return dev.base in flaky and (ts // 45) % 4 == 0

    def cycle(ts, with_audit):
        batch = []
        h, day = hour_at(ts), day_at(ts)
        for dev in devices:
            if dropped(dev, ts):
                continue
            st, paused = dev.status(ts, remote)
            if paused and int(ts / a.interval) % 10:      # paused: heartbeat only every 10th cycle
                continue
            d = dev.sample(ts, h, day, a.scenario, a.interval)
            d["agent_status"] = st
            if with_audit:
                fa = dev.file_audit(ts)
                if fa:
                    d["file_audit"] = fa
            batch.append(d)
        return batch

    # ---- backfill history so the evidence thresholds are met at once
    if a.backfill > 0:
        steps = int(a.backfill * 60 / a.interval)
        print(f"Backfilling {a.backfill:g} min ({steps} cycles x {len(devices)} devices)...", flush=True)
        pending = []
        for i in range(steps, 0, -1):
            ts = t0 - i * a.interval
            pending.extend(cycle(ts, with_audit=(i == steps)))
            if len(pending) >= 150:
                apply(post(a.server, token, pending))
                pending = []
        if pending:
            apply(post(a.server, token, pending))

    print(f"Simulating {len(devices)} devices, scenario '{a.scenario}', 1 day = {a.day_seconds:g}s. Ctrl+C to stop.", flush=True)
    n = 0
    while True:
        ts = time.time()
        batch = cycle(ts, with_audit=(n % 60 == 0))
        try:
            apply(post(a.server, token, batch))
            if n % 12 == 0:
                print(f"cycle {n}: sent {len(batch)} samples, simulated time {hour_at(ts):05.2f} h", flush=True)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            print("Server unreachable:", e, flush=True)
        n += 1
        if a.cycles and n >= a.cycles:
            return 0
        time.sleep(max(0.2, a.interval - (time.time() - ts)))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Simulator stopped.")
