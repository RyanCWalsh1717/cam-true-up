"""Draft reconciliation workbook: what a person checks before sending each tenant its year-end statement.

Sheets: Summary (one row per tenant, key numbers first), one statement sheet per tenant (pool -> lease adjustments
-> share -> less estimates -> balance, every step with its lease section or how it was worked out), Account map
(proposed vs confirmed), Assumptions (everything worked out or not stated), Dates (statement and audit deadlines).
Every sheet is headed DRAFT; nothing is sent from here.
"""
from __future__ import annotations

import csv
import io
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .reconcile import CategoryResult, PropertyCheck, TenantResult

MONEY = '#,##0.00;(#,##0.00);"-"'
BOLD = Font(bold=True)
HEAD = PatternFill("solid", fgColor="DDE4EE")
DRAFT = "DRAFT - for review; not sent to the tenant"


def load_estimates(data: bytes, name: str) -> dict[str, dict[str, float]]:
    """Estimates billed for the period, per lease: CSV or xlsx with columns lease (lease id or Yardi code),
    opex, taxes. Returns {lease: {'opex': $, 'taxes': $}}."""
    rows: list[dict] = []
    if name.lower().endswith(".csv"):
        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    else:
        from openpyxl import load_workbook  # noqa: PLC0415
        ws = load_workbook(io.BytesIO(data), data_only=True).worksheets[0]
        it = ws.iter_rows(values_only=True)
        hdr = [str(c or "").strip().lower() for c in next(it)]
        rows = [dict(zip(hdr, r)) for r in it]
    out: dict[str, dict[str, float]] = {}
    for r in rows:
        r = {str(k or "").strip().lower(): v for k, v in r.items()}
        key = str(r.get("lease") or r.get("lease_id") or r.get("yardi") or "").strip()
        if not key:
            continue
        d = out.setdefault(key, {})
        for col in ("opex", "taxes"):
            v = r.get(col)
            if v not in (None, ""):
                d[col] = d.get(col, 0.0) + float(str(v).replace(",", "").replace("$", ""))
    return out


def _w(ws, widths):
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w


def _title(ws, text: str, sub: str):
    ws["A1"] = text
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = DRAFT
    ws["A2"].font = Font(bold=True, color="B00020")
    ws["A3"] = sub


def _category_block(ws, r: int, c: CategoryResult) -> int:
    ws.cell(r, 1, c.category).font = Font(bold=True, size=12)
    r += 1
    for i, h in enumerate(("GL account", "Name", "GL amount", "In the pool", "Note"), 1):
        x = ws.cell(r, i, h)
        x.font, x.fill = BOLD, HEAD
    r += 1
    for ln in c.lines:
        ws.cell(r, 1, ln.account)
        ws.cell(r, 2, ln.name)
        ws.cell(r, 3, ln.gl_amount).number_format = MONEY
        ws.cell(r, 4, ln.in_pool).number_format = MONEY
        ws.cell(r, 5, ln.note)
        r += 1
    ws.cell(r, 2, "Pool as booked").font = BOLD
    ws.cell(r, 3, c.pool_before).number_format = MONEY
    r += 1
    for s in c.steps:
        ws.cell(r, 2, s.label)
        ws.cell(r, 4, s.amount).number_format = MONEY
        ws.cell(r, 5, s.how)
        r += 1
    ws.cell(r, 2, "Pool the share applies to").font = BOLD
    if c.billable_pool is not None:
        ws.cell(r, 4, c.billable_pool).number_format = MONEY
    else:
        ws.cell(r, 5, "can't be worked out - see notes")
    r += 1
    if c.share:
        ws.cell(r, 2, c.share.label)
        ws.cell(r, 4, c.share.pct / 100.0).number_format = "0.0000%"
        ws.cell(r, 5, f"{c.share.how}" + (f" ({c.share.section})" if c.share.section else ""))
    else:
        ws.cell(r, 2, "Tenant's share")
        ws.cell(r, 5, "not stated and not worked out")
    r += 1
    ws.cell(r, 2, "Part of the period billed")
    ws.cell(r, 4, c.time_factor).number_format = "0.0000"
    ws.cell(r, 5, c.time_how)
    r += 1
    ws.cell(r, 2, "Tenant's actual").font = BOLD
    if c.tenant_amount is not None:
        ws.cell(r, 4, c.tenant_amount).number_format = MONEY
    r += 1
    ws.cell(r, 2, "Less estimates billed")
    if c.estimate is not None:
        ws.cell(r, 4, -c.estimate).number_format = MONEY
    ws.cell(r, 5, c.estimate_how)
    r += 1
    ws.cell(r, 2, "Balance due / (credit)").font = BOLD
    if c.balance is not None:
        ws.cell(r, 4, c.balance).number_format = MONEY
        ws.cell(r, 4).font = BOLD
    else:
        ws.cell(r, 5, "estimates not on file" if c.tenant_amount is not None else "")
    r += 1
    for n in c.skipped:
        ws.cell(r, 2, "Note")
        ws.cell(r, 5, n)
        r += 1
    return r + 1


