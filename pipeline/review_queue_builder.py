"""
review_queue_builder.py — Turns a DetectionResult into a workbook Ryan fills in
=================================================================================
Two tabs, one row per genuine exception (not one row per transaction):

  'Reallocation Exceptions' — multi-building groups that don't tie to the
     configured pro-rata schedule. Ryan enters an Action per row; blank
     override columns let him specify exact target amounts when the default
     "reallocate to pro-rata" isn't right.

  'Keyword Flags' — transactions matching a review keyword (reclass, rcls,
     etc). Ryan enters an Action + target building/account per row.

A third 'Summary' tab records run metadata (source file, period, counts) so
the disposition-loader can sanity-check it's being fed the review queue that
matches the GL it's about to apply to.

This workbook is the single point where judgment enters the pipeline —
everything else is mechanical.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import List

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

from cam_true_up_engine import DetectionResult
from property_config import PropertyConfig


_HEADER_FONT = Font(name='Arial', bold=True, color='FFFFFF', size=10)
_HEADER_FILL = PatternFill('solid', fgColor='1F4E78')
_BODY_FONT = Font(name='Arial', size=10)
_INPUT_FILL = PatternFill('solid', fgColor='FFFF99')
_WRAP = Alignment(wrap_text=True, vertical='top')

REALLOCATION_ACTIONS = [
    'Reallocate to pro-rata',
    'Leave as-coded (no action)',
    'Manual override (enter $ by building)',
    'Needs PM follow-up',
]

KEYWORD_ACTIONS = [
    'Confirm — no change needed',
    'Reclass to different building/account',
    'Needs PM follow-up',
]


def _style_header(ws, row: int, ncols: int):
    for c in range(1, ncols + 1):
        cell = ws.cell(row=row, column=c)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(wrap_text=True, vertical='center', horizontal='center')
    ws.row_dimensions[row].height = 30


def _autosize(ws, widths: dict):
    for col, width in widths.items():
        ws.column_dimensions[col].width = width


def build_reallocation_sheet(wb, cfg: PropertyConfig, candidates: list):
    ws = wb.create_sheet('Reallocation Exceptions')
    building_codes = [b.yardi_code for b in cfg.buildings]

    headers = ['Control', 'Reference', 'Account', 'Account Name', 'Description', 'Total $']
    for code in building_codes:
        headers += [f'{code} Actual $', f'{code} Actual %', f'{code} Expected %']
    headers += ['Reason(s)', 'Action', 'Manual Override $ (by building, comma-sep)', 'Notes']

    ws.append(headers)
    _style_header(ws, 1, len(headers))

    for cand in candidates:
        row = [cand.control, cand.reference, cand.account_code, cand.account_name,
               cand.description, round(cand.total_amount, 2)]
        for code in building_codes:
            actual_amt = None
            for t in cand.transactions:
                if t.entity == code:
                    actual_amt = (actual_amt or 0) + t.net_amount
            row.append(round(actual_amt, 2) if actual_amt is not None else None)
            row.append(cand.actual_pct.get(code))
            row.append(cand.expected_pct.get(code, 0.0))
        row.append(' | '.join(cand.reasons))
        row.append('')   # Action (blank — Ryan fills in)
        row.append('')   # Manual override
        row.append('')   # Notes
        ws.append(row)

    n = ws.max_row
    for r in range(2, n + 1):
        for c in range(1, len(headers) + 1):
            ws.cell(row=r, column=c).font = _BODY_FONT
        # Reason(s) and Notes columns wrap
        ws.cell(row=r, column=len(headers) - 3).alignment = _WRAP
        ws.cell(row=r, column=len(headers)).alignment = _WRAP

    action_col = len(headers) - 2
    override_col = len(headers) - 1
    notes_col = len(headers)
    for r in range(2, n + 1):
        ws.cell(row=r, column=action_col).fill = _INPUT_FILL
        ws.cell(row=r, column=override_col).fill = _INPUT_FILL
        ws.cell(row=r, column=notes_col).fill = _INPUT_FILL

    # Data validation dropdown for Action
    from openpyxl.worksheet.datavalidation import DataValidation
    dv = DataValidation(type='list', formula1='"' + ','.join(REALLOCATION_ACTIONS) + '"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f'{get_column_letter(action_col)}2:{get_column_letter(action_col)}{max(n,2)}')

    widths = {get_column_letter(1): 12, get_column_letter(2): 20, get_column_letter(3): 10,
              get_column_letter(4): 24, get_column_letter(5): 30}
    widths[get_column_letter(len(headers) - 3)] = 45
    widths[get_column_letter(action_col)] = 32
    widths[get_column_letter(override_col)] = 30
    widths[get_column_letter(notes_col)] = 30
    _autosize(ws, widths)
    ws.freeze_panes = 'A2'
    return ws


def build_keyword_sheet(wb, flags: list):
    ws = wb.create_sheet('Keyword Flags')
    headers = ['Row #', 'Date', 'Building', 'Account', 'Account Name', 'Description',
               'Control', 'Reference', 'Debit', 'Credit', 'Matched Keyword(s)',
               'Action', 'Target Building', 'Target Account', 'Notes']
    ws.append(headers)
    _style_header(ws, 1, len(headers))

    for f in flags:
        t = f.transaction
        ws.append([
            t.row_number, t.date.isoformat() if t.date else '', t.entity,
            t.account_code, t.account_name, t.description or t.remarks,
            t.control, t.reference, round(t.debit, 2), round(t.credit, 2),
            ', '.join(sorted(set(f.matched_keywords))),
            '', '', '', '',
        ])

    n = ws.max_row
    for r in range(2, n + 1):
        for c in range(1, len(headers) + 1):
            ws.cell(row=r, column=c).font = _BODY_FONT
        for c in (12, 13, 14, 15):
            ws.cell(row=r, column=c).fill = _INPUT_FILL

    from openpyxl.worksheet.datavalidation import DataValidation
    dv = DataValidation(type='list', formula1='"' + ','.join(KEYWORD_ACTIONS) + '"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f'L2:L{max(n,2)}')

    widths = {'A': 8, 'B': 12, 'C': 10, 'D': 10, 'E': 24, 'F': 34, 'G': 12, 'H': 18,
              'I': 12, 'J': 12, 'K': 24, 'L': 30, 'M': 14, 'N': 14, 'O': 30}
    _autosize(ws, widths)
    ws.freeze_panes = 'A2'
    return ws


def build_summary_sheet(wb, cfg: PropertyConfig, det: DetectionResult, source_file: str, period_label: str):
    ws = wb.create_sheet('Summary', 0)
    ws.column_dimensions['A'].width = 42
    ws.column_dimensions['B'].width = 40

    rows = [
        ('CAM True-Up — Review Queue', ''),
        ('Property', cfg.display()),
        ('Source GL file', os.path.basename(source_file)),
        ('Period', period_label),
        ('Generated', datetime.now().strftime('%Y-%m-%d %H:%M')),
        ('', ''),
        ('Total transactions in export', det.total_transaction_count),
        ('Excluded (non-CAM property codes)', det.excluded_transaction_count),
        ('', ''),
        ('Multi-building groups — auto-confirmed (tie to pro-rata, no action needed)', det.reallocation_confirmed_count),
        ('Multi-building groups — flagged as exceptions (see Reallocation Exceptions tab)', len(det.reallocation_candidates)),
        ('Keyword-flagged transactions (see Keyword Flags tab)', len(det.keyword_flags)),
        ('', ''),
        ('Total lines requiring your review', det.review_item_count),
        ('', ''),
        ('HOW TO USE THIS FILE', ''),
        ('1. Review each row on the two exception tabs.', ''),
        ('2. Fill in the yellow Action column (and overrides where applicable).', ''),
        ('3. Save this file and run the workbook generator with it to produce', ''),
        ('   the final Consolidated / Summary / Adjusted / Building Summary workbook.', ''),
    ]
    for label, val in rows:
        ws.append([label, val])
    for r in range(1, ws.max_row + 1):
        ws.cell(row=r, column=1).font = Font(name='Arial', size=10, bold=(r == 1))
        ws.cell(row=r, column=2).font = Font(name='Arial', size=10)
    ws.cell(row=1, column=1).font = Font(name='Arial', size=14, bold=True)
    return ws


def generate_review_queue(
    det: DetectionResult,
    cfg: PropertyConfig,
    source_file: str,
    period_label: str,
    output_path: str,
) -> str:
    """Build and save the review-queue workbook. Returns output_path."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    build_summary_sheet(wb, cfg, det, source_file, period_label)
    build_reallocation_sheet(wb, cfg, det.reallocation_candidates)
    build_keyword_sheet(wb, det.keyword_flags)
    wb.save(output_path)
    return output_path
