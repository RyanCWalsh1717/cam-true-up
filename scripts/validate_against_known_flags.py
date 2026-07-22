"""
validate_against_known_flags.py — Sanity-check detection against a manually
reviewed prior-year workbook.
==============================================================================
If you have an old CAM true-up workbook that already has a 'Flagged Detail'
tab (Control/Reference/... /Flag Type columns) from a prior manual review,
this script runs the detector against the raw GL sheet and reports:

  - how many of the known flagged (control, reference) groups actually tie
    to the property's pro-rata schedule (i.e. didn't need review at all)
  - how many the detector independently flags as exceptions
  - the overall review-queue size reduction vs. the raw transaction count

This isn't a strict precision/recall check against the old tags — a manual
review's own tagging is inherently a bit inconsistent (the same kind of
transaction sometimes lands in different buckets depending on who reviewed
it). It's a sanity check that the tie/no-tie math is doing the right thing
and that the review queue is genuinely smaller than "read everything."

Usage:
    python scripts/validate_against_known_flags.py <path_to_old_workbook.xlsx> \\
        --property tcam --raw-sheet Report1 --flagged-sheet "Flagged Detail"
"""

import argparse
import os
import sys
from collections import Counter

import openpyxl

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'pipeline'))

from parsers.yardi_gl import parse_gl  # noqa: E402
from property_config import get_config  # noqa: E402
from cam_true_up_engine import run_detection  # noqa: E402


def load_known_flags(path: str, sheet: str):
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet]
    known = {}
    for r in range(7, ws.max_row + 1):
        control = str(ws.cell(row=r, column=6).value or '').strip()
        reference = str(ws.cell(row=r, column=7).value or '').strip()
        ftype = ws.cell(row=r, column=13).value
        if not ftype:
            continue
        known.setdefault((control, reference), set()).add(ftype)
    return known


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('workbook')
    ap.add_argument('--property', required=True, help='Property code, e.g. tcam')
    ap.add_argument('--raw-sheet', default='Report1')
    ap.add_argument('--flagged-sheet', default='Flagged Detail')
    args = ap.parse_args()

    cfg = get_config(args.property)
    if not cfg:
        print(f"No config found for property '{args.property}' under data/{args.property}/config.yaml")
        sys.exit(1)

    parsed = parse_gl(args.workbook, sheet_name=args.raw_sheet)
    det = run_detection(parsed.all_transactions, cfg)

    total_groups = len(det.reallocation_candidates) + det.reallocation_confirmed_count
    print(f"Raw transactions:                 {det.total_transaction_count:,}")
    print(f"Excluded (non-CAM property codes): {det.excluded_transaction_count:,}")
    print(f"Multi-building reference groups:   {total_groups:,}")
    if total_groups:
        print(f"  auto-confirmed (tie, no review): {det.reallocation_confirmed_count:,} "
              f"({det.reallocation_confirmed_count / total_groups:.0%})")
        print(f"  flagged as exceptions:           {len(det.reallocation_candidates):,} "
              f"({len(det.reallocation_candidates) / total_groups:.0%})")
    print(f"Keyword flags:                     {len(det.keyword_flags):,}")
    print(f"Review queue size:                 {det.review_item_count:,} "
          f"(vs {det.total_transaction_count:,} raw transactions, "
          f"{det.review_item_count / det.total_transaction_count:.0%})")

    try:
        known = load_known_flags(args.workbook, args.flagged_sheet)
    except KeyError:
        print(f"\nNo '{args.flagged_sheet}' tab found — skipping comparison against prior manual review.")
        return

    print(f"\n--- Comparison against '{args.flagged_sheet}' ({len(known)} known groups) ---")
    type_counts = Counter()
    for types in known.values():
        for t in types:
            type_counts[t] += 1
    print("Known flag types:", dict(type_counts))

    my_realloc_keys = {(c.control.strip(), c.reference.strip()) for c in det.reallocation_candidates}
    my_kw_keys = {(f.transaction.control.strip(), f.transaction.reference.strip()) for f in det.keyword_flags}
    my_all = my_realloc_keys | my_kw_keys

    by_type = {}
    for key, types in known.items():
        for t in types:
            by_type.setdefault(t, []).append(key)

    for t, keys in by_type.items():
        flagged_by_me = sum(1 for k in keys if k in my_all)
        tied_by_me = len(keys) - flagged_by_me
        print(f"  {t}: {len(keys)} known -> I flag {flagged_by_me} for review, "
              f"consider {tied_by_me} OK (ties to schedule / no keyword match)")


if __name__ == '__main__':
    main()
