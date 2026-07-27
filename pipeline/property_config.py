"""
property_config.py — Per-property configuration for the CAM True-Up tool
=========================================================================
Properties are configured via YAML files at:
    data/{property_code}/config.yaml

The pipeline auto-discovers any folder under data/ that contains a config.yaml.
Adding a new property requires only that file — no code changes.

Usage
-----
    from property_config import PropertyConfig, get_config, list_properties

    cfg = get_config('tcam')
    props = discover_properties(data_dir)   # for a property selector

YAML schema
-----------
See data/tcam/config.yaml for a fully-annotated example.
Required fields: property_code, property_name.
Everything else has sensible defaults.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any


# ── Sub-config dataclasses ────────────────────────────────────────────────────

@dataclass
class BuildingConfig:
    """One building in a multi-building property's pro-rata allocation schedule."""
    name:       str = ''          # display label, e.g. 'Building 1'
    yardi_code: str = ''          # Yardi property code, e.g. 'tcam-1'
    share_pct:  float = 0.0       # decimal fraction, e.g. 0.277 for 27.7%
    notes:      str = ''


# ── Main PropertyConfig dataclass ─────────────────────────────────────────────

@dataclass
class PropertyConfig:
    """All per-property constants consumed by the CAM true-up engine."""

    # ── Identifiers ────────────────────────────────────────────────────────────
    property_code:         str
    property_name:         str = ''
    property_display_name: str = ''
    property_address:      str = ''

    # ── Buildings / pro-rata schedule ─────────────────────────────────────────
    # Empty = single-building property (no cross-building reallocation checks).
    buildings: List[BuildingConfig] = field(default_factory=list)

    # Yardi property codes to exclude entirely from the CAM pool
    # (e.g. ground lease / garage entities that don't participate in CAM).
    excluded_property_codes: List[str] = field(default_factory=list)

    # ── Matching tolerances ────────────────────────────────────────────────────
    # A multi-building reference group "ties" to the pro-rata schedule when
    # every building's actual share is within this absolute percentage-point
    # tolerance of its configured share_pct (e.g. 0.01 = within 1 point).
    tie_tolerance_pct: float = 0.01

    # A multi-building reference group's total dollar amount must also be
    # non-zero and each building's line must be within this dollar amount of
    # its pro-rata-implied share, whichever tolerance is looser.
    tie_tolerance_dollars: float = 1.00

    # ── Keyword flags ─────────────────────────────────────────────────────────
    # Case-insensitive regex patterns checked against each transaction's
    # description and remarks fields. Any match -> "Flagged for review".
    # None = use DEFAULT_FLAG_KEYWORDS below.
    flag_keywords: Optional[List[str]] = None

    # ── GL scope ───────────────────────────────────────────────────────────────
    # Account code prefixes considered part of the CAM-recoverable expense pool.
    # Empty = all expense accounts (6xxxxx) in scope.
    cam_account_prefixes: List[str] = field(default_factory=list)

    # ── Nexus AP detail cross-check ───────────────────────────────────────────
    # Maps the property label used in Nexus AP exports (Line Item Property
    # Name column) to the matching Yardi building code used in the GL.
    # Nexus property names not listed here are treated as out of CAM scope
    # (e.g. a 4th building, garage entity, or an unrelated property that
    # happens to share a vendor/invoice batch) and are dropped with a count
    # reported, same as excluded_property_codes on the GL side.
    nexus_property_map: Dict[str, str] = field(default_factory=dict)

    # ── Output naming ──────────────────────────────────────────────────────────
    file_prefix: str = 'CAM'

    # ─────────────────────────────────────────────────────────────────────────

    @classmethod
    def load(cls, property_code: str, data_dir: str = 'data') -> 'PropertyConfig':
        import yaml
        config_path = os.path.join(data_dir, property_code, 'config.yaml')
        if not os.path.exists(config_path):
            raise FileNotFoundError(f'Property config not found: {config_path}')
        with open(config_path, 'r', encoding='utf-8') as f:
            raw = yaml.safe_load(f) or {}
        return cls._from_dict(raw)

    @classmethod
    def _from_dict(cls, d: Dict[str, Any]) -> 'PropertyConfig':
        buildings = []
        for b in (d.get('buildings') or []):
            buildings.append(BuildingConfig(
                name       = str(b.get('name', '')),
                yardi_code = str(b.get('yardi_code', '')),
                share_pct  = float(b.get('share_pct', 0.0)),
                notes      = str(b.get('notes', '')),
            ))

        return cls(
            property_code           = str(d.get('property_code', '')),
            property_name           = str(d.get('property_name', '')),
            property_display_name   = str(d.get('property_display_name', '')),
            property_address        = str(d.get('property_address', '')),
            buildings                = buildings,
            excluded_property_codes  = [str(c).strip().lower() for c in (d.get('excluded_property_codes') or [])],
            tie_tolerance_pct        = float(d.get('tie_tolerance_pct', 0.01)),
            tie_tolerance_dollars    = float(d.get('tie_tolerance_dollars', 1.00)),
            flag_keywords            = (
                [str(k) for k in d['flag_keywords']] if d.get('flag_keywords') else None
            ),
            cam_account_prefixes     = [str(p) for p in (d.get('cam_account_prefixes') or [])],
            nexus_property_map      = {
                str(k): str(v) for k, v in (d.get('nexus_property_map') or {}).items()
            },
            file_prefix              = str(d.get('file_prefix', 'CAM')),
        )

    # ── Computed properties ───────────────────────────────────────────────────

    @property
    def is_multi_building(self) -> bool:
        return len(self.buildings) > 1

    @property
    def building_schedule(self) -> Dict[str, float]:
        """Map of yardi_code -> share_pct for this property's buildings."""
        return {b.yardi_code.strip().lower(): b.share_pct for b in self.buildings if b.yardi_code}

    def schedule_total(self) -> float:
        return sum(b.share_pct for b in self.buildings)

    def display(self) -> str:
        return self.property_display_name or self.property_name or self.property_code

    def effective_flag_keywords(self) -> List[str]:
        return self.flag_keywords if self.flag_keywords is not None else list(DEFAULT_FLAG_KEYWORDS)

    def compiled_flag_patterns(self) -> List['re.Pattern']:
        return [re.compile(re.escape(k), re.IGNORECASE) if _is_plain(k) else re.compile(k, re.IGNORECASE)
                for k in self.effective_flag_keywords()]


