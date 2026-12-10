# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""Grid, facility and hosting factors for GreenSight IT.

Every device declares WHO it belongs to (the organization's own region and site/office), WHERE its
electricity is consumed (eGRID subregion) and HOW it is hosted (on-prem, colocation, cloud). For an
external server the region/site is the owning office; hosting_location and the grid describe the
colocation facility or cloud provider region where it physically runs. This module turns that into the factors the engine needs:

  * grid emission factor (kg CO2e/kWh) and generation mix -> clean / mixed / coal-gas-heavy label
  * facility overhead (PUE)
  * cloud energy estimate from vCPU utilisation when no watts are available
  * GHG Protocol scope: on-prem electricity is Scope 2; colocation and cloud services are
    reported as Scope 3 Category 1 (purchased services), location-based, as an estimate.

Sources (cited in the proposal and the Methods tab):
  EPA eGRID2023 summary tables (rev. 2, June 2025): subregion total output CO2e rates and resource mix.
  Uptime Institute Global Data Center Survey 2025: average PUE 1.54.
  AWS 2024 sustainability reporting: PUE 1.15.
  Microsoft 2025 Environmental Sustainability Report: design PUE 1.12.
  Cloud Carbon Footprint (CCF) methodology: W per vCPU (min/max) and 0.392 W per GB memory.
Values are planning factors: replace them with utility, landlord or provider data where available.
"""

LB_PER_KG = 2.20462

# eGRID2023 subregions used by the demo fleet. lb CO2e per MWh (total output) and resource mix in %.
GRIDS = {
    "NWPP": {"name": "WECC Northwest", "lb_mwh": 635.2, "states": "WA, OR, ID, NV, UT, MT",
             "mix": {"coal": 16.4, "oil": 0.2, "gas": 24.8, "other_fossil": 0.3, "nuclear": 3.1, "hydro": 38.7,
                     "biomass": 1.0, "wind": 11.6, "solar": 3.1, "geothermal": 0.7, "other": 0.1}},
    "CAMX": {"name": "WECC California", "lb_mwh": 438.2, "states": "CA",
             "mix": {"coal": 2.1, "oil": 0.0, "gas": 42.9, "other_fossil": 0.7, "nuclear": 8.0, "hydro": 14.1,
                     "biomass": 2.2, "wind": 6.6, "solar": 20.1, "geothermal": 3.6, "other": 0.0}},
    "RFCW": {"name": "RFC West", "lb_mwh": 916.1, "states": "OH, IN, WV, western PA, northern IL",
             "mix": {"coal": 25.0, "oil": 0.3, "gas": 37.8, "other_fossil": 0.7, "nuclear": 28.4, "hydro": 1.0,
                     "biomass": 0.3, "wind": 5.5, "solar": 0.8, "geothermal": 0.0, "other": 0.1}},
    "SRVC": {"name": "SERC Virginia/Carolina", "lb_mwh": 593.1, "states": "VA, NC, SC",
             "mix": {"coal": 10.5, "oil": 0.1, "gas": 39.3, "other_fossil": 0.2, "nuclear": 39.9, "hydro": 1.4,
                     "biomass": 2.1, "wind": 0.5, "solar": 6.0, "geothermal": 0.0, "other": 0.1}},
    "ERCT": {"name": "ERCOT All", "lb_mwh": 740.8, "states": "most of TX",
             "mix": {"coal": 12.7, "oil": 0.0, "gas": 49.6, "other_fossil": 0.4, "nuclear": 8.5, "hydro": 0.1,
                     "biomass": 0.2, "wind": 22.6, "solar": 5.9, "geothermal": 0.0, "other": 0.0}},
    "NYUP": {"name": "NPCC Upstate NY", "lb_mwh": 242.8, "states": "upstate NY",
             "mix": {"coal": 0.0, "oil": 0.1, "gas": 25.5, "other_fossil": 0.3, "nuclear": 32.3, "hydro": 32.9,
                     "biomass": 1.2, "wind": 5.6, "solar": 2.1, "geothermal": 0.0, "other": 0.0}},
    "US": {"name": "U.S. average", "lb_mwh": 770.884, "states": "national average (default)",
           "mix": {"coal": 16.1, "oil": 0.5, "gas": 43.2, "other_fossil": 0.5, "nuclear": 18.5, "hydro": 5.7,
                   "biomass": 1.1, "wind": 10.0, "solar": 3.9, "geothermal": 0.4, "other": 0.1}},
}

# Facility factors by hosting model / provider.
FACILITY = {
    "on-prem": {"pue": 1.54, "basis": "Uptime Institute 2025 average PUE (override per site)"},
    "colo": {"pue": 1.54, "basis": "Uptime Institute 2025 average PUE (use the landlord's reported value)"},
    "aws": {"pue": 1.15, "basis": "AWS 2024: PUE 1.15"},
    "azure": {"pue": 1.12, "basis": "Microsoft: design PUE 1.12"},
}

# Cloud regions mapped to the grid that physically supplies them (location-based method).
CLOUD_REGIONS = {
    "aws:us-west-2": ("NWPP", "Oregon"), "aws:us-east-1": ("SRVC", "N. Virginia"), "aws:us-east-2": ("RFCW", "Ohio"),
    "azure:westus2": ("NWPP", "Washington"), "azure:eastus": ("SRVC", "Virginia"), "azure:westus": ("CAMX", "California"),
    "azure:southcentralus": ("ERCT", "Texas"),
}

# Cloud Carbon Footprint coefficients (W per vCPU at 0% and 100% utilisation; W per GB memory)
CCF_VCPU_W = {"aws": (0.74, 3.5), "azure": (0.78, 3.76), "default": (0.75, 3.6)}
CCF_MEM_W_PER_GB = 0.392

PRICE = 0.1341   # $/kWh, EIA 2025 U.S. commercial average (override per device with electricity_price)
CLEAN_BELOW = 0.25    # kg CO2e/kWh
DIRTY_FROM = 0.40     # kg CO2e/kWh, or coal share >= 25%


def kg_per_kwh(code):
    g = GRIDS.get(code) or GRIDS["US"]
    return g["lb_mwh"] / LB_PER_KG / 1000


def classify(code):
    g = GRIDS.get(code) or GRIDS["US"]
    m, ef = g["mix"], kg_per_kwh(code)
    clean = m["nuclear"] + m["hydro"] + m["wind"] + m["solar"] + m["geothermal"]
    renewable = m["hydro"] + m["wind"] + m["solar"] + m["geothermal"] + m["biomass"]
    fossil = m["coal"] + m["oil"] + m["gas"] + m["other_fossil"]
    if ef < CLEAN_BELOW:
        label = "Clean"
    elif ef >= DIRTY_FROM or m["coal"] >= 25:
        label = "Coal/gas-heavy"
    else:
        label = "Mixed"
    return {"grid": code if code in GRIDS else "US", "grid_name": g["name"], "kg_per_kwh": round(ef, 4), "label": label,
            "clean_pct": round(clean, 1), "renewable_pct": round(renewable, 1), "fossil_pct": round(fossil, 1),
            "coal_pct": m["coal"], "gas_pct": m["gas"],
            "mix": {"Coal": m["coal"], "Gas": m["gas"], "Oil/other fossil": round(m["oil"] + m["other_fossil"], 1),
                    "Nuclear": m["nuclear"], "Hydro": m["hydro"], "Wind": m["wind"], "Solar": m["solar"],
                    "Bio/geo/other": round(m["biomass"] + m["geothermal"] + m["other"], 1)}}


def resolve(p, device_type):
    """Location and hosting factors for one device from its latest payload."""
    hosting = p.get("hosting") or ("on-prem" if device_type in ("server", "edge", "unknown") else "endpoint")
    if device_type in ("laptop", "desktop") and hosting == "on-prem":
        hosting = "endpoint"
    provider = (p.get("provider") or "").lower() or None
    cloud_region = p.get("cloud_region")
    code = (p.get("grid") or "").upper() or None
    if hosting == "cloud" and provider and cloud_region and not code:
        code = CLOUD_REGIONS.get(f"{provider}:{cloud_region}", ("US", ""))[0]
    code = code if code in GRIDS else "US"
    fac_key = provider if hosting == "cloud" and provider in FACILITY else ("colo" if hosting == "colo" else "on-prem")
    fac = FACILITY[fac_key]
    is_server = device_type in ("server", "unknown") or hosting in ("colo", "cloud")
    pue = p.get("pue") or (fac["pue"] if is_server else 1.0)
    g = classify(code)
    host_loc = p.get("hosting_location")
    if not host_loc and hosting == "cloud":
        host_loc = f"{(provider or 'cloud').upper()} {cloud_region or ''}".strip()
    if not host_loc and hosting == "colo":
        host_loc = "Colocation facility"
    return {**g, "site": p.get("site") or "Unassigned", "region": p.get("region") or "Unassigned",
            "hosting_location": host_loc or "On site",
            "hosting": hosting, "provider": provider, "cloud_region": cloud_region,
            "external": hosting in ("colo", "cloud"), "pue": round(pue, 3),
            "facility_basis": fac["basis"] if is_server else "endpoint: no facility overhead",
            "price": p.get("electricity_price") or PRICE, "monthly_cost_usd": p.get("monthly_cost_usd"),
            "scope": "Scope 3 Cat. 1 (purchased cloud/colo services)" if hosting in ("colo", "cloud") else "Scope 2 (purchased electricity)"}


def cloud_watts(provider, vcpu, mem_gb, cpu_percent):
    lo, hi = CCF_VCPU_W.get(provider or "default", CCF_VCPU_W["default"])
    return vcpu * (lo + (hi - lo) * cpu_percent / 100) + CCF_MEM_W_PER_GB * (mem_gb or 0)


def footprint(loc, it_kwh_yr, device_type):
    """Annual energy, carbon and cost for one device."""
    if it_kwh_yr is None:
        return None
    fac_kwh = it_kwh_yr * loc["pue"]
    carbon_kg = fac_kwh * loc["kg_per_kwh"]
    energy_cost = fac_kwh * loc["price"]
    bill = (loc["monthly_cost_usd"] or 0) * 12
    total_cost = bill if loc["external"] and bill else energy_cost
    return {"it_kwh_yr": round(it_kwh_yr), "facility_kwh_yr": round(fac_kwh), "kg_co2e_yr": round(carbon_kg, 1),
            "energy_cost_usd_yr": round(energy_cost),
            "bill_usd_yr": round(bill) if bill else None, "total_cost_usd_yr": round(total_cost),
            "energy_in_bill": bool(loc["external"] and bill)}


def table():
    """All grids with their classification, for the Regions tab and the report."""
    return [{**classify(k), "states": v["states"], "lb_co2e_per_mwh": v["lb_mwh"]} for k, v in GRIDS.items()]
