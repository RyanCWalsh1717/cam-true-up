"""Per-tenant reconciliation: every rule on made-up records, then a run over the real Rev Labs record copies.

    python -m pytest tests/test_tenant_recon.py -q
"""
from __future__ import annotations

import io
import os
import sys
import unittest
from datetime import date
from types import SimpleNamespace

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(ROOT, "pipeline"))

from recon import account_map, capital, dates, pool as poolmod, records, statements  # noqa: E402
from recon.reconcile import (Inputs, accrual, billed_fraction, property_check, reconcile_tenant,  # noqa: E402
                             share_for)
from recon.terms import read_terms  # noqa: E402


def P(value, section="§1", status="active"):
    return {"value": value, "section": section, "status": status}


def lease(**kw) -> dict:
    """A made-up lease body in the lease master's shape."""
    b = {
        "lease_id": kw.get("lease_id", "acme_test"), "property_id": "testprop", "lifecycle_status": "active",
        "parties_premises": {
            "tenant": {"tenant_entity": P(kw.get("tenant", "Acme Bio, Inc."))},
            "yardi_lease_id": P(kw.get("yardi", "t0000001")),
            "premises_total_rsf": P(kw.get("rsf", 10000.0)),
            "stipulated_rentable_areas": [{"scope": "building", "rsf": kw.get("bld", 100000.0), "section": "§2.1",
                                           "status": "active"}],
        },
        "critical_dates": {"commencement_date": P(kw.get("start", "2020-01-01")),
                           "expiration_date_canonical": P(kw.get("end", "2030-12-31"))},
        "proportionate_shares": kw.get("shares", [{"purposes": ["operating_expenses", "taxes"], "pct": 10.0,
                                                   "section": "§1.1", "status": "active"}]),
        "opex": kw.get("opex", {"opex_structure": P("triple_net"), "excluded_costs": ["marketing_costs"]}),
        "taxes": kw.get("taxes", {"tax_structure": P("triple_net")}),
    }
    return b


def pool(year=2025, scale=1.0, revenue=1_000_000.0) -> poolmod.Pool:
    R = "OPERATING EXPENSES - RECOVERABLE"
    lines = [
        poolmod.PoolLine("610110", "Cleaning-Contract Svc", 100_000 * scale, [100_000 * scale / 12] * 12, R),
        poolmod.PoolLine("613110", "Utilities-Electricity", 200_000 * scale, [200_000 * scale / 12] * 12, R),
        poolmod.PoolLine("633110", "Landscaping Exterior-Contract Svc", 50_000 * scale, [50_000 * scale / 12] * 12, R),
        poolmod.PoolLine("637130", "Admin-Management Fees", 40_000 * scale, [40_000 * scale / 12] * 12, R),
        poolmod.PoolLine("637510", "Admin-Marketing", 10_000 * scale, [10_000 * scale / 12] * 12, R),
        poolmod.PoolLine("641110", "Real Estate Taxes", 300_000 * scale, [300_000 * scale / 12] * 12, R),
        poolmod.PoolLine("613115", "Tenant Electric Reimbursement", 5_000, None, R),
        poolmod.PoolLine("680110", "NR-Prof Fees-Legal", 7_000, None, "OPERATING EXPENSES - NON RECOVERABLE"),
    ]
    return poolmod.Pool(year, lines, "test pool", revenue, {}, {"440100 Recovery - Operating Expense": 35_000.0})


def run(body, p=None, inp=None, **kw):
    p = p or pool()
    amap = account_map.build(p.lines)
    return reconcile_tenant(read_terms(body), p, amap, inp or Inputs(), **kw)


class Terms(unittest.TestCase):
    def test_stated_and_not_stated(self):
        t = read_terms(lease())
        self.assertEqual(t.tenant, "Acme Bio, Inc.")
        self.assertTrue(t.opex_structure.stated)
        self.assertFalse(t.gross_up.known)
        self.assertEqual(t.gross_up.show(), "not stated")

    def test_superseded_value_is_not_used(self):
        b = lease(opex={"opex_structure": P("base_year", status="superseded")})
        self.assertIsNone(read_terms(b).opex_structure.value)

    def test_computed_rent_commencement(self):
        b = lease()
        b["critical_dates"]["rent_commencement_date"] = P({"anchor": "commencement_date", "duration_value": 2,
                                                           "duration_unit": "months", "direction": "after"})
        t = read_terms(b)
        self.assertEqual(t.rent_commencement.value, date(2020, 3, 1))
        self.assertIn("worked out", t.rent_commencement.how)


