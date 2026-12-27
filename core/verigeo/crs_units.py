# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""CRS fact-finding and empirical distortion checks (units, equal-area, extent suitability).

Upstream VeriGeo treated "not geographic and not EPSG:3857" as metric.  That is wrong for
(a) projected CRSs in feet / US survey feet (distance parameters in metres were applied
unconverted), (b) a UTM zone or State Plane used far outside its area of use, and
(c) CRS labels that contradict the coordinates (degrees labelled as metres).  It also chose a
UTM zone from the bbox *centre* without checking that the extent fits one zone and it fell back
to a hard-coded Pennsylvania bbox when reprojection failed.

Everything here is computed from pyproj metadata and from sampled geometry; no table of
named places or datasets is used.  The only constant knowledge is geodesy.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from pyproj import CRS, Geod, Transformer

GEOD = Geod(ellps="WGS84")

_EQUAL_AREA_METHODS = (
    "equal area", "albers", "equal earth", "mollweide", "sinusoidal", "ease", "cylindrical equal",
    "lambert azimuthal equal area", "eckert iv", "eckert vi",
)
_CONFORMAL_METHODS = ("transverse mercator", "lambert conic conformal", "mercator", "stereographic", "utm")


@dataclass
class CrsFacts:
    crs: CRS
    is_geographic: bool
    is_projected: bool
    linear_unit: Optional[str]
    metres_per_unit: Optional[float]
    is_web_mercator: bool
    is_equal_area: bool
    is_conformal: bool
    method: str
    area_of_use: Optional[Tuple[float, float, float, float]]   # west, south, east, north (deg)
    authority: Optional[str]

    @property
    def is_metric(self) -> bool:
        """Projected, linear unit is the metre (factor 1) and not an area-distorting web projection."""
        return bool(self.is_projected and self.metres_per_unit is not None
                    and abs(self.metres_per_unit - 1.0) < 1e-9 and not self.is_web_mercator)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "authority": self.authority, "name": self.crs.name, "is_geographic": self.is_geographic,
            "is_projected": self.is_projected, "linear_unit": self.linear_unit,
            "metres_per_unit": self.metres_per_unit, "is_web_mercator": self.is_web_mercator,
            "is_equal_area": self.is_equal_area, "is_conformal": self.is_conformal,
            "projection_method": self.method, "area_of_use": self.area_of_use,
        }


def crs_facts(crs_like: Any) -> CrsFacts:
    crs = CRS.from_user_input(crs_like)
    geographic = bool(crs.is_geographic)
    projected = bool(crs.is_projected)
    unit_name = None
    factor = None
    try:
        ax = crs.axis_info[0]
        unit_name = ax.unit_name
        factor = float(ax.unit_conversion_factor) if projected else None
    except Exception:
        pass
    method = ""
    try:
        method = (crs.coordinate_operation.method_name or "") if crs.coordinate_operation else ""
    except Exception:
        method = ""
    lname = (crs.name or "").lower() + " " + method.lower()
    web_merc = ("pseudo-mercator" in lname) or ("popular visualisation" in lname) or crs.to_epsg() in (3857, 900913)
    equal_area = any(m in lname for m in _EQUAL_AREA_METHODS) and not web_merc
    conformal = any(m in lname for m in _CONFORMAL_METHODS)
    aou = None
    try:
        if crs.area_of_use:
            a = crs.area_of_use
            aou = (a.west, a.south, a.east, a.north)
    except Exception:
        aou = None
    auth = None
    try:
        e = crs.to_authority()
        auth = f"{e[0]}:{e[1]}" if e else None
    except Exception:
        auth = None
    return CrsFacts(crs, geographic, projected, unit_name, factor, web_merc, equal_area, conformal, method, aou, auth)


