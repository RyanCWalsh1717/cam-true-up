"""Chart-of-accounts answers, variable-share gross-up, period bucketing and the MRI GL path.

    python -m pytest tests/test_chart_map.py -q
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import date
from types import SimpleNamespace

import openpyxl
import yaml

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(ROOT, "pipeline"))

from parsers.mri_gl import looks_like_mri, parse_mri_gl  # noqa: E402
from recon import account_map, pool as poolmod  # noqa: E402
from recon.reconcile import Inputs, reconcile_tenant  # noqa: E402
from recon.terms import read_terms  # noqa: E402

from test_tenant_recon import P, lease, pool  # noqa: E402


class Proposals(unittest.TestCase):
    def test_mri_operating_accounts_are_not_excluded_by_number(self):
        self.assertEqual(account_map.propose("50300000", "Cleaning Gen. Contract", None).pool, "opex")
        self.assertEqual(account_map.propose("61100000", "Administrative Payroll", None).pool, "opex")
        self.assertEqual(account_map.propose("68100000", "Mortgage Interest", None).exclusion, "debt_service")

    def test_mri_non_escalatable_and_entity_costs(self):
        self.assertEqual(account_map.propose("62501000", "Admin - Non-Escl", None).pool, "excluded")
        self.assertEqual(account_map.propose("64101000", "Other Expenses-Non Esc", None).pool, "excluded")
        self.assertEqual(account_map.propose("61610000", "Fund Legal", None).exclusion, "landlord_entity_costs")
        self.assertEqual(account_map.propose("52950000", "Work Order Offset", None).pool, "separately_billed")
        self.assertEqual(account_map.propose("60300000", "RE Tax Consulting Fees", None).pool, "taxes")

    def test_yardi_rule_unchanged(self):
        self.assertEqual(account_map.propose("615110", "RM-Pay/Wages", None).pool, "opex")
        self.assertEqual(account_map.propose("801110", "Interest Expense", None).pool, "excluded")


class Answers(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.dir, "coa"))
        os.makedirs(os.path.join(self.dir, "prop"))
        with open(os.path.join(self.dir, "coa", "properties.yaml"), "w") as f:
            yaml.safe_dump({"prop": "chartx"}, f)
        with open(os.path.join(self.dir, "coa", "chartx.yaml"), "w") as f:
            yaml.safe_dump({"613110": {"pool": "opex", "cap_category": "utilities", "evidence": "chart says"},
                            "633110": {"pool": "excluded", "confirmed_by": "RW", "confirmed_on": "2026-12-01"}}, f)
        with open(os.path.join(self.dir, "prop", "account_map.yaml"), "w") as f:
            yaml.safe_dump({"613110": {"variable_pct": 0.6, "evidence": "Kardin 60%"}}, f)

    def test_chart_then_property_and_who_confirmed(self):
        ans = account_map.load_for("prop", data_dir=self.dir)
        self.assertEqual(ans["613110"]["variable_pct"], 0.6)
        self.assertIn("chart says", ans["613110"]["evidence"])
        self.assertIn("Kardin 60%", ans["613110"]["evidence"])
        m = account_map.build(pool().lines, ans)
        self.assertFalse(m["613110"].confirmed)                 # evidence alone is a proposal
        self.assertTrue(m["613110"].why.startswith("proposed from evidence"))
        self.assertAlmostEqual(m["613110"].variable_share, 0.6)
        self.assertTrue(m["633110"].confirmed)                  # named confirmer
        self.assertEqual(m["633110"].pool, "excluded")

    def test_unlisted_property_has_no_chart(self):
        self.assertIsNone(account_map.chart_for("nowhere", data_dir=self.dir))
        self.assertEqual(account_map.load_for("nowhere", data_dir=self.dir), {})

    def test_yaml_round_trip_keeps_variable_pct(self):
        m = account_map.build(pool().lines, account_map.load_for("prop", data_dir=self.dir))
        y = yaml.safe_load(account_map.to_yaml(m, "RW", "2026-12-01"))
        self.assertEqual(y["613110"]["variable_pct"], 0.6)
        self.assertEqual(y["613110"]["confirmed_by"], "RW")

    def test_repo_charts_load(self):
        for chart in ("grp_yardi", "mri_275grove"):
            ans = account_map.load_confirmed(os.path.join(account_map.DATA_DIR, "coa", f"{chart}.yaml"))
            self.assertGreater(len(ans), 40, chart)
            self.assertTrue(all(v.get("evidence") for v in ans.values()), chart)
        self.assertEqual(account_map.chart_for("tcam"), "grp_yardi")
        self.assertEqual(account_map.chart_for("275grove"), "mri_275grove")


class GrossUpShare(unittest.TestCase):
    def test_only_the_variable_part_is_grossed_up(self):
        body = lease(opex={"opex_structure": P("triple_net"),
                           "gross_up": P({"occupancy_pct": 95.0, "variable_costs_only": True})})
        p = pool()
        full = account_map.build(p.lines, {"613110": {"variable": True}, "610110": {"variable": False},
                                           "637130": {"variable": False}})
        part = account_map.build(p.lines, {"613110": {"variable_pct": 0.6}, "610110": {"variable": False},
                                           "637130": {"variable": False}})
        inp = Inputs(occupancy_pct={2025: 76.0})
        r_full = reconcile_tenant(read_terms(body), p, full, inp)
        r_part = reconcile_tenant(read_terms(body), p, part, inp)
        add_full = sum(s.amount for s in r_full.opex.steps if s.label.startswith("Gross-up"))
        add_part = sum(s.amount for s in r_part.opex.steps if s.label.startswith("Gross-up"))
        self.assertAlmostEqual(add_full, 200_000 * (95 / 76 - 1), places=2)
        self.assertAlmostEqual(add_part, 0.6 * 200_000 * (95 / 76 - 1), places=2)
        step = next(s for s in r_part.opex.steps if s.label.startswith("Gross-up"))
        self.assertIn("613110 60%", step.how)


class Periods(unittest.TestCase):
    def test_gl_buckets_by_accounting_period_not_date(self):
        T = SimpleNamespace
        txns = [T(account_code="615110", account_name="RM-Pay/Wages", date=date(2024, 12, 20), period="Jan-2025",
                  net_amount=100.0, entity="tcam-1"),
                T(account_code="615110", account_name="RM-Pay/Wages", date=date(2025, 12, 31), period="Jan-2026",
                  net_amount=50.0, entity="tcam-1"),
                T(account_code="615110", account_name="RM-Pay/Wages", date=date(2025, 3, 5), period=None,
                  net_amount=10.0, entity="tcam-1")]
        gl = SimpleNamespace(all_transactions=txns, metadata=SimpleNamespace(source_file="x.xlsx", period="2025"))
        p = poolmod.from_gl(gl, 2025)
        ln = p.line("615110")
        self.assertAlmostEqual(ln.amount, 110.0)          # Dec-2024-dated line posted to Jan-2025 counts; Jan-2026 not
        self.assertAlmostEqual(ln.months[0], 100.0)
        self.assertAlmostEqual(ln.months[2], 10.0)        # no period -> its date


class MriGl(unittest.TestCase):
    def _file(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "BREA_GENLEDG"
        rows = [
            [None] * 13,
            ["Database:", "Q1", None, None, None, None, None, "General Ledger", None, None, None, "Page:", 1],
            ["ENTITY:", "F56060", None, None, None, None, None, "Production", None, None, None, "Date:", None],
            [None, None, None, None, None, None, None, "275 Grove Street", None, None, None, "Time:", None],
            [None] * 13,
            ["Accrual", None, None, None, None, None, None, "01/24 - 12/24", None, None, None, None, None],
            ["Account", None, None, "Entry", None, None, "Site", "Job", None, None, None, None, None],
            ["Entity", "Period", None, "Date", "Src", "Reference", "Id", "Code", "Dept", "Description", "Debit",
             "Credit", "Balance"],
            ["50300000", None, None, "Cleaning Gen. Contract", None, None, None, None, None, "Balance Forward", None,
             None, 0],
            ["F56060", "01/24", None, date(2023, 12, 28), "AP", "149386", "J6", None, None, "UG2 Dec", 768, 0, 768],
            [None, None, None, None, None, None, None, None, None, "second description line", None, None, None],
            ["F56060", "02/24", None, date(2024, 2, 8), "AP", "149999", "J6", None, None, "UG2 Jan", 1000, 0, 1768],
            ["50300000 - Cleaning Gen. Contract  (Continued)"] + [None] * 12,
            ["F56060", "02/24", None, date(2024, 2, 9), "GJ", "777", "J6", None, None, "reverse", 0, 200, 1568],
            [None, None, None, None, None, None, None, None, "** Account Totals", None, 1768, 200, 1568],
            ["10200000", None, None, "Cash - Local Deposit Act", None, None, None, None, None, "Balance Forward",
             None, None, 5000],
            ["F56060", "01/24", None, date(2024, 1, 3), "CM", "1", "J6", None, None, "receipt", 50, 0, 5050],
            [None, None, None, None, None, None, None, None, "** Account Totals", None, 50, 0, 5050],
        ]
        for r in rows:
            ws.append(r)
        path = os.path.join(tempfile.mkdtemp(), "mri.xlsx")
        wb.save(path)
        return path

    def test_parse_and_pool(self):
        path = self._file()
        self.assertTrue(looks_like_mri(path))
        g = parse_mri_gl(path)
        self.assertEqual(g.validation["status"], "PASS", g.validation["warnings"])
        self.assertEqual(g.metadata.property_name, "275 Grove Street")
        self.assertEqual(g.metadata.period, "01/24 - 12/24")
        acct = next(a for a in g.accounts if a.account_code == "50300000")
        self.assertEqual(len(acct.transactions), 3)          # the '(Continued)' header did not start a new account
        self.assertAlmostEqual(acct.net_change, 1568.0)
        p = poolmod.from_gl_file(path, 2024)
        self.assertEqual([ln.account for ln in p.lines], ["50300000"])   # cash (1xxxxxxx) left out
        self.assertAlmostEqual(p.line("50300000").amount, 1568.0)        # 12/28/2023 invoice in period 01/24 counts
        self.assertAlmostEqual(p.line("50300000").months[1], 800.0)


if __name__ == "__main__":
    unittest.main()
