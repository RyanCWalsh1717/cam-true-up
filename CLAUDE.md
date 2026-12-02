# CAM True-Up

## What This Is

A standalone tool for reconciling a multi-building CRE property's GL against
its pro-rata allocation schedule during a CAM true-up. Built after observing
Ryan spend ~6 hours manually reviewing The Campus at Marlborough's 2025 GL
(`2025 GL - RCW.xlsx`) line-by-line with a Claude Excel add-in.

Deliberately a **separate repo/tool** from `ga-automation` (RevLabs monthly
close automation) — different property, different cadence (annual/quarterly
vs. monthly), different workflow shape (exception review queue vs. JE
generation). Shares patterns (YAML property config, pro-rata building-split
math) but not code, since the two tools don't share a release cycle.

---

## Key Finding From the Source Workbook

The original manual workbook's "Adjusted" tab does **not** follow a stable
per-account rule (e.g. "this account always pools to Building 1"). Digging
into the actual formulas: specific cells for specific account/month
combinations were hand-patched with one-off formulas (e.g. a single row's
December column pointing at a hardcoded Consolidated row range × a pro-rata
percentage, while every other cell in that same row used a normal per-building
formula). There's no extractable static rule — every reallocation was a
manual, transaction-level decision. That's the reason it took 6 hours, and
the reason this tool surfaces exceptions for human judgment rather than
trying to auto-resolve them.

What **is** mechanical, and what this tool automates:
- Multi-building reference groups (same control+reference posted to >1
  building) can be checked against the pro-rata schedule with simple math.
  On the 2025 file, ~89% of these groups already tied — no review needed.
- Keyword-based flags (reclass, rcls, recode) reliably catch ad-hoc
  correction journal entries. Routine monthly accrual/reversal pairs
  ("reversal of", "reversed by") were deliberately excluded from the default
  keyword list — they're normal mechanics, not exceptions, and matched a
  large fraction of the GL when tested (noise, not signal).

## Design Choice: Adjustment Lines, Not In-Place Edits

The final workbook generator never edits original GL rows. Instead, each
confirmed disposition produces one or more synthetic "True-Up Adjustment"
lines appended to Consolidated (clearly tagged via a Source column). This
mirrors how a real true-up JE works, keeps the original GL immutable and
auditable, and avoids the fragile hand-patched per-cell formulas that made
the manual workbook hard to trust on re-open.

---

## File Structure

```
app.py                          Streamlit UI: two tabs (Generate Review
                                 Queue / Generate Final Workbook).

pipeline/
  property_config.py            YAML-driven per-property config: building
                                 pro-rata schedule, exclusions, tolerances,
                                 keyword overrides. Auto-discovers
                                 data/{code}/config.yaml — no code changes
                                 needed to onboard a new property.

  parsers/
    yardi_gl.py                  Yardi GL Detail export parser. Handles the
                                  multi-entity combined-GL format (row 6 col A
                                  = 'Property') and single-entity format.
                                  Returns GLTransaction/GLAccount/GLParseResult.

    nexus_ap_detail.py            Nexus AP invoice-line-detail CSV parser
                                   (Vendor, Line Item Property Name, GL Code,
                                   Quantity, Invoice Number/Date/Total, Line
                                   Amount, Description). Returns NexusLine.

  cam_true_up_engine.py           Detection: groups transactions by
                                  (control, reference); flags multi-building
                                  groups that don't tie to the configured
                                  pro-rata schedule (missing buildings OR
                                  percentage/dollar tolerance breach).
                                  Separately flags keyword matches.

  nexus_gl_reconciler.py          Two optional Nexus-based detectors:
                                  reconcile() cross-checks Nexus AP detail
                                  (coding intent at invoice entry) against
                                  the posted GL, joined on invoice number ==
                                  GL reference, per (building, account). Two
                                  data-quality guards before flagging
                                  anything: excludes invoices where the
                                  Nexus export's own lines don't sum to its
                                  Invoice Total (incomplete extract) and
                                  invoices dated outside the GL's own date
                                  range (scope mismatch) — both reported in
                                  stats, not silently dropped.
                                  detect_split_anomalies() checks within
                                  Nexus alone (no GL involved): for each
                                  (vendor, account_code) that's normally
                                  split across every configured building,
                                  flags any invoice from that combination
                                  coded to fewer buildings than its own
                                  established norm — e.g. a shared payroll
                                  invoice that landed 100% on one building.
                                  Keyed by (invoice_number, account_code),
                                  NOT invoice_number alone — a single invoice
                                  routinely carries multiple GL codes (a
                                  payroll invoice with both 615110 RM-Pay/
                                  Wages and 637110 Admin-Pay/Wages lines);
                                  keying by invoice number alone merges them
                                  into one bucket under whichever account the
                                  first line happened to carry.

  review_queue_builder.py         Builds the workbook Ryan fills in: one row
                                  per exception (not per transaction), with a
                                  dropdown Action column and blank override
                                  columns. 'Summary' tab has run metadata.

  workbook_generator.py           Reads back a completed review queue,
                                  converts confirmed dispositions into
                                  AdjustmentLine objects, and builds the final
                                  Consolidated / Summary / Summary (Adjusted) /
                                  Building Summary workbook via SUMIFS formulas.

scripts/
  validate_against_known_flags.py  Reruns detection against an old workbook
                                    with a manually-built 'Flagged Detail' tab
                                    and reports tie-rate / review-queue size
                                    vs. the prior manual tagging. Useful when
                                    tuning tolerances or onboarding a new
                                    property with a similar audit trail.

data/
  tcam/config.yaml                 The Campus at Marlborough: 3 buildings,
                                    27.7% / 31.67% / 40.63% pro-rata schedule
                                    (sourced from the 2025 true-up's Building
                                    Summary tab — confirm annually, typically
                                    re-derived from leased/leasable SF).
                                    nexus_property_map confirmed by matching
                                    dollar amounts to the GL for a sample
                                    invoice (Amazon Capital Services,
                                    ref 1HMD-KNG4-C3Y4): "- 100"=tcam-1,
                                    "- 350"=tcam-2, "- 250"=tcam-3.
```

