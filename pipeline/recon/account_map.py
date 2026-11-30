"""GL account -> how it reaches tenants: proposed from the account's name, number and GL section; a person confirms.

Each account gets:
  pool          'opex' | 'taxes' | 'excluded' | 'separately_billed'
  exclusion     the lease-master exclusion category the cost falls in (a lease that excludes it drops it), or None
  cap_category  the controllable-cap category that makes it uncontrollable (utilities, snow_and_ice, insurance,
                taxes, security, amenity_subsidies ...), or None = controllable
  variable      True when the cost moves with occupancy (grossed up), False when fixed
  why           how the proposal was reached, in words
  confirmed     True once a person has confirmed it (data/<property>/account_map.yaml)

Confirmed answers live in data/<property>/account_map.yaml:

    "613115":
      pool: separately_billed
      exclusion: charges_to_specific_tenants
      cap_category: utilities
      variable: true
      confirmed_by: <name>
      confirmed_on: 2026-12-01
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass

import yaml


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


# (words in the account name, exclusion category) - checked in order
_EXCLUSION_WORDS = [
    (("leasing commission", "brokerage"), "leasing_commissions"),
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


def propose(account: str, name: str, section: str | None) -> AccountMapping:
    sec = (section or "").upper()
    why = []
    exclusion = next((cat for words, cat in _EXCLUSION_WORDS if _has(name, words)), None)
    cap = next((cat for words, cat in _CAP_WORDS if _has(name, words)), None)
    if _has(name, ("real estate tax", "property tax", "tax consultant")) and not sec.startswith("OPERATING EXPENSES - NON"):
        pool = "taxes"
        exclusion = None
        why.append("named as real estate tax")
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
        elif account[:1] == "6" and account < "680000":
            why.append("property operating expense account (6xxxxx below 680000)")
        else:
            pool = "excluded"
            why.append("outside the property operating expense accounts")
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


def build(pool_lines, confirmed: dict[str, dict] | None = None) -> dict[str, AccountMapping]:
    confirmed = confirmed or {}
    out = {}
    for ln in pool_lines:
        m = propose(ln.account, ln.name, ln.section)
        c = confirmed.get(ln.account)
        if c:
            m.pool = c.get("pool", m.pool)
            m.exclusion = c.get("exclusion", m.exclusion)
            m.cap_category = c.get("cap_category", m.cap_category)
            m.variable = bool(c.get("variable", m.variable))
            m.confirmed = True
            m.confirmed_by = c.get("confirmed_by")
            m.why = f"confirmed by {c.get('confirmed_by') or 'a person'}" + (
                f" on {c.get('confirmed_on')}" if c.get("confirmed_on") else "")
        out[ln.account] = m
    return out


def to_yaml(mappings: dict[str, AccountMapping], confirmed_by: str, confirmed_on: str) -> str:
    """The map as a confirmed-answers file (what a person saves after checking each row)."""
    data = {}
    for a, m in sorted(mappings.items()):
        d = asdict(m)
        data[a] = {"name": d["name"], "pool": d["pool"], "exclusion": d["exclusion"],
                   "cap_category": d["cap_category"], "variable": d["variable"],
                   "confirmed_by": confirmed_by, "confirmed_on": confirmed_on}
    return yaml.safe_dump(data, sort_keys=True, allow_unicode=True)
