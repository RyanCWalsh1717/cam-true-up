"""
cam_true_up_engine.py — Automated exception detection for CAM true-ups
========================================================================
Takes parsed GL transactions (see parsers/yardi_gl.py) for a multi-building
property and surfaces the two mechanical categories of line that a CAM
true-up review actually needs a human to look at:

  1. Reallocation candidates — an invoice/journal entry (same control +
     reference) posted across more than one building. Checked against the
     property's configured pro-rata schedule; only the ones that DON'T tie
     (or don't cover every building) are surfaced. Ones that already tie
     need no review at all.

  2. Keyword flags — any transaction whose description/remarks matches a
     configured keyword (reclass, reversal, etc.) — these are journal-entry
     corrections a reviewer should confirm ties out correctly.

Everything else is deliberately NOT auto-resolved: which building a cost
should be split across, or which GL account it belongs on, is a judgment
call. This module's job is to shrink "read every line" down to "read the
handful of lines that actually need a decision."
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from property_config import PropertyConfig


# ---------------------------------------------------------------------------
# Result data structures
# ---------------------------------------------------------------------------

@dataclass
class ReallocationCandidate:
    """One control+reference group spanning multiple buildings that needs a look."""
    control: str
    reference: str
    account_code: str
    account_name: str
    description: str
    total_amount: float
    buildings_covered: List[str]           # yardi_codes present in this group
    actual_pct: Dict[str, float]            # yardi_code -> actual share
    expected_pct: Dict[str, float]          # yardi_code -> configured share
    reasons: List[str]                      # why this was flagged
    transactions: list = field(default_factory=list)  # underlying GLTransaction rows

    @property
    def row_numbers(self) -> List[int]:
        return [t.row_number for t in self.transactions]


@dataclass
class KeywordFlag:
    """One transaction whose description/remarks matched a review keyword."""
    transaction: object            # GLTransaction
    matched_keywords: List[str]


@dataclass
class DetectionResult:
    reallocation_candidates: List[ReallocationCandidate]
    reallocation_confirmed_count: int   # groups that tied — no review needed
    keyword_flags: List[KeywordFlag]
    excluded_transaction_count: int
    total_transaction_count: int

    @property
    def review_item_count(self) -> int:
        return len(self.reallocation_candidates) + len(self.keyword_flags)


# ---------------------------------------------------------------------------
# Core detection
# ---------------------------------------------------------------------------

def _group_key(txn) -> Optional[Tuple[str, str]]:
    control = (txn.control or '').strip()
    reference = (txn.reference or '').strip()
    if not control and not reference:
        return None
    return (control, reference)


def detect_reallocation_candidates(
    transactions: list,
    cfg: PropertyConfig,
) -> Tuple[List[ReallocationCandidate], int]:
    """
    Group transactions by (control, reference); for any group spanning more
    than one configured building, check the split against cfg's pro-rata
    schedule. Returns (candidates needing review, count of groups that tied).
    """
    schedule = cfg.building_schedule  # {yardi_code: share_pct}
    if not schedule:
        return [], 0

    groups: Dict[Tuple[str, str], list] = {}
    for txn in transactions:
        entity = (txn.entity or '').strip().lower()
        if entity not in schedule:
            continue
        key = _group_key(txn)
        if key is None:
            continue
        groups.setdefault(key, []).append(txn)

    candidates: List[ReallocationCandidate] = []
    tied_count = 0

    for key, txns in groups.items():
        buildings = sorted({t.entity for t in txns})
        if len(buildings) < 2:
            continue  # single-building — nothing to reconcile here

        by_building: Dict[str, float] = {}
        for t in txns:
            by_building[t.entity] = by_building.get(t.entity, 0.0) + t.net_amount
        total = sum(by_building.values())

        reasons: List[str] = []
        actual_pct: Dict[str, float] = {}

        if abs(total) < 0.01:
            # Nets to ~zero (e.g. a reallocation paired with its reversal) —
            # nothing meaningful to check a percentage split against.
            continue

        for code in buildings:
            actual_pct[code] = by_building[code] / total

        missing = [c for c, pct in schedule.items() if pct > 0 and c not in buildings]
        if missing:
            reasons.append(
                f"Only posted to {', '.join(buildings)} — missing {', '.join(missing)} "
                f"per the configured schedule."
            )

        for code in buildings:
            expected = schedule.get(code, 0.0)
            actual = actual_pct[code]
            pct_off = abs(actual - expected)
            dollar_off = abs(by_building[code] - total * expected)
            if pct_off > cfg.tie_tolerance_pct and dollar_off > cfg.tie_tolerance_dollars:
                reasons.append(
                    f"{code}: actual {actual:.1%} vs expected {expected:.1%} "
                    f"(${by_building[code]:,.2f} vs ${total * expected:,.2f})"
                )

        if not reasons:
            tied_count += 1
            continue

        first = txns[0]
        candidates.append(ReallocationCandidate(
            control=first.control,
            reference=first.reference,
            account_code=first.account_code,
            account_name=first.account_name,
            description=first.description or first.remarks,
            total_amount=round(total, 2),
            buildings_covered=buildings,
            actual_pct=actual_pct,
            expected_pct={c: schedule.get(c, 0.0) for c in buildings},
            reasons=reasons,
            transactions=txns,
        ))

    return candidates, tied_count


def detect_keyword_flags(
    transactions: list,
    cfg: PropertyConfig,
) -> List[KeywordFlag]:
    """Flag any transaction whose description/remarks matches a configured keyword."""
    patterns = cfg.compiled_flag_patterns()
    flags: List[KeywordFlag] = []
    for txn in transactions:
        haystack = f"{txn.description} {txn.remarks}"
        matched = [p.pattern for p in patterns if p.search(haystack)]
        if matched:
            flags.append(KeywordFlag(transaction=txn, matched_keywords=matched))
    return flags


def run_detection(
    transactions: list,
    cfg: PropertyConfig,
) -> DetectionResult:
    """
    Full detection pass: filters out excluded property codes, then runs
    both detectors over the remaining transactions.
    """
    excluded = set(cfg.excluded_property_codes)
    in_scope = [t for t in transactions if (t.entity or '').strip().lower() not in excluded]
    excluded_count = len(transactions) - len(in_scope)

    if cfg.cam_account_prefixes:
        in_scope = [
            t for t in in_scope
            if any(t.account_code.startswith(p) for p in cfg.cam_account_prefixes)
        ]

    candidates, tied_count = detect_reallocation_candidates(in_scope, cfg)
    keyword_flags = detect_keyword_flags(in_scope, cfg)

    return DetectionResult(
        reallocation_candidates=candidates,
        reallocation_confirmed_count=tied_count,
        keyword_flags=keyword_flags,
        excluded_transaction_count=excluded_count,
        total_transaction_count=len(transactions),
    )