class Shares(unittest.TestCase):
    Y = (date(2025, 1, 1), date(2025, 12, 31))

    def test_stated_pct(self):
        s = read_terms(lease()).share_for("operating_expenses", *self.Y)
        self.assertEqual((s.pct, s.how), (10.0, "stated"))

    def test_worked_out_from_stated_rsf(self):
        s = read_terms(lease(shares=[{"purposes": [], "numerator_rsf": 5000, "denominator_rsf": 50000}])) \
            .share_for("taxes", *self.Y)
        self.assertAlmostEqual(s.pct, 10.0)
        self.assertIn("worked out", s.how)

    def test_purpose_specific_beats_general_and_superseded_skipped(self):
        sh = [{"purposes": [], "pct": 9.0}, {"purposes": ["taxes"], "pct": 12.0},
              {"purposes": ["taxes"], "pct": 99.0, "status": "superseded"}]
        self.assertEqual(read_terms(lease(shares=sh)).share_for("taxes", *self.Y).pct, 12.0)

    def test_effective_dates(self):
        sh = [{"purposes": ["operating_expenses"], "pct": 8.0, "effective_end": "2024-06-30"},
              {"purposes": ["operating_expenses"], "pct": 11.0, "effective_start": "2024-07-01"}]
        self.assertEqual(read_terms(lease(shares=sh)).share_for("operating_expenses", *self.Y).pct, 11.0)

    def test_several_undated_shares_flagged(self):
        sh = [{"purposes": ["operating_expenses"], "pct": 8.0, "period_description": "initially"},
              {"purposes": ["operating_expenses"], "pct": 11.0, "period_description": "from the First Amendment"}]
        s = read_terms(lease(shares=sh)).share_for("operating_expenses", *self.Y)
        self.assertEqual(s.pct, 11.0)
        self.assertTrue(any("More than one" in f for f in s.flags))

    def test_fallback_yardi_area_and_lease_difference_flagged(self):
        t = read_terms(lease(shares=[], rsf=10000.0, bld=100500.0))
        inp = Inputs(yardi_area={"acme_test": 10000.0}, yardi_building_rsf=100000.0)
        s, flags = share_for(t, "operating_expenses", *self.Y, inp)
        self.assertAlmostEqual(s.pct, 10.0)
        self.assertIn("Yardi", s.how)
        self.assertTrue(any("100,500" in f for f in flags))

    def test_fallback_lease_areas_then_none(self):
        t = read_terms(lease(shares=[], rsf=10000.0, bld=80000.0))
        s, _ = share_for(t, "operating_expenses", *self.Y, Inputs())
        self.assertAlmostEqual(s.pct, 12.5)
        b = lease(shares=[])
        b["parties_premises"]["stipulated_rentable_areas"] = []
        s, flags = share_for(read_terms(b), "operating_expenses", *self.Y, Inputs())
        self.assertIsNone(s)
        self.assertTrue(flags)


class Period(unittest.TestCase):
    Y = (date(2025, 1, 1), date(2025, 12, 31))

    def test_full_partial_and_outside(self):
        self.assertEqual(billed_fraction(read_terms(lease()), *self.Y)[0], 1.0)
        f, how = billed_fraction(read_terms(lease(start="2025-07-01")), *self.Y)
        self.assertAlmostEqual(f, 184 / 365)
        self.assertIn("worked out", how)
        f, how = billed_fraction(read_terms(lease(end="2025-03-31")), *self.Y)
        self.assertAlmostEqual(f, 90 / 365)
        self.assertEqual(billed_fraction(read_terms(lease(end="2024-12-31")), *self.Y)[0], 0.0)

    def test_stated_additional_rent_start_wins(self):
        b = lease(start="2025-01-01")
        b["opex"]["additional_rent_commencement"] = [P({"trigger": "fixed_date", "start_date": "2025-04-01"})]
        f, how = billed_fraction(read_terms(b), *self.Y)
        self.assertAlmostEqual(f, 275 / 365)
        self.assertIn("stated", how)


