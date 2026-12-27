# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Evidence-based attribute scale typing (extensive / intensive / nominal / unknown).

Why this replaces upstream VeriGeo's ``classify_attribute_semantics``
---------------------------------------------------------------------
Upstream (NS-VGP/1.0) had four defects that silently corrupt aggregation:

1. Pattern precedence: *nominal* patterns were tested first with ``(^|_)state``
   / ``county`` / ``zone`` / ``class`` / ``type`` anywhere in the name, so
   ``county_population``, ``state_pop`` or ``zone_count`` were typed *nominal*
   and then excluded from interpolation (counts silently dropped).
2. Numeric data stored as text ("12,345", "7.5%") was typed nominal from its
   dtype alone, and zero-padded codes stored as ints lost their identity.
3. The final fallback was ``"intensive"`` for anything unrecognised, so an
   unknown total (e.g. ``households_2020``) was area-averaged instead of
   conserved.  Unknown must stay unknown and be surfaced to the caller.
4. Name/value contradictions (a "rate" column holding 1e6, a "count" column
   holding fractions, an "id" column that is a measurement) were never noticed.

The head-noun rule used here: in a compound name the *last* recognised
measurement token decides (``county_population`` -> population -> extensive,
``pop_density`` -> density -> intensive, ``state_name`` -> name -> nominal).
Intensive modifiers that change the support semantics (``per``, ``rate``,
``share``, ``density``, ``median`` ...) outrank an extensive head
(``population_share``).

The vocabulary below is *linguistic* (what a column name denotes), not a
dataset or domain template; callers can always pass ``overrides`` and the
result carries the evidence so a human or an LLM can audit it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np

EXTENSIVE = "extensive"
INTENSIVE = "intensive"
NOMINAL = "nominal"
UNKNOWN = "unknown"

# Tokens are lower-case alphanumeric fragments of the column name.
_INTENSIVE_MODIFIERS = {
    "rate", "density", "pct", "percent", "percentage", "ratio", "share", "fraction",
    "prop", "proportion", "per", "capita", "index", "mean", "avg", "average", "median",
    "mode", "score", "gini", "prevalence", "mortality", "incidence", "probability",
    "prob", "albedo", "slope", "aspect", "elevation", "altitude", "temp", "temperature",
    "ndvi", "evi", "ndwi", "mndwi", "nbr", "savi", "lst", "aqi", "pm10", "no2", "o3",
    "concentration", "intensity", "yield", "price", "cost", "speed", "age", "height",
    "depth", "emissivity", "reflectance", "radiance",
}
_EXTENSIVE_HEADS = {
    "pop", "population", "total", "count", "cnt", "sum", "num", "number", "households",
    "household", "hh", "units", "cases", "deaths", "births", "emissions", "tons", "tonnes",
    "volume", "area", "aland", "awater", "crimes", "incidents", "jobs", "employment",
    "workers", "students", "enrollment", "population", "gdp", "revenue", "length",
    "mass", "biomass", "stock", "capacity", "trips", "visits", "vehicles", "buildings",
    "dwellings", "hectares", "acres", "sqm", "km2", "m2", "ha",
}
_NOMINAL_HEADS = {
    "id", "fid", "gid", "oid", "uid", "uuid", "guid", "geoid", "fips", "statefp", "countyfp",
    "tractce", "code", "name", "label", "type", "class", "category", "cat", "zone", "key",
    "zip", "zcta", "zcta5ce20", "iso", "country", "state", "county", "region", "district",
    "city", "street", "address", "status", "kind", "group", "landcover", "lulc", "use",
}
_UNIT_SUFFIX_EXTENSIVE = re.compile(r"(?:^|_)(?:m2|km2|sqm|sqkm|ha|acres|hectares)$")
_PER_UNIT = re.compile(r"(?:^|_)per_?(?:capita|km2|sqkm|ha|100k|100000|1000|1k|10k|household|hh|person|sq\w*)")

_RAW_INTENSIVE = [re.compile(p, re.I) for p in (r"pm2_?5", r"pm_?10", r"(?:^|_)o3(?:$|_)", r"(?:^|_)no2(?:$|_)")]


def _tokens(name: str) -> List[str]:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(name).strip())
    return [t for t in re.split(r"[^A-Za-z0-9]+", s.lower()) if t]


