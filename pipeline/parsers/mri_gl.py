"""
MRI General Ledger Parser
==========================
Reads an MRI "General Ledger" report saved to Excel (sheet BREA_GENLEDG / MRI_GENLEDG; e.g. 275 Grove) into the
same GLTransaction / GLParseResult shapes as parsers/yardi_gl.py, so the rest of the app treats both the same.

Layout:
  - page headers repeat ("Database:", "Accrual", "Account | Entry | Site | Job", "Entity | Period | ...")
  - an account starts with a row: A = 8-digit account, D = account name, J = 'Balance Forward', M = balance
    (a page break may repeat it as "50300000 - Cleaning Gen. Contract  (Continued)")
  - transaction rows: A = entity (e.g. F56060), B = period 'MM/YY', D = date, E = source, F = reference, G = id,
    H = job, I = dept, J = description, K = debit, L = credit, M = running balance
  - a second description line sits alone in J (skipped)
  - each account ends with I = '** Account Totals', K/L/M = debits, credits, net (used to validate)
"""

from __future__ import annotations

import os
import re
from datetime import datetime, date

import openpyxl

from .yardi_gl import GLAccount, GLMetadata, GLParseResult, GLTransaction, _safe_float, _safe_str

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_ACCT_RE = re.compile(r"^(\d{8})(?:\s*-\s*(.+?)\s*\(Continued\))?$")


def _period(raw) -> str | None:
    """'01/24' -> 'Jan-2024'."""
    s = _safe_str(raw)
    m = re.fullmatch(r"(\d{1,2})/(\d{2,4})", s)
    if not m:
        return s or None
    mo, yr = int(m.group(1)), int(m.group(2))
    yr = yr + 2000 if yr < 100 else yr
    return f"{_MONTHS[mo - 1]}-{yr}" if 1 <= mo <= 12 else s


def parse_mri_gl(filepath: str) -> GLParseResult:
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    meta = GLMetadata(property_code="", property_name="", period="", book="", source_file=os.path.basename(filepath),
                      parsed_at=datetime.now().isoformat())
    accounts: list[GLAccount] = []
    all_txns: list[GLTransaction] = []
    warnings: list[str] = []
    cur: GLAccount | None = None
    entities: list[str] = []

    for row_num, row in enumerate(ws.iter_rows(min_row=1, max_col=13, values_only=True), 1):
        a, b, d, e, f, g, i, j, k, l, m = (row[0], row[1], row[3], row[4], row[5], row[6], row[8], row[9], row[10],
                                           row[11], row[12])
        sa = _safe_str(a)
        # header bits: property name sits in H on page headers; period range on the 'Accrual' line
        if sa == "Accrual" and row[7] and not meta.period:
            meta.period = _safe_str(row[7])
            meta.book = "Accrual"
            continue
        if sa in ("ENTITY:",) and row[1]:
            meta.property_code = _safe_str(row[1])
            continue
        if not meta.property_name and _safe_str(row[11]) == "Time:" and row[7]:
            meta.property_name = _safe_str(row[7])   # page header: H = property name on the 'Time:' line

        acct_m = _ACCT_RE.match(sa)
        if acct_m and (d or acct_m.group(2)):
            code = acct_m.group(1)
            if cur is not None and cur.account_code == code:
                continue  # "(Continued)" after a page break
            name = _safe_str(d) or _safe_str(acct_m.group(2))
            cur = GLAccount(code, name, _safe_float(m), 0.0, 0.0, 0.0, 0.0, [])
            accounts.append(cur)
            continue

        if _safe_str(i).startswith("** Account Totals") and cur is not None:
            cur.total_debits = round(sum(t.debit for t in cur.transactions), 2)
            cur.total_credits = round(sum(t.credit for t in cur.transactions), 2)
            cur.net_change = round(cur.total_debits - cur.total_credits, 2)
            cur.ending_balance = round(cur.beginning_balance + cur.net_change, 2)
            if abs(_safe_float(k) - cur.total_debits) > 0.01 or abs(_safe_float(l) - cur.total_credits) > 0.01:
                warnings.append(f"Account {cur.account_code}: parsed debits/credits {cur.total_debits:,.2f}/"
                                f"{cur.total_credits:,.2f} vs report totals {_safe_float(k):,.2f}/{_safe_float(l):,.2f}")
            continue

        # transaction: entity code in A, period in B, an amount in K or L
        if cur is not None and sa and b is not None and (k is not None or l is not None) and not acct_m \
                and sa not in ("Entity", "Account", "Database:", "ENTITY:"):
            ent = sa.lower()
            if ent not in entities:
                entities.append(ent)
            dt = d.date() if isinstance(d, datetime) else (d if isinstance(d, date) else None)
            t = GLTransaction(account_code=cur.account_code, account_name=cur.account_name, date=dt,
                              period=_period(b), description=_safe_str(j), control=_safe_str(e), reference=_safe_str(f),
                              debit=_safe_float(k), credit=_safe_float(l), balance=_safe_float(m), remarks="",
                              row_number=row_num, entity=ent)
            cur.transactions.append(t)
            all_txns.append(t)

    wb.close()
    meta.entities = entities
    total_d = round(sum(a.total_debits for a in accounts), 2)
    total_c = round(sum(a.total_credits for a in accounts), 2)
    validation = {"status": "PASS" if not warnings else "WARNINGS", "gl_balanced": abs(total_d - total_c) < 0.01,
                  "total_debits": total_d, "total_credits": total_c, "accounts_parsed": len(accounts),
                  "transactions_parsed": len(all_txns), "unbalanced_accounts": 0, "warnings": warnings}
    return GLParseResult(metadata=meta, accounts=accounts, all_transactions=all_txns, validation=validation)


def looks_like_mri(filepath: str) -> bool:
    """True when the workbook is an MRI General Ledger report."""
    try:
        wb = openpyxl.load_workbook(filepath, read_only=True)
        name = wb.sheetnames[0].upper()
        wb.close()
        return "GENLEDG" in name
    except Exception:
        return False
