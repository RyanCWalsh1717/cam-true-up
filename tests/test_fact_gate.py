"""The fact gate on the tenant reconciliation (recon/fact_gate.py, terms.apply_gate): made-up lease records and a
made-up gate for every rule. Uses grp_records.usable when it can be found (GRP_RECORDS_SRC, or the grp-records clones
beside this repo); without it only the "module missing" rules run.

    python -m pytest tests/test_fact_gate.py -q
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "tests"))
for _p in (os.environ.get("GRP_RECORDS_SRC"), Path.home() / ".claude" / "grp-records-factcheck" / "src",
           ROOT.parent / "grp-records-factcheck" / "src"):
    if _p and (Path(_p) / "grp_records" / "usable.py").exists():
        sys.path.insert(0, str(_p))
        break

from recon import account_map, capital, dates, fact_gate  # noqa: E402
from recon.reconcile import Inputs, property_check, reconcile_tenant  # noqa: E402
from recon.terms import read_terms  # noqa: E402
from test_tenant_recon import lease, pool  # noqa: E402

USABLE = fact_gate._lib()
WHY = "its quote is not in the document"
Y = (date(2025, 1, 1), date(2025, 12, 31))


def cap_opex():
    return {"opex_structure": {"value": "triple_net", "section": "§5"}, "excluded_costs": ["marketing_costs"],
            "controllable_expense_cap": {"value": {"cap_pct": 5.0, "compounding": "cumulative_compounding",
                                                   "base_year_number": 2024}, "section": "§5.4"}}


def run(body, gate, inp=None):
    p = pool()
    return reconcile_tenant(read_terms(body, gate), p, account_map.build(p.lines),
                            inp or Inputs(other_pools={2024: pool(2024, 0.9)}))


class Declared(unittest.TestCase):
    def test_facts_used(self):
        self.assertTrue(fact_gate.used("proportionate_shares[2].pct"))
        self.assertTrue(fact_gate.used("opex.controllable_expense_cap"))
        self.assertTrue(fact_gate.used("opex.management_fee.fee_pct"))
        self.assertTrue(fact_gate.used("opex.excluded_costs"))
        self.assertFalse(fact_gate.used("parties_premises.landlord.landlord_entity"))


class ModuleMissing(unittest.TestCase):
    def test_off_and_says_so(self):
        real = fact_gate._lib
        fact_gate._lib = lambda: None
        try:
            g = fact_gate.load()
        finally:
            fact_gate._lib = real
        self.assertFalse(g.on)
        self.assertEqual(g.status_line(), fact_gate.NOT_ON_SERVER)
        a, b = run(lease(), None), run(lease(), g)
        self.assertEqual((a.status, a.opex.tenant_amount), (b.status, b.opex.tenant_amount))

    def test_failed_build_writes_nothing(self):
        self.assertIsNone(fact_gate.build_and_write("not-a-db://x", [lease()]))


@unittest.skipIf(USABLE is None, "grp_records.usable not found (set GRP_RECORDS_SRC)")
class Gate(unittest.TestCase):
    PATHS = ["critical_dates.commencement_date", "critical_dates.expiration_date_canonical", "opex.opex_structure",
             "opex.excluded_costs", "opex.controllable_expense_cap.cap_pct", "opex.controllable_expense_cap.compounding",
             "opex.controllable_expense_cap.base_year_number", "proportionate_shares[0].pct",
             "proportionate_shares[0].purposes", "parties_premises.premises_total_rsf",
             "parties_premises.stipulated_rentable_areas[0].rsf", "taxes.tax_structure"]

    def gate(self, blocked=None, mode="enforce", lid="acme_test"):
        blocked = blocked or {}
        rg = USABLE.RecordGate("lease", lid, "stamp",
                               usable={p: "verified|quote found" for p in self.PATHS if p not in blocked},
                               unusable={p: ["quote_not_found", w] for p, w in blocked.items()})
        g = USABLE.Gate(built_at="2026-12-01T09:00:00", records={f"lease/{lid}": rg})
        return fact_gate.AppGate(g, lib=USABLE, mode=mode)

    def test_usable_passes_through(self):
        a, b = run(lease(opex=cap_opex()), None), run(lease(opex=cap_opex()), self.gate())
        self.assertEqual((a.status, a.opex.tenant_amount, a.taxes.tenant_amount),
                         (b.status, b.opex.tenant_amount, b.taxes.tenant_amount))
        self.assertFalse(b.opex.waiting)

    def test_blocked_cap_is_not_no_cap(self):
        r = run(lease(opex=cap_opex()), self.gate({"opex.controllable_expense_cap.cap_pct": WHY}))
        self.assertIsNone(r.opex.tenant_amount)
        self.assertIsNone(r.opex.balance)
        self.assertEqual(r.status, "waiting on confirmation")
        self.assertIn("the controllable-expense cap", r.opex.skipped[0])
        self.assertIn(WHY, r.status_why)
        self.assertIsNotNone(r.taxes.tenant_amount)      # taxes don't rest on the cap

    def test_blocked_share_never_bills_zero_or_areas(self):
        inp = Inputs(yardi_area={"acme_test": 10000.0}, yardi_building_rsf=100000.0)
        r = run(lease(), self.gate({"proportionate_shares[0].pct": WHY}), inp)
        self.assertIsNone(r.opex.share)                  # not swapped for the Yardi-area share
        self.assertIsNone(r.opex.tenant_amount)
        self.assertIsNone(r.taxes.tenant_amount)
        self.assertTrue(any("not worked out from areas instead" in f for f in r.flags))
        self.assertIn("proportionate share", r.opex.waiting[0])

    def test_blocked_exclusions(self):
        r = run(lease(), self.gate({"opex.excluded_costs": WHY}))
        self.assertIsNone(r.opex.tenant_amount)
        self.assertIn("the exclusion list", r.opex.waiting[0])

    def test_grace_keeps_and_labels(self):
        a = run(lease(opex=cap_opex()), None)
        r = run(lease(opex=cap_opex()), self.gate({"opex.controllable_expense_cap.cap_pct": WHY}, "grace:2099-12-31"))
        self.assertEqual(r.opex.tenant_amount, a.opex.tenant_amount)
        self.assertEqual(r.status, a.status)
        self.assertTrue(any("grace period" in f for f in r.flags))

    def test_off_changes_nothing(self):
        a = run(lease(opex=cap_opex()), None)
        g = self.gate({"opex.controllable_expense_cap.cap_pct": WHY}, "off")
        r = run(lease(opex=cap_opex()), g)
        self.assertEqual((r.status, r.opex.tenant_amount, r.flags), (a.status, a.opex.tenant_amount, a.flags))
        self.assertIn("off", g.status_line())

    def test_not_judged_waits(self):
        g = fact_gate.AppGate(USABLE.Gate.load(Path(tempfile.mkdtemp()) / "none"), lib=USABLE, mode="enforce")
        r = run(lease(), g)
        self.assertEqual(r.status, "waiting on confirmation")
        self.assertIn("not been judged", r.status_why)

    def test_property_check_says_who_is_left_out(self):
        p = pool()
        r = run(lease(), self.gate({"proportionate_shares[0].pct": WHY}))
        self.assertTrue(any("not worked out because lease terms" in n for n in property_check([r], p).notes))

    def test_terms_table_and_capital(self):
        g = self.gate({"opex.controllable_expense_cap.cap_pct": WHY, "opex.excluded_costs": WHY})
        t = read_terms(lease(opex=cap_opex()), g)
        row = dates.terms_table([t])[0]
        self.assertTrue(row["Cap"].startswith("Not confirmed"))
        item = capital.CapitalItem("Roof", 100000.0, "capital_improvements_general", date(2025, 6, 30), 20.0)
        a = capital.check(item, t, Inputs(), 2025)
        self.assertEqual(a.answer, "a person decides")
        self.assertIn("Not answered", a.why[0])

    def test_build_with_db_then_load(self):
        from grp_records.db import DB
        d = Path(tempfile.mkdtemp())
        url = "sqlite:///" + str(d / "s.db").replace("\\", "/")
        db = DB(url)
        db.create_tables()
        db.close()
        self.assertIsNotNone(fact_gate.build_and_write(url, [lease()], d / "gate"))
        g = fact_gate.load(d / "gate")
        self.assertEqual(g.gate.status("lease", "acme_test", "proportionate_shares[0].pct").how, "not_checked")


if __name__ == "__main__":
    unittest.main()
