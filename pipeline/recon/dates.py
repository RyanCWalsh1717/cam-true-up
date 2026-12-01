"""Tenant audit rights, statement deadlines and base years: the obligations calendar, filtered to recoveries.

Dated items come from grp_records.calendar (the one GRP obligations calendar): the operating-cost statement due each
year, audit request and completion windows, tax payment timing. Windows that run from an event the record cannot
date (the statement being sent, the books being made available) are listed as waiting; when a person enters the date
the statement went out, the audit request deadline is counted from it here with the calendar's own `shift`.

grp_records is the gOS record-store library (private repo). It is imported when installed, or from GRP_RECORDS_SRC /
a sibling clone (../grp-records/src); without it the dated list is empty and the page says so.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from datetime import date

from .terms import LeaseTerms, duration_words

_WORDS = ("operating", "audit", "tax", "statement", "reconcil", "cam ", "additional rent", "base year")


def _calendar():
    try:
        from grp_records import calendar as cal  # noqa: PLC0415
        return cal
    except ImportError:
        pass
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.environ.get("GRP_RECORDS_SRC"),
              os.path.normpath(os.path.join(here, "..", "..", "..", "grp-records", "src"))):
        if p and os.path.isdir(os.path.join(p, "grp_records")):
            if p not in sys.path:
                sys.path.append(p)
            try:
                from grp_records import calendar as cal  # noqa: PLC0415
                return cal
            except ImportError:
                return None
    return None


@dataclass
class DateRow:
    date: date | None
    tenant: str
    what: str
    how_known: str
    waiting_on: str | None = None
    lease_id: str | None = None


def _relevant(what: str) -> bool:
    w = what.lower()
    return any(x in w for x in _WORDS)


def calendar_available() -> bool:
    return _calendar() is not None


def _term_of(what: str) -> str | None:
    """The lease term a calendar item is dated from, by its wording (for the fact gate)."""
    w = what.lower()
    if "audit" in w:
        return "audit_completion_window" if ("complet" in w or "finish" in w) else "audit_request_window"
    if "statement" in w or "reconcil" in w:
        return "ye_statement_deadline"
    if "tax" in w:
        return "tax_payment_timing"
    return None


def dates_for(bodies: list[dict], today: date, statement_sent: dict[str, date] | None = None,
              gate=None) -> list[DateRow]:
    """Recovery-related dates for the leases. statement_sent: lease_id -> date the year-end statement went out.
    With `gate` (fact_gate.AppGate) a date worked out from a lease term that is not confirmed is not shown (grace:
    shown and labelled)."""
    from .terms import read_terms  # noqa: PLC0415
    terms = {b.get("lease_id"): read_terms(b, gate) for b in bodies}

    def gated(row: DateRow) -> DateRow:
        t = terms.get(row.lease_id)
        key = _term_of(row.what)
        lab = (t.blocked.get(key) or next((v for k, v in t.blocked.items() if k in ("commencement", "expiration")),
                                          None)) if t is not None and key else None
        if lab:
            if t.enforced:
                return DateRow(None, row.tenant, row.what, f"not worked out: {lab}", None, row.lease_id)
            row.how_known = f"{row.how_known}; {lab}"
        return row

    cal = _calendar()
    rows: list[DateRow] = []
    if cal is not None:
        recs = [("lease", b.get("lease_id"), b, b.get("property_id")) for b in bodies]
        c = cal.from_bodies(recs, today=today)
        names = {b.get("lease_id"): b for b in bodies}
        for i in c.items:
            if _relevant(i.what):
                rows.append(gated(DateRow(i.date, i.counterparty or "", i.what, i.how_known, None, i.record_id)))
        for i in c.waiting:
            if _relevant(i.what) and i.record_id in names:
                rows.append(gated(DateRow(None, i.counterparty or "", i.what, "waiting", i.waiting_on, i.record_id)))
    # the audit request deadline counted from a statement date a person entered
    for b in bodies:
        t = terms[b.get("lease_id")]
        sent = (statement_sent or {}).get(t.lease_id)
        rt = t.audit_request_window.value
        if sent and isinstance(rt, dict) and rt.get("duration_value") is not None and cal is not None:
            d = cal.shift(sent, rt.get("duration_value"), rt.get("duration_unit"), rt.get("direction") or "after")
            if d:
                rows.append(DateRow(d, t.tenant, f"{t.tenant} may ask to audit operating costs until",
                                    f"worked out: {duration_words(rt)} - statement sent {sent.isoformat()} (entered)",
                                    None, t.lease_id))
    rows.sort(key=lambda r: (r.date is None, r.date or date.max, r.tenant))
    return rows


def terms_table(terms: list[LeaseTerms]) -> list[dict]:
    """One row per lease: the recovery terms that drive audits and billing, in plain words."""
    out = []
    for t in terms:
        cap = t.cap.value if isinstance(t.cap.value, dict) else {}
        bys = ", ".join(f"{b.get('category')}: {b.get('base_year')}" for b in t.base_years if b.get("base_year"))
        if t.enforced:      # the fact gate: say which are not confirmed, never "not stated"
            bys = "; ".join(x for x in [bys] + [v for k, v in t.blocked.items() if k.startswith("base_year:")] if x)
        out.append({
            "Tenant": t.tenant,
            "Structure": t.opex_structure.show(lambda v: str(v).replace("_", " ")),
            "Year-end statement due": t.ye_statement_deadline.show(duration_words),
            "Audit right": t.audit_right.show(lambda v: "yes" if v else "no"),
            "Audit request window": t.audit_request_window.show(duration_words),
            "Audit must finish": t.audit_completion_window.show(duration_words),
            "Overbilling threshold": t.audit_threshold_pct.show(lambda v: f"{v:g}%"),
            "Audit lookback": t.audit_lookback.show(lambda v: f"{v.get('prior_periods')} prior year(s): {v.get('trigger')}"
                                                     if isinstance(v, dict) else str(v)),
            "Objection window": t.billing_objection_window.show(duration_words),
            "Landlord billing time limit": t.ll_billing_lookback.show(duration_words),
            "Base years": bys or "not stated",
            "Cap": (f"{cap.get('cap_pct'):g}% {str(cap.get('compounding') or '').replace('_', ' ')}, base "
                    f"{cap.get('base_year') or 'not stated'} ({t.cap.section})") if cap.get("cap_pct") is not None
                   else t.cap.how if t.cap.how.startswith("Not confirmed") else "not stated",
            "Gross-up": t.gross_up.show(lambda v: (f"to {v.get('occupancy_pct'):g}%" if v.get("occupancy_pct")
                                                   else "to full occupancy" if v.get("full_occupancy") else "stated")
                                        if isinstance(v, dict) else str(v)),
            "Tax year": t.tax_year.show(lambda v: v.get("description") or f"starts month {v.get('start_month')}"
                                        if isinstance(v, dict) else str(v)),
            "In the record": "opex + taxes" if t.opex_present and t.taxes_present else
                             "opex only" if t.opex_present else "taxes only" if t.taxes_present else
                             "no recovery terms read yet",
        })
    return out
