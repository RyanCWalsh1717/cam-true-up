"""GL account -> how it reaches tenants: proposed from the account's name, number and GL section; a person confirms.

Each account gets:
  pool          'opex' | 'taxes' | 'excluded' | 'separately_billed'
  exclusion     the lease-master exclusion category the cost falls in (a lease that excludes it drops it), or None
  cap_category  the controllable-cap category that makes it uncontrollable (utilities, snow_and_ice, insurance,
                taxes, security, amenity_subsidies ...), or None = controllable
  variable      True when the cost moves with occupancy (grossed up), False when fixed
  variable_pct  the part of the cost that moves with occupancy (0.6 = 60% variable / 40% fixed), when known; the
                gross-up applies to this part only. None = all (variable=True) or none (variable=False).
  why           how the proposal was reached, in words
  confirmed     True once a person has confirmed it

Two files can hold answers, read in this order (later wins):

  data/coa/<chart>.yaml           one per chart of accounts (GRP's Yardi chart, a property's MRI chart), shared by
                                  every property on that chart. Entries carry `evidence` (e.g. what Kardin did) and
                                  count as CONFIRMED only when they carry `confirmed_by`; otherwise they replace the
                                  name-based proposal but stay proposals.
  data/<property>/account_map.yaml  property-specific answers (same format).

    "613110":
      name: Utilities-Electricity
      pool: opex
      cap_category: utilities
      variable_pct: 0.6
      evidence: "Kardin TCAM 2025: grossed up on 60% ('40% Fixed') in every schedule"
      confirmed_by: <name>
      confirmed_on: 2026-12-01
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass

import yaml

_HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.normpath(os.path.join(_HERE, "..", "..", "data"))


@dataclass
class AccountMapping:
    account: str
    name: str
    pool: str
    exclusion: str | None
    cap_category: str | None
    variable: bool
    why: str
    confirmed: bool = False
    confirmed_by: str | None = None
    variable_pct: float | None = None
    evidence: str | None = None

    @property
    def variable_share(self) -> float:
        """The part of the cost grossed up: variable_pct when known, else all or nothing."""
        if self.variable_pct is not None:
            return max(0.0, min(1.0, float(self.variable_pct)))
        return 1.0 if self.variable else 0.0


# (words in the account name, exclusion category) - checked in order
_EXCLUSION_WORDS = [
    (("leasing commission", "brokerage", "leasing expense"), "leasing_commissions"),
    (("fund legal", "fund admin", "audit fee", "appraisal"), "landlord_entity_costs"),
    (("work order offset", "tenant related expense"), "charges_to_specific_tenants"),
    (("financing cost", "acquisition cost"), "sale_or_financing_costs"),
    (("marketing", "advertis", "promotion"), "marketing_costs"),
    (("charit", "donation", "political", "sponsorship"), "political_or_charitable"),
    (("interest expense", "mortgage interest", "loan fee", "debt service"), "debt_service"),
    (("ground rent", "ground lease"), "ground_rent"),
    (("depreciation", "amortization"), "depreciation_non_cash"),
    (("penalt", "fine"), "fines_penalties"),
    (("late fee", "late charge"), "late_fees_ll_payments"),
    (("tenant improvement", "ti allowance"), "ti_for_other_tenants"),
    (("legal",), "legal_fees_tenant_disputes"),
    (("reserve",), "reserves_for_future"),
    (("tenant electric", "submeter", "reimbursable", "billback", "bill back"), "charges_to_specific_tenants"),
    (("capital", "capex"), "capital_improvements_general"),
]
_CAP_WORDS = [
    (("electric", "gas", "water", "sewer", "utilit", "steam", "fuel", "energy"), "utilities"),
    (("snow", "ice removal"), "snow_and_ice"),
    (("insurance",), "insurance"),
    (("real estate tax", "property tax", "tax consultant"), "taxes"),
    (("security",), "security"),
    (("amenit", "food service", "fitness"), "amenity_subsidies"),
    (("union",), "union_wages"),
]
_VARIABLE_WORDS = ("clean", "janitor", "trash", "electric", "gas", "water", "sewer", "utilit", "management fee",
                   "supplies", "tenant relations", "food service")


def _has(name: str, words) -> bool:
    n = name.lower()
    return any(w in n for w in words)


def _is_operating_number(account: str) -> bool:
    """Property operating-expense account by number: GRP's Yardi chart is 6 digits, 6xxxxx below 680000 (680xxx+ is
    non-recoverable); an MRI chart is 8 digits with operating expenses in 5xxxxxxx-6xxxxxxx."""
    a = str(account)
    if len(a) == 6:
        return a[:1] == "6" and a < "680000"
    if len(a) == 8:
        return a[:1] in ("5", "6")
    return False


def propose(account: str, name: str, section: str | None) -> AccountMapping:
    sec = (section or "").upper()
    why = []
    exclusion = next((cat for words, cat in _EXCLUSION_WORDS if _has(name, words)), None)
    cap = next((cat for words, cat in _CAP_WORDS if _has(name, words)), None)
    if _has(name, ("real estate tax", "property tax", "tax consultant", "re tax consult", "real property tax")) \
            and not sec.startswith("OPERATING EXPENSES - NON"):
        pool = "taxes"
        exclusion = None
        why.append("named as real estate tax")
    elif _has(name, ("non-esc", "non esc", "non-recov", "non recov")) or name.upper().startswith("NR-"):
        pool = "excluded"
        why.append("named as non-escalatable / non-recoverable")
    elif "NON RECOVERABLE" in sec or "NON-RECOVERABLE" in sec:
        pool = "excluded"
        why.append(f"the GL books it under '{section}'")
    elif sec and "RECOVERABLE" not in sec:
        pool = "excluded"
        why.append(f"the GL books it outside operating expenses ('{section}')")
    elif exclusion == "charges_to_specific_tenants":
        pool = "separately_billed"
        why.append("named as a tenant reimbursement / billback (billed to the tenant directly, not through opex)")
    else:
        pool = "opex"
        if sec:
            why.append(f"the GL books it under '{section}'")
        elif _is_operating_number(account):
            why.append("property operating expense account by number")
        else:
            pool = "excluded"
            why.append("outside the property operating expense accounts")
        if pool == "opex" and exclusion in ("leasing_commissions", "landlord_entity_costs", "sale_or_financing_costs",
                                            "debt_service", "political_or_charitable", "marketing_costs"):
            why.append("proposed excluded only for leases that list it; otherwise included")
    if exclusion and pool != "separately_billed":
        why.append(f"name suggests '{exclusion.replace('_', ' ')}'")
    if cap:
        why.append(f"name suggests uncontrollable '{cap.replace('_', ' ')}'")
    variable = _has(name, _VARIABLE_WORDS)
    why.append("varies with occupancy" if variable else "fixed with occupancy")
    return AccountMapping(account, name, pool, exclusion, cap, variable, "proposed: " + "; ".join(why))


def load_confirmed(path: str) -> dict[str, dict]:
    if not path or not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {str(k): (v or {}) for k, v in data.items()}


def chart_for(property_code: str | None, data_dir: str = DATA_DIR) -> str | None:
    """The chart of accounts a property's GL uses (data/coa/properties.yaml), or None when not listed."""
    if not property_code:
        return None
    path = os.path.join(data_dir, "coa", "properties.yaml")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get(str(property_code).strip().lower())