class AccountMap(unittest.TestCase):
    def test_proposals(self):
        m = account_map.build(pool().lines)
        self.assertEqual(m["610110"].pool, "opex")
        self.assertTrue(m["610110"].variable)
        self.assertEqual(m["613110"].cap_category, "utilities")
        self.assertEqual(m["641110"].pool, "taxes")
        self.assertEqual(m["613115"].pool, "separately_billed")
        self.assertEqual(m["680110"].pool, "excluded")
        self.assertEqual(m["637510"].exclusion, "marketing_costs")
        self.assertFalse(m["633110"].variable)
        self.assertTrue(all(not x.confirmed and x.why.startswith("proposed") for x in m.values()))

    def test_confirmed_overrides_and_yaml_round_trip(self):
        m = account_map.build(pool().lines, {"633110": {"pool": "excluded", "confirmed_by": "RW"}})
        self.assertEqual(m["633110"].pool, "excluded")
        self.assertTrue(m["633110"].confirmed)
        import yaml
        y = yaml.safe_load(account_map.to_yaml(m, "RW", "2026-12-01"))
        self.assertEqual(y["633110"]["pool"], "excluded")

    def test_no_section_uses_account_number(self):
        self.assertEqual(account_map.propose("615110", "RM-Pay/Wages", None).pool, "opex")
        self.assertEqual(account_map.propose("801110", "Interest Expense", None).pool, "excluded")


