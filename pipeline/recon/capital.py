"""Can a capital item be passed through to tenants under each lease, and at what annual amount?

A person describes the item (what, cost, in-service date, useful life, which kind it is). Each lease is read for:
  - whether it lets capital costs into operating expenses at all (permitted_capex_in_opex_allowed, and whether its
    exclusion list names capital improvements);
  - the kinds it permits (cost-saving, compliance with laws passed after the lease date, other in words);
  - how the cost is spread (amortization) and any interest factor.
The answer per lease is "recoverable", "not recoverable" or "a person decides" (the lease's words are shown), with the
annual amortized amount and the tenant's share of it when recoverable. Nothing is assumed: a useful life the person
did not enter is not invented, and an interest rate the lease names but does not quantify is left out and said so.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .reconcile import Inputs, share_for
from .terms import CAPITAL_NEEDS, LeaseTerms, held

KINDS = {
    "cost_saving_amortized": "Cost-saving (reduces operating expenses)",
    "legal_compliance_post_lease": "Required by a law that took effect after the lease date",
    "replacement_or_repair": "Replacement or major repair of a building system",
    "other_describe": "Other",
}


@dataclass
class CapitalItem:
    description: str
    cost: float
    kind: str                         # a KINDS key
    in_service: date | None = None
    useful_life_years: float | None = None
    interest_rate_pct: float | None = None    # only when the person enters one; leases often name a rate in words
    law_effective: date | None = None         # for compliance items: when the law took effect
    expected_annual_savings: float | None = None


@dataclass
class CapitalAnswer:
    lease_id: str
    tenant: str
    answer: str                       # 'recoverable' | 'not recoverable' | 'a person decides'
    why: list[str] = field(default_factory=list)
    annual_amount: float | None = None
    annual_how: str | None = None
    share_pct: float | None = None
    share_how: str | None = None
    tenant_annual: float | None = None
    lease_words: str | None = None


def _lease_date(t: LeaseTerms) -> date | None:
    cd = t.raw.get("critical_dates") or {}
    for k in ("lease_date", "execution_date", "lease_execution_date", "effective_date"):
        v = cd.get(k)
        v = v.get("value") if isinstance(v, dict) else v
        if isinstance(v, str):
            try:
                return date.fromisoformat(v[:10])
            except ValueError:
                pass
    for d in t.raw.get("documents") or []:
        if isinstance(d, dict) and str(d.get("document_type") or "").lower() in ("lease", "original_lease"):
            v = d.get("document_date") or d.get("date")
            if isinstance(v, str):
                try:
                    return date.fromisoformat(v[:10])
                except ValueError:
                    pass
    return None


def _annual(item: CapitalItem) -> tuple[float | None, str | None]:
    if not item.useful_life_years:
        return None, None
    n = float(item.useful_life_years)
    if item.interest_rate_pct:
        r = item.interest_rate_pct / 100.0
        pay = item.cost * r / (1 - (1 + r) ** -n)
        return pay, (f"worked out: level annual payment of ${item.cost:,.2f} over {n:g} years at "
                     f"{item.interest_rate_pct:g}% (rate entered)")
    return item.cost / n, f"worked out: ${item.cost:,.2f} / {n:g} years straight-line"


def check(item: CapitalItem, t: LeaseTerms, inp: Inputs, year: int) -> CapitalAnswer:
    a = CapitalAnswer(t.lease_id, t.tenant, "a person decides")
    if not t.opex_present:
        a.why.append("The lease record holds no operating-expense terms - read the lease's operating-expense "
                     "article into the record first.")
        return a
    waits = held(t, CAPITAL_NEEDS)
    if waits:       # the fact gate: the lease's capital terms are not confirmed
        if t.enforced:
            a.why.append(f"Not answered: {waits[0]}"
                         + (f" (and {len(waits) - 1} more term(s) not confirmed)" if len(waits) > 1 else "") + ".")
            return a
        a.why += [f"Answered during the grace period, but: {w}" for w in waits]
    allowed = t.capex_allowed
    general_excluded = "capital_improvements_general" in t.excluded
    a.lease_words = "; ".join(x for x in (
        f"capital in operating expenses: {'allowed' if allowed.value else 'not allowed'} ({allowed.section})"
        if allowed.known else None,
        ("permitted kinds: " + ", ".join(KINDS.get(c, c) for c in t.capex_categories)) if t.capex_categories else None,
        f"amortization: {t.capex_amortization.value} ({t.capex_amortization.section})" if t.capex_amortization.known else None,
        f"interest: {t.capex_interest.value} ({t.capex_interest.section})" if t.capex_interest.known else None,
        "the exclusion list names capital improvements" if general_excluded else None,
    ) if x)
    if allowed.known and allowed.value is False:
        a.answer = "not recoverable"
        a.why.append(f"The lease does not allow capital costs in operating expenses ({allowed.section}).")
        return a
    if not allowed.known and not t.capex_categories:
        if general_excluded:
            a.answer = "not recoverable"
            a.why.append("The lease excludes capital improvements and the record states no permitted exceptions.")
        else:
            a.why.append("The lease record says nothing about capital costs - a person reads the lease.")
        return a

    kind = item.kind
    if kind in t.capex_categories:
        if kind == "legal_compliance_post_lease":
            ld = _lease_date(t)
            if item.law_effective is None:
                a.why.append("Compliance items qualify only for laws that took effect after the lease date - enter "
                             "the law's effective date." + (f" Lease date: {ld.isoformat()}." if ld else ""))
                return a
            if ld is None:
                a.why.append(f"The law took effect {item.law_effective.isoformat()}; the lease date is not in the "
                             f"record - a person compares.")
                return a
            if item.law_effective <= ld:
                a.answer = "not recoverable"
                a.why.append(f"The law took effect {item.law_effective.isoformat()}, not after the lease date "
                             f"{ld.isoformat()}.")
                return a
            a.why.append(f"The law took effect {item.law_effective.isoformat()}, after the lease date {ld.isoformat()}.")
        a.answer = "recoverable"
        a.why.append(f"The lease permits {KINDS.get(kind, kind).lower()} capital items "
                     f"({t.capex_amortization.section or allowed.section}).")
    elif "other_describe" in t.capex_categories:
        a.why.append("The lease permits other capital items described only in words - a person compares the item "
                     "with the lease text.")
        return a
    else:
        a.answer = "not recoverable"
        a.why.append(f"'{KINDS.get(kind, kind)}' is not a kind of capital item the lease permits"
                     + (f" (it permits: {', '.join(KINDS.get(c, c) for c in t.capex_categories)})."
                        if t.capex_categories else "."))
        return a

    a.annual_amount, a.annual_how = _annual(item)
    if a.annual_amount is None:
        a.why.append("Enter the useful life to work out the annual amount.")
    elif t.capex_interest.known and not item.interest_rate_pct:
        a.why.append(f"The lease adds interest ({t.capex_interest.value}); no rate entered, so the annual amount is "
                     f"principal only.")
    if kind == "cost_saving_amortized" and item.expected_annual_savings is not None and a.annual_amount:
        if item.expected_annual_savings < a.annual_amount:
            a.why.append(f"Many leases limit a cost-saving item to the savings it produces: expected savings "
                         f"${item.expected_annual_savings:,.2f}/yr are below the amortized ${a.annual_amount:,.2f}/yr "
                         f"- check the lease's amortization wording: {t.capex_amortization.value or 'not stated'}.")
    s, _flags = share_for(t, "operating_expenses", date(year, 1, 1), date(year, 12, 31), inp)
    if s:
        a.share_pct, a.share_how = s.pct, s.how
        if a.annual_amount is not None:
            a.tenant_annual = round(a.annual_amount * s.pct / 100.0, 2)
    if t.expiration.value and item.in_service and a.annual_amount and item.useful_life_years:
        end = item.in_service.year + item.useful_life_years
        if end > t.expiration.value.year:
            a.why.append(f"Amortization runs past the lease's expiration ({t.expiration.value.isoformat()}); the "
                         f"tenant bears only the years within its term.")
    return a