def load_for(property_code: str | None = None, chart: str | None = None, data_dir: str = DATA_DIR) -> dict[str, dict]:
    """The chart's shared answers, then the property's own (property wins). Either file may be missing. `chart`
    defaults to the property's listed chart."""
    chart = chart or chart_for(property_code, data_dir)
    out: dict[str, dict] = {}
    if chart:
        out.update(load_confirmed(os.path.join(data_dir, "coa", f"{chart}.yaml")))
    if property_code:
        for k, v in load_confirmed(os.path.join(data_dir, property_code, "account_map.yaml")).items():
            prev = out.get(k, {})
            merged = {**prev, **v}
            if prev.get("evidence") and v.get("evidence") and prev["evidence"] != v["evidence"]:
                merged["evidence"] = f"{prev['evidence']}; {v['evidence']}"
            out[k] = merged
    return out


def build(pool_lines, confirmed: dict[str, dict] | None = None) -> dict[str, AccountMapping]:
    """Proposal per pool account, overridden by any answer on file. An answer counts as confirmed when it names who
    confirmed it; an answer without `confirmed_by` (e.g. evidence from Kardin's schedules) stays a proposal."""
    confirmed = confirmed or {}
    out = {}
    for ln in pool_lines:
        m = propose(ln.account, ln.name, ln.section)
        c = confirmed.get(ln.account)
        if c:
            m.pool = c.get("pool", m.pool)
            m.exclusion = c.get("exclusion", m.exclusion)
            m.cap_category = c.get("cap_category", m.cap_category)
            if c.get("variable_pct") is not None:
                m.variable_pct = float(c["variable_pct"])
                m.variable = m.variable_pct > 0
            else:
                m.variable = bool(c.get("variable", m.variable))
            m.evidence = c.get("evidence")
            if c.get("confirmed_by"):
                m.confirmed = True
                m.confirmed_by = c.get("confirmed_by")
                m.why = f"confirmed by {c.get('confirmed_by')}" + (
                    f" on {c.get('confirmed_on')}" if c.get("confirmed_on") else "")
            else:
                m.why = "proposed from evidence: " + (m.evidence or "answer on file without a confirmer")
        out[ln.account] = m
    return out


def to_yaml(mappings: dict[str, AccountMapping], confirmed_by: str, confirmed_on: str) -> str:
    """The map as a confirmed-answers file (what a person saves after checking each row)."""
    data = {}
    for a, m in sorted(mappings.items()):
        d = asdict(m)
        row = {"name": d["name"], "pool": d["pool"], "exclusion": d["exclusion"],
               "cap_category": d["cap_category"], "variable": d["variable"]}
        if d.get("variable_pct") is not None:
            row["variable_pct"] = d["variable_pct"]
        if d.get("evidence"):
            row["evidence"] = d["evidence"]
        row.update({"confirmed_by": confirmed_by, "confirmed_on": confirmed_on})
        data[a] = row
    return yaml.safe_dump(data, sort_keys=True, allow_unicode=True)