---

## Data Flow

1. Upload raw Yardi GL export → `parse_gl()` → flat list of `GLTransaction`.
2. `run_detection()`:
   - filters out `excluded_property_codes` (e.g. ground/garage entities)
   - groups remaining transactions by (control, reference); for groups
     spanning >1 configured building, checks the split against
     `building_schedule` within `tie_tolerance_pct` / `tie_tolerance_dollars`
   - separately scans description+remarks against `flag_keywords`
3. `generate_review_queue()` → workbook with only the exceptions, plus blank
   Action/override columns.
4. Ryan fills in Actions, saves.
5. `load_reallocation_dispositions()` / `load_keyword_dispositions()` read the
   completed queue back in.
6. `build_adjustment_lines()` converts confirmed dispositions into
   `AdjustmentLine` objects:
   - **Reallocate to pro-rata**: for each configured building, adjustment =
     (pro-rata-implied share of the group total) − (actual amount posted to
     that building). Nets to zero across the group.
   - **Manual override**: same idea, but target amounts come from the
     `"tcam-1:1234.56, tcam-2:2345.67, ..."` override string instead of the
     schedule.
   - **Reclass** (keyword flags): a reversing line on the original
     property/account + an offsetting line on the target property/account.
7. `generate_true_up_workbook()` builds Consolidated (GL rows + adjustment
   rows) and the three pivot/summary tabs, all SUMIFS-formula-driven.

---

## Account Code / GL Conventions

Follows the same Yardi conventions as `ga-automation` (6-digit string account
codes, `6xxxxx`/`8xxxxx` = property expense). No COA classification logic is
built into this tool yet — `cam_account_prefixes` in config.yaml is available
as a scope filter but defaults to unrestricted (trusts the GL export is
already scoped to CAM-eligible accounts, as Yardi GL Detail exports typically
are when pulled for this purpose).

## Nexus vs GL Reconciliation — Validation Notes

