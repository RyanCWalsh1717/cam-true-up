"""Run the per-tenant reconciliation from the command line (the same engine as the app's Tenant reconciliation tab).

    python scripts/run_tenant_recon.py --property revlabs --year 2025 \
        --tenancy-schedule "path/to/Tenancy Schedule.xlsx" --out recon_2025.xlsx [--estimates est.csv]
        [--occupancy 2025=84.9] [--account-map data/revlabspm/account_map.yaml]

Prints one line per tenant and writes the draft workbook. Reads records only; writes only --out.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipeline"))

from recon import account_map, dates, fact_gate, pool as poolmod, records, statements  # noqa: E402
from recon.reconcile import Inputs, property_check, reconcile_tenant  # noqa: E402
from recon.terms import read_terms  # noqa: E402


def run(property_id: str, year: int, tenancy_schedule: str | None = None, estimates: str | None = None,
        occupancy: dict[int, float] | None = None, amap_path: str | None = None, today: date | None = None,
        gate=None):
    """gate: fact_gate.AppGate (only confirmed lease terms used); None = the lease terms as recorded."""
    bodies = records.lease_bodies(property_id)
    terms = [read_terms(b, gate) for b in bodies]
    pools = records.actual_pools(property_id)
    if year not in pools:
        raise SystemExit(f"No {year} actuals record for {property_id} (have: {sorted(pools)})")
    pool = poolmod.from_budget_actual(pools[year])
    inp = Inputs(occupancy_pct=occupancy or {},
                 other_pools={y: poolmod.from_budget_actual(r) for y, r in pools.items() if y != year})
    rsf, rsf_how = records.building_rsf(property_id)
    inp.yardi_building_rsf, inp.yardi_building_rsf_how = rsf, rsf_how
    area_notes = []
    if tenancy_schedule:
        ts = records.parse_tenancy_schedule(tenancy_schedule)
        inp.yardi_area, area_notes = records.areas_for(terms, ts)
        area_notes.insert(0, f"Yardi Tenancy Schedule as of {ts.as_of}: areas used for worked-out shares in {year} - "
                             f"a person confirms no premises changed size during {year}.")
    if estimates:
        with open(estimates, "rb") as f:
            inp.estimates = statements.load_estimates(f.read(), estimates)
    amap = account_map.build(pool.lines, account_map.load_confirmed(amap_path) if amap_path else {})
    results = [reconcile_tenant(t, pool, amap, inp) for t in terms]
    chk = property_check(results, pool)
    rows = dates.dates_for(bodies, today or date.today(), gate=gate)
    return results, amap, pool, chk, rows, dates.terms_table(terms), area_notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--property", required=True)
    ap.add_argument("--year", type=int, required=True)
    ap.add_argument("--tenancy-schedule")
    ap.add_argument("--estimates")
    ap.add_argument("--occupancy", action="append", default=[], help="YEAR=PCT, e.g. 2025=84.9")
    ap.add_argument("--account-map")
    ap.add_argument("--out")
    a = ap.parse_args()
    occ = {int(k): float(v) for k, v in (x.split("=") for x in a.occupancy)}
    gate = fact_gate.load()
    print(gate.status_line())
    results, amap, pool, chk, rows, trows, notes = run(a.property, a.year, a.tenancy_schedule, a.estimates, occ,
                                                       a.account_map, gate=gate)
    print(f"Pool: {pool.source}")
    for r in results:
        o, x = r.opex, r.taxes
        print(f"{r.tenant:34} {r.status:22} opex share {o.share.pct if o.share else float('nan'):8.4f}% "
              f"opex {o.tenant_amount if o.tenant_amount is not None else float('nan'):>14,.2f} "
              f"taxes {x.tenant_amount if x.tenant_amount is not None else float('nan'):>14,.2f}")
    for n in chk.notes:
        print(" -", n)
    for n in notes:
        print(" -", n)
    if a.out:
        with open(a.out, "wb") as f:
            f.write(statements.build_workbook(results, amap, pool.source, str(a.year), chk, rows, trows, notes,
                                              a.property))
        print("Wrote", a.out)


if __name__ == "__main__":
    main()