class Opex(unittest.TestCase):
    def test_exclusion_listed_is_removed_and_unlisted_flagged(self):
        r = run(lease())
        # pool: 100k + 200k + 50k + 40k = 390k (marketing out, tenant electric billed directly)
        self.assertAlmostEqual(r.opex.pool_after, 390_000)
        self.assertAlmostEqual(r.opex.tenant_amount, 39_000)
        r2 = run(lease(opex={"opex_structure": P("triple_net"), "excluded_costs": []}))
        self.assertAlmostEqual(r2.opex.pool_after, 400_000)
        self.assertTrue(any("does not name" in ln.note for ln in r2.opex.lines if ln.account == "637510"))

    def test_management_fee_over_rate_on_opex(self):
        o = {"opex_structure": P("triple_net"), "excluded_costs": ["marketing_costs"],
             "management_fee": P({"fee_pct": 5.0, "form": "cap", "bases": ["operating_expenses"],
                                  "charged_as": "inside_opex"})}
        r = run(lease(opex=o))
        # allowed = 5% x 350k = 17.5k; booked 40k -> 22.5k out
        self.assertAlmostEqual(r.opex.pool_after, 390_000 - 22_500)
        self.assertTrue(any("Management fee above" in s.label for s in r.opex.steps))

    def test_management_fee_on_gross_revenues_within(self):
        o = {"opex_structure": P("triple_net"), "management_fee": P({"fee_pct": 5.0, "bases": ["gross_revenues"],
                                                                    "charged_as": "inside_opex"})}
        r = run(lease(opex=o))
        self.assertTrue(any("within" in n for n in r.opex.skipped))

    def test_management_fee_excluded_or_separate(self):
        o = {"opex_structure": P("triple_net"), "management_fee": P({"charged_as": "excluded"})}
        self.assertAlmostEqual(run(lease(opex=o)).opex.pool_after, 360_000)
        o = {"opex_structure": P("triple_net"), "management_fee": P({"fee_pct": 3.0, "bases": ["gross_revenues"],
                                                                    "charged_as": "separate_charge"})}
        r = run(lease(opex=o))
        self.assertAlmostEqual(r.opex.pool_after, 360_000)
        self.assertTrue(any("own charge" in n for n in r.opex.skipped))

    def test_gross_up_variable_only(self):
        o = {"opex_structure": P("triple_net"), "excluded_costs": ["marketing_costs"],
             "gross_up": P({"occupancy_pct": 95.0, "variable_costs_only": True})}
        r = run(lease(opex=o), inp=Inputs(occupancy_pct={2025: 76.0}))
        # variable: cleaning 100k, electricity 200k, mgmt fee 40k -> x 95/76 -> +85k
        self.assertAlmostEqual(r.opex.pool_after, 390_000 + 340_000 * (95 / 76 - 1))
        r = run(lease(opex=o))
        self.assertTrue(any("occupancy" in n and "not entered" in n for n in r.opex.skipped))
        r = run(lease(opex=o), inp=Inputs(occupancy_pct={2025: 97.0}))
        self.assertAlmostEqual(r.opex.pool_after, 390_000)

    def _cap(self, comp, base="Operating Year 2023"):
        return {"opex_structure": P("triple_net"), "excluded_costs": ["marketing_costs"],
                "controllable_expense_cap": P({"cap_pct": 5.0, "compounding": comp, "base_year": base,
                                               "excluded_categories": ["utilities"]})}

    def test_cap_cumulative_compounding(self):
        inp = Inputs(other_pools={2023: pool(2023, scale=0.8)})
        r = run(lease(opex=self._cap("cumulative_compounding")), inp=inp)
        # controllables 2025 = cleaning 100k + landscaping 50k + fee 40k = 190k; 2023 = 152k; cap = 152k*1.05^2
        limit = 152_000 * 1.05 ** 2
        self.assertAlmostEqual(r.opex.pool_after, 390_000 - (190_000 - limit), places=2)

    def test_cap_non_compounding_and_non_cumulative(self):
        inp = Inputs(other_pools={2023: pool(2023, scale=0.8), 2024: pool(2024, scale=0.9)})
        r = run(lease(opex=self._cap("cumulative_non_compounding")), inp=inp)
        self.assertAlmostEqual(r.opex.pool_after, 390_000 - (190_000 - 152_000 * 1.10), places=2)
        r = run(lease(opex=self._cap("non_cumulative")), inp=inp)
        self.assertAlmostEqual(r.opex.pool_after, 390_000 - (190_000 - 171_000 * 1.05), places=2)

    def test_cap_needs_base_pool_and_first_year(self):
        r = run(lease(opex=self._cap("cumulative_compounding")))
        self.assertTrue(any("not on file" in n for n in r.opex.skipped))
        r = run(lease(opex=self._cap("cumulative_compounding", base="Operating Year 2025")))
        self.assertTrue(any("first capped year" in n for n in r.opex.skipped))

    def test_base_year(self):
        o = {"opex_structure": P("base_year"), "excluded_costs": ["marketing_costs"],
             "recovery_details": {"base_years": [{"category": "opex", "base_year": "2023", "section": "§5"}]}}
        r = run(lease(opex=o), inp=Inputs(other_pools={2023: pool(2023, scale=0.8)}))
        self.assertAlmostEqual(r.opex.billable_pool, 390_000 - 312_000)
        self.assertAlmostEqual(r.opex.tenant_amount, 7_800)
        r = run(lease(opex=o))
        self.assertIsNone(r.opex.tenant_amount)
        self.assertTrue(any("not on file" in n for n in r.opex.skipped))

    def test_taxes_and_tax_base_year(self):
        r = run(lease())
        self.assertAlmostEqual(r.taxes.tenant_amount, 30_000)
        o = {"opex_structure": P("triple_net"),
             "recovery_details": {"base_years": [{"category": "taxes", "base_year": "2023"}]}}
        r = run(lease(opex=o), inp=Inputs(other_pools={2023: pool(2023, scale=0.8)}))
        self.assertAlmostEqual(r.taxes.tenant_amount, 6_000)

    def test_estimates_balance_by_lease_or_yardi_code(self):
        r = run(lease(), inp=Inputs(estimates={"acme_test": {"opex": 40_000, "taxes": 25_000}}))
        self.assertAlmostEqual(r.opex.balance, -1_000)
        self.assertAlmostEqual(r.taxes.balance, 5_000)
        self.assertAlmostEqual(r.balance, 4_000)
        r = run(lease(), inp=Inputs(estimates={"t0000001": {"opex": 39_000}}))
        self.assertAlmostEqual(r.opex.balance, 0)
        self.assertIsNone(r.taxes.balance)

    def test_status(self):
        self.assertEqual(run(lease()).status, "draft")
        b = lease(opex={})
        self.assertEqual(run(b).status, "indicative")
        self.assertEqual(run(lease(end="2024-12-31")).status, "not billed in period")
        self.assertTrue(any("proposal" in f for f in run(lease()).flags))

    def test_quarter_accrual_uses_months(self):
        r = run(lease(), start=date(2025, 1, 1), end=date(2025, 6, 30),
                inp=Inputs(estimates={"acme_test": {"opex": 18_000, "taxes": 15_000}}))
        self.assertAlmostEqual(r.opex.tenant_amount, 19_500)
        rows = accrual([r])
        self.assertAlmostEqual(rows[0]["accrue"], 1_500)

    def test_property_check(self):
        chk = property_check([run(lease())], pool())
        self.assertTrue(any("39,000.00" in n for n in chk.notes))