@dataclass
class AttributeTyping:
    column: str
    kind: str
    confidence: float
    evidence: List[str] = field(default_factory=list)
    numeric_as_text: bool = False
    contradictions: List[str] = field(default_factory=list)

    @property
    def usable_for_aggregation(self) -> bool:
        return self.kind in {EXTENSIVE, INTENSIVE}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "column": self.column, "kind": self.kind, "confidence": round(self.confidence, 3),
            "evidence": list(self.evidence), "numeric_as_text": self.numeric_as_text,
            "contradictions": list(self.contradictions),
        }


def coerce_numeric_text(values: Any) -> Optional[np.ndarray]:
    """Parse numbers stored as text ("12,345", "7.5%", " 42 ").  Returns float array or None.

    Leading-zero fixed-width digit strings ("06037") are identifiers, not numbers.
    """
    try:
        arr = np.asarray(values, dtype=object)
    except Exception:
        return None
    if arr.size == 0:
        return None
    out = np.full(arr.shape, np.nan)
    parsed = 0
    nonnull = 0
    zero_padded = 0
    for i, v in enumerate(arr.ravel()):
        if v is None or (isinstance(v, float) and np.isnan(v)):
            continue
        nonnull += 1
        if isinstance(v, (int, float, np.number)):
            out.ravel()[i] = float(v)
            parsed += 1
            continue
        s = str(v).strip()
        if re.fullmatch(r"0\d+", s):
            zero_padded += 1
            continue
        s2 = s.replace(",", "").replace("%", "").replace("$", "").replace(" ", "")
        try:
            out.ravel()[i] = float(s2)
            parsed += 1
        except ValueError:
            continue
    if nonnull == 0 or zero_padded / nonnull > 0.2:
        return None
    if parsed / nonnull < 0.95:
        return None
    return out


