"""Where the reconciliation's records come from.

Lease records: the lease master's records folder (a copy of grp-lease-schema/leases, which the record store keeps in
step through grp_records.sync.FolderSync when GRP_RECORDS_DB is set). Pools: budget-master actuals records
(grp-budget-schema/records/*_actual.json). Areas: Yardi's Tenancy Schedule export and the property master's
total_rsf (accounting-system entry first: Yardi governs areas).

    CAM_LEASES_DIR     folder of lease records (default: <app>/_schemas/grp-lease-schema/leases, then ../lease-schema/leases)
    CAM_BUDGET_DIR     folder of budget records  (default: <app>/_schemas/grp-budget-schema/records, then ../budget-schema/records)
    CAM_PROPERTY_DIR   folder of property records (default: <app>/_schemas/grp-property-schema/properties, then ../property-schema/properties)
"""
from __future__ import annotations

import glob
import json
import os
import re
from dataclasses import dataclass, field

APP = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))


def _first_dir(env: str, *cands: str) -> str | None:
    for p in (os.environ.get(env), *cands):
        if p and os.path.isdir(p):
            return p
    return None


def leases_dir() -> str | None:
    return _first_dir("CAM_LEASES_DIR", os.path.join(APP, "_schemas", "grp-lease-schema", "leases"),
                      os.path.join(APP, "..", "lease-schema", "leases"))


def budget_dir() -> str | None:
    return _first_dir("CAM_BUDGET_DIR", os.path.join(APP, "_schemas", "grp-budget-schema", "records"),
                      os.path.join(APP, "..", "budget-schema", "records"))


def property_dir() -> str | None:
    return _first_dir("CAM_PROPERTY_DIR", os.path.join(APP, "_schemas", "grp-property-schema", "properties"),
                      os.path.join(APP, "..", "property-schema", "properties"))


def refresh_from_store() -> str:
    """Bring the app's record folders in step with the record store (only when GRP_RECORDS_DB is set and grp_records
    is installed). Returns one line saying where the records came from."""
    if not os.environ.get("GRP_RECORDS_DB"):
        return "Records come from the app's own copy of the schema repos."
    try:
        from grp_records.sync import FolderSync  # noqa: PLC0415
    except ImportError:
        return "GRP_RECORDS_DB is set but grp_records is not installed; using the app's copy of the records."
    folders = {"lease-schema": os.path.join(APP, "_schemas", "grp-lease-schema"),
               "budget-schema": os.path.join(APP, "_schemas", "grp-budget-schema"),
               "property-schema": os.path.join(APP, "_schemas", "grp-property-schema")}
    sync = FolderSync(folders, may_rewrite=os.path.isdir(os.path.join(APP, "_schemas")))
    note = sync.refresh().note
    build_fact_gate()
    return note


def build_fact_gate() -> None:
    """The fact gate (recon/fact_gate.py) for the lease records just synced, built with the store's db whether or not
    GRP_RECORDS_SOURCE is 'store'. Never raises; on any error no gate is written."""
    if not os.environ.get("GRP_RECORDS_DB"):
        return
    try:
        from grp_records.sync import db_url  # noqa: PLC0415
        from . import fact_gate  # noqa: PLC0415
        fact_gate.build_and_write(db_url(), lease_bodies())
    except Exception:  # noqa: BLE001
        import logging  # noqa: PLC0415
        logging.getLogger(__name__).exception("fact gate not built")


