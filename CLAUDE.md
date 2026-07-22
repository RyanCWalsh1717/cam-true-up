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

  cam_true_up_engine.py           Detection: groups transactions by
                                  (control, reference); flags multi-building
                                  groups that don't tie to the configured
                                  pro-rata schedule (missing buildings OR
                                  percentage/dollar tolerance breach).
                                  Separately flags keyword matches.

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