class Capital(unittest.TestCase):
    O = {"opex_structure": P("triple_net"), "excluded_costs": ["capital_improvements_general"],
         "permitted_capex_in_opex_allowed": P(True, "§9.1(b)"),
         "permitted_capex_categories": ["cost_saving_amortized", "legal_compliance_post_lease"],
         "permitted_capex_amortization": P("useful life per GAAP"),
         "permitted_capex_interest_factor": P("prime plus 1%")}

    def chk(self, item, o=None, **kw):
        b = lease(opex=o if o is not None else self.O, **kw)
        b["critical_dates"]["lease_date"] = P("2019-06-01")
        return capital.check(item, read_terms(b), Inputs(), 2025)

    def test_cost_saving_recoverable_with_share(self):
        a = self.chk(capital.CapitalItem("LED retrofit", 100_000, "cost_saving_amortized", date(2025, 1, 1), 10))
        self.assertEqual(a.answer, "recoverable")
        self.assertAlmostEqual(a.annual_amount, 10_000)
        self.assertAlmostEqual(a.tenant_annual, 1_000)
        self.assertTrue(any("interest" in w for w in a.why))

    def test_interest_rate_entered(self):
        a = self.chk(capital.CapitalItem("x", 100_000, "cost_saving_amortized", None, 10, 6.0))
        self.assertAlmostEqual(a.annual_amount, 100_000 * 0.06 / (1 - 1.06 ** -10), places=2)

    def test_kind_not_permitted(self):
        a = self.chk(capital.CapitalItem("Roof replacement", 500_000, "replacement_or_repair"))
        self.assertEqual(a.answer, "not recoverable")

    def test_compliance_law_date(self):
        a = self.chk(capital.CapitalItem("Sprinkler", 50_000, "legal_compliance_post_lease", None, 15))
        self.assertEqual(a.answer, "a person decides")
        a = self.chk(capital.CapitalItem("Sprinkler", 50_000, "legal_compliance_post_lease", None, 15,
                                         law_effective=date(2018, 1, 1)))
        self.assertEqual(a.answer, "not recoverable")
        a = self.chk(capital.CapitalItem("Sprinkler", 50_000, "legal_compliance_post_lease", None, 15,
                                         law_effective=date(2022, 1, 1)))
        self.assertEqual(a.answer, "recoverable")

    def test_not_allowed_and_no_terms_and_other(self):
        o = dict(self.O, permitted_capex_in_opex_allowed=P(False))
        self.assertEqual(self.chk(capital.CapitalItem("x", 1, "cost_saving_amortized"), o).answer, "not recoverable")
        self.assertEqual(self.chk(capital.CapitalItem("x", 1, "cost_saving_amortized"), {}).answer, "a person decides")
        o = dict(self.O, permitted_capex_categories=["other_describe"])
        self.assertEqual(self.chk(capital.CapitalItem("x", 1, "replacement_or_repair"), o).answer, "a person decides")

    def test_savings_below_amortization_and_runs_past_term(self):
        a = self.chk(capital.CapitalItem("LED", 100_000, "cost_saving_amortized", date(2025, 1, 1), 10,
                                         expected_annual_savings=4_000))
        self.assertTrue(any("savings" in w for w in a.why))
        self.assertTrue(any("past the lease's expiration" in w for w in a.why))