def build_workbook(results: list[TenantResult], amap, pool_source: str, year_label: str,
                   check: PropertyCheck | None, dates=None, terms_rows=None, area_notes=None,
                   property_name: str = "") -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    _title(ws, f"{property_name} operating expense and tax reconciliation {year_label}",
           f"Pool: {pool_source}. Built {date.today().isoformat()}.")
    hdr = ("Tenant", "Status", "Opex share", "Opex actual", "Opex estimates", "Opex balance", "Tax share",
           "Tax actual", "Tax estimates", "Tax balance", "Total balance", "Why / open points")
    for i, h in enumerate(hdr, 1):
        x = ws.cell(5, i, h)
        x.font, x.fill = BOLD, HEAD
    r = 6
    for t in results:
        vals = (t.tenant, t.status,
                (t.opex.share.pct / 100.0) if t.opex.share else None, t.opex.tenant_amount, t.opex.estimate,
                t.opex.balance, (t.taxes.share.pct / 100.0) if t.taxes.share else None, t.taxes.tenant_amount,
                t.taxes.estimate, t.taxes.balance, t.balance, t.status_why)
        for i, v in enumerate(vals, 1):
            c = ws.cell(r, i, v)
            if i in (3, 7):
                c.number_format = "0.0000%"
            elif i in (4, 5, 6, 8, 9, 10, 11):
                c.number_format = MONEY
        r += 1
    r += 1
    if check:
        ws.cell(r, 1, "Property check").font = BOLD
        r += 1
        for n in check.notes:
            ws.cell(r, 1, n)
            r += 1
    _w(ws, (34, 20, 11, 14, 14, 14, 11, 14, 14, 14, 14, 90))

    for t in results:
        s = wb.create_sheet((t.tenant[:28] or t.lease_id[:28]).replace("/", "-").replace(":", ""))
        _title(s, f"{t.tenant} - statement of operating expenses and taxes, {year_label}",
               f"Lease record {t.lease_id}; Yardi {t.yardi_lease_id or 'code not in record'}. Status: {t.status}. "
               f"{t.status_why}")
        rr = 5
        for c in (t.opex, t.taxes):
            rr = _category_block(s, rr, c)
        if t.flags:
            s.cell(rr, 1, "Open points").font = BOLD
            rr += 1
            for f in t.flags:
                s.cell(rr, 2, f)
                rr += 1
        _w(s, (12, 44, 16, 16, 110))
        for row in s.iter_rows(min_row=5):
            row[4].alignment = Alignment(wrap_text=True, vertical="top")

    am = wb.create_sheet("Account map")
    _title(am, "GL account map", "Proposed rows are the tool's reading of the account; a person confirms each.")
    for i, h in enumerate(("Account", "Name", "Pool", "Exclusion category", "Cap category (uncontrollable)",
                           "Varies with occupancy", "Confirmed", "How"), 1):
        x = am.cell(5, i, h)
        x.font, x.fill = BOLD, HEAD
    for j, m in enumerate(sorted(amap.values(), key=lambda m: m.account), 6):
        for i, v in enumerate((m.account, m.name, m.pool, m.exclusion, m.cap_category, "yes" if m.variable else "no",
                               "yes" if m.confirmed else "proposed", m.why), 1):
            am.cell(j, i, v)
    _w(am, (10, 34, 16, 26, 22, 12, 11, 90))

    asum = wb.create_sheet("Assumptions")
    _title(asum, "Everything worked out or not stated", "Stated terms are not listed; see each statement.")
    rr = 5
    for t in results:
        items = [f for f in t.flags]
        for c in (t.opex, t.taxes):
            if c.share and c.share.how != "stated":
                items.append(f"{c.category} share: {c.share.how}")
            items += [f"{c.category}: {n}" for n in c.skipped]
            if c.time_how.startswith("worked out") or "assumed" in c.time_how or "confirms" in c.time_how:
                items.append(f"{c.category} period: {c.time_how}")
        for it in dict.fromkeys(items):
            asum.cell(rr, 1, t.tenant)
            asum.cell(rr, 2, it)
            rr += 1
    for n in area_notes or []:
        asum.cell(rr, 1, "Yardi areas")
        asum.cell(rr, 2, n)
        rr += 1
    _w(asum, (34, 150))

    if dates is not None or terms_rows:
        ds = wb.create_sheet("Dates")
        _title(ds, "Statement deadlines, audit windows and base years", "From the obligations calendar.")
        rr = 5
        for i, h in enumerate(("Date", "Tenant", "What", "How known / waiting on"), 1):
            x = ds.cell(rr, i, h)
            x.font, x.fill = BOLD, HEAD
        rr += 1
        for d in dates or []:
            ds.cell(rr, 1, d.date.isoformat() if d.date else "not dated yet")
            ds.cell(rr, 2, d.tenant)
            ds.cell(rr, 3, d.what)
            ds.cell(rr, 4, d.waiting_on and f"waiting on: {d.waiting_on}" or d.how_known)
            rr += 1
        if terms_rows:
            rr += 1
            keys = list(terms_rows[0].keys())
            for i, h in enumerate(keys, 1):
                x = ds.cell(rr, i, h)
                x.font, x.fill = BOLD, HEAD
            rr += 1
            for row in terms_rows:
                for i, k in enumerate(keys, 1):
                    ds.cell(rr, i, row[k])
                rr += 1
        _w(ds, (16, 30, 60, 60))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