def _is_plain(pattern: str) -> bool:
    """True if pattern has no regex metacharacters (treat as a literal keyword)."""
    return not re.search(r'[.^$*+?{}\[\]\\|()]', pattern)


# Default keyword list used when a property config doesn't override it.
# Deliberately narrow: routine monthly accrual/reversal pairs ("reversal of",
# "reversed by") are normal accounting mechanics, not exceptions, and match
# a large fraction of any GL — including them would swamp the review queue
# with noise. These target ad-hoc journal-entry corrections specifically.
DEFAULT_FLAG_KEYWORDS: List[str] = [
    'reclass',
    'rcls',
    'recode',
    'correcting entry',
]


# ── Property discovery ────────────────────────────────────────────────────────

def discover_properties(data_dir: str) -> List[Dict[str, Any]]:
    """Scan data_dir for property folders containing a config.yaml."""
    results = []
    if not os.path.isdir(data_dir):
        return results
    for entry in sorted(os.scandir(data_dir), key=lambda e: e.name):
        if not entry.is_dir():
            continue
        cfg_path = os.path.join(entry.path, 'config.yaml')
        if not os.path.exists(cfg_path):
            continue
        try:
            cfg = PropertyConfig.load(entry.name, data_dir)
            results.append({
                'code':         cfg.property_code or entry.name,
                'display_name': cfg.display(),
                'address':      cfg.property_address,
                'cfg':          cfg,
            })
        except Exception:
            pass
    return results


_HERE = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_DATA_DIR = os.path.join(_HERE, '..', 'data')


def get_config(property_code: str) -> Optional[PropertyConfig]:
    if not property_code:
        return None
    try:
        return PropertyConfig.load(str(property_code).strip().lower(), _DEFAULT_DATA_DIR)
    except FileNotFoundError:
        return None


def list_properties(data_dir: Optional[str] = None) -> List[str]:
    d = data_dir or _DEFAULT_DATA_DIR
    return [p['code'] for p in discover_properties(d)]