Run against the real 2025 TCAM files (`Report Results.csv`, 4,289 lines /
1,346 invoices; GL `2025 GL - RCW.xlsx`):
- 81 invoices (6%) had an incomplete Nexus extract (lines don't sum to the
  invoice's own total) — excluded, not flagged.
- 0 invoices were out-of-period for this run, but the GL's actual date range
  extended earlier than its "Jan 2025-Dec 2025" label (some transactions
  dated in 2024) — the guard uses the GL's real transaction dates, not its
  label, so this is intentional, not a bug.
- After both guards: 289 findings, 288 `missing_in_gl` / 1 `amount_mismatch`,
  spread across the full year (not clustered at period-end) — suggesting
  genuine gaps rather than posting-lag timing artifacts, though Ryan should
  still eyeball invoice_date on each before assuming that.
- This tab is currently **read-only / informational** — findings here don't
  feed `workbook_generator.py`'s adjustment-line generator the way
  Reallocation Exceptions and Keyword Flags dispositions do. Wire that up if
  Ryan wants confirmed Nexus findings to auto-generate missing GL entries.

## Nexus Split-Anomaly Detector — Validation Notes

Found via a real example Ryan gave: JLL payroll invoices (615110 RM-Pay/Wages)
for Aug–Oct 2025 were coded 100% to Building 1 in Nexus instead of the usual
3-way pro-rata split. `detect_split_anomalies()` catches this by comparing
each invoice's building coverage against the established norm for its own
(vendor, account_code) — no hardcoded "this account should always split"
rule, since that norm doesn't hold for every account.

Caught the exact 7 invoices (~$157,749 total), correctly using the 21 other
JLL/615110 invoices that DO span all 3 buildings as the established pattern.
Across the whole 2025 file it found 108 total anomalies across many vendor/
account combinations — worth Ryan's eye on the false-positive rate at scale
(e.g. a vendor that legitimately does one-off single-building repairs
alongside occasional multi-building ones could trip this if the multi-
building instances happen to hit `min_pattern_invoices`).

**Bug fixed during development**: the first version keyed invoices by
invoice_number alone. A single payroll invoice carries both 615110 and
637110 lines, so that silently merged both accounts' dollar amounts into
one bucket under whichever account the first line happened to carry —
findings looked plausible (right invoice numbers, right pattern) but wrong
account codes and merged totals. Fixed by keying on (invoice_number,
account_code). Worth remembering when extending this: anything joining on
invoice/reference number alone should assume multiple GL codes per invoice
are the norm, not the exception, for this data.

## Tenant Reconciliation (tab 3, `pipeline/recon/`, `views/tenant_recon.py`)

Per-tenant operating-expense and real estate tax reconciliation from the gOS lease records (2026-11-30). Each lease's
own terms, as the lease master records them, are applied to the year's pool: exclusions (by a GL account map a
person confirms), management fee rate, gross-up, controllable cap (three compounding kinds), base year, share, part
of the year billed, then less estimates billed = balance. Also: a capital-item recoverability check per lease, and
statement deadlines / audit windows from `grp_records.calendar`. Output is a DRAFT workbook; nothing is sent.

- Records: lease master folder (`CAM_LEASES_DIR`), budget-master actuals (`CAM_BUDGET_DIR`), property master
  (`CAM_PROPERTY_DIR`); `records.refresh_from_store()` keeps `_schemas/` in step with the record store when
  `GRP_RECORDS_DB` is set. Locally they default to the sibling repo clones.
- Rules: only what records state; worked-out values say how; "not stated" never becomes 0. A lease with no
  operating-expense terms in its record gets an "indicative" result, never a draft statement. Shares the lease does
  not state are worked out from Yardi areas (Yardi governs areas) and the lease's stipulated building area is shown
  beside them.
- Fact gate (safeguard layer 4, 2026-12-01; `recon/fact_gate.py`, rule in `grp_records.usable`): after the store
  sync the gate is built for the lease records (with `GRP_RECORDS_DB`) and written to `CAM_FACT_GATE_DIR` (default
  `_schemas/` on a deploy, else `.fact_gate/`). `read_terms(body, gate)` holds back terms that are not confirmed; an
  amount resting on one (cap, share, exclusions, fee, gross-up, base year, dates) is not worked out and says which -
  a blocked cap never means "no cap", a blocked share never bills 0% or falls back to areas. Status "waiting on
  confirmation". `GRP_FACT_GATE` = enforce (default) / `grace:YYYY-MM-DD` / off. `FACTS_USED` lists every field read.
- CLI: `python scripts/run_tenant_recon.py --property revlabs --year 2025 --tenancy-schedule <xlsx> --out <xlsx>`.
- Tests: `python -m pytest tests/test_tenant_recon.py -q` (made-up records for every rule + a Rev Labs run when the
  sibling record copies exist).

## Hosting (Azure Web App grp-cam)

Deploys from `master` via `.github/workflows/master_grp-cam.yml` (setup in README "Azure hosting"). Plan
`asp-grp-linux`, run-from-package (the package is read-only: never write under the app folder; use the temp folder or
`/home/data`). `GRP_RECORDS_DB` is set, `GRP_RECORDS_SOURCE` is not (compare only). Tests + a headless AppTest run of
`app.py` gate the deploy, so keep `app.py` importable with no lease records present.

## Known Limitations

- `tie_tolerance_pct` / `tie_tolerance_dollars` are global per property, not
  per-account. If a specific account genuinely needs a different tolerance,
  it isn't currently overridable — would need a per-account tolerance map in
  `PropertyConfig` if that turns out to matter in practice.
- Detection was validated against one year of one property (TCAM 2025). The
  keyword list and tolerances are reasonable defaults, not proven across
  other properties' Yardi description conventions — re-run
  `scripts/validate_against_known_flags.py` when onboarding a new property if
  a prior manually-flagged workbook exists.
- No automated recalculation check in this dev environment (no LibreOffice
  on this machine to run the xlsx skill's `recalc.py`) — formulas were
  reviewed for correctness by hand and the underlying pivot logic
  independently verified in Python, but confirm the final workbook opens
  cleanly in Excel with no `#REF!`/`#VALUE!` errors before relying on it.

## People

- **Ryan Walsh** — GRP accountant, tool operator.
