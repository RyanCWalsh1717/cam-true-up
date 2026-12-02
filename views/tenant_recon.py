"""Tenant reconciliation tab: each lease's own recovery terms applied to the year's pool, plus the capital-item check
and the statement / audit dates. Drafts only - the workbook is downloaded and a person sends the statements."""
from __future__ import annotations

import os
import sys
from datetime import date

import streamlit as st

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipeline"))

from recon import account_map, capital, dates, fact_gate, pool as poolmod, records, statements  # noqa: E402
from recon.reconcile import Inputs, accrual, property_check, reconcile_tenant  # noqa: E402
from recon.terms import read_terms  # noqa: E402


def _money(x):
    if x is None:
        return "not on file"
    return f"${x:,.0f}" if x >= 0 else f"(${-x:,.0f})"


@st.cache_data(ttl=300, show_spinner=False)
def _records():
    note = records.refresh_from_store()
    return records.lease_bodies(), note


def render():
    bodies, note = _records()
    st.caption(note)
    props = sorted({b.get("property_id") for b in bodies if b.get("property_id")})
    if not props:
        st.warning("No lease records found. Set CAM_LEASES_DIR to the lease master's records folder.")
        return
    c1, c2, c3 = st.columns([2, 1, 1])
    prop = c1.selectbox("Property", props, index=props.index("revlabs") if "revlabs" in props else 0)
    pools = records.actual_pools(prop)
    if not pools:
        st.warning(f"No actuals for {prop} in the budget master. Load the year's 12-month statement there first.")
        return
    years = sorted(pools, reverse=True)
    year = c2.selectbox("Year", years)
    through = c3.selectbox("Through", ["Full year", "Q1", "Q2", "Q3"], help="A quarter gives the true-up accrual "
                           "year to date.")
    with st.expander("Inputs: Yardi areas, estimates billed, occupancy, confirmed account map", expanded=False):
        ts_file = st.file_uploader("Yardi Tenancy Schedule (.xlsx) - areas for shares the lease does not state",
                                   type=["xlsx"], key="recon_ts")
        est_file = st.file_uploader("Estimates billed for the period (CSV/xlsx: lease, opex, taxes)",
                                    type=["csv", "xlsx"], key="recon_est")
        map_file = st.file_uploader("Confirmed account map (account_map.yaml)", type=["yaml", "yml"], key="recon_map")
        occ = st.number_input(f"Building average occupancy {year} (%) - for gross-up; leave 0 if not known",
                              min_value=0.0, max_value=100.0, value=0.0, step=0.1)

    pool = poolmod.from_budget_actual(pools[year])
    gate = fact_gate.load()
    st.caption(gate.status_line())
    terms = [read_terms(b, gate) for b in bodies if b.get("property_id") == prop]
    held = [(t.tenant, lab) for t in terms for lab in t.blocked.values()]
    if held:
        enforce = gate.current_mode() == "enforce"
        st.warning(f"{len(held)} lease term{'s' if len(held) != 1 else ''} this reconciliation uses "
                   f"{'are' if len(held) != 1 else 'is'} not confirmed"
                   + (": the amounts resting on them are not worked out (never $0, never 'no cap')." if enforce
                      else ": they are used during the grace period and labelled."))
        with st.expander("Which terms, and why"):
            st.markdown("\n".join(f"- {tn}: {lab}" for tn, lab in held))
    inp = Inputs(occupancy_pct={year: occ} if occ else {},
                 other_pools={y: poolmod.from_budget_actual(r) for y, r in pools.items() if y != year})
    inp.yardi_building_rsf, inp.yardi_building_rsf_how = records.building_rsf(prop)
    area_notes = []
    if ts_file is not None:
        import tempfile  # noqa: PLC0415
        with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as tmp:
            tmp.write(ts_file.getbuffer())
        ts = records.parse_tenancy_schedule(tmp.name)
        inp.yardi_area, area_notes = records.areas_for(terms, ts)
        area_notes.insert(0, f"Yardi Tenancy Schedule as of {ts.as_of}: areas used for worked-out shares in {year} - "
                             f"a person confirms no premises changed size during {year}.")
    if est_file is not None:
        inp.estimates = statements.load_estimates(est_file.getvalue(), est_file.name)
        inp.estimates_how = f"estimates billed ({est_file.name})"
    confirmed = {}
    if map_file is not None:
        import yaml  # noqa: PLC0415
        confirmed = {str(k): v or {} for k, v in (yaml.safe_load(map_file.getvalue()) or {}).items()}
    amap = account_map.build(pool.lines, confirmed)
    q = {"Full year": 12, "Q1": 3, "Q2": 6, "Q3": 9}[through]
    import calendar as _cal  # noqa: PLC0415
    end = date(year, q, _cal.monthrange(year, q)[1])
    results = [reconcile_tenant(t, pool, amap, inp, date(year, 1, 1), end) for t in terms]
    chk = property_check(results, pool) if q == 12 else None

    tabs = st.tabs(["Reconciliation", "Capital item", "Dates and audit rights", "Account map"])
    with tabs[0]:
        billed = [r for r in results if r.status != "not billed in period"]
        due = sum(r.balance for r in billed if r.balance is not None)
        m = st.columns(4)
        m[0].metric("Tenants billed", len(billed))
        m[1].metric("Draft statements", sum(r.status == "draft" for r in billed))
        m[2].metric("Tenants' share of opex", _money(sum(r.opex.tenant_amount or 0 for r in billed)))
        m[3].metric("Balance due / (credit)", _money(due) if any(r.balance is not None for r in billed)
                    else "estimates not on file")
        st.dataframe([{
            "Tenant": r.tenant, "Status": r.status,
            "Opex share": f"{r.opex.share.pct:.2f}%" if r.opex.share else
                          "not confirmed" if r.opex.waiting else "not stated",
            "Opex": _money(r.opex.tenant_amount), "Opex billed": _money(r.opex.estimate),
            "Taxes": _money(r.taxes.tenant_amount), "Taxes billed": _money(r.taxes.estimate),
            "Due / (credit)": _money(r.balance)} for r in results], hide_index=True, width="stretch")
        if chk:
            for n in chk.notes:
                st.caption(n)
        for r in billed:
            with st.expander(f"{r.tenant} - {r.status}"):
                st.write(r.status_why)
                for c in (r.opex, r.taxes):
                    st.markdown(f"**{c.category}**: pool {_money(c.pool_before)} -> "
                                f"{_money(c.billable_pool) if c.billable_pool is not None else 'not worked out'} "
                                f"x {c.share.pct:.4f}%" if c.share else f"**{c.category}**: no share")
                    for s in c.steps:
                        st.markdown(f"- {s.label}: {_money(s.amount)} - {s.how}")
                    for n in c.skipped:
                        st.markdown(f"- {n}")
                for f in r.flags:
                    st.warning(f)
        if q != 12:
            st.subheader(f"True-up accrual through {through}")
            st.dataframe(accrual(results), hide_index=True, width="stretch")
        rows = dates.dates_for([b for b in bodies if b.get("property_id") == prop], date.today(), gate=gate)
        wb = statements.build_workbook(results, amap, pool.source, f"{year}" + ("" if q == 12 else f" through {through}"),
                                       chk, rows, dates.terms_table(terms), area_notes, prop)
        st.download_button("Download draft statements (.xlsx)", wb,
                           file_name=f"{prop}_{year}_{through.replace(' ', '')}_recon_DRAFT.xlsx")
        for n in area_notes:
            st.caption(n)

    with tabs[1]:
        st.write("Is a capital item recoverable under each lease, and at what annual amount?")
        with st.form("capital"):
            d = st.text_input("What it is", "")
            cc = st.columns(3)
            cost = cc[0].number_input("Cost ($)", min_value=0.0, step=1000.0)
            kind = cc[1].selectbox("Kind", list(capital.KINDS), format_func=capital.KINDS.get)
            life = cc[2].number_input("Useful life (years; 0 = not known)", min_value=0.0, step=1.0)
            cc = st.columns(3)
            ins = cc[0].date_input("In service", value=date(year, 12, 31))
            rate = cc[1].number_input("Interest rate % (only if known)", min_value=0.0, step=0.25)
            law = cc[2].date_input("Law took effect (compliance items)", value=None)
            sav = st.number_input("Expected annual savings ($, cost-saving items; 0 = not known)", min_value=0.0)
            go = st.form_submit_button("Check each lease")
        if go and d and cost:
            item = capital.CapitalItem(d, cost, kind, ins, life or None, rate or None, law, sav or None)
            st.dataframe([{"Tenant": a.tenant, "Answer": a.answer,
                           "Annual amount": _money(a.annual_amount) if a.annual_amount is not None else "",
                           "Tenant's share / yr": _money(a.tenant_annual) if a.tenant_annual is not None else "",
                           "Why": " ".join(a.why), "The lease": a.lease_words or "no capital terms in the record"}
                          for a in (capital.check(item, t, inp, year) for t in terms)],
                         hide_index=True, width="stretch")

    with tabs[2]:
        if not dates.calendar_available():
            st.info("The obligations calendar (grp_records) is not installed here; only the terms table shows.")
        sent = {}
        with st.expander("Statement sent dates (counts the audit request window from them)"):
            for t in terms:
                v = st.date_input(f"{t.tenant}: {year} statement sent", value=None, key=f"sent_{t.lease_id}")
                if v:
                    sent[t.lease_id] = v
        rows = dates.dates_for([b for b in bodies if b.get("property_id") == prop], date.today(), sent, gate)
        st.dataframe([{"Date": r.date.isoformat() if r.date else "not dated yet", "Tenant": r.tenant,
                       "What": r.what, "How known": (f"waiting on: {r.waiting_on}" if r.waiting_on else r.how_known)}
                      for r in rows], hide_index=True, width="stretch")
        st.dataframe(dates.terms_table(terms), hide_index=True, width="stretch")

    with tabs[3]:
        st.caption("Proposed rows are the tool's reading of each GL account; a person checks each and saves the "
                   "confirmed file under data/<property>/account_map.yaml (or uploads it above).")
        st.dataframe([{"Account": m.account, "Name": m.name, "Pool": m.pool, "Exclusion": m.exclusion or "",
                       "Uncontrollable": m.cap_category or "", "Varies with occupancy": m.variable,
                       "Confirmed": m.confirmed, "How": m.why} for m in amap.values()],
                     hide_index=True, width="stretch")
        who = st.text_input("Confirmed by (your name)")
        if who:
            st.download_button("Download as confirmed account_map.yaml",
                               account_map.to_yaml(amap, who, date.today().isoformat()),
                               file_name="account_map.yaml")
