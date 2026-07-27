"""
nexus_gl_reconciler.py — Cross-checks Nexus AP detail against the posted GL
==============================================================================
Nexus AP detail is the source-of-truth coding *intent* at invoice entry time
(which building, which GL account, what share of the invoice). This
reconciles it against what actually landed in the GL — joined on
invoice number (Nexus) == reference (GL) — per (building, account) combo,
catching three things the pro-rata tie-check alone can't see:

  missing_in_gl      — Nexus coded a building/account for this invoice that
                        never shows up in the GL at all (never posted, or
                        posted somewhere the join can't find it)
  missing_in_nexus   — the GL posted a building/account for this invoice
                        that Nexus has no record of — a likely miscode
  amount_mismatch    — both have it, but the dollar amount differs

Only invoices Nexus actually knows about are checked. GL journal entries /
accruals with no invoice number (or one that never appears in Nexus) have no
Nexus counterpart and are out of scope here — that's what
cam_true_up_engine's keyword/reallocation detectors are for.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Tuple

from property_config import PropertyConfig


@dataclass
class ReconciliationFinding:
    invoice_number: str
    invoice_date: Optional[date]
    vendor: str
    building: str
    account_code: str
    account_name: str
    category: str          # 'missing_in_gl' | 'missing_in_nexus' | 'amount_mismatch'
    nexus_amount: float
    gl_amount: float
    description: str


def find_incomplete_extract_invoices(nexus_lines: list, tolerance: float = 1.00) -> Dict[str, float]:
    """
    Invoice numbers whose Nexus lines don't sum to their own 'Invoice Total'
    field — meaning the CSV export itself is missing lines for that invoice
    (a filtered report, a line under some export threshold, etc). Comparing
    these against the GL would flag the export's gaps as GL errors, so
    they're excluded from reconciliation and reported separately.
    Returns {invoice_number: line_sum - invoice_total}.
    """
    totals: Dict[str, float] = {}
    sums: Dict[str, float] = {}
    for n in nexus_lines:
        totals[n.invoice_number] = n.invoice_total
        sums[n.invoice_number] = sums.get(n.invoice_number, 0.0) + n.line_amount
    return {
        inv: round(sums[inv] - totals[inv], 2)
        for inv in totals
        if abs(sums[inv] - totals[inv]) > tolerance
    }


def _index_nexus(nexus_lines: list, cfg: PropertyConfig, skip_invoices: set):
    """invoice -> (building, account_code) -> {amount, vendor, account_name, description}"""
    schedule = set(cfg.building_schedule.keys())
    by_invoice: Dict[str, Dict[Tuple[str, str], dict]] = {}
    unmapped: Dict[str, int] = {}

    for n in nexus_lines:
        if n.invoice_number in skip_invoices:
            continue
        building = cfg.nexus_property_map.get(n.property_name.strip())
        if not building:
            unmapped[n.property_name] = unmapped.get(n.property_name, 0) + 1
            continue
        if building not in schedule:
            continue
        key = (building, n.account_code)
        bucket = by_invoice.setdefault(n.invoice_number, {}).setdefault(key, {
            'amount': 0.0, 'vendor': n.vendor, 'account_name': n.account_name,
            'description': n.description, 'invoice_date': n.invoice_date,
        })
        bucket['amount'] += n.line_amount
        # Later lines may carry a cleaner description/account_name than the first
        if n.description and not bucket['description']:
            bucket['description'] = n.description

    return by_invoice, unmapped


def _index_gl(gl_transactions: list, cfg: PropertyConfig):
    """reference -> (building, account_code) -> {amount, account_name, description}"""
    schedule = set(cfg.building_schedule.keys())
    by_reference: Dict[str, Dict[Tuple[str, str], dict]] = {}

    for t in gl_transactions:
        ref = (t.reference or '').strip()
        if not ref:
            continue
        entity = (t.entity or '').strip().lower()
        if entity not in schedule:
            continue
        key = (entity, t.account_code)
        bucket = by_reference.setdefault(ref, {}).setdefault(key, {
            'amount': 0.0, 'account_name': t.account_name,
            'description': t.description or t.remarks, 'invoice_date': t.date,
        })
        bucket['amount'] += t.net_amount

    return by_reference


def reconcile(
    nexus_lines: list,
    gl_transactions: list,
    cfg: PropertyConfig,
    amount_tolerance: float = 1.00,
) -> Tuple[List[ReconciliationFinding], dict]:
    # A Nexus export commonly spans a wider date range than the GL export
    # being checked against it (e.g. Nexus covers 3 years, GL covers one
    # fiscal year). An invoice dated outside the GL's own date range can
    # never be found in it — that's a scope mismatch, not a GL error — so
    # exclude those invoices rather than flag them as missing.
    gl_dates = [t.date for t in gl_transactions if t.date]
    out_of_period_invoices: Dict[str, date] = {}
    if gl_dates:
        gl_min, gl_max = min(gl_dates), max(gl_dates)
        invoice_dates: Dict[str, date] = {}
        for n in nexus_lines:
            if n.invoice_date:
                invoice_dates[n.invoice_number] = n.invoice_date
        out_of_period_invoices = {
            inv: d for inv, d in invoice_dates.items() if d < gl_min or d > gl_max
        }

    incomplete_extract_invoices = find_incomplete_extract_invoices(nexus_lines, amount_tolerance)
    skip_invoices = set(incomplete_extract_invoices.keys()) | set(out_of_period_invoices.keys())
    nexus_by_invoice, unmapped_nexus_properties = _index_nexus(
        nexus_lines, cfg, skip_invoices=skip_invoices)
    gl_by_reference = _index_gl(gl_transactions, cfg)

    findings: List[ReconciliationFinding] = []

    for invoice, nexus_keys in nexus_by_invoice.items():
        gl_keys = gl_by_reference.get(invoice, {})
        combo_keys = set(nexus_keys.keys()) | set(gl_keys.keys())

        for combo in combo_keys:
            building, account_code = combo
            nexus_bucket = nexus_keys.get(combo)
            gl_bucket = gl_keys.get(combo)
            nexus_amt = round(nexus_bucket['amount'], 2) if nexus_bucket else 0.0
            gl_amt = round(gl_bucket['amount'], 2) if gl_bucket else 0.0

            if abs(nexus_amt - gl_amt) <= amount_tolerance:
                continue

            if nexus_bucket and not gl_bucket:
                category = 'missing_in_gl'
            elif gl_bucket and not nexus_bucket:
                category = 'missing_in_nexus'
            else:
                category = 'amount_mismatch'

            account_name = (nexus_bucket or gl_bucket or {}).get('account_name', '')
            vendor = (nexus_bucket or {}).get('vendor', '')
            description = (nexus_bucket or gl_bucket or {}).get('description', '')
            invoice_date = (nexus_bucket or gl_bucket or {}).get('invoice_date')

            findings.append(ReconciliationFinding(
                invoice_number=invoice, invoice_date=invoice_date, vendor=vendor, building=building,
                account_code=account_code, account_name=account_name,
                category=category, nexus_amount=nexus_amt, gl_amount=gl_amt,
                description=description,
            ))

    stats = {
        'nexus_invoices': len(nexus_by_invoice),
        'nexus_lines': len(nexus_lines),
        'unmapped_nexus_properties': unmapped_nexus_properties,
        'incomplete_extract_invoice_count': len(incomplete_extract_invoices),
        'out_of_period_invoice_count': len(out_of_period_invoices),
        'findings_count': len(findings),
    }
    return findings, stats


# ---------------------------------------------------------------------------
# Split-anomaly detection — is THIS invoice coded the way this vendor/account
# is normally coded?
# ---------------------------------------------------------------------------

@dataclass
class SplitAnomaly:
    """
    A Nexus invoice coded to fewer buildings than its own vendor+account
    combination is normally split across — e.g. a shared payroll invoice
    that landed 100% on one building instead of the usual pro-rata split.
    """
    vendor: str
    account_code: str
    account_name: str
    invoice_number: str
    invoice_date: Optional[date]
    total_amount: float
    buildings_covered: List[str]
    missing_buildings: List[str]
    actual_amounts: Dict[str, float]
    suggested_amounts: Dict[str, float]     # total_amount redistributed per the pro-rata schedule
    pattern_invoice_count: int              # how many OTHER invoices for this vendor/account establish the full-building pattern
    description: str


def detect_split_anomalies(
    nexus_lines: list,
    cfg: PropertyConfig,
    min_pattern_invoices: int = 2,
) -> List[SplitAnomaly]:
    """
    Flags Nexus invoices coded to a subset of the configured buildings when
    the SAME vendor + GL account combination is normally split across every
    building. This is a within-Nexus check — it doesn't touch the GL at all
    — so it catches coding mistakes at AP entry time, before they ever reach
    the GL for the reconcile() check above to compare.

    Only fires when at least `min_pattern_invoices` OTHER invoices for that
    (vendor, account_code) cover every configured building AND that full-
    coverage pattern is the majority for the group (not itself the rare
    exception) — otherwise a vendor/account with genuinely no established
    norm would get flagged on every invoice.
    """
    schedule = cfg.building_schedule
    all_buildings = set(schedule.keys())
    if len(all_buildings) < 2:
        return []

    incomplete = set(find_incomplete_extract_invoices(nexus_lines).keys())

    # Keyed by (invoice_number, account_code) — NOT invoice_number alone.
    # A single invoice routinely carries multiple GL codes (e.g. a payroll
    # invoice with both 615110 RM-Pay/Wages and 637110 Admin-Pay/Wages
    # lines); keying by invoice number alone merges those into one bucket
    # under whichever account the first line happened to carry, silently
    # corrupting both the reported account and the dollar total.
    by_invoice_account: Dict[Tuple[str, str], dict] = {}
    for n in nexus_lines:
        if n.invoice_number in incomplete:
            continue
        building = cfg.nexus_property_map.get(n.property_name.strip())
        if not building or building not in all_buildings:
            continue
        key = (n.invoice_number, n.account_code)
        rec = by_invoice_account.setdefault(key, {
            'vendor': n.vendor, 'account_name': n.account_name,
            'description': n.description, 'invoice_date': n.invoice_date,
            'buildings': {},
        })
        rec['buildings'][building] = rec['buildings'].get(building, 0.0) + n.line_amount
        if n.description and not rec['description']:
            rec['description'] = n.description

    groups: Dict[Tuple[str, str], list] = {}
    for (inv, account_code), rec in by_invoice_account.items():
        key = (rec['vendor'], account_code)
        groups.setdefault(key, []).append((inv, rec))

    anomalies: List[SplitAnomaly] = []
    for (vendor, account_code), invoices in groups.items():
        full_coverage = [(inv, rec) for inv, rec in invoices if set(rec['buildings']) == all_buildings]
        partial_coverage = [(inv, rec) for inv, rec in invoices if set(rec['buildings']) != all_buildings]

        if len(full_coverage) < min_pattern_invoices:
            continue
        if len(full_coverage) < len(partial_coverage):
            continue  # full-building coverage isn't actually the norm for this vendor/account

        for inv, rec in partial_coverage:
            total = sum(rec['buildings'].values())
            covered = sorted(rec['buildings'].keys())
            missing = sorted(all_buildings - set(covered))
            anomalies.append(SplitAnomaly(
                vendor=vendor, account_code=account_code,
                account_name=rec['account_name'], invoice_number=inv,
                invoice_date=rec['invoice_date'], total_amount=round(total, 2),
                buildings_covered=covered, missing_buildings=missing,
                actual_amounts={b: round(v, 2) for b, v in rec['buildings'].items()},
                suggested_amounts={b: round(total * schedule[b], 2) for b in all_buildings},
                pattern_invoice_count=len(full_coverage),
                description=rec['description'],
            ))

    return anomalies