def bounds_wgs84(gdf: Any) -> Tuple[float, float, float, float]:
    """Bounds in lon/lat.  Raises (never falls back to a made-up bbox)."""
    if gdf.crs is None:
        raise ValueError("layer has no CRS; assign the correct source CRS explicitly")
    g = gdf.geometry[gdf.geometry.notna() & ~gdf.geometry.is_empty]
    if len(g) == 0:
        raise ValueError("layer has no non-empty geometry; cannot determine extent")
    if not CRS.from_user_input(gdf.crs).is_geographic:
        g = g.to_crs("EPSG:4326")
    b = tuple(float(v) for v in g.total_bounds)
    if not all(math.isfinite(v) for v in b):
        raise ValueError(f"non-finite extent after reprojection to EPSG:4326: {b}")
    return b  # type: ignore[return-value]


def suspect_crs_label(gdf: Any) -> Optional[str]:
    """Detect coordinates that contradict the declared CRS (e.g. degrees labelled as metres)."""
    if gdf.crs is None:
        return None
    facts = crs_facts(gdf.crs)
    g = gdf.geometry[gdf.geometry.notna() & ~gdf.geometry.is_empty]
    if len(g) == 0:
        return None
    minx, miny, maxx, maxy = (float(v) for v in g.total_bounds)
    if facts.is_projected and max(abs(minx), abs(maxx)) <= 180.0 and max(abs(miny), abs(maxy)) <= 90.0:
        span = max(maxx - minx, maxy - miny)
        if span < 20.0:
            return (f"CRS '{facts.crs.name}' is projected ({facts.linear_unit}) but all coordinates lie within "
                    f"±180/±90 (span {span:.4g}); the data are probably geographic degrees mislabelled as projected")
    if facts.is_geographic and (max(abs(minx), abs(maxx)) > 180.0 + 1e-6 or max(abs(miny), abs(maxy)) > 90.0 + 1e-6):
        return (f"CRS '{facts.crs.name}' is geographic but coordinates reach ({minx:.4g},{miny:.4g})..({maxx:.4g},{maxy:.4g}); "
                "the data are probably projected metres mislabelled as degrees")
    return None


def outside_area_of_use(gdf: Any, facts: CrsFacts) -> Optional[float]:
    """Fraction of the layer extent lying outside the CRS area of use (None if unknown)."""
    if facts.area_of_use is None or not facts.is_projected:
        return None
    try:
        w, s, e, n = bounds_wgs84(gdf)
    except Exception:
        return None
    aw, as_, ae, an = facts.area_of_use
    if aw > ae:   # antimeridian-crossing area of use: not evaluated
        return None
    ix = max(0.0, min(e, ae) - max(w, aw))
    iy = max(0.0, min(n, an) - max(s, as_))
    tot = max((e - w) * (n - s), 1e-12)
    return float(1.0 - (ix * iy) / tot)


def metres_to_crs_units(distance_m: float, facts: CrsFacts) -> float:
    if not facts.is_projected or facts.metres_per_unit is None:
        raise ValueError("distance in metres cannot be expressed in the units of a geographic CRS")
    return float(distance_m) / facts.metres_per_unit


def _utm_epsg(lon: float, lat: float) -> str:
    zone = int(math.floor((lon + 180.0) / 6.0)) + 1
    zone = max(1, min(60, zone))
    return f"EPSG:{(32600 if lat >= 0 else 32700) + zone}"


def local_crs(kind: str, lon0: float, lat0: float) -> CRS:
    """Custom azimuthal CRS centred on the data ('laea' equal-area or 'aeqd' equidistant)."""
    proj = {"laea": "laea", "aeqd": "aeqd"}[kind]
    return CRS.from_proj4(
        f"+proj={proj} +lat_0={lat0:.6f} +lon_0={lon0:.6f} +x_0=0 +y_0=0 +datum=WGS84 +units=m +no_defs"
    )