def _load(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def lease_bodies(property_id: str | None = None, folder: str | None = None) -> list[dict]:
    folder = folder or leases_dir()
    if not folder:
        return []
    out = []
    for p in sorted(glob.glob(os.path.join(folder, "*.json"))):
        try:
            b = _load(p)
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(b, dict) and b.get("lease_id") and (property_id is None or b.get("property_id") == property_id):
            out.append(b)
    return out


def actual_pools(property_id: str, folder: str | None = None) -> dict[int, dict]:
    """year -> budget-master actuals record for the property."""
    folder = folder or budget_dir()
    out = {}
    if not folder:
        return out
    for p in sorted(glob.glob(os.path.join(folder, "*.json"))):
        try:
            b = _load(p)
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(b, dict) and b.get("kind") == "actual" and b.get("property_id") == property_id:
            out[int(b["year"])] = b
    return out


def building_rsf(property_id: str, folder: str | None = None) -> tuple[float | None, str]:
    folder = folder or property_dir()
    if not folder:
        return None, "property master not available"
    p = os.path.join(folder, f"{property_id}.json")
    if not os.path.exists(p):
        return None, f"no property master record for {property_id}"
    rows = [r for r in (_load(p).get("total_rsf") or []) if isinstance(r, dict) and r.get("rsf")]
    for r in rows:
        if r.get("source_type") == "accounting_system":
            return float(r["rsf"]), f"property master, Yardi as of {r.get('as_of')}: {r.get('source')}"
    return None, "the property master has no Yardi (accounting system) building area"


# ── Yardi Tenancy Schedule ───────────────────────────────────────────────────────────────────────────────────────

@dataclass
class YardiLease:
    code: str
    name: str
    units: str
    area: float


@dataclass
class TenancySchedule:
    as_of: str | None
    leases: list[YardiLease] = field(default_factory=list)


def _norm(name: str) -> str:
    n = re.sub(r"\(.*?\)", "", name or "").lower()
    n = re.sub(r"[^a-z0-9 ]", " ", n)
    n = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|the|usa)\b", " ", n)
    return " ".join(n.split())


def parse_tenancy_schedule(path: str) -> TenancySchedule:
    """Yardi 'Tenancy Schedule II' export: one row per lease (Lease column 'Name (t0000011)', Lease Area)."""
    import openpyxl  # noqa: PLC0415
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb.worksheets[0]
    ts = TenancySchedule(None)
    hdr = None
    for row in ws.iter_rows(values_only=True):
        cells = [c for c in row]
        text = " ".join(str(c) for c in cells if c is not None)
        if ts.as_of is None and "As of Date" in text:
            m = re.search(r"As of Date:\s*([0-9/]+)", text)
            ts.as_of = m.group(1) if m else None
        if hdr is None and any(str(c or "").strip() == "Lease" for c in cells):
            hdr = {str(c).strip(): i for i, c in enumerate(cells) if c is not None}
            continue
        if hdr is None:
            continue
        lease = cells[hdr.get("Lease", 2)] if len(cells) > hdr.get("Lease", 2) else None
        m = re.search(r"\((t\d+)\)", str(lease or ""))
        if not m:
            continue
        area = cells[hdr["Lease Area"]] if "Lease Area" in hdr and len(cells) > hdr["Lease Area"] else None
        try:
            area = float(area)
        except (TypeError, ValueError):
            continue
        units = cells[hdr.get("Unit(s)", 1)]
        ts.leases.append(YardiLease(m.group(1), str(lease).split("(")[0].strip(), str(units or "").strip(), area))
    return ts


def areas_for(terms, ts: TenancySchedule) -> tuple[dict[str, float], list[str]]:
    """lease_id -> Yardi area. Matched on the lease record's Yardi lease code; other Yardi leases with the same tenant
    name are added and listed for a person to confirm (ids link by wording + a person)."""
    out, notes = {}, []
    used = set()
    for t in terms:
        rows = [y for y in ts.leases if t.yardi_lease_id and y.code == t.yardi_lease_id]
        used |= {y.code for y in rows}
        if rows:
            out[t.lease_id] = sum(y.area for y in rows)
            for y in rows:
                if _norm(y.name) != _norm(t.tenant):
                    notes.append(f"Yardi names lease {y.code} '{y.name}'; the lease record's tenant is '{t.tenant}' "
                                 f"(matched on the Yardi code).")
    for t in terms:
        if t.lease_id not in out and not t.yardi_lease_id:
            continue
        extra = [y for y in ts.leases if y.code not in used and _norm(y.name) and _norm(y.name) == _norm(t.tenant)]
        for y in extra:
            out[t.lease_id] = out.get(t.lease_id, 0.0) + y.area
            used.add(y.code)
            notes.append(f"Yardi lease {y.code} '{y.name}' (units {y.units}, {y.area:,.0f} RSF) added to {t.tenant} by "
                         f"name - a person confirms it belongs to this lease.")
    for y in ts.leases:
        if y.code not in used:
            notes.append(f"Yardi lease {y.code} '{y.name}' ({y.area:,.0f} RSF) matches no lease record.")
    return out, notes
