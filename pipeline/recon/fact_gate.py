"""The fact gate (safeguard layer 4) for the tenant reconciliation: a lease term reaches a statement only when usable.

The rule lives once, in grp-records (`grp_records.usable`): a person confirmed the fact, or its quote was found in
the document with the value in it, and no flag is open on it. This module only wires it in:

  - `build_and_write(db_url, bodies)`  after the record-store sync (records.refresh_from_store), the gate for the
                                      lease records, written to `gate_dir()`. Never raises.
  - `load()`                          the gate the sync wrote, wrapped (`AppGate`). No file yet = every fact "not
                                      judged" (so, under enforce, nothing is used until the sync has run with the
                                      record store configured).
  - `AppGate.use(...)`                the value the reconciliation may use, or None with "Not confirmed — <what>:
                                      <reason>". terms.apply_gate puts it on every term the reconciliation reads.

    GRP_FACT_GATE      unset / 'enforce' (default), 'grace:YYYY-MM-DD' (values kept and labelled until that day), 'off'
    CAM_FACT_GATE_DIR  where the gate file is kept (default: <app>/_schemas on a deploy, else <app>/.fact_gate)

When grp-records has no `usable` module here yet (before grp-records#68), the gate is off and the page says "Fact
checks aren't on this server yet". Nothing here ever crashes the app.
"""
from __future__ import annotations

import logging
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
APP = Path(__file__).resolve().parent.parent.parent
NOT_ON_SERVER = "Fact checks aren't on this server yet."

# Every lease-record field the reconciliation reads (recon/terms.py read_terms, capital.py, dates.py), as
# grp_records.accuracy patterns: '[*]' = any list index, a trailing '*' = anything below. Found by reading the code.
_TERMS = [
    "critical_dates.commencement_date", "critical_dates.rent_commencement_date",
    "critical_dates.expiration_date_canonical", "critical_dates.expiration_date",
    "critical_dates.opex_ye_statement_deadline", "critical_dates.tenant_audit_request_deadline",
    "critical_dates.tenant_audit_completion_deadline",
    "critical_dates.lease_date", "critical_dates.execution_date", "critical_dates.lease_execution_date",
    "critical_dates.effective_date",
    "parties_premises.premises_total_rsf",
    "opex.opex_structure", "opex.excluded_costs", "opex.management_fee", "opex.gross_up",
    "opex.controllable_expense_cap", "opex.ye_statement_deadline", "opex.audit_right_granted",
    "opex.audit_request_window", "opex.audit_completion_window", "opex.audit_overbilling_threshold_pct",
    "opex.audit_lookback", "opex.billing_objection_window", "opex.ll_billing_lookback_limit",
    "opex.permitted_capex_in_opex_allowed", "opex.permitted_capex_categories", "opex.permitted_capex_amortization",
    "opex.permitted_capex_interest_factor",
    "taxes.tax_year", "taxes.tax_payment_timing",
]
# Dict-valued terms: the leaves the reconciliation computes with or branches on (tier A, 2026-12-02). Scalar terms
# have no leaves.
_RT = ("duration_value", "duration_unit", "anchor", "direction")          # a ResponseTime that dates something
_LEAVES = {
    "critical_dates.rent_commencement_date": _RT,                           # ComputedDate (terms._date_term)
    "critical_dates.opex_ye_statement_deadline": _RT, "opex.ye_statement_deadline": _RT,
    "critical_dates.tenant_audit_request_deadline": _RT, "opex.audit_request_window": _RT,
    "critical_dates.tenant_audit_completion_deadline": _RT, "opex.audit_completion_window": _RT,
    "taxes.tax_payment_timing": _RT,
    "opex.billing_objection_window": _RT,                                   # shown only (terms table): a time limit
    "opex.ll_billing_lookback_limit": ("value", "unit"),                    # shown only (terms table): a time limit
    "opex.management_fee": ("fee_pct", "form", "bases", "charged_as"),
    "opex.gross_up": ("occupancy_pct", "full_occupancy", "variable_costs_only"),
    "opex.controllable_expense_cap": ("cap_pct", "compounding", "base_year", "base_year_number", "first_capped_year",
                                      "measured_on_tenant_share", "excluded_categories"),
    "opex.audit_lookback": ("prior_periods",),                              # shown only (terms table): a count
    "taxes.tax_year": ("start_month",),
}
_LISTS = [
    "parties_premises.stipulated_rentable_areas[*].rsf", "parties_premises.stipulated_rentable_areas[*].scope",
    "opex.additional_rent_commencement[*]", "opex.additional_rent_commencement[*].start_date",
    "opex.additional_rent_commencement[*].applies_to_suite_ids",
    "opex.recovery_details.base_years[*].base_year", "opex.recovery_details.base_years[*].category",
    "proportionate_shares[*].pct", "proportionate_shares[*].numerator_rsf", "proportionate_shares[*].denominator_rsf",
    "proportionate_shares[*].purposes", "proportionate_shares[*].effective_start",
    "proportionate_shares[*].effective_end", "documents[*].document_date", "documents[*].date",
]
FACTS_USED: list[tuple[str, str]] = ([("lease", p) for p in _TERMS]
                                     + [("lease", f"{p}.{x}") for p, xs in _LEAVES.items() for x in xs]
                                     + [("lease", p) for p in _LISTS])

