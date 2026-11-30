"""The year's expense pool, by GL account, from what the apps already load.

Two sources:
  - a budget-master actuals record (kind=actual, e.g. revlabs_2025_actual: Yardi's 12-month statement, reviewed and
    promoted), which keeps each account's months, its GL section ("OPERATING EXPENSES - RECOVERABLE") and the
    property's revenue and recovery-income lines;
  - a Yardi GL Detail export parsed by this app (parsers/yardi_gl.py), summed by account and month.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass
class PoolLine:
    account: str
    name: str
    amount: float                       # the period's total
    months: list[float] | None = None   # Jan..Dec, when the source keeps months
    section: str | None = None          # the GL's own group heading (e.g. "OPERATING EXPENSES - RECOVERABLE")

    def for_months(self, first: int, last: int) -> float:
        """The amount for months first..last (1-12). Without months, the whole amount."""
        if not self.months:
            return self.amount
        return float(sum((m or 0.0) for m in self.months[first - 1:last]))


@dataclass
class Pool:
    year: int
    lines: list[PoolLine]
    source: str
    revenue_total: float | None = None            # gross revenues, for a management fee measured on them
    revenue_detail: dict[str, float] = field(default_factory=dict)   # notable revenue lines (termination fees)
    recovery_billed: dict[str, float] = field(default_factory=dict)  # recovery income accounts -> amount billed
    recovery_billed_months: dict[str, list[float]] = field(default_factory=dict)

    def line(self, account: str) -> PoolLine | None:
        return next((ln for ln in self.lines if ln.account == account), None)


RECOVERY_INCOME_WORDS = ("recovery",)


def from_budget_actual(record: dict) -> Pool:
    """A budget-master actuals record -> Pool. Expense lines only (subtotals and headings dropped); revenue total and
    recovery income lines kept beside the pool for the management-fee base and the property-level check."""
    year = int(record.get("year") or str(record.get("period_start") or "0")[:4])
    by_acct = {str(ln.get("account")): ln for ln in record.get("lines") or []}

    def heading(ln: dict) -> str | None:
        # the nearest level-2 group this line rolls into (e.g. 600200 OPERATING EXPENSES - RECOVERABLE)
        seen, cur = set(), ln
        while cur and cur.get("rolls_into") and cur["rolls_into"] not in seen:
            seen.add(cur["rolls_into"])
            parent = by_acct.get(str(cur["rolls_into"]))
            if parent is None:
                break
            if parent.get("level") == 2:
                # the subtotal's own heading line names the group: 649999 TOTAL X -> X
                return str(parent.get("description") or "").replace("TOTAL ", "", 1)
            cur = parent
        return None

    lines, recovery, recovery_m, revenue_detail = [], {}, {}, {}
    revenue_total = None
    for ln in record.get("lines") or []:
        acct, desc, total = str(ln.get("account")), str(ln.get("description") or ""), ln.get("total")
        if acct == "599999" or desc.upper().strip() == "TOTAL REVENUE":
            revenue_total = float(total) if total is not None else None
        if ln.get("is_subtotal") or ln.get("is_heading") or total is None:
            continue
        if ln.get("kind") == "income":
            if any(w in desc.lower() for w in RECOVERY_INCOME_WORDS):
                recovery[f"{acct} {desc}"] = float(total)
                recovery_m[f"{acct} {desc}"] = [float(m or 0) for m in (ln.get("months") or [])]
            elif "termination" in desc.lower():
                revenue_detail[f"{acct} {desc}"] = float(total)
            continue
        months = [float(m or 0) for m in ln["months"]] if ln.get("months") else None
        lines.append(PoolLine(acct, desc, float(total), months, heading(ln)))
    return Pool(year, lines, f"budget-master actuals {record.get('record_id')} ({record.get('entity') or ''})",
                revenue_total, revenue_detail, recovery, recovery_m)


def from_gl(gl_result, year: int, cam_prefixes: tuple[str, ...] = ("6",)) -> Pool:
    """A parsed Yardi GL Detail export -> Pool for `year`: each account's net change by month. Only accounts starting
    with `cam_prefixes` (property expense) are kept; the GL Detail carries no section headings, so the account map's
    proposals come from account names and numbers alone."""
    acc: dict[str, PoolLine] = {}
    for t in gl_result.all_transactions:
        if not str(t.account_code).startswith(cam_prefixes):
            continue
        d = t.date
        if not isinstance(d, date) or d.year != year:
            continue
        ln = acc.setdefault(t.account_code, PoolLine(t.account_code, t.account_name, 0.0, [0.0] * 12, None))
        ln.months[d.month - 1] += t.net_amount
        ln.amount += t.net_amount
    lines = [ln for ln in sorted(acc.values(), key=lambda x: x.account) if abs(ln.amount) > 0.005]
    return Pool(year, lines, f"Yardi GL Detail {gl_result.metadata.source_file} ({gl_result.metadata.period})")
