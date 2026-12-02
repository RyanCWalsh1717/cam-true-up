"""Per-tenant operating expense and real estate tax reconciliation: each lease's own terms applied to the pool.

Steps for operating expenses (each one recorded as a line on the tenant's statement, with the lease section):
  1. the pool: accounts the account map puts in 'opex'
  2. the lease's exclusions: an account whose exclusion category the lease lists is taken out; an account that looks
     like an excluded category the lease does NOT list stays in and is flagged for a person
  3. management fee: a stated rate or cap applied to its stated base; the excess over it comes out
  4. gross-up: variable costs grossed up to the stated occupancy when the building's occupancy (entered) is lower
  5. controllable-expense cap: controllable costs over the capped amount (base-year controllables grown at the stated
     rate and compounding) come out
  6. base year: the tenant pays only the increase over the base-year pool (worked out the same way)
  7. tenant's share x the part of the period the tenant was billed
then less estimates billed = balance due (credit when negative). Taxes follow the same path with their own share.

Nothing is defaulted: a term the record does not state is shown as "not stated" and its step is skipped with a note,
except the share, which may be worked out from Yardi areas (Yardi governs areas) and says so.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .account_map import AccountMapping
from .pool import Pool, PoolLine
from .terms import (AREA_NEEDS, CAP_CATEGORY_LABELS, EXCLUSION_LABELS, OPEX_NEEDS, TAX_NEEDS, LeaseTerms, Share, Term,
                    held, year_of)


@dataclass
class Step:
    label: str
    amount: float               # the change this step makes to the pool (negative = taken out)
    how: str                    # the lease section / how it was worked out
    accounts: list[str] = field(default_factory=list)


@dataclass
class LineResult:
    account: str
    name: str
    gl_amount: float
    in_pool: float              # after exclusions and gross-up (before cap / base year / share)
    note: str


@dataclass
class CategoryResult:
    category: str               # 'Operating expenses' | 'Real estate taxes'
    lines: list[LineResult] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    pool_before: float = 0.0
    pool_after: float = 0.0     # after exclusions, fee, gross-up and cap
    base_pool: float | None = None
    billable_pool: float = 0.0  # what the share applies to (pool, or increase over base)
    share: Share | None = None
    time_factor: float = 0.0
    time_how: str = ""
    tenant_amount: float | None = None
    estimate: float | None = None
    estimate_how: str = "not on file"
    balance: float | None = None   # tenant_amount - estimate (positive = tenant owes)
    skipped: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)   # fact gate: lease terms not confirmed that this amount rests on


@dataclass
class TenantResult:
    lease_id: str
    tenant: str
    yardi_lease_id: str | None
    status: str                 # 'draft' | 'indicative' | 'not billed in period'
    status_why: str
    period: tuple[date, date]
    opex: CategoryResult
    taxes: CategoryResult
    flags: list[str] = field(default_factory=list)
    terms: LeaseTerms | None = field(default=None, repr=False)

    @property
    def balance(self) -> float | None:
        vals = [c.balance for c in (self.opex, self.taxes) if c.balance is not None]
        return sum(vals) if vals else None


@dataclass
class Inputs:
    """What the reconciliation needs beyond the lease and the pool. Every field is optional; a missing one skips its
    step with a note."""
    occupancy_pct: dict[int, float] = field(default_factory=dict)    # year -> building average occupancy %, entered
    occupancy_how: str = "entered"
    other_pools: dict[int, Pool] = field(default_factory=dict)        # base-year / prior-year pools
    estimates: dict[str, dict[str, float]] = field(default_factory=dict)  # lease_id -> {'opex': $, 'taxes': $}
    estimates_how: str = "estimates billed file"
    yardi_area: dict[str, float] = field(default_factory=dict)        # lease_id -> Yardi lease area (RSF)
    yardi_building_rsf: float | None = None
    yardi_building_rsf_how: str = "Yardi"


def _f(x: float) -> str:
    return f"${x:,.2f}" if x >= 0 else f"(${-x:,.2f})"


# ── the period a tenant is billed ────────────────────────────────────────────────────────────────────────────────

def billed_fraction(t: LeaseTerms, start: date, end: date) -> tuple[float, str]:
    """Share of [start, end] the tenant owes recoveries for, by days. From the lease's additional-rent start (when
    stated as a date), else its commencement, to its expiration."""
    days = (end - start).days + 1
    s, s_how = None, None
    arc = t.additional_rent_start.value if isinstance(t.additional_rent_start.value, dict) else None
    if arc and arc.get("start_date"):
        s, s_how = date.fromisoformat(str(arc["start_date"])[:10]), f"additional rent starts {arc['start_date']} (stated)"
    elif t.commencement.value:
        s = t.commencement.value
        s_how = f"commencement {s.isoformat()}"
        if arc and arc.get("trigger"):
            s_how += (f" (the lease starts additional rent on '{str(arc['trigger']).replace('_', ' ')}' - no date "
                      f"recorded, commencement used; a person confirms)")
    e = t.expiration.value
    lo, hi = max(start, s) if s else start, min(end, e) if e else end
    how = []
    if s and s > start:
        how.append(f"from {s_how}")
    if e and e < end:
        how.append(f"to expiration {e.isoformat()}")
    if not s:
        how.append("commencement not stated - whole period assumed; a person confirms")
    if hi < lo:
        return 0.0, "not a tenant in the period (" + "; ".join(how or ["outside the term"]) + ")"
    n = (hi - lo).days + 1
    if n == days:
        return 1.0, "whole period" + (f" ({'; '.join(how)})" if how else "")
    return n / days, f"worked out: {n} of {days} days ({'; '.join(how)})"


# ── shares ───────────────────────────────────────────────────────────────────────────────────────────────────────

def share_for(t: LeaseTerms, purpose: str, start: date, end: date, inp: Inputs) -> tuple[Share | None, list[str]]:
    flags = []
    s = t.share_for(purpose, start, end)
    if s and s.blocked:
        if t.enforced:      # a share the lease states but not confirmed: never 0%, never one worked out instead
            return None, [f"{s.blocked}. The share is not worked out from areas instead."]
        return s, s.flags + [s.blocked]
    if s:
        return s, s.flags
    # nothing stated: work one out from areas. Yardi governs areas; the lease's stipulated areas are compared.
    area, bld = inp.yardi_area.get(t.lease_id), inp.yardi_building_rsf
    if area and bld:
        pct = 100.0 * area / bld
        how = (f"worked out: Yardi lease area {area:,.0f} RSF / Yardi building {bld:,.0f} RSF "
               f"({inp.yardi_building_rsf_how})")
        lease_prem, lease_bld = t.premises_rsf.value, t.building_rsf_stated.value
        if lease_bld and abs(lease_bld - bld) > 0.5:
            alt = 100.0 * (lease_prem or area) / lease_bld
            flags.append(f"The lease stipulates the building at {lease_bld:,.0f} RSF ({t.building_rsf_stated.section})"
                         f" - that would make the share {alt:.4f}% instead of {pct:.4f}%. Yardi governs areas; a "
                         f"person confirms which the lease requires.")
        if lease_prem and abs(lease_prem - area) > 0.5:
            flags.append(f"Lease premises {lease_prem:,.0f} RSF vs Yardi {area:,.0f} RSF.")
        flags.append("No proportionate share is stated in the lease record; the share is worked out from areas.")
        return Share(pct, None, how, "Tenant's share (worked out)", [purpose]), flags
    if t.premises_rsf.value and t.building_rsf_stated.value:
        pct = 100.0 * t.premises_rsf.value / t.building_rsf_stated.value
        flags.append("No proportionate share is stated and no Yardi area was given; the share is worked out from "
                     "the lease's own areas.")
        return Share(pct, t.building_rsf_stated.section,
                     f"worked out: lease premises {t.premises_rsf.value:,.0f} RSF / stipulated building "
                     f"{t.building_rsf_stated.value:,.0f} RSF", "Tenant's share (worked out)", [purpose]), flags
    flags.append(f"No share for {purpose.replace('_', ' ')} is stated and no areas are on file: no amount can be "
                 f"worked out.")
    return None, flags


# ── operating expenses ───────────────────────────────────────────────────────────────────────────────────────────

def _months(start: date, end: date) -> tuple[int, int]:
    return start.month, end.month


def _opex_pool(t: LeaseTerms, pool: Pool, amap: dict[str, AccountMapping], start: date, end: date,
               occupancy: float | None, occ_how: str, res: CategoryResult | None) -> tuple[float, dict[str, float]]:
    """Steps 1-4 for one pool; returns (pool after, {account: amount in pool}). Records lines/steps on `res`."""
    m0, m1 = _months(start, end)
    amounts: dict[str, float] = {}
    excluded_steps: dict[str, list[str]] = {}
    for ln in pool.lines:
        m = amap.get(ln.account)
        if m is None:
            continue
        gl = ln.for_months(m0, m1)
        if m.pool != "opex":
            if res is not None and m.pool in ("separately_billed",) and abs(gl) > 0.005:
                res.lines.append(LineResult(ln.account, ln.name, gl, 0.0, "billed to tenants directly - not in the "
                                                                          "operating expense pool"))
            continue
        if m.exclusion and m.exclusion in t.excluded:
            excluded_steps.setdefault(m.exclusion, []).append(ln.account)
            if res is not None:
                res.lines.append(LineResult(ln.account, ln.name, gl, 0.0,
                                            f"excluded: the lease excludes {EXCLUSION_LABELS.get(m.exclusion, m.exclusion)}"))
            continue
        amounts[ln.account] = gl
        note = "included"
        if m.exclusion and t.opex_present:
            note = (f"included - looks like {EXCLUSION_LABELS.get(m.exclusion, m.exclusion)}, which the lease's "
                    f"exclusion list does not name; check the lease's full list")
        if res is not None:
            res.lines.append(LineResult(ln.account, ln.name, gl, gl, note))
    before = sum(amounts.values())
    if res is not None:
        res.pool_before = sum(ln.for_months(m0, m1) for ln in pool.lines
                              if amap.get(ln.account) and amap[ln.account].pool == "opex")
        for cat, accts in excluded_steps.items():
            amt = sum(pool.line(a).for_months(m0, m1) for a in accts)
            res.steps.append(Step(f"Excluded: {EXCLUSION_LABELS.get(cat, cat)}", -amt,
                                  f"the lease's exclusion list ({t.opex_structure.section or 'opex article'})", accts))

    # 3. management fee
    fee_accts = [a for a in amounts if "management fee" in amap[a].name.lower()]
    mf = t.management_fee.value if isinstance(t.management_fee.value, dict) else None
    if fee_accts and mf:
        charged = mf.get("charged_as")
        fee_gl = sum(amounts[a] for a in fee_accts)
        if charged == "excluded":
            for a in fee_accts:
                amounts.pop(a)
            if res is not None:
                res.steps.append(Step("Management fee excluded", -fee_gl, f"the lease excludes it ({t.management_fee.section})",
                                      fee_accts))
        elif mf.get("fee_pct") is not None and (mf.get("form") in ("stated_rate", "cap", None)):
            pct, bases = float(mf["fee_pct"]), mf.get("bases") or []
            base_amt, base_how = None, None
            if "operating_expenses" in bases:
                base_amt = sum(v for a, v in amounts.items() if a not in fee_accts)
                base_how = "operating expenses in the pool, excluding the fee"
            elif "gross_revenues" in bases and pool.revenue_total is not None:
                frac = (m1 - m0 + 1) / 12.0
                base_amt = pool.revenue_total * frac
                base_how = f"gross revenues {_f(base_amt)} (the GL's total revenue)"
                if pool.revenue_detail:
                    base_how += ("; includes " + ", ".join(f"{k} {_f(v)}" for k, v in pool.revenue_detail.items())
                                 + " - check whether the lease counts these")
            if base_amt is None:
                if res is not None:
                    res.skipped.append(f"Management fee: {pct:g}% of {', '.join(bases) or 'an unstated base'} "
                                       f"({t.management_fee.section}) - base not available here; fee left as booked "
                                       f"({_f(fee_gl)}). A person checks it.")
            else:
                allowed = pct / 100.0 * base_amt
                if charged == "separate_charge":
                    for a in fee_accts:
                        amounts.pop(a)
                    if res is not None:
                        res.steps.append(Step("Management fee billed separately, not in opex", -fee_gl,
                                              f"{t.management_fee.section}", fee_accts))
                        res.skipped.append(f"The lease bills the management fee as its own charge: {pct:g}% of "
                                           f"{base_how} = {_f(allowed)} for the building; not on this statement.")
                elif fee_gl > allowed + 0.005:
                    excess = fee_gl - allowed
                    # take the excess off the fee accounts pro rata
                    for a in fee_accts:
                        amounts[a] -= excess * (amounts[a] / fee_gl if fee_gl else 0)
                    if res is not None:
                        res.steps.append(Step("Management fee above the lease's rate", -excess,
                                              f"worked out: {pct:g}% x {base_how} = {_f(allowed)} allowed vs "
                                              f"{_f(fee_gl)} booked ({t.management_fee.section})", fee_accts))
                elif res is not None:
                    res.skipped.append(f"Management fee {_f(fee_gl)} is within the lease's {pct:g}% = {_f(allowed)} "
                                       f"({t.management_fee.section}). Base: {base_how}.")
    elif fee_accts and res is not None and t.opex_present:
        res.skipped.append("Management fee: the lease record states no fee rate - booked fee kept; a person checks.")

    # 4. gross-up
    gu = t.gross_up.value if isinstance(t.gross_up.value, dict) else None
    if gu:
        target = gu.get("occupancy_pct") or (100.0 if gu.get("full_occupancy") else None)
        if target is None:
            if res is not None:
                res.skipped.append(f"Gross-up stated ({t.gross_up.section}) without an occupancy level - not applied.")
        elif occupancy is None:
            if res is not None:
                res.skipped.append(f"Gross-up to {target:g}% stated ({t.gross_up.section}) but the building's "
                                   f"occupancy for the period was not entered - not applied.")
        elif occupancy < target:
            add, accts = 0.0, []
            for a in list(amounts):
                if amap[a].variable:
                    extra = amounts[a] * (target / occupancy - 1.0)
                    amounts[a] += extra
                    add += extra
                    accts.append(a)
            if res is not None:
                note = "" if gu.get("variable_costs_only") else " (the lease does not limit it to variable costs; " \
                                                               "variable accounts used - a person confirms)"
                res.steps.append(Step(f"Gross-up to {target:g}% occupancy", add,
                                      f"worked out: variable costs x {target:g}% / {occupancy:.2f}% occupancy "
                                      f"({occ_how}){note} ({t.gross_up.section})", accts))
                for lr in res.lines:
                    if lr.account in accts:
                        lr.in_pool = amounts[lr.account]
                        lr.note += f"; grossed up to {target:g}%"
        elif res is not None:
            res.skipped.append(f"Gross-up: occupancy {occupancy:.2f}% is at or above {target:g}% - nothing to add.")
    return sum(amounts.values()), amounts


def _controllable(t: LeaseTerms, amap: dict[str, AccountMapping], amounts: dict[str, float]) -> float:
    cap = t.cap.value or {}
    excl = set(cap.get("excluded_categories") or [])
    return sum(v for a, v in amounts.items() if not (amap[a].cap_category and amap[a].cap_category in excl))


def _cap_base_year(t: LeaseTerms) -> tuple[int | None, str]:
    cap = t.cap.value or {}
    if cap.get("base_year_number"):
        return int(cap["base_year_number"]), "stated"
    y = year_of(cap.get("base_year"))
    if y:
        return y, f"worked out from '{cap.get('base_year')}'"
    if "first" in str(cap.get("base_year") or "").lower() and "full" in str(cap.get("base_year") or "").lower() \
            and t.commencement.value:
        c = t.commencement.value
        y = c.year if (c.month, c.day) == (1, 1) else c.year + 1
        return y, f"worked out: first full calendar year after commencement {c.isoformat()} (calendar operating year assumed)"
    return None, "not stated"


def _pool_for_year(inp: Inputs, pool: Pool, year: int) -> Pool | None:
    return pool if pool.year == year else inp.other_pools.get(year)


def reconcile_opex(t: LeaseTerms, pool: Pool, amap: dict[str, AccountMapping], start: date, end: date,
                   inp: Inputs) -> CategoryResult:
    res = CategoryResult("Operating expenses")
    occ = inp.occupancy_pct.get(pool.year)
    after, amounts = _opex_pool(t, pool, amap, start, end, occ, inp.occupancy_how, res)
    frac_year = ((end - start).days + 1) / ((date(pool.year, 12, 31) - date(pool.year, 1, 1)).days + 1)

    # 5. controllable cap
    cap = t.cap.value if isinstance(t.cap.value, dict) else None
    if cap and cap.get("cap_pct") is not None:
        p = float(cap["cap_pct"]) / 100.0
        by, by_how = _cap_base_year(t)
        first = year_of(cap.get("first_capped_year")) or (by + 1 if by else None)
        comp = cap.get("compounding")
        if by is None:
            res.skipped.append(f"Controllable cap {cap['cap_pct']:g}% ({t.cap.section}): base year not stated - not applied.")
        elif pool.year < (first or by + 1):
            res.skipped.append(f"Controllable cap {cap['cap_pct']:g}%: first capped year is {first} - not applied in "
                               f"{pool.year}.")
        else:
            ref_year = pool.year - 1 if comp == "non_cumulative" else by
            ref_pool = _pool_for_year(inp, pool, ref_year)
            if ref_pool is None:
                res.skipped.append(f"Controllable cap {cap['cap_pct']:g}% ({t.cap.section}): the {ref_year} pool is "
                                   f"not on file - not applied. Load that year's actuals.")
            elif comp not in ("cumulative_compounding", "cumulative_non_compounding", "non_cumulative"):
                res.skipped.append(f"Controllable cap {cap['cap_pct']:g}%: compounding "
                                   f"'{comp or 'not stated'}' - not applied; a person works it from the lease text.")
            else:
                _, ref_amts = _opex_pool(t, ref_pool, amap, date(ref_year, 1, 1), date(ref_year, 12, 31),
                                         inp.occupancy_pct.get(ref_year), inp.occupancy_how, None)
                ref_ctrl = _controllable(t, amap, ref_amts)
                n = pool.year - by
                if comp == "cumulative_compounding":
                    limit, how = ref_ctrl * (1 + p) ** n, f"{ref_year} controllables {_f(ref_ctrl)} x (1 + {p:.2%})^{n}"
                elif comp == "cumulative_non_compounding":
                    limit, how = ref_ctrl * (1 + p * n), f"{ref_year} controllables {_f(ref_ctrl)} x (1 + {p:.2%} x {n})"
                else:
                    limit, how = ref_ctrl * (1 + p), f"{ref_year} controllables {_f(ref_ctrl)} x (1 + {p:.2%})"
                limit *= frac_year
                if frac_year < 0.999:
                    how += f" x {frac_year:.4f} of the year"
                ctrl = _controllable(t, amap, amounts)
                excl = ", ".join(CAP_CATEGORY_LABELS.get(c, c) for c in cap.get("excluded_categories") or [])
                if ctrl > limit + 0.005:
                    res.steps.append(Step(f"Controllable-expense cap ({cap['cap_pct']:g}%)", -(ctrl - limit),
                                          f"worked out: controllables {_f(ctrl)} over the cap {_f(limit)} = {how}; "
                                          f"base year {by} ({by_how}); not capped: {excl or 'none listed'} "
                                          f"({t.cap.section})"))
                    after -= ctrl - limit
                else:
                    res.skipped.append(f"Controllable cap: controllables {_f(ctrl)} within the cap {_f(limit)} ({how}).")
                if cap.get("measured_on_tenant_share"):
                    res.skipped.append("The lease measures the cap on the tenant's share; with one share all year the "
                                       "result is the same as on the building pool.")
    elif t.cap.known:
        res.skipped.append(f"Controllable cap stated ({t.cap.section}) without a rate - not applied.")
    res.pool_after = after

    # 6. base year
    by_t = t.base_year_for("opex")
    base_year = year_of(by_t.value.get("base_year")) if by_t.value else None
    if t.opex_structure.value == "base_year" and not base_year:
        res.skipped.append("The lease is a base-year lease but the record states no base year - the whole pool is "
                           "shown; a person enters the base year in the lease record.")
    res.billable_pool = after
    if base_year:
        bp = _pool_for_year(inp, pool, base_year)
        if bp is None:
            res.skipped.append(f"Base year {base_year} ({by_t.section}): that year's pool is not on file - the "
                               f"increase can't be worked out. Load the {base_year} actuals.")
            res.billable_pool = None
        else:
            base_occ = inp.occupancy_pct.get(base_year)
            base_after, _ = _opex_pool(t, bp, amap, date(base_year, 1, 1), date(base_year, 12, 31), base_occ,
                                       inp.occupancy_how, None)
            base_after *= frac_year
            res.base_pool = base_after
            res.billable_pool = max(0.0, after - base_after)
            res.steps.append(Step(f"Less base year {base_year}", -min(after, base_after),
                                  f"base-year pool worked out the same way{' x part of year' if frac_year < .999 else ''}"
                                  f" ({by_t.section})"))
    return res


# ── taxes ────────────────────────────────────────────────────────────────────────────────────────────────────────

def reconcile_taxes(t: LeaseTerms, pool: Pool, amap: dict[str, AccountMapping], start: date, end: date,
                    inp: Inputs) -> CategoryResult:
    res = CategoryResult("Real estate taxes")
    m0, m1 = _months(start, end)
    for ln in pool.lines:
        m = amap.get(ln.account)
        if m and m.pool == "taxes":
            amt = ln.for_months(m0, m1)
            res.lines.append(LineResult(ln.account, ln.name, amt, amt, "included"))
    res.pool_before = res.pool_after = res.billable_pool = sum(lr.in_pool for lr in res.lines)
    ty = t.tax_year.value if isinstance(t.tax_year.value, dict) else None
    if ty and ty.get("start_month") not in (None, 1):
        res.skipped.append(f"The lease's tax year starts in month {ty.get('start_month')} ({t.tax_year.section}); "
                           f"the GL is by calendar year - a person re-cuts the tax bills by the lease's tax year.")
    elif not ty:
        res.skipped.append("Tax year not stated in the lease record; taxes are reconciled on the GL's calendar year.")
    by_t = t.base_year_for("taxes")
    base_year = year_of(by_t.value.get("base_year")) if by_t.value else None
    if base_year:
        bp = _pool_for_year(inp, pool, base_year)
        if bp is None:
            res.skipped.append(f"Tax base year {base_year}: that year's taxes are not on file - increase not worked out.")
            res.billable_pool = None
        else:
            base = sum(ln.amount for ln in bp.lines if amap.get(ln.account) and amap[ln.account].pool == "taxes")
            frac = ((end - start).days + 1) / ((date(pool.year, 12, 31) - date(pool.year, 1, 1)).days + 1)
            res.base_pool = base * frac
            res.billable_pool = max(0.0, res.pool_after - res.base_pool)
            res.steps.append(Step(f"Less tax base year {base_year}", -min(res.pool_after, res.base_pool),
                                  f"{by_t.section}"))
    return res


# ── one tenant ───────────────────────────────────────────────────────────────────────────────────────────────────

def _finish(res: CategoryResult, share: Share | None, frac: float, frac_how: str, est: float | None, est_how: str):
    res.share, res.time_factor, res.time_how = share, frac, frac_how
    if share is not None and res.billable_pool is not None:
        res.tenant_amount = round(res.billable_pool * share.pct / 100.0 * frac, 2)
    res.estimate = est
    res.estimate_how = est_how if est is not None else "not on file"
    if res.tenant_amount is not None and est is not None:
        res.balance = round(res.tenant_amount - est, 2)


def _hold(res: CategoryResult, waits: list[str], enforce: bool) -> None:
    """Fact gate: under enforce the amount is not worked out and says which term it waits on (a blocked cap never
    means 'no cap', a blocked share never bills 0%); under grace the amount stands and is labelled."""
    res.waiting = waits
    more = f" (and {len(waits) - 1} more term{'s' if len(waits) > 2 else ''} not confirmed)" if len(waits) > 1 else ""
    if enforce:
        res.tenant_amount = res.balance = res.billable_pool = None
        res.skipped.insert(0, f"{res.category} not worked out: {waits[0]}{more}")
    else:
        res.skipped.insert(0, f"Worked out during the grace period, but: {waits[0]}{more}")


def reconcile_tenant(t: LeaseTerms, pool: Pool, amap: dict[str, AccountMapping], inp: Inputs,
                     start: date | None = None, end: date | None = None) -> TenantResult:
    start = start or date(pool.year, 1, 1)
    end = end or date(pool.year, 12, 31)
    flags: list[str] = []
    frac, frac_how = billed_fraction(t, start, end)
    opex = reconcile_opex(t, pool, amap, start, end, inp)
    taxes = reconcile_taxes(t, pool, amap, start, end, inp)
    o_share, o_flags = share_for(t, "operating_expenses", start, end, inp)
    x_share, x_flags = share_for(t, "taxes", start, end, inp)
    flags += o_flags + [f for f in x_flags if f not in o_flags]
    est = inp.estimates.get(t.lease_id) or (inp.estimates.get(t.yardi_lease_id) if t.yardi_lease_id else None) or {}
    _finish(opex, o_share, frac, frac_how, est.get("opex"), inp.estimates_how)
    _finish(taxes, x_share, frac, frac_how, est.get("taxes"), inp.estimates_how)
    # the fact gate: an amount resting on a lease term that is not confirmed is not worked out (grace: labelled)
    for res, needs, purpose in ((opex, OPEX_NEEDS, "operating_expenses"), (taxes, TAX_NEEDS, "taxes")):
        if frac == 0.0:     # outside the term by its (usable) dates: nothing is owed whatever the other terms say
            break
        w = held(t, needs)
        stated = t.share_for(purpose, start, end)
        if stated is not None and stated.blocked:
            w.append(stated.blocked)
        elif stated is None and not (inp.yardi_area.get(t.lease_id) and inp.yardi_building_rsf):
            w += held(t, AREA_NEEDS)
        if w:
            _hold(res, list(dict.fromkeys(w)), t.enforced)

    unconfirmed = [a for a, m in amap.items() if not m.confirmed]
    if unconfirmed:
        flags.append(f"{len(unconfirmed)} GL account(s) are mapped by proposal only - confirm the account map before "
                     f"sending.")
    if frac == 0.0:
        status, why = "not billed in period", frac_how
    elif not t.opex_present:
        status = "indicative"
        why = ("The lease record holds no operating-expense terms (structure, exclusions, cap, gross-up, audit): "
               "only the GL's own recoverable accounts and a worked-out share are applied. Read the lease's "
               "operating-expense article into the record before a statement is drafted.")
    elif opex.share is None:
        status, why = "indicative", "No share could be stated or worked out."
    else:
        status = "draft"
        why = "Lease terms applied as recorded; a person checks and sends."
        if t.opex_structure.value not in ("triple_net", "base_year", "modified_gross", None):
            flags.append(f"Operating-expense structure '{t.opex_structure.value}' - check the lease text before sending.")
    waits = list(dict.fromkeys(opex.waiting + taxes.waiting))
    if waits and frac > 0:
        if t.enforced:
            status = "waiting on confirmation"
            why = (f"{len(waits)} lease term{'s' if len(waits) != 1 else ''} this statement rests on "
                   f"{'are' if len(waits) != 1 else 'is'} not confirmed, so the amounts resting on "
                   f"{'them' if len(waits) != 1 else 'it'} are not worked out: " + "; ".join(waits[:3])
                   + (f" (and {len(waits) - 3} more)" if len(waits) > 3 else "") + ".")
        else:
            flags += waits
    if t.lifecycle and t.lifecycle not in ("active",) and frac > 0:
        flags.append(f"Lease status is '{t.lifecycle}'.")
    if t.excluded and "other_describe" in t.excluded:
        flags.append("The lease's exclusion list has items the record keeps only in words - read the verbatim list "
                     "against the included accounts.")
    return TenantResult(t.lease_id, t.tenant, t.yardi_lease_id, status, why, (start, end), opex, taxes, flags, t)


@dataclass
class PropertyCheck:
    """Sum of the tenants' worked-out charges vs the recovery income the GL shows billed (estimates + adjustments)."""
    tenants_opex: float
    tenants_taxes: float
    billed: dict[str, float]
    notes: list[str]


