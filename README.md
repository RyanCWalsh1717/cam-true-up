# CAM True-Up

Automates the mechanical part of an annual/quarterly CAM true-up: reconciling
a multi-building property's GL against its pro-rata allocation schedule.

On the 2025 Campus at Marlborough true-up (a ~5,700-line, 3-building GL that
took about 6 hours to review by hand), this tool auto-confirmed **89% of
multi-building line groups** as already tying to the pro-rata schedule, and
cut the review queue down to **~10% of the raw transaction count** — the
lines that actually need a judgment call.

## What it does

1. **Parses** the raw Yardi GL export directly (no manual copy/paste into a
   "Consolidated" tab).
2. **Auto-detects** two mechanical exception categories:
   - Any invoice/journal entry (same control + reference) posted across more
     than one building, checked against the property's configured pro-rata
     schedule. Only the ones that **don't tie** are surfaced — most already do.
   - Any transaction whose description matches a review keyword (reclass,
     rcls, recode, etc).
3. **(Optional) Cross-checks Nexus AP detail against the GL.** Nexus is the
   source-of-truth coding *intent* at invoice entry (which building, which
   GL account, what share of the invoice). Joining on invoice number == GL
   reference catches things the pro-rata check alone can't: an invoice
   coded in Nexus that never posted to the GL, a GL posting Nexus has no
   record of (a likely miscode), or an amount that differs between the two.
   Two guards keep this from crying wolf: invoices where the Nexus export's
   own lines don't sum to its own Invoice Total (an incomplete extract, not
   a GL error) and invoices dated outside the GL export's date range (a
   scope mismatch) are excluded and reported separately, not flagged.
   Separately, it also checks *within* Nexus alone: for each vendor+GL
   account combination that's normally split across every building (e.g. a
   shared payroll invoice), it flags any invoice from that same combination
   that landed on only one building instead — catching AP-entry miscodes
   before they ever reach the GL. On the 2025 TCAM file this caught 7 JLL
   payroll invoices (~$157,749) coded 100% to Building 1 for a 3-month
   stretch, instead of the usual pro-rata split.
4. **Produces a Review Queue workbook** — a short list of exceptions, not a
   line-by-line audit log — where you fill in one Action column per row.
5. **Generates the final workbook** (Consolidated / Summary / Summary
   (Adjusted) / Building Summary) from your decisions, entirely via SUMIFS
   formulas so it recalculates if you change an Action and regenerate.

What it deliberately does **not** do: decide which building a cost belongs
on, or which GL account it should move to. That's a judgment call — the tool
just finds the handful of transactions that need one.

## Quick start

```bash
pip install -r requirements.txt
streamlit run app.py
```

**Step 1 — Generate Review Queue**: pick the property, upload the raw Yardi
GL export, run detection, download the review queue.

**Step 2 — Generate Final Workbook**: fill in the yellow Action column on
both tabs of the review queue, save it, then upload it alongside the same GL
export to produce the final workbook.

## Adding a new property

Create `data/{property_code}/config.yaml` (copy `data/tcam/config.yaml` as a
template) with:
- `buildings`: the pro-rata schedule (name, Yardi code, share_pct)
- `excluded_property_codes`: Yardi codes to drop from the CAM pool entirely
- `tie_tolerance_pct` / `tie_tolerance_dollars`: how close a split needs to
  be to the schedule before it's considered "tied" vs. flagged
- `flag_keywords`: override the default keyword list if your PM uses
  different conventions in Yardi descriptions

No code changes needed — the property selector picks it up automatically.

If you'll also cross-check Nexus AP detail, add `nexus_property_map` to the
config mapping the "Line Item Property Name" label Nexus uses (e.g.
`"BH TCAM Owner LLC - 100"`) to the matching Yardi building code.

## Validating against a prior manual review

If you have an old workbook with a hand-built `Flagged Detail` tab from a
manual review, run:

```bash
python scripts/validate_against_known_flags.py path/to/old_workbook.xlsx --property tcam
```

This reports how many of the old flags actually tie to the pro-rata schedule
(and so didn't need review), vs. how many the detector independently flags.

## Azure hosting (grp-cam)

Same pattern as grp-budget and grp-draws. `.github/workflows/master_grp-cam.yml` deploys every push to `master`:
dependencies go into `.python_packages` on GitHub's runner, the lease / budget / property masters are checked out
into `_schemas/` (where `pipeline/recon/records.py` reads them), grp-records and grp-core are installed, the tests
and a headless run of `app.py` must pass, then the zip is deployed.

1. **App Service** `grp-cam` (Linux, Python 3.12) on plan `asp-grp-linux`, resource group `rg-grp-apps`.
   - Startup command: `python -m streamlit run app.py --server.port 8000 --server.address 0.0.0.0`
   - App settings: `SCM_DO_BUILD_DURING_DEPLOYMENT=false`,
     `PYTHONPATH=/home/site/wwwroot/.python_packages/lib/site-packages`,
     `GRP_RECORDS_DB=postgresql://grp-cam@grp-records-db-cus.postgres.database.azure.com/grp_records`,
     `SCM_MAX_ZIP_PACKAGE_COUNT=2`; Always On.
   - `WEBSITE_RUN_FROM_PACKAGE=1` only **after** the first deploy has succeeded (saved before a failing deploy, the
     app is down until a package lands), then redeploy.
   - Leave `GRP_RECORDS_SOURCE` unset. Unset, the store is only compared with the deployed records (nothing is
     written). `store` would rewrite `_schemas/`, which is read-only under run-from-package; that needs the records
     copied to `/home/data` first (as Draws does with `GRP_SCHEMAS_LIVE`).
2. **Identity:** system-assigned managed identity on. In the record store database it gets SELECT only, on the
   same nine tables as grp-draws (drafts, entities, links, record_files, record_versions, records, review_items,
   schema_gaps, source_files).
3. **Authentication:** App Service Authentication, Microsoft (Entra) provider, same tenant; require sign-in.
4. **Deploy secrets** (repo Settings > Secrets > Actions): `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`,
   `AZURE_SUBSCRIPTION_ID` (a user-assigned identity with Website Contributor on `grp-cam`, federated credential
   subject `repo:RyanCWalsh1717@278171605/cam-true-up@1309025148:ref:refs/heads/master`), and `CAM_REPOS_TOKEN`
   (fine-grained PAT, Contents read-only on grp-lease-schema, grp-budget-schema, grp-property-schema,
   grp-core-schema, grp-records). Lease and budget checkouts are required; the other three degrade gracefully
   (grep the run log for "not checked out").

The app writes only to the system temp folder (uploads, generated workbooks), never under `/home/site/wwwroot`.

## Architecture

See [CLAUDE.md](CLAUDE.md) for the module layout and design notes.
