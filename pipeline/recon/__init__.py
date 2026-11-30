"""Per-tenant operating-expense (CAM) and real estate tax reconciliation from the lease records.

The building-level true-up (the review queue and final workbook in this app) cleans the year's GL. This package takes
the cleaned pool one step further: each lease's own recovery terms, as the lease master records them, are applied to
it, tenant by tenant.

    terms.py      the lease's recovery terms read from the record (stated / worked out / not stated)
    pool.py       the year's expense pool: a budget-master actuals record or a Yardi GL Detail export
    account_map.py  GL account -> pool, exclusion category, cap category, variable/fixed: proposed, a person confirms
    reconcile.py  per-tenant reconciliation: exclusions, management fee, gross-up, cap, base year, share, true-up
    capital.py    is a capital item recoverable under each lease, and at what annual amount
    dates.py      statement deadlines, audit windows and base years (grp_records.calendar where installed)
    statements.py draft workbook: summary, one statement per tenant, account map, assumptions, dates

Everything here is a draft a person checks and sends; nothing is written anywhere but the downloaded file.
"""
