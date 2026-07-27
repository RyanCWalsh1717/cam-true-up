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

  'Nexus vs GL' (only when a Nexus AP detail export is supplied) — invoices
     where what Nexus coded at AP entry doesn't match what landed in the GL:
     missing_in_gl (coded in Nexus, never posted — or a timing lag if the
     invoice date is near the GL export's cutoff), missing_in_nexus (posted
     to the GL under a building/account Nexus has no record of — a likely
     miscode), and amount_mismatch. Read-only reference tab for now — findings
     here don't feed the adjustment-line generator in workbook_generator.py.

A 'Summary' tab records run metadata (source file, period, counts) so
the disposition-loader can sanity-check it's being fed the review queue that
matches the GL it's about to apply to.

This workbook is the single point where judgment enters the pipeline —
everything else is mechanical.
"""

from __future__ import annotations

import os
from datetime import date, datetime
from typing import List, Optional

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


_NEXUS_CATEGORY_LABELS = {
    'missing_in_gl': 'Coded in Nexus, not found in GL',
    'missing_in_nexus': 'Posted to GL, not found in Nexus',
    'amount_mismatch': 'Amount differs between Nexus and GL',
}


def build_nexus_split_sheet(wb, cfg: PropertyConfig, anomalies: list):
    ws = wb.create_sheet('Nexus Split Check')
    building_codes = [b.yardi_code for b in cfg.buildings]

    headers = ['Invoice #', 'Invoice Date', 'Vendor', 'Account', 'Account Name', 'Total $',
               'Missing Building(s)', 'Established Pattern (# invoices)']
    for code in building_codes:
        headers += [f'{code} Actual $', f'{code} Suggested $']
    headers += ['Description', 'Action', 'Notes']
    ws.append(headers)
    _style_header(ws, 1, len(headers))

    anomalies_sorted = sorted(anomalies, key=lambda a: (a.invoice_date or date.min, a.vendor, a.invoice_number))
    for a in anomalies_sorted:
        row = [a.invoice_number, a.invoice_date.isoformat() if a.invoice_date else '', a.vendor,
               a.account_code, a.account_name, a.total_amount,
               ', '.join(a.missing_buildings), a.pattern_invoice_count]
        for code in building_codes:
            row.append(a.actual_amounts.get(code))
            row.append(a.suggested_amounts.get(code))
        row += [a.description, '', '']
        ws.append(row)

    n = ws.max_row
    action_col = len(headers) - 1
    notes_col = len(headers)
    for r in range(2, n + 1):
        for c in range(1, len(headers) + 1):
            ws.cell(row=r, column=c).font = _BODY_FONT
        ws.cell(row=r, column=len(headers) - 2).alignment = _WRAP
        ws.cell(row=r, column=action_col).fill = _INPUT_FILL
        ws.cell(row=r, column=notes_col).fill = _INPUT_FILL

    from openpyxl.worksheet.datavalidation import DataValidation
    dv = DataValidation(
        type='list',
        formula1='"Confirmed OK — no action,Correct to pro-rata split,Needs PM follow-up"',
        allow_blank=True,
    )
    ws.add_data_validation(dv)
    dv.add(f'{get_column_letter(action_col)}2:{get_column_letter(action_col)}{max(n,2)}')

    widths = {'A': 16, 'B': 12, 'C': 22, 'D': 10, 'E': 24, 'F': 12, 'G': 16, 'H': 14}
    widths[get_column_letter(len(headers) - 2)] = 34
    widths[get_column_letter(action_col)] = 28
    widths[get_column_letter(notes_col)] = 26
    _autosize(ws, widths)
    ws.freeze_panes = 'A2'
    return ws


def build_nexus_sheet(wb, findings: list, nexus_stats: dict):
    ws = wb.create_sheet('Nexus vs GL')
    headers = ['Invoice #', 'Invoice Date', 'Vendor', 'Building', 'Account', 'Account Name',
               'Issue', 'Nexus $', 'GL $', 'Difference $', 'Description',
               'Action', 'Notes']
    ws.append(headers)
    _style_header(ws, 1, len(headers))

    findings_sorted = sorted(findings, key=lambda f: (f.invoice_date or date.min, f.invoice_number))
    for f in findings_sorted:
        ws.append([
            f.invoice_number, f.invoice_date.isoformat() if f.invoice_date else '', f.vendor,
            f.building, f.account_code, f.account_name,
            _NEXUS_CATEGORY_LABELS.get(f.category, f.category),
            f.nexus_amount, f.gl_amount, round(f.nexus_amount - f.gl_amount, 2),
            f.description, '', '',
        ])

    n = ws.max_row
    for r in range(2, n + 1):
        for c in range(1, len(headers) + 1):
            ws.cell(row=r, column=c).font = _BODY_FONT
        ws.cell(row=r, column=11).alignment = _WRAP
        ws.cell(row=r, column=12).fill = _INPUT_FILL
        ws.cell(row=r, column=13).fill = _INPUT_FILL

    from openpyxl.worksheet.datavalidation import DataValidation
    dv = DataValidation(
        type='list',
        formula1='"Confirmed OK — no action,Post missing GL entry,Reclass in GL,Needs PM follow-up"',
        allow_blank=True,
    )
    ws.add_data_validation(dv)
    dv.add(f'L2:L{max(n,2)}')

    widths = {'A': 16, 'B': 12, 'C': 22, 'D': 10, 'E': 10, 'F': 24, 'G': 30,
              'H': 12, 'I': 12, 'J': 12, 'K': 34, 'L': 26, 'M': 26}
    _autosize(ws, widths)
    ws.freeze_panes = 'A2'

    if nexus_stats.get('unmapped_nexus_properties'):
        note_row = n + 2
        unmapped_str = ', '.join(f"{k} ({v})" for k, v in nexus_stats['unmapped_nexus_properties'].items())
        ws.cell(row=note_row, column=1).value = (
            f"Excluded {sum(nexus_stats['unmapped_nexus_properties'].values())} Nexus lines from "
            f"properties not in this property's nexus_property_map (not part of the CAM pool): {unmapped_str}"
        )
        ws.cell(row=note_row, column=1).font = Font(name='Arial', size=9, italic=True)
    if nexus_stats.get('incomplete_extract_invoice_count'):
        note_row2 = n + 3
        ws.cell(row=note_row2, column=1).value = (
            f"Excluded {nexus_stats['incomplete_extract_invoice_count']} invoices where the Nexus export's own "
            f"lines don't sum to its Invoice Total field (incomplete extract, not a GL error) — re-pull those "
            f"specific invoices from Nexus if you want them checked."
        )
        ws.cell(row=note_row2, column=1).font = Font(name='Arial', size=9, italic=True)

    return ws


def build_summary_sheet(wb, cfg: PropertyConfig, det: DetectionResult, source_file: str, period_label: str,
                         nexus_findings: Optional[list] = None, nexus_stats: Optional[dict] = None,
                         split_anomalies: Optional[list] = None):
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
    ]

    if nexus_findings is not None:
        rows += [
            ('', ''),
            ('Nexus AP detail invoices checked against GL', (nexus_stats or {}).get('nexus_invoices', 0)),
            ('Nexus vs GL findings (see Nexus vs GL tab)', len(nexus_findings)),
        ]

    if split_anomalies is not None:
        rows += [
            ('', ''),
            ('Nexus invoices coded to fewer buildings than their vendor/account norm '
             '(see Nexus Split Check tab)', len(split_anomalies)),
        ]

    rows += [
        ('', ''),
        ('HOW TO USE THIS FILE', ''),
        ('1. Review each row on the exception tabs.', ''),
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
    nexus_findings: Optional[list] = None,
    nexus_stats: Optional[dict] = None,
    split_anomalies: Optional[list] = None,
) -> str:
    """
    Build and save the review-queue workbook. Returns output_path.
    nexus_findings/nexus_stats (from nexus_gl_reconciler.reconcile) are
    optional — pass both to add the 'Nexus vs GL' tab.
    split_anomalies (from nexus_gl_reconciler.detect_split_anomalies) is
    optional — pass it to add the 'Nexus Split Check' tab.
    """
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    build_summary_sheet(wb, cfg, det, source_file, period_label, nexus_findings, nexus_stats, split_anomalies)
    build_reallocation_sheet(wb, cfg, det.reallocation_candidates)
    build_keyword_sheet(wb, det.keyword_flags)
    if nexus_findings is not None:
        build_nexus_sheet(wb, nexus_findings, nexus_stats or {})
    if split_anomalies is not None:
        build_nexus_split_sheet(wb, cfg, split_anomalies)
    wb.save(output_path)
    return output_path
