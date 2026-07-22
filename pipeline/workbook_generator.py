"""
workbook_generator.py — Final CAM true-up workbook
=====================================================
Consumes:
  - the parsed GL transactions (parsers/yardi_gl.py)
  - a completed review-queue workbook (review_queue_builder.py, with Ryan's
    Action/override columns filled in)

Produces a workbook with four tabs:
  - Consolidated       — every in-scope GL transaction, plus one synthetic
                          "True-Up Adjustment" line per disposition that
                          calls for a change. Adjustments are additive and
                          clearly labeled — original GL rows are never edited.
  - Summary             — As-Coded pivot (Account x Building x Month), GL
                          rows only, via SUMIFS formulas against Consolidated.
  - Summary (Adjusted)  — same pivot, GL + Adjustment rows, via SUMIFS.
  - Building Summary    — Adjusted vs As-Coded total by building + variance.

Why adjustment lines instead of editing the original rows in place: it's
what a real true-up JE does, it keeps the original GL immutable and
auditable, and it avoids the fragile hand-patched per-cell formulas that
made the manual version of this workbook hard to trust.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

from property_config import PropertyConfig


_HEADER_FONT = Font(name='Arial', bold=True, color='FFFFFF', size=10)
_HEADER_FILL = PatternFill('solid', fgColor='1F4E78')
_ADJ_FILL = PatternFill('solid', fgColor='FFF2CC')
_BODY_FONT = Font(name='Arial', size=10)

_MONTH_ABBR = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
               'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']


@dataclass
class AdjustmentLine:
    account_code: str
    account_name: str
    entity: str
    amount: float          # positive = net debit increase, negative = net credit
    period: str             # e.g. 'Jun-2025'
    description: str
    source_ref: str         # control/reference of the disposition that generated this


# ---------------------------------------------------------------------------
# Reading a completed review queue back into dispositions
# ---------------------------------------------------------------------------

def load_reallocation_dispositions(review_queue_path: str, cfg: PropertyConfig) -> list:
    """Read the 'Reallocation Exceptions' tab. Returns list of dicts, one per row."""
    wb = openpyxl.load_workbook(review_queue_path, data_only=True)
    ws = wb['Reallocation Exceptions']
    headers = [c.value for c in ws[1]]
    action_col = headers.index('Action') + 1
    override_col = headers.index('Manual Override $ (by building, comma-sep)') + 1

    out = []
    for r in range(2, ws.max_row + 1):
        row = {headers[c - 1]: ws.cell(row=r, column=c).value for c in range(1, len(headers) + 1)}
        action = (row.get('Action') or '').strip()
        if not action or action.startswith('Leave as-coded') or action.startswith('Needs PM'):
            continue
        row['_action'] = action
        row['_override_raw'] = ws.cell(row=r, column=override_col).value
        out.append(row)
    return out


def load_keyword_dispositions(review_queue_path: str) -> list:
    """Read the 'Keyword Flags' tab. Returns rows with Action == reclass."""
    wb = openpyxl.load_workbook(review_queue_path, data_only=True)
    ws = wb['Keyword Flags']
    headers = [c.value for c in ws[1]]

    out = []
    for r in range(2, ws.max_row + 1):
        row = {headers[c - 1]: ws.cell(row=r, column=c).value for c in range(1, len(headers) + 1)}
        action = (row.get('Action') or '').strip()
        if not action.startswith('Reclass'):
            continue
        row['_action'] = action
        out.append(row)
    return out


def _period_from_date(d: Optional[date]) -> str:
    if not d:
        return ''
    return f"{_MONTH_ABBR[d.month - 1]}-{d.year}"


def build_adjustment_lines(
    reallocation_dispositions: list,
    keyword_dispositions: list,
    transactions_by_control_ref: Dict[Tuple[str, str], list],
    cfg: PropertyConfig,
) -> List[AdjustmentLine]:
    """Convert confirmed dispositions into synthetic true-up adjustment lines."""
    adjustments: List[AdjustmentLine] = []
    schedule = cfg.building_schedule

    for row in reallocation_dispositions:
        key = ((row.get('Control') or '').strip(), (row.get('Reference') or '').strip())
        txns = transactions_by_control_ref.get(key, [])
        if not txns:
            continue
        account_code = row.get('Account')
        account_name = row.get('Account Name')
        total = float(row.get('Total $') or 0.0)
        # Use the latest period among the group's transactions for the adjustment
        period = _period_from_date(max((t.date for t in txns if t.date), default=None))

        if row['_action'].startswith('Reallocate to pro-rata'):
            actual_by_building: Dict[str, float] = {}
            for t in txns:
                actual_by_building[t.entity] = actual_by_building.get(t.entity, 0.0) + t.net_amount
            for code, share in schedule.items():
                if share <= 0:
                    continue
                target = round(total * share, 2)
                current = round(actual_by_building.get(code, 0.0), 2)
                delta = round(target - current, 2)
                if abs(delta) < 0.01:
                    continue
                adjustments.append(AdjustmentLine(
                    account_code=account_code, account_name=account_name, entity=code,
                    amount=delta, period=period,
                    description=f"True-up: re-split to pro-rata ({row.get('Description','')})",
                    source_ref=f"{row.get('Control') or ''}/{row.get('Reference') or ''}",
                ))

        elif row['_action'].startswith('Manual override'):
            raw = str(row.get('_override_raw') or '').strip()
            if not raw:
                continue
            # Expected format: "tcam-1:1234.56, tcam-2:2345.67, tcam-3:3456.78"
            actual_by_building = {}
            for t in txns:
                actual_by_building[t.entity] = actual_by_building.get(t.entity, 0.0) + t.net_amount
            for part in raw.split(','):
                if ':' not in part:
                    continue
                code, amt_str = part.split(':', 1)
                code = code.strip().lower()
                try:
                    target = float(amt_str.strip())
                except ValueError:
                    continue
                current = round(actual_by_building.get(code, 0.0), 2)
                delta = round(target - current, 2)
                if abs(delta) < 0.01:
                    continue
                adjustments.append(AdjustmentLine(
                    account_code=account_code, account_name=account_name, entity=code,
                    amount=delta, period=period,
                    description=f"True-up: manual override ({row.get('Description','')})",
                    source_ref=f"{row.get('Control') or ''}/{row.get('Reference') or ''}",
                ))

    for row in keyword_dispositions:
        target_building = (row.get('Target Building') or '').strip().lower()
        target_account = str(row.get('Target Account') or '').strip()
        if not target_building and not target_account:
            continue
        orig_entity = row.get('Building')
        orig_account = str(row.get('Account'))
        amount = round(float(row.get('Debit') or 0.0) - float(row.get('Credit') or 0.0), 2)
        period = _period_from_date(
            date.fromisoformat(row['Date']) if row.get('Date') else None
        )
        # Reverse out of the original property/account
        adjustments.append(AdjustmentLine(
            account_code=orig_account, account_name=row.get('Account Name'),
            entity=orig_entity, amount=-amount, period=period,
            description=f"True-up: reclass ({row.get('Description','')})",
            source_ref=f"{row.get('Control') or ''}/{row.get('Reference') or ''}",
        ))
        # Add into the target property/account
        adjustments.append(AdjustmentLine(
            account_code=target_account or orig_account,
            account_name=row.get('Account Name'),
            entity=target_building or orig_entity, amount=amount, period=period,
            description=f"True-up: reclass ({row.get('Description','')})",
            source_ref=f"{row.get('Control') or ''}/{row.get('Reference') or ''}",
        ))

    return adjustments


def index_transactions_by_control_ref(transactions: list) -> Dict[Tuple[str, str], list]:
    out: Dict[Tuple[str, str], list] = {}
    for t in transactions:
        key = ((t.control or '').strip(), (t.reference or '').strip())
        out.setdefault(key, []).append(t)
    return out


# ---------------------------------------------------------------------------
# Workbook assembly
# ---------------------------------------------------------------------------

def _style_header(ws, ncols: int, row: int = 1):
    for c in range(1, ncols + 1):
        cell = ws.cell(row=row, column=c)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(wrap_text=True, vertical='center', horizontal='center')


def build_consolidated_sheet(wb, transactions: list, adjustments: List[AdjustmentLine]):
    ws = wb.create_sheet('Consolidated')
    headers = ['Property', 'Date', 'Period', 'Description', 'Control', 'Reference',
               'Debit', 'Credit', 'Account', 'Account Name', 'Source', 'Note']
    ws.append(headers)
    _style_header(ws, len(headers))

    for t in transactions:
        ws.append([
            t.entity, t.date.isoformat() if t.date else '', t.period,
            t.description or t.remarks, t.control, t.reference,
            round(t.debit, 2), round(t.credit, 2), t.account_code, t.account_name,
            'GL', '',
        ])

    adj_start_row = ws.max_row + 1
    for a in adjustments:
        debit = a.amount if a.amount > 0 else 0.0
        credit = -a.amount if a.amount < 0 else 0.0
        ws.append([
            a.entity, '', a.period, a.description, '', a.source_ref,
            round(debit, 2), round(credit, 2), a.account_code, a.account_name,
            'Adjustment', f'Generated from review queue ({a.source_ref})',
        ])

    for r in range(adj_start_row, ws.max_row + 1):
        for c in range(1, len(headers) + 1):
            ws.cell(row=r, column=c).fill = _ADJ_FILL

    for r in range(2, ws.max_row + 1):
        for c in range(1, len(headers) + 1):
            ws.cell(row=r, column=c).font = _BODY_FONT

    widths = {'A': 10, 'B': 12, 'C': 10, 'D': 36, 'E': 12, 'F': 20, 'G': 12, 'H': 12,
              'I': 10, 'J': 24, 'K': 12, 'L': 34}
    for col, w in widths.items():
        ws.column_dimensions[col].width = w
    ws.freeze_panes = 'A2'
    return ws, len(transactions) + len(adjustments)


def _distinct_months(transactions: list, adjustments: List[AdjustmentLine]) -> List[str]:
    months = set()
    for t in transactions:
        if t.period:
            months.add(t.period)
    for a in adjustments:
        if a.period:
            months.add(a.period)

    def sort_key(m):
        mo, yr = m.split('-')
        return (int(yr), _MONTH_ABBR.index(mo))

    return sorted(months, key=sort_key)


def build_pivot_sheet(
    wb, sheet_name: str, cfg: PropertyConfig, accounts: List[Tuple[str, str]],
    months: List[str], last_data_row: int, source_filter: Optional[str],
):
    """
    Account x Building grid with one Jan..Dec + Total column set.
    source_filter='GL' -> As-Coded (SUMIFS restricted to Source='GL').
    source_filter=None -> Adjusted (SUMIFS over everything, GL + Adjustment).
    """
    ws = wb.create_sheet(sheet_name)
    headers = ['Account', 'Account Name', 'Building'] + months + ['Total']
    ws.append(headers)
    _style_header(ws, len(headers))

    building_codes = [b.yardi_code for b in cfg.buildings]
    data_range_end = last_data_row + 1  # Consolidated header is row 1

    for account_code, account_name in accounts:
        for bcode in building_codes:
            row_vals = [account_code, account_name, bcode]
            for m in months:
                debit_range = f"Consolidated!$G$2:$G${data_range_end}"
                credit_range = f"Consolidated!$H$2:$H${data_range_end}"
                acct_range = f"Consolidated!$I$2:$I${data_range_end}"
                bldg_range = f"Consolidated!$A$2:$A${data_range_end}"
                period_range = f"Consolidated!$C$2:$C${data_range_end}"
                source_range = f"Consolidated!$K$2:$K${data_range_end}"

                if source_filter:
                    formula = (
                        f"=SUMIFS({debit_range},{acct_range},$A{ws.max_row+1},"
                        f"{bldg_range},$C{ws.max_row+1},{period_range},{get_column_letter(4+months.index(m))}$1,"
                        f"{source_range},\"{source_filter}\")"
                        f"-SUMIFS({credit_range},{acct_range},$A{ws.max_row+1},"
                        f"{bldg_range},$C{ws.max_row+1},{period_range},{get_column_letter(4+months.index(m))}$1,"
                        f"{source_range},\"{source_filter}\")"
                    )
                else:
                    formula = (
                        f"=SUMIFS({debit_range},{acct_range},$A{ws.max_row+1},"
                        f"{bldg_range},$C{ws.max_row+1},{period_range},{get_column_letter(4+months.index(m))}$1)"
                        f"-SUMIFS({credit_range},{acct_range},$A{ws.max_row+1},"
                        f"{bldg_range},$C{ws.max_row+1},{period_range},{get_column_letter(4+months.index(m))}$1)"
                    )
                row_vals.append(formula)
            ws.append(row_vals)

    total_col = get_column_letter(len(headers))
    first_month_col = get_column_letter(4)
    last_month_col = get_column_letter(3 + len(months))
    for r in range(2, ws.max_row + 1):
        ws.cell(row=r, column=len(headers)).value = f"=SUM({first_month_col}{r}:{last_month_col}{r})"
        for c in range(1, len(headers) + 1):
            ws.cell(row=r, column=c).font = _BODY_FONT

    ws.column_dimensions['A'].width = 10
    ws.column_dimensions['B'].width = 26
    ws.column_dimensions['C'].width = 10
    for m in months:
        ws.column_dimensions[get_column_letter(4 + months.index(m))].width = 12
    ws.column_dimensions[total_col].width = 14
    ws.freeze_panes = 'D2'
    return ws


def build_building_summary_sheet(
    wb, cfg: PropertyConfig, accounts: List[Tuple[str, str]], months: List[str],
):
    ws = wb.create_sheet('Building Summary')
    building_codes = [b.yardi_code for b in cfg.buildings]

    # 'Total' column on the Summary / Summary (Adjusted) pivots sits after
    # Account, Account Name, Building, and one column per month — compute
    # its letter rather than hardcoding it, so this doesn't silently break
    # for a partial-year or multi-year GL export (month count != 12).
    pivot_total_col = get_column_letter(3 + len(months) + 1)

    headers = ['Account', 'Account Name']
    headers += [f'Adjusted {b}' for b in building_codes] + ['Adjusted Total']
    headers += [f'As-Coded {b}' for b in building_codes] + ['As-Coded Total']
    headers += [f'Variance {b}' for b in building_codes]
    ws.append(headers)
    _style_header(ws, len(headers))

    for account_code, account_name in accounts:
        row_idx = ws.max_row + 1
        row = [account_code, account_name]
        for b in building_codes:
            f = (f"=SUMIFS('Summary (Adjusted)'!${pivot_total_col}:${pivot_total_col},"
                 f"'Summary (Adjusted)'!$A:$A,$A{row_idx},'Summary (Adjusted)'!$C:$C,\"{b}\")")
            row.append(f)
        row.append(f"=SUM({get_column_letter(3)}{row_idx}:{get_column_letter(2+len(building_codes))}{row_idx})")

        for b in building_codes:
            f = (f"=SUMIFS(Summary!${pivot_total_col}:${pivot_total_col},"
                 f"Summary!$A:$A,$A{row_idx},Summary!$C:$C,\"{b}\")")
            row.append(f)
        row.append(f"=SUM({get_column_letter(4+len(building_codes))}{row_idx}:{get_column_letter(3+2*len(building_codes))}{row_idx})")

        for i, b in enumerate(building_codes):
            adj_letter = get_column_letter(3 + i)
            ascoded_letter = get_column_letter(4 + len(building_codes) + i)
            row.append(f"={adj_letter}{row_idx}-{ascoded_letter}{row_idx}")

        ws.append(row)

    for r in range(2, ws.max_row + 1):
        for c in range(1, len(headers) + 1):
            ws.cell(row=r, column=c).font = _BODY_FONT

    ws.column_dimensions['A'].width = 10
    ws.column_dimensions['B'].width = 26
    for c in range(3, len(headers) + 1):
        ws.column_dimensions[get_column_letter(c)].width = 15
    ws.freeze_panes = 'C2'
    return ws


def generate_true_up_workbook(
    transactions: list,
    adjustments: List[AdjustmentLine],
    cfg: PropertyConfig,
    output_path: str,
) -> str:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    consolidated_ws, last_row_count = build_consolidated_sheet(wb, transactions, adjustments)
    last_data_row = last_row_count  # row 1 is header, data rows are 2..(1+count)

    accounts = sorted({(t.account_code, t.account_name) for t in transactions})
    months = _distinct_months(transactions, adjustments)

    build_pivot_sheet(wb, 'Summary', cfg, accounts, months, last_data_row, source_filter='GL')
    build_pivot_sheet(wb, 'Summary (Adjusted)', cfg, accounts, months, last_data_row, source_filter=None)
    build_building_summary_sheet(wb, cfg, accounts, months)

    wb.move_sheet('Consolidated', offset=-len(wb.sheetnames))
    wb.save(output_path)
    return output_path