def property_check(results: list[TenantResult], pool: Pool) -> PropertyCheck:
    to = sum(r.opex.tenant_amount or 0 for r in results)
    tx = sum(r.taxes.tenant_amount or 0 for r in results)
    notes = []
    opex_billed = sum(v for k, v in pool.recovery_billed.items() if "operating" in k.lower() and " py" not in k.lower())
    tax_billed = sum(v for k, v in pool.recovery_billed.items() if "tax" in k.lower() and " py" not in k.lower())
    if opex_billed:
        notes.append(f"Operating expenses: tenants' worked-out total {_f(to)} vs recovery income booked {_f(opex_billed)}"
                     f" -> {_f(to - opex_billed)} {'more owed' if to >= opex_billed else 'over-billed'} across the "
                     f"building (property level; per-tenant estimates come from the estimates file).")
    if tax_billed:
        notes.append(f"Real estate taxes: tenants' worked-out total {_f(tx)} vs recovery income booked {_f(tax_billed)}"
                     f" -> {_f(tx - tax_billed)}.")
    waiting = [r for r in results if r.status == "waiting on confirmation"]
    if waiting:
        notes.append(f"{len(waiting)} tenant(s) not worked out because lease terms they rest on are not confirmed "
                     f"({', '.join(r.tenant for r in waiting)}): left out of the tenants' totals above, not counted "
                     f"as $0.")
    py = {k: v for k, v in pool.recovery_billed.items() if " py" in k.lower()}
    if py:
        notes.append("Prior-year adjustments booked in the year (not part of this year's estimates): "
                     + ", ".join(f"{k} {_f(v)}" for k, v in py.items()) + ".")
    return PropertyCheck(to, tx, pool.recovery_billed, notes)


def accrual(results: list[TenantResult]) -> list[dict]:
    """Quarterly CAM / RET true-up accrual from period results (period = year to date): worked-out minus billed."""
    rows = []
    for r in results:
        for c in (r.opex, r.taxes):
            rows.append({"tenant": r.tenant, "lease_id": r.lease_id, "category": c.category,
                         "worked_out": c.tenant_amount, "billed": c.estimate,
                         "accrue": c.balance, "how": c.time_how, "status": r.status})
    return rows