def classify_attribute(
    column_name: str,
    values: Any | None = None,
    explicit_overrides: Optional[Dict[str, str]] = None,
) -> AttributeTyping:
    """Classify one attribute using name semantics *and* value evidence."""
    name = str(column_name)
    if explicit_overrides and name in explicit_overrides:
        kind = str(explicit_overrides[name]).lower()
        return AttributeTyping(name, kind, 1.0, ["explicit override"])

    toks = _tokens(name)
    ev: List[str] = []
    name_kind: Optional[str] = None
    name_conf = 0.0

    raw = name.lower()
    if any(p.search(raw) for p in _RAW_INTENSIVE):
        name_kind, name_conf = INTENSIVE, 0.85
        ev.append("name matches an intensive physical quantity")
    elif _PER_UNIT.search(raw):
        name_kind, name_conf = INTENSIVE, 0.9
        ev.append("name contains a 'per <unit>' normalisation")
    elif _UNIT_SUFFIX_EXTENSIVE.search(raw):
        name_kind, name_conf = EXTENSIVE, 0.8
        ev.append("name ends with an additive area unit")
    else:
        # head-noun rule: scan right-to-left for the last recognised token
        head: Optional[str] = None
        head_kind: Optional[str] = None
        for t in reversed(toks):
            if t in _INTENSIVE_MODIFIERS:
                head, head_kind = t, INTENSIVE
                break
            if t in _EXTENSIVE_HEADS:
                head, head_kind = t, EXTENSIVE
                break
            if t in _NOMINAL_HEADS:
                head, head_kind = t, NOMINAL
                break
        if head is not None:
            name_kind, name_conf = head_kind, 0.8
            ev.append(f"head token '{head}' -> {head_kind}")
            # an intensive modifier anywhere before an extensive head makes it a ratio
            if head_kind == EXTENSIVE:
                mods = [t for t in toks if t in {"rate", "density", "pct", "percent", "percentage",
                                                  "ratio", "share", "fraction", "proportion", "per",
                                                  "mean", "avg", "average", "median"}]
                if mods:
                    name_kind, name_conf = INTENSIVE, 0.85
                    ev.append(f"modifier '{mods[0]}' turns the quantity into an intensive ratio")

    # ---- value evidence -------------------------------------------------
    numeric_as_text = False
    arr_num: Optional[np.ndarray] = None
    contradictions: List[str] = []
    text_like = False
    if values is not None:
        try:
            arr = np.asarray(values)
            if arr.dtype.kind in {"U", "S", "O"}:
                coerced = coerce_numeric_text(arr)
                if coerced is not None:
                    numeric_as_text = True
                    arr_num = coerced
                    ev.append("numeric values stored as text were coerced")
                else:
                    text_like = True
            elif arr.dtype.kind in {"i", "u", "f", "b"}:
                arr_num = arr.astype(float)
        except Exception:
            arr_num = None
    if text_like:
        return AttributeTyping(name, NOMINAL, 0.9, ev + ["non-numeric text values"], False, [])

    finite = None
    if arr_num is not None:
        finite = arr_num[np.isfinite(arr_num)]
        if finite.size == 0:
            finite = None

    value_kind: Optional[str] = None
    value_conf = 0.0
    if finite is not None and finite.size >= 3:
        is_int = bool(np.all(np.abs(finite - np.round(finite)) < 1e-9))
        uniq_ratio = len(np.unique(finite)) / finite.size
        vmin, vmax = float(finite.min()), float(finite.max())
        if is_int and uniq_ratio >= 0.98 and vmax - vmin >= finite.size and name_kind is None and finite.size >= 10:
            value_kind, value_conf = NOMINAL, 0.5
            ev.append("unique integers with wide range look like identifiers")
        elif name_kind is None:
            if is_int and vmin >= 0 and vmax <= 12 and len(np.unique(finite)) <= 12:
                value_kind, value_conf = UNKNOWN, 0.0
                ev.append("small-integer codes: could be categories or counts; not auto-typed")
            elif (not is_int) and -1.0 <= vmin and vmax <= 1.0:
                value_kind, value_conf = INTENSIVE, 0.4
                ev.append("fractional values in [-1,1] resemble an index/ratio")
        # contradictions between name semantics and values
        if name_kind == INTENSIVE and any(t in toks for t in ("pct", "percent", "percentage")) and (vmax > 100.0 or vmin < 0.0):
            contradictions.append(f"'percent' column has values outside [0,100] ({vmin:g}..{vmax:g})")
        if name_kind == INTENSIVE and any(t in toks for t in ("share", "fraction", "prop", "proportion", "probability")) and (vmax > 1.0 + 1e-9 or vmin < 0.0):
            contradictions.append(f"fraction column has values outside [0,1] ({vmin:g}..{vmax:g})")
        if name_kind == EXTENSIVE and vmin < 0.0:
            contradictions.append(f"additive quantity has negative values (min {vmin:g})")
        if name_kind == EXTENSIVE and not is_int and any(t in toks for t in ("count", "cnt", "cases", "deaths", "households")):
            contradictions.append("count-like column has fractional values (already apportioned estimates?)")
        if name_kind == NOMINAL and not is_int and finite.size and np.std(finite) > 0 and uniq_ratio < 0.5 and name_kind is not None:
            contradictions.append("identifier-like column holds continuous values")

    if name_kind is not None:
        conf = name_conf - (0.35 if contradictions else 0.0)
        kind = name_kind
        if contradictions and conf < 0.5:
            kind, conf = UNKNOWN, conf
            ev.append("name/value contradiction: left untyped for human or LLM review")
        return AttributeTyping(name, kind, max(conf, 0.0), ev, numeric_as_text, contradictions)
    if value_kind is not None and value_kind != UNKNOWN:
        return AttributeTyping(name, value_kind, value_conf, ev, numeric_as_text, contradictions)
    ev.append("no lexical or value evidence")
    return AttributeTyping(name, UNKNOWN, 0.0, ev, numeric_as_text, contradictions)


def classify_attribute_semantics(
    column_name: str,
    values: Any | None = None,
    explicit_overrides: Optional[Dict[str, str]] = None,
) -> str:
    """Backward compatible string API (``unknown`` is now a legal result)."""
    return classify_attribute(column_name, values, explicit_overrides).kind


def classify_schema(gdf: Any, overrides: Optional[Dict[str, str]] = None) -> Dict[str, AttributeTyping]:
    geom = gdf.geometry.name if hasattr(gdf, "geometry") else None
    out: Dict[str, AttributeTyping] = {}
    for col in gdf.columns:
        if col == geom:
            continue
        out[str(col)] = classify_attribute(str(col), gdf[col].to_numpy(), overrides)
    return out