# Wording the reconciliation only shows (statement notes, the terms table): tier B, shown with a label, never blocked.
_SHOWN = [
    *[f"{p}.description" for p, xs in _LEAVES.items() if xs is _RT],        # duration_words prefers the words
    "opex.audit_lookback.trigger", "taxes.tax_year.description",
    "opex.additional_rent_commencement[*].trigger",
]
FACTS_SHOWN: list[tuple[str, str]] = [("lease", p) for p in _SHOWN]


def _rx(pattern: str) -> re.Pattern:
    """Same meaning as grp_records.accuracy.matches (kept here so it works before the library is loaded)."""
    return re.compile(re.escape(pattern).replace(r"\[\*\]", r"\[\d+\]").replace(r"\*", r".+"))


_PATTERNS = [_rx(p) for _, p in FACTS_USED]


def used(path: str) -> bool:
    return any(r.fullmatch(path) for r in _PATTERNS)


def _lib():
    """grp_records.usable, or None when grp-records here doesn't have it yet."""
    try:
        from grp_records import usable  # noqa: PLC0415
        return usable
    except Exception:
        pass
    for p in (os.environ.get("GRP_RECORDS_SRC"), APP / "_vendor" / "grp-records" / "src",
              APP.parent / "grp-records" / "src"):
        if p and Path(p).is_dir() and str(p) not in sys.path:
            sys.path.append(str(p))
    try:
        from grp_records import usable  # noqa: PLC0415
        return usable
    except Exception:
        return None


def gate_dir() -> Path:
    if os.environ.get("CAM_FACT_GATE_DIR"):
        return Path(os.environ["CAM_FACT_GATE_DIR"])
    return APP / "_schemas" if (APP / "_schemas").is_dir() else APP / ".fact_gate"


@dataclass
class Used:
    value: Any
    usable: bool
    label: str | None


@dataclass
class Blocked:
    record_id: str
    path: str
    label: str


@dataclass
class AppGate:
    """The gate as this app uses it. `gate` None = off (module missing); `note` = one line for the records status."""
    gate: Any = None
    note: str = ""
    lib: Any = None
    mode: str | None = None                 # fixed mode (tests); None = read GRP_FACT_GATE each time
    blocked: list[Blocked] = field(default_factory=list)

    @property
    def on(self) -> bool:
        return self.gate is not None and self.current_mode() != "off"

    def current_mode(self) -> str:
        if self.gate is None or self.lib is None:
            return "off"
        return self.mode or self.lib.gate_mode()

    def use(self, record_type: str, record_id: str, path: str, value: Any, what: str | None = None) -> Used:
        """The value to use, or None (enforce) with the label. A value the record doesn't hold has nothing to gate."""
        if value is None or not self.on:
            return Used(value, True, None)
        u = self.gate.use(record_type, record_id, path, value, what=what, mode=self.current_mode())
        if not u.usable and u.label:
            if not any(b.record_id == record_id and b.path == path for b in self.blocked):
                self.blocked.append(Blocked(record_id, path, u.label))
        return Used(u.value, u.usable, u.label)

    def judged(self, record_type: str, record_id: str, path: str) -> bool:
        """Whether the gate holds this fact itself or facts below it (else it judges it by the facts beside it)."""
        rg = self.gate.record(record_type, record_id) if self.gate is not None else None
        if rg is None:
            return False
        return path in rg.usable or path in rg.unusable or any(
            p.startswith(path + ".") or p.startswith(path + "[") for p in list(rg.usable) + list(rg.unusable))

    def status_line(self) -> str:
        if self.gate is None:
            return self.note or NOT_ON_SERVER
        m = self.current_mode()
        if m == "off":
            return "Fact checks are off here (GRP_FACT_GATE=off): lease terms are used as recorded."
        head = ("Fact checks: grace period until " + m.split(":", 1)[1] + ": lease terms not yet confirmed are used "
                "and labelled.") if m.startswith("grace") else \
            "Fact checks: lease terms not yet confirmed are not used."
        built = getattr(self.gate, "built_at", "")
        extra = getattr(self.gate, "note", "")
        return " ".join(x for x in (head, f"Checked {built[:16].replace('T', ' ')}." if built else "", extra) if x)


def load(folder: Path | None = None) -> AppGate:
    lib = _lib()
    if lib is None:
        return AppGate(None, NOT_ON_SERVER)
    try:
        return AppGate(lib.Gate.load(folder or gate_dir()), lib=lib)
    except Exception:
        log.exception("fact gate couldn't be read")
        return AppGate(lib.Gate(note="The fact gate couldn't be read."), lib=lib)


def build_and_write(db_url: str, bodies: list[dict], folder: Path | None = None) -> Path | None:
    """The gate for these lease records, written for the pages. Never raises: on any error it logs and writes none."""
    try:
        lib = _lib()
        if lib is None:
            return None
        from grp_records.db import DB  # noqa: PLC0415
        db = DB(db_url)
        try:
            recs = [("lease", b["lease_id"], b) for b in bodies if isinstance(b, dict) and b.get("lease_id")]
            g = lib.build(db, recs)
        finally:
            try:
                db.close()
            except Exception:
                pass
        out = Path(folder or gate_dir())
        out.mkdir(parents=True, exist_ok=True)
        return g.write(out)
    except Exception:
        log.exception("fact gate build failed; no gate written")
        return None