class DatesAndOutputs(unittest.TestCase):
    def body(self):
        o = {"opex_structure": P("triple_net"), "audit_right_granted": P(True),
             "ye_statement_deadline": P({"duration_value": 120, "duration_unit": "days", "anchor": "end_of_period",
                                         "direction": "after"}),
             "audit_request_window": P({"duration_value": 90, "duration_unit": "days",
                                        "anchor": "occurrence_of_event", "direction": "after"})}
        return lease(opex=o)

    def test_terms_table(self):
        row = dates.terms_table([read_terms(self.body())])[0]
        self.assertEqual(row["Audit right"], "yes (§1)")
        self.assertEqual(row["Cap"], "not stated")

    @unittest.skipUnless(dates.calendar_available(), "grp_records not available")
    def test_calendar_dates_and_audit_from_sent_date(self):
        rows = dates.dates_for([self.body()], date(2026, 1, 15), {"acme_test": date(2026, 4, 1)})
        self.assertTrue(any(r.date == date(2026, 4, 30) and "statement" in r.what.lower() for r in rows))
        self.assertTrue(any(r.date == date(2026, 6, 30) and "audit" in r.what.lower() for r in rows))

    def test_workbook_and_estimates_file(self):
        est = statements.load_estimates(b"lease,opex,taxes\nacme_test,\"40,000\",25000\n", "e.csv")
        self.assertEqual(est, {"acme_test": {"opex": 40000.0, "taxes": 25000.0}})
        p = pool()
        amap = account_map.build(p.lines)
        rs = [reconcile_tenant(read_terms(lease()), p, amap, Inputs(estimates=est))]
        data = statements.build_workbook(rs, amap, p.source, "2025", property_check(rs, p), [], None, [], "Test")
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data))
        self.assertIn("Account map", wb.sheetnames)
        self.assertEqual(wb["Summary"]["A2"].value, statements.DRAFT)

    def test_pool_from_budget_actual_and_gl(self):
        rec = {"record_id": "x", "year": 2025, "kind": "actual", "lines": [
            {"account": "400000", "description": "INCOME", "level": 0, "is_subtotal": True, "is_heading": True},
            {"account": "440100", "description": "Recovery - Operating Expense", "level": 4, "kind": "income",
             "rolls_into": "449999", "months": [1] * 12, "total": 12},
            {"account": "599999", "description": "TOTAL REVENUE", "level": 1, "is_subtotal": True, "total": 500},
            {"account": "600200", "description": "OPERATING EXPENSES - RECOVERABLE", "level": 2, "is_subtotal": True,
             "is_heading": True},
            {"account": "610110", "description": "Cleaning", "level": 4, "kind": "expense", "rolls_into": "610999",
             "months": [10] * 12, "total": 120},
            {"account": "610999", "description": "TOTAL CLEANING", "level": 3, "is_subtotal": True,
             "rolls_into": "649999", "total": 120},
            {"account": "649999", "description": "TOTAL OPERATING EXPENSES - RECOVERABLE", "level": 2,
             "is_subtotal": True, "total": 120},
        ]}
        p = poolmod.from_budget_actual(rec)
        self.assertEqual([ln.account for ln in p.lines], ["610110"])
        self.assertEqual(p.lines[0].section, "OPERATING EXPENSES - RECOVERABLE")
        self.assertEqual(p.revenue_total, 500)
        self.assertIn("440100 Recovery - Operating Expense", p.recovery_billed)
        tx = [SimpleNamespace(account_code="610110", account_name="Cleaning", date=date(2025, 3, 2), net_amount=50.0),
              SimpleNamespace(account_code="610110", account_name="Cleaning", date=date(2024, 3, 2), net_amount=9.0),
              SimpleNamespace(account_code="411150", account_name="Rent", date=date(2025, 3, 2), net_amount=-9.0)]
        gl = SimpleNamespace(all_transactions=tx, metadata=SimpleNamespace(source_file="gl.xlsx", period="2025"))
        p = poolmod.from_gl(gl, 2025)
        self.assertEqual((len(p.lines), p.lines[0].amount, p.lines[0].months[2]), (1, 50.0, 50.0))


REV = {"leases": os.path.join(ROOT, "..", "lease-schema", "leases"),
       "budget": os.path.join(ROOT, "..", "budget-schema", "records"),
       "ts": os.path.join(ROOT, "..", "revlabs_sep_upload", "09.26 Rev Labs Tenancy Schedule.xlsx")}


@unittest.skipUnless(all(os.path.exists(p) for p in REV.values()), "Rev Labs record copies not on this machine")
class RevLabs(unittest.TestCase):
    def test_2025(self):
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import run_tenant_recon
        res, amap, p, chk, rows, trows, notes = run_tenant_recon.run("revlabs", 2025, REV["ts"],
                                                                     today=date(2026, 11, 30))
        by = {r.lease_id: r for r in res}
        accent = by["accent_therapeutics_revlabs_full"]
        self.assertEqual(accent.status, "draft")
        self.assertAlmostEqual(accent.opex.share.pct, 100 * 65003 / 179480, places=4)
        self.assertEqual(by["alchemab_revlabs"].status, "not billed in period")
        self.assertEqual({by[k].status for k in ("keros_revlabs", "orum_revlabs", "triana_revlabs")}, {"indicative"})
        self.assertAlmostEqual(by["keros_revlabs"].opex.share.pct, 100 * 35662 / 179480, places=4)
        # opex pool = recoverable opex less taxes less tenant electric billed directly
        self.assertAlmostEqual(accent.opex.pool_after, 6530145.47 - 2674143.53 - 214485.79, places=2)
        self.assertTrue(any("Termination" in n for n in accent.opex.skipped))
        self.assertTrue(any("Accent" in r.tenant and r.date for r in rows) or not dates.calendar_available())


if __name__ == "__main__":
    unittest.main()