def sample_distortion(crs: CRS, bounds: Tuple[float, float, float, float], n: int = 64, seed: int = 7) -> Dict[str, float]:
    """Measured planar-vs-geodesic *distance* error (%) for random point pairs inside ``bounds``.

    This is an empirical check of the chosen CRS (not an assumption): pairs are drawn inside
    the data extent, projected, and the planar length is compared with the WGS84 geodesic.
    """
    rng = np.random.default_rng(seed)
    w, s, e, nn = bounds
    lons = rng.uniform(w, e, size=(n, 2))
    lats = rng.uniform(s, nn, size=(n, 2))
    tr = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    x1, y1 = tr.transform(lons[:, 0], lats[:, 0])
    x2, y2 = tr.transform(lons[:, 1], lats[:, 1])
    planar = np.hypot(np.asarray(x2) - np.asarray(x1), np.asarray(y2) - np.asarray(y1))
    _, _, geod = GEOD.inv(lons[:, 0], lats[:, 0], lons[:, 1], lats[:, 1])
    geod = np.asarray(geod)
    ok = (geod > 1.0) & np.isfinite(planar)
    if ok.sum() == 0:
        return {"max_distance_error_pct": float("nan"), "mean_distance_error_pct": float("nan"), "pairs": 0}
    err = np.abs(planar[ok] - geod[ok]) / geod[ok] * 100.0
    return {"max_distance_error_pct": float(err.max()), "mean_distance_error_pct": float(err.mean()), "pairs": int(ok.sum())}


@dataclass
class MetricCrsChoice:
    crs: CRS
    code: str
    purpose: str
    rationale: str
    distortion: Dict[str, float]
    warnings: List[str] = field(default_factory=list)


def choose_metric_crs(
    bounds: Tuple[float, float, float, float],
    *,
    equal_area: bool,
    max_distance_error_pct: float = 0.1,
) -> MetricCrsChoice:
    """Pick a planar metric CRS whose *measured* error over the extent is acceptable.

    Preference order: UTM (conformal) when the extent fits a zone, then a local LAEA/AEQD centred
    on the data.  Extents that no planar CRS can represent within tolerance are reported with a
    warning recommending geodesic computation.
    """
    w, s, e, n = bounds
    lon0 = 0.5 * (w + e)
    lat0 = 0.5 * (s + n)
    candidates: List[Tuple[str, CRS, str]] = []
    if equal_area:
        candidates.append(("laea", local_crs("laea", lon0, lat0), "area-preserving local Lambert azimuthal equal-area"))
    else:
        if abs(lat0) < 80.0 and (e - w) <= 6.0:
            code = _utm_epsg(lon0, lat0)
            candidates.append((code, CRS.from_user_input(code), "conformal UTM zone fitted to extent"))
        candidates.append(("aeqd", local_crs("aeqd", lon0, lat0), "local azimuthal equidistant centred on data"))
    best: Optional[MetricCrsChoice] = None
    for key, crs, purpose in candidates:
        d = sample_distortion(crs, (w, s, e, n))
        choice = MetricCrsChoice(crs, key if key.startswith("EPSG") else crs.to_proj4(), purpose, purpose, d)
        if best is None or d["max_distance_error_pct"] < best.distortion["max_distance_error_pct"]:
            best = choice
        if equal_area or d["max_distance_error_pct"] <= max_distance_error_pct:
            best = choice
            break
    assert best is not None
    if not equal_area and best.distortion["max_distance_error_pct"] > max_distance_error_pct:
        best.warnings.append(
            f"best planar CRS still has up to {best.distortion['max_distance_error_pct']:.3f}% distance error over this "
            f"extent ({e - w:.1f}° x {n - s:.1f}°); prefer geodesic distances"
        )
    best.rationale = (f"{best.purpose}; measured max planar-vs-geodesic distance error "
                      f"{best.distortion['max_distance_error_pct']:.4f}%")
    return best


def area_ratio_vs_equal_area(gdf: Any, bounds: Tuple[float, float, float, float]) -> Dict[str, float]:
    """Compare layer area in its own CRS with the local equal-area truth (empirical)."""
    ea = local_crs("laea", 0.5 * (bounds[0] + bounds[2]), 0.5 * (bounds[1] + bounds[3]))
    g = gdf.geometry[gdf.geometry.notna() & ~gdf.geometry.is_empty]
    own = float(g.area.sum())
    ref = float(g.to_crs(ea).area.sum())
    return {"area_in_layer_crs": own, "area_equal_area": ref,
            "relative_error_pct": float(abs(own - ref) / max(ref, 1e-12) * 100.0)}
