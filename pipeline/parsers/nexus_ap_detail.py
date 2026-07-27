"""
Nexus AP Detail Parser
========================
Parses a Nexus AP invoice-line-detail export (CSV) — the source-of-truth
coding for each invoice at AP entry time: which building it was split
across, which GL account each portion hit, and what share of the invoice
each line represents.

Expected columns (header row):
    Vendor Name, Line Item Property Name, GL Code, Quantity, Invoice Number,
    Invoice Date, Invoice Total, Line Amount, Item Description

'GL Code' arrives as "637330 (Admin-Dues/Subscriptions)" — split into code
and name. 'Quantity' is the line's share of the invoice (1.0 for a
single-building invoice; a fraction for a multi-building split) — informational,
not required for reconciliation (building is read from Line Item Property Name).
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import datetime, date
from typing import List, Optional


@dataclass
class NexusLine:
    vendor: str
    property_name: str      # raw Nexus label, e.g. "BH TCAM Owner LLC - 100"
    account_code: str
    account_name: str
    quantity: float
    invoice_number: str
    invoice_date: Optional[date]
    invoice_total: float
    line_amount: float
    description: str


def _parse_money(raw) -> float:
    s = str(raw or '').strip().replace('$', '').replace(',', '')
    if not s:
        return 0.0
    negative = s.startswith('(') and s.endswith(')')
    if negative:
        s = s[1:-1]
    try:
        val = float(s)
    except ValueError:
        return 0.0
    return -val if negative else val


def _parse_gl_code(raw: str):
    raw = (raw or '').strip()
    m = re.match(r'^(\S+)\s*\((.+)\)\s*$', raw)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return raw, ''


def _parse_date(raw: str) -> Optional[date]:
    s = (raw or '').strip()
    if not s:
        return None
    for fmt in ('%m/%d/%Y', '%Y-%m-%d'):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def parse_nexus_detail(filepath: str) -> List[NexusLine]:
    lines: List[NexusLine] = []
    with open(filepath, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            account_code, account_name = _parse_gl_code(row.get('GL Code', ''))
            try:
                qty = float(row.get('Quantity') or 0.0)
            except (ValueError, TypeError):
                qty = 0.0
            lines.append(NexusLine(
                vendor=(row.get('Vendor Name') or '').strip(),
                property_name=(row.get('Line Item Property Name') or '').strip(),
                account_code=account_code,
                account_name=account_name,
                quantity=qty,
                invoice_number=(row.get('Invoice Number') or '').strip(),
                invoice_date=_parse_date(row.get('Invoice Date')),
                invoice_total=_parse_money(row.get('Invoice Total')),
                line_amount=_parse_money(row.get('Line Amount')),
                description=(row.get('Item Description') or '').strip(),
            ))
    return lines


if __name__ == '__main__':
    import sys
    from collections import Counter

    if len(sys.argv) < 2:
        print("Usage: python nexus_ap_detail.py <path_to_report_results.csv>")
        sys.exit(1)

    lines = parse_nexus_detail(sys.argv[1])
    print(f"Parsed {len(lines):,} lines")
    props = Counter(l.property_name for l in lines)
    print("Property names:", dict(props))
    print(f"Distinct invoices: {len({l.invoice_number for l in lines}):,}")
