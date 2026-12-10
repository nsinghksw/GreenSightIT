# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""Downloadable reports: multi-sheet Excel workbook (.xlsx) and per-table CSV.

Standard library only: the .xlsx is written directly as Office Open XML (a zip of XML parts)
with a bold header row, frozen panes, filters and column widths. Text that could be read as a
formula by a spreadsheet (=, +, -, @ at the start) is prefixed with an apostrophe in CSV to
prevent CSV/formula injection; the workbook stores all text as inline strings, never formulas.
"""
import csv
import io
import time
import zipfile
from xml.sax.saxutils import escape

_CAT = {"offline": "Stopped reporting", "capacity": "Resource pressure", "cloud_waste": "Idle cloud spend",
        "comatose": "Server doing nothing", "dirty_grid_idle": "Idle on coal/gas grid", "unsupported": "Out of support",
        "gpu_idle": "Idle GPU", "telemetry_gap": "Missing data", "battery": "Weak battery",
        "unusual_pattern": "Unusual pattern", "dark_data": "Dark data"}


def _sev_count(fleet, k):
    return fleet.get("exception_counts", {}).get(k, 0)


def tables(fleet, events, window, region):
    """Every report table as (name, columns, rows). Columns: (key, header, width)."""
    t, b, ext = fleet["totals"], fleet["baseline"], fleet["external"]
    gen = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(fleet["generated"]))
    summary = [
        ("Report generated", gen), ("Window (hours)", round(window / 3600, 2)), ("Region filter", region or "All regions"),
        ("Data source", ", ".join(t["sources"]) or "none"), ("Systems observed", t["systems"]), ("Reporting now", t["fresh"]),
        ("Regions / sites", f"{t['regions']} / {t['sites']}"), ("External (colo + cloud) servers", t["external"]),
        ("Annual energy incl. PUE (kWh)", t["annual_kwh_est"]), ("Annual carbon (t CO2e, location-based)", t["annual_tco2_est"]),
        ("Annual cost: energy + external bills ($)", t["annual_cost_usd"]),
        ("Baseline total (t CO2e/yr)", b["total_t"]), ("  Scope 2 on-prem electricity (t)", b["scope2_t"]),
        ("  Scope 3 cloud/colo services (t)", b["services_t"]), ("  Scope 3 embodied (t)", b["embodied_t"]),
        ("Critical exceptions", _sev_count(fleet, "critical")), ("High exceptions", _sev_count(fleet, "high")),
        ("Actions proposed", len(fleet["actions"])),
        ("Addressable savings ($/yr)", sum(a["usd_yr"] for a in fleet["actions"])),
        ("Addressable carbon (kg CO2e/yr)", round(sum(a["tco2_yr"] for a in fleet["actions"]) * 1000)),
        ("Note", "Decision support only. Simulated rows are labelled; modelled watts and cloud estimates are not meter readings."),
    ]
    fleet_rows = []
    for d in fleet["devices"]:
        loc, fp = d.get("location") or {}, d.get("footprint") or {}
        fleet_rows.append({
            "id": d["id"], "source": d["source"], "type": d["type"], "role": d.get("role"), "region": loc.get("region"), "site": loc.get("site"),
            "hosting": loc.get("hosting"), "hosting_location": loc.get("hosting_location"), "provider": loc.get("provider"), "grid": loc.get("grid"), "grid_label": loc.get("label"),
            "kg_per_kwh": loc.get("kg_per_kwh"), "clean_pct": loc.get("clean_pct"), "coal_pct": loc.get("coal_pct"),
            "state": d["state_now"], "cpu_p95": (d["cpu"] or {}).get("p95"), "mem_p95": (d["mem"] or {}).get("p95"),
            "gpu_p95": (d["gpu"] or {}).get("p95") if d["gpu"] else None, "avg_watts": d.get("avg_watts"), "power_basis": d.get("power_basis"),
            "pue": loc.get("pue"), "kwh_yr": fp.get("facility_kwh_yr"), "kg_co2e_yr": fp.get("kg_co2e_yr"),
            "cost_usd_yr": fp.get("total_cost_usd_yr"), "coverage_pct": round(d["coverage"] * 100),
            "evidence": "sufficient" if d["evidence_ok"] else "insufficient", "pattern": (d.get("pattern") or {}).get("pattern"),
            "flags": "; ".join(f["label"] for f in d["flags"])})
    region_rows, site_rows = [], []
    for r in fleet["regions"]:
        region_rows.append({**{k: r[k] for k in ("region", "devices", "fresh", "external", "grid", "grid_name", "label", "kg_per_kwh",
                                                 "clean_pct", "coal_pct", "kwh_yr", "kg_co2e_yr", "cost_usd_yr",
                                                 "kg_per_device", "external_kg_yr", "flags", "save_usd_yr", "save_kg_yr", "shift_kg_yr", "critical", "high")},
                            "sites": ", ".join(s["site"] or "-" for s in r["sites"])})
        for s in r["sites"]:
            site_rows.append({"region": r["region"], **s, "hosted_at": ", ".join(s.get("hosted_at") or [])})
    grid_rows = [{**{k: g[k] for k in ("grid", "grid_name", "states", "lb_co2e_per_mwh", "kg_per_kwh", "label", "clean_pct",
                                       "renewable_pct", "fossil_pct", "coal_pct", "gas_pct")},
                  **{"mix_" + k.split("/")[0].lower(): v for k, v in g["mix"].items()}} for g in fleet["grids"]]
    act_rows = [{k: a.get(k) for k in ("priority", "device", "region", "site", "grid", "hosting", "hosting_location", "type", "label", "reason", "recommended",
                                       "action", "owner", "effort", "scope", "kwh_yr", "usd_yr", "tco2_yr", "one_off", "payback_months", "verify")}
                for a in fleet["actions"]]
    base_rows = [{k: r.get(k) for k in ("class", "devices", "kwh_yr", "scope2_t", "services_t", "embodied_t", "scope3_t", "total_t",
                                        "cost_usd", "kg_per_device", "embodied_basis")} for r in b["by_class"]]
    CAT_LABEL = _CAT
    fleet = {**fleet, "exceptions": [{**e, "category": CAT_LABEL.get(e.get("category"), e.get("category"))} for e in fleet["exceptions"]]}
    ev_rows = [{**{k: e.get(k) for k in ("id", "severity", "device", "region", "site", "text")}, "category": CAT_LABEL.get(e.get("category"), e.get("category")),
                "opened": _ts(e.get("opened")), "last_seen": _ts(e.get("last_seen")), "resolved": _ts(e.get("resolved")),
                "acknowledged": _ts(e.get("ack_ts")), "ack_by": e.get("ack_by"), "notified": e.get("notified")} for e in events]
    C = lambda *cols: [(c[0], c[1], c[2] if len(c) > 2 else 14) for c in cols]  # noqa: E731
    return [
        ("Summary", C(("k", "Item", 42), ("v", "Value", 60)), [{"k": k, "v": v} for k, v in summary]),
        ("Exceptions", C(("severity", "Severity", 10), ("category", "Category", 16), ("device", "Device", 20), ("type", "Type", 9),
                         ("region", "Region", 18), ("site", "Site", 22), ("hosting", "Hosting", 9), ("hosting_location", "Hosted at", 24), ("grid", "Grid", 7),
                         ("grid_label", "Grid label", 14), ("text", "Finding", 70)), fleet["exceptions"]),
        ("Events", C(("id", "Event #", 8), ("severity", "Severity", 10), ("category", "Category", 16), ("device", "Device", 20),
                     ("region", "Region", 18), ("site", "Site", 22), ("text", "Finding", 60), ("opened", "Opened", 19),
                     ("last_seen", "Last seen", 19), ("resolved", "Resolved", 19), ("acknowledged", "Acknowledged", 19),
                     ("ack_by", "Ack by", 14), ("notified", "Notifications", 40)), ev_rows),
        ("Regions", C(("region", "Region", 20), ("sites", "Sites", 36), ("devices", "Devices", 8), ("fresh", "Reporting", 9),
                      ("external", "External", 8), ("grid", "Office grid", 9), ("grid_name", "Grid name", 22), ("label", "Grid label", 14),
                      ("kg_per_kwh", "kg CO2e/kWh", 11), ("clean_pct", "Clean %", 8), ("coal_pct", "Coal %", 8), ("kwh_yr", "kWh/yr", 10),
                      ("kg_co2e_yr", "kg CO2e/yr", 11), ("cost_usd_yr", "Cost $/yr", 10),
                      ("kg_per_device", "kg/device", 9), ("external_kg_yr", "External kg/yr", 12), ("flags", "Actions", 8), ("save_usd_yr", "Savings $/yr", 11),
                      ("save_kg_yr", "Savings kg/yr", 11), ("shift_kg_yr", "Clean-grid shift kg/yr", 14),
                      ("critical", "Critical", 8), ("high", "High", 8)), region_rows),
        ("Sites", C(("region", "Region", 20), ("site", "Site (office)", 26), ("grid", "Office grid", 9), ("label", "Grid label", 14),
                    ("kg_per_kwh", "kg CO2e/kWh", 11), ("devices", "Devices", 8), ("external", "External owned", 10), ("hosted_at", "Hosted at", 36), ("kwh_yr", "kWh/yr", 10), ("kg_co2e_yr", "kg CO2e/yr", 11),
                    ("cost_usd_yr", "Cost $/yr", 10)), site_rows),
        ("External", C(("device", "Server", 20), ("role", "Role", 28), ("hosting", "Hosting", 8), ("provider", "Provider", 9),
                       ("cloud_region", "Cloud region", 13), ("hosting_location", "Hosted at", 24), ("region", "Owner region", 16), ("site", "Owner site", 20), ("grid", "Grid", 7), ("grid_label", "Grid label", 14),
                       ("kg_per_kwh", "kg CO2e/kWh", 11), ("pue", "PUE", 6), ("vcpu", "vCPU", 6),
                       ("cpu_p95", "CPU P95 %", 9), ("avg_watts", "Avg W", 8), ("power_basis", "Energy basis", 26),
                       ("it_kwh_yr", "IT kWh/yr", 10), ("facility_kwh_yr", "kWh/yr incl. PUE", 12), ("kg_co2e_yr", "kg CO2e/yr", 11),
                       ("monthly_cost_usd", "Bill $/month", 11), ("bill_usd_yr", "Bill $/yr", 10),
                       ("usd_per_kwh", "$ per kWh", 9), ("finding", "Finding", 28), ("recommended", "Recommended option", 34),
                       ("save_usd_yr", "Savings $/yr", 11), ("save_kg_yr", "Savings kg/yr", 11)), ext["rows"]),
        ("Hosting locations", C(("hosting_location", "Hosting location", 28), ("hosting", "Type", 8), ("provider", "Provider", 9), ("grid", "Grid", 7),
                                ("grid_label", "Grid label", 14), ("kg_per_kwh", "kg CO2e/kWh", 11), ("pue", "PUE", 6),
                                ("servers", "Servers", 8), ("owners_txt", "Owned by (site, region)", 44), ("facility_kwh_yr", "kWh/yr", 10),
                                ("kg_co2e_yr", "kg CO2e/yr", 11), ("bill_usd_yr", "Bills $/yr", 10)),
         [{**h, "owners_txt": "; ".join(h["owners"])} for h in ext.get("locations", [])]),
        ("Fleet", C(("id", "System", 20), ("source", "Source", 9), ("type", "Type", 9), ("role", "Role", 28), ("region", "Region", 18),
                    ("site", "Site", 22), ("hosting", "Hosting", 9), ("hosting_location", "Hosted at", 22), ("provider", "Provider", 8), ("grid", "Grid", 7),
                    ("grid_label", "Grid label", 14), ("kg_per_kwh", "kg CO2e/kWh", 11), ("clean_pct", "Clean %", 8), ("coal_pct", "Coal %", 7),
                    ("state", "State", 8), ("cpu_p95", "CPU P95", 8), ("mem_p95", "Mem P95", 8), ("gpu_p95", "GPU P95", 8),
                    ("avg_watts", "Avg W", 8), ("power_basis", "Power basis", 26), ("pue", "PUE", 6), 
                    ("kwh_yr", "kWh/yr", 9), ("kg_co2e_yr", "kg CO2e/yr", 10), ("cost_usd_yr", "Cost $/yr", 9),
                    ("coverage_pct", "Coverage %", 9), ("evidence", "Evidence", 11), ("pattern", "AI pattern", 26), ("flags", "Flags", 40)), fleet_rows),
        ("Actions", C(("priority", "#", 5), ("device", "Device", 20), ("region", "Region", 18), ("site", "Site", 22), ("grid", "Grid", 7),
                      ("hosting", "Hosting", 9), ("hosting_location", "Hosted at", 22), ("type", "Type", 9), ("label", "Finding", 26), ("reason", "Evidence", 40),
                      ("recommended", "Recommended option", 36), ("action", "Playbook action", 50), ("owner", "Owner", 24),
                      ("effort", "Effort", 8), ("scope", "Carbon scope", 30), ("kwh_yr", "kWh/yr", 9), ("usd_yr", "$/yr", 9),
                      ("tco2_yr", "t CO2e/yr", 9), ("one_off", "One-off $", 9), ("payback_months", "Payback mo", 10), ("verify", "Verify by", 44)), act_rows),
        ("Baseline", C(("class", "Class", 14), ("devices", "Devices", 8), ("kwh_yr", "kWh/yr incl. PUE", 14), ("scope2_t", "Scope 2 t", 10),
                       ("services_t", "Scope 3 services t", 14), ("embodied_t", "Scope 3 embodied t", 14), ("scope3_t", "Scope 3 total t", 12),
                       ("total_t", "Total t", 9), ("cost_usd", "Cost $/yr", 10), ("kg_per_device", "kg/device", 9),
                       ("embodied_basis", "Embodied basis", 40)), base_rows),
        ("Grid factors", C(("grid", "eGRID", 7), ("grid_name", "Name", 22), ("states", "Area", 28), ("lb_co2e_per_mwh", "lb CO2e/MWh", 11),
                           ("kg_per_kwh", "kg CO2e/kWh", 11), ("label", "Label", 14), ("clean_pct", "Clean %", 8), ("renewable_pct", "Renewable %", 10),
                           ("fossil_pct", "Fossil %", 8), ("coal_pct", "Coal %", 7), ("gas_pct", "Gas %", 7), ("mix_nuclear", "Nuclear %", 9),
                           ("mix_hydro", "Hydro %", 8), ("mix_wind", "Wind %", 8), ("mix_solar", "Solar %", 8)), grid_rows),
    ]


def _ts(t):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else None


# ----------------------------------------------------------------------------- CSV
def _safe(v):
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return "" if v is None else v


def csv_bytes(table):
    name, cols, rows = table
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow([c[1] for c in cols])
    for r in rows:
        w.writerow([_safe(r.get(c[0])) for c in cols])
    return ("﻿" + buf.getvalue()).encode("utf-8")   # BOM so Excel opens UTF-8 correctly


# ----------------------------------------------------------------------------- XLSX
def _col(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(ref, v, style=0):
    st = f' s="{style}"' if style else ""
    if v is None or v == "":
        return ""
    if isinstance(v, bool):
        return f'<c r="{ref}" t="inlineStr"{st}><is><t>{"Yes" if v else "No"}</t></is></c>'
    if isinstance(v, (int, float)):
        return f'<c r="{ref}"{st}><v>{v}</v></c>'
    text = escape(str(v)).replace("\x00", "")
    return f'<c r="{ref}" t="inlineStr"{st}><is><t xml:space="preserve">{text}</t></is></c>'


def _sheet(cols, rows):
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
           '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>',
           "<cols>" + "".join(f'<col min="{i + 1}" max="{i + 1}" width="{c[2]}" customWidth="1"/>' for i, c in enumerate(cols)) + "</cols>",
           "<sheetData>",
           '<row r="1">' + "".join(_cell(f"{_col(i)}1", c[1], 1) for i, c in enumerate(cols)) + "</row>"]
    for n, r in enumerate(rows, start=2):
        out.append(f'<row r="{n}">' + "".join(_cell(f"{_col(i)}{n}", r.get(c[0]), 2 if isinstance(r.get(c[0]), str) else 0)
                                             for i, c in enumerate(cols)) + "</row>")
    out.append("</sheetData>")
    out.append(f'<autoFilter ref="A1:{_col(len(cols) - 1)}{max(1, len(rows) + 1)}"/>')
    out.append("</worksheet>")
    return "".join(out)


STYLES = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
          '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font></fonts>'
          '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
          '<fill><patternFill patternType="solid"><fgColor rgb="FF163F45"/><bgColor indexed="64"/></patternFill></fill></fills>'
          '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
          '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
          '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
          '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
          '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="top" wrapText="0"/></xf></cellXfs>'
          '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


def xlsx_bytes(all_tables):
    buf = io.BytesIO()
    n = len(all_tables)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                   + "".join(f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(n))
                   + '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
                   '</Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                   '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
                   '</Relationships>')
        z.writestr("docProps/core.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                   'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
                   'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:title>GreenSight IT report</dc:title>'
                   '<dc:creator>GreenSight IT</dc:creator>'
                   f'<dcterms:created xsi:type="dcterms:W3CDTF">{time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}</dcterms:created>'
                   '</cp:coreProperties>')
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + "".join(f'<sheet name="{escape(t[0])}" sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, t in enumerate(all_tables))
                   + "</sheets>"
                   + "<definedNames>" + "".join(
                       f'<definedName name="_xlnm._FilterDatabase" localSheetId="{i}" hidden="1">\'{escape(t[0])}\'!$A$1:${_col(len(t[1]) - 1)}${max(1, len(t[2]) + 1)}</definedName>'
                       for i, t in enumerate(all_tables)) + "</definedNames></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i + 1}.xml"/>' for i in range(n))
                   + f'<Relationship Id="rId{n + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                   "</Relationships>")
        z.writestr("xl/styles.xml", STYLES)
        for i, (_, cols, rows) in enumerate(all_tables):
            z.writestr(f"xl/worksheets/sheet{i + 1}.xml", _sheet(cols, rows))
    return buf.getvalue()
