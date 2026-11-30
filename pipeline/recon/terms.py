"""A lease's recovery terms, read from its lease-master record (a JSON body as the record store keeps it).

Each term is a `Term`: the value, the lease section it comes from, and how it is known:
  "stated"                 the record states it
  "worked out: ..."        counted or divided from figures the record (or Yardi) states; the text says how
  "not stated"             the record does not say; the value is None, never a default

The record is already the combined lease: an amendment's term replaces the one it amends (the master keeps the old
value under prior_values / status=superseded), so only active values are read here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

NOT_STATED = "not stated"

# plain-English labels for the master's exclusion and cap-category codes (shown on statements and screens)
EXCLUSION_LABELS = {
    "leasing_commissions": "leasing commissions",
    "marketing_costs": "marketing and advertising",
    "ti_for_other_tenants": "improvements for other tenants",
    "legal_fees_tenant_disputes": "legal fees of disputes with tenants",
    "debt_service": "debt service (interest and principal)",
    "ground_rent": "ground rent",
    "hazmat_remediation_general": "hazardous materials remediation",
    "insured_losses": "costs reimbursed by insurance",
    "charges_to_specific_tenants": "costs charged to particular tenants",
    "capital_improvements_general": "capital improvements",
    "cost_to_correct_defects": "correcting construction defects",
    "late_fees_ll_payments": "landlord's late fees",
    "political_or_charitable": "political or charitable contributions",
    "reserves_for_future": "reserves",
    "enforcement_costs_other_tenants": "enforcing other tenants' leases",
    "mitigation_or_impact_fees": "mitigation or impact fees",
    "casualty_or_condemnation": "casualty or condemnation repairs",
    "taxes": "real estate taxes (billed separately)",
    "depreciation_non_cash": "depreciation and non-cash items",
    "affiliate_above_market": "affiliate charges above market",
    "code_compliance_existing_at_lease_date": "compliance with laws in effect at the lease date",
    "tap_fees": "utility tap fees",
    "executive_compensation": "landlord executive pay",
    "other_tenant_moving_costs": "other tenants' moving costs",
    "sale_or_financing_costs": "sale or financing costs",
    "fines_penalties": "fines and penalties",
    "initial_construction": "initial construction",
    "landlord_entity_costs": "landlord entity costs",
    "vacant_space_costs": "preparing vacant space",
    "warranty_recoverable": "costs recoverable under warranties",
    "management_fee_above_cap": "management fee above the stated rate",
    "other_describe": "other (see the lease's list)",
}
CAP_CATEGORY_LABELS = {
    "utilities": "utilities", "snow_and_ice": "snow and ice removal", "insurance": "insurance", "taxes": "taxes",
    "security": "security", "legal_compliance": "legal compliance", "amenity_subsidies": "amenity subsidies",
    "union_wages": "union wages", "uncontrollable_other": "other uncontrollable costs", "other_describe": "other",
}


@dataclass
class Term:
    value: Any = None
    section: str | None = None
    how: str = NOT_STATED

    @property
    def stated(self) -> bool:
        return self.how == "stated"

    @property
    def known(self) -> bool:
        return self.value is not None

    def show(self, fmt=str) -> str:
        if self.value is None:
            return "not stated"
        s = fmt(self.value)
        if self.section:
            s += f" ({self.section})"
        if self.how not in ("stated", NOT_STATED):
            s += f" [{self.how}]"
        return s


def _active(x: Any) -> bool:
    return not (isinstance(x, dict) and str(x.get("status") or "").lower() == "superseded")


def prov(x: Any) -> Term:
    """A Provision (a dict with value/section/status) as a Term; a bare value counts as stated."""
    if x is None:
        return Term()
    if isinstance(x, dict) and "value" in x:
        if not _active(x) or x.get("value") in (None, "", [], {}):
            return Term()
        return Term(x["value"], x.get("section"), "stated")
    if x in ("", [], {}):
        return Term()
    return Term(x, None, "stated")


def _d(x: Any) -> date | None:
    if isinstance(x, date):
        return x
    if isinstance(x, str):
        try:
            return date.fromisoformat(x[:10])
        except ValueError:
            return None
    return None


def _add_months(d: date, n: int) -> date:
    import calendar as _c
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    m += 1
    return date(y, m, min(d.day, _c.monthrange(y, m)[1]))


def _date_term(x: Any, anchors: dict[str, date]) -> Term:
    """A critical date: a stated ISO date, or a computed {anchor, duration_value, duration_unit, direction}."""
    t = prov(x)
    if t.value is None:
        return t
    v = t.value
    if isinstance(v, str):
        d = _d(v)
        return Term(d, t.section, "stated") if d else Term()
    if isinstance(v, dict):
        anchor = anchors.get(str(v.get("anchor") or ""))
        n, unit, direction = v.get("duration_value"), str(v.get("duration_unit") or ""), v.get("direction")
        if anchor and n is not None and unit in ("days", "months", "years"):
            sign = -1 if direction == "before" else 1
            if unit == "days":
                d = anchor + timedelta(days=sign * int(n))
            else:
                d = _add_months(anchor, sign * int(n) * (12 if unit == "years" else 1))
            return Term(d, t.section, f"worked out: {int(n)} {unit} {direction or 'after'} the "
                                      f"{str(v.get('anchor')).replace('_', ' ')} ({anchor.isoformat()})")
    return Term()


@dataclass
class Share:
    pct: float                    # percent points (12.5 = 12.5%)
    section: str | None
    how: str
    label: str                    # the lease's defined term or "Tenant's share"
    purposes: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)


@dataclass
class LeaseTerms:
    lease_id: str
    property_id: str | None
    tenant: str
    yardi_lease_id: str | None
    lifecycle: str | None
    premises_rsf: Term
    building_rsf_stated: Term
    commencement: Term
    expiration: Term
    rent_commencement: Term
    additional_rent_start: Term          # the stated start trigger/date for opex and tax charges
    opex_present: bool
    taxes_present: bool
    opex_structure: Term
    tenant_pays_method: Term
    excluded: list[str]
    excluded_verbatim: str | None
    included_verbatim: str | None
    management_fee: Term
    gross_up: Term
    cap: Term
    base_years: list[dict]
    ye_statement_deadline: Term
    audit_right: Term
    audit_request_window: Term
    audit_completion_window: Term
    audit_threshold_pct: Term
    audit_lookback: Term
    billing_objection_window: Term
    ll_billing_lookback: Term
    capex_allowed: Term
    capex_categories: list[str]
    capex_amortization: Term
    capex_interest: Term
    tax_structure: Term
    tax_year: Term
    tax_payment_timing: Term
    shares: list[dict]
    raw: dict = field(repr=False, default_factory=dict)

    # ── shares ──
    def share_for(self, purpose: str, start: date, end: date) -> Share | None:
        """The stated share for `purpose` ('operating_expenses' or 'taxes') in force over [start, end]. None when the
        record states none (the caller then works one out from areas and says so)."""
        wanted = {purpose, "all_additional_rent"}
        if purpose == "operating_expenses":
            wanted.add("cam")
        cands = []
        for s in self.shares:
            if not _active(s):
                continue
            ps = list(s.get("purposes") or [])
            if ps and not (set(ps) & wanted):
                continue
            es, ee = _d(s.get("effective_start")), _d(s.get("effective_end"))
            if (es and es > end) or (ee and ee < start):
                continue
            cands.append(s)
        if not cands:
            return None
        # a share naming the purpose beats a general one; among equals the later entry (amendments come after)
        cands.sort(key=lambda s: (purpose in (s.get("purposes") or []), _d(s.get("effective_start")) or date.min))
        pick = cands[-1]
        flags = []
        undated = [s for s in cands if s is not pick and not s.get("effective_start") and not s.get("effective_end")]
        if undated or (len(cands) > 1 and pick.get("period_description")):
            others = "; ".join(f"{s.get('pct')}% ({s.get('period_description') or s.get('section') or 'no period'})"
                               for s in cands if s is not pick)
            flags.append(f"More than one stated share could apply this year (also {others}); the latest listed "
                         f"({pick.get('pct')}%, {pick.get('period_description') or 'no period stated'}) is used - "
                         f"a person confirms.")
        label = pick.get("defined_term") or "Tenant's share"
        if pick.get("pct") is not None:
            return Share(float(pick["pct"]), pick.get("section"), "stated", label, list(pick.get("purposes") or []),
                         flags)
        n, d = pick.get("numerator_rsf"), pick.get("denominator_rsf")
        if n and d:
            return Share(100.0 * float(n) / float(d), pick.get("section"),
                         f"worked out: stated {float(n):,.0f} RSF / {float(d):,.0f} RSF", label,
                         list(pick.get("purposes") or []), flags)
        return None

    def base_year_for(self, category: str) -> Term:
        for b in self.base_years:
            if _active(b) and b.get("category") == category and b.get("base_year"):
                return Term(b, b.get("section"), "stated")
        return Term()


def read_terms(body: dict) -> LeaseTerms:
    pp = body.get("parties_premises") or {}
    cd = body.get("critical_dates") or {}
    opex = body.get("opex") or {}
    taxes = body.get("taxes") or {}
    tenant = prov(((pp.get("tenant") or {}).get("tenant_entity"))).value or body.get("lease_id")

    commencement = _date_term(cd.get("commencement_date"), {})
    anchors = {"commencement_date": commencement.value} if commencement.value else {}
    rent_comm = _date_term(cd.get("rent_commencement_date"), anchors)
    expiration = _date_term(cd.get("expiration_date_canonical") or cd.get("expiration_date"),
                            {**anchors, "rent_commencement_date": rent_comm.value} if rent_comm.value else anchors)

    bld = Term()
    for a in pp.get("stipulated_rentable_areas") or []:
        if _active(a) and a.get("scope") == "building" and a.get("rsf"):
            bld = Term(float(a["rsf"]), a.get("section"), "stated")
    prem = prov(pp.get("premises_total_rsf"))
    if prem.value is not None:
        prem = Term(float(prem.value), prem.section, "stated")

    arc = Term()
    for e in opex.get("additional_rent_commencement") or []:
        t = prov(e)
        if t.value and not (t.value.get("applies_to_suite_ids") or []):
            arc = t
            break

    rd = opex.get("recovery_details") or {}
    return LeaseTerms(
        lease_id=body.get("lease_id") or "", property_id=body.get("property_id"), tenant=str(tenant),
        yardi_lease_id=prov(pp.get("yardi_lease_id")).value, lifecycle=body.get("lifecycle_status"),
        premises_rsf=prem, building_rsf_stated=bld, commencement=commencement, expiration=expiration,
        rent_commencement=rent_comm, additional_rent_start=arc,
        opex_present=bool(opex), taxes_present=bool(taxes),
        opex_structure=prov(opex.get("opex_structure")), tenant_pays_method=prov(opex.get("tenant_pays_method")),
        excluded=[x for x in (opex.get("excluded_costs") or []) if isinstance(x, str)],
        excluded_verbatim=opex.get("excluded_costs_verbatim"),
        included_verbatim=prov(rd.get("included_costs_verbatim")).value,
        management_fee=prov(opex.get("management_fee")), gross_up=prov(opex.get("gross_up")),
        cap=prov(opex.get("controllable_expense_cap")),
        base_years=[b for b in (rd.get("base_years") or []) if isinstance(b, dict)],
        ye_statement_deadline=prov(opex.get("ye_statement_deadline") or cd.get("opex_ye_statement_deadline")),
        audit_right=prov(opex.get("audit_right_granted")),
        audit_request_window=prov(opex.get("audit_request_window") or cd.get("tenant_audit_request_deadline")),
        audit_completion_window=prov(opex.get("audit_completion_window")
                                     or cd.get("tenant_audit_completion_deadline")),
        audit_threshold_pct=prov(opex.get("audit_overbilling_threshold_pct")),
        audit_lookback=prov(opex.get("audit_lookback")),
        billing_objection_window=prov(opex.get("billing_objection_window")),
        ll_billing_lookback=prov(opex.get("ll_billing_lookback_limit")),
        capex_allowed=prov(opex.get("permitted_capex_in_opex_allowed")),
        capex_categories=[x for x in (opex.get("permitted_capex_categories") or []) if isinstance(x, str)],
        capex_amortization=prov(opex.get("permitted_capex_amortization")),
        capex_interest=prov(opex.get("permitted_capex_interest_factor")),
        tax_structure=prov(taxes.get("tax_structure")), tax_year=prov(taxes.get("tax_year")),
        tax_payment_timing=prov(taxes.get("tax_payment_timing")),
        shares=[s for s in (body.get("proportionate_shares") or []) if isinstance(s, dict)],
        raw=body,
    )


def year_of(text: Any) -> int | None:
    """A four-digit year in a base-year text ('Operating Year 2026' -> 2026). None when the text names none."""
    m = re.search(r"\b(19|20)\d{2}\b", str(text or ""))
    return int(m.group(0)) if m else None


def duration_words(rt: Any) -> str:
    """A ResponseTime / Duration dict in plain words."""
    if not isinstance(rt, dict):
        return str(rt) if rt is not None else "not stated"
    if rt.get("description"):
        return str(rt["description"])
    n = rt.get("duration_value", rt.get("value"))
    unit = str(rt.get("duration_unit", rt.get("unit")) or "").replace("_", " ")
    anchor = str(rt.get("anchor") or "").replace("_", " ")
    return f"{n:g} {unit} {rt.get('direction') or ''} {anchor}".strip() if n is not None else "stated in words only"
