# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Scientific verification and SAFE repair of raster / satellite data.

Nothing here is tied to a named product.  Facts are derived from (a) file
metadata (GDAL tags, band descriptions, scales/offsets, nodata), (b) the data
values (always read decimated or windowed, never fully for large rasters), and
(c) a caller-supplied ``expectations`` dict.  A small amount of *generic physical
knowledge* is used and is documented where applied, e.g. reflectance is
dimensionless and normally in [0, 1.2]; a geographic CRS has angular units so a
"metre" resolution cannot be read from it directly; a DEM must not contain void
sentinels inside valid data.

All ``verify_*`` / ``inspect_*`` functions are pure.  Only ``repair_*`` write,
and they always write a NEW file, never modifying the input.
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import os
from dataclasses import replace
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.transform import Affine
from rasterio.warp import reproject, transform as _warp_transform, transform_bounds
from rasterio.windows import Window
from rasterio.windows import transform as _win_transform

from core.verigeo.records import Finding, VerificationReport, file_digest

__all__ = [
    "inspect_raster", "verify_raster", "verify_alignment", "verify_cloud_mask",
    "apply_mask", "verify_resampling", "recommend_resampling",
    "verify_temporal_consistency", "verify_dem", "verify_radiometry",
    "ratio_index_sensitivity", "repair_scale_offset", "repair_align_to_reference",
    "repair_define_nodata", "aggregate_report",
]

PathLike = Union[str, "os.PathLike[str]"]

# ---------------------------------------------------------------------------
# generic helpers
# ---------------------------------------------------------------------------

# Sentinel values that are conventional "no data" markers across raster formats
# (signed 16-bit min, common float fill, unsigned 16-bit max, float32 lowest).
_SENTINELS = (-9999.0, -32768.0, 65535.0, -3.4028234663852886e38)
_CATEGORICAL_OK = {"nearest", "mode"}
_RESAMPLING_NAMES = {r.name: r for r in Resampling}
_M_PER_FOOT = 0.3048


def _rs(name: str) -> Resampling:
    if name not in _RESAMPLING_NAMES:
        raise ValueError(f"unknown resampling method {name!r}")
    return _RESAMPLING_NAMES[name]


def _meters_per_degree(lat_deg: float) -> Tuple[float, float]:
    """(metres per degree longitude, metres per degree latitude) on WGS84 (series expansion)."""
    p = math.radians(lat_deg)
    lat_m = 111132.954 - 559.822 * math.cos(2 * p) + 1.175 * math.cos(4 * p)
    lon_m = 111412.84 * math.cos(p) - 93.5 * math.cos(3 * p)
    return lon_m, lat_m


def _crs_info(crs) -> Dict[str, Any]:
    """CRS facts via pyproj axis info: units name, metres per unit (None if angular)."""
    if crs is None:
        return {"wkt": None, "epsg": None, "units": None, "metres_per_unit": None,
                "is_geographic": None, "is_projected": None}
    import pyproj
    pc = pyproj.CRS.from_wkt(crs.to_wkt())
    unit, factor = None, None
    if pc.axis_info:
        unit = pc.axis_info[0].unit_name
        factor = pc.axis_info[0].unit_conversion_factor
    geo = bool(pc.is_geographic)
    epsg = None
    try:
        epsg = pc.to_epsg(min_confidence=70)
    except Exception:  # pragma: no cover
        pass
    return {"wkt": crs.to_wkt(), "epsg": epsg, "units": unit,
            # for angular CRS the factor is radians/unit, which is not a length
            "metres_per_unit": None if geo else factor,
            "angular_radians_per_unit": factor if geo else None,
            "is_geographic": geo, "is_projected": bool(pc.is_projected)}


def _res_metres(ds) -> Optional[Tuple[float, float]]:
    if ds.crs is None:
        return None
    info = _crs_info(ds.crs)
    rx, ry = abs(ds.transform.a), abs(ds.transform.e)
    if info["is_geographic"]:
        lat = 0.5 * (ds.bounds.bottom + ds.bounds.top)
        lon_m, lat_m = _meters_per_degree(lat)
        return rx * lon_m, ry * lat_m
    f = info["metres_per_unit"]
    return (rx * f, ry * f) if f else None


def _sample_shape(h: int, w: int, max_pixels: int) -> Tuple[int, int]:
    if h * w <= max_pixels:
        return h, w
    f = math.sqrt(h * w / max_pixels)
    return max(1, int(h / f)), max(1, int(w / f))


def _read_sample(ds, idx: int, max_pixels: int) -> np.ndarray:
    """Decimated (nearest) read as float64; large rasters are never loaded fully."""
    oh, ow = _sample_shape(ds.height, ds.width, max_pixels)
    a = ds.read(idx, out_shape=(oh, ow), resampling=Resampling.nearest)
    return a.astype("float64", copy=False)


def _valid_mask(a: np.ndarray, nodata: Optional[float]) -> np.ndarray:
    v = np.isfinite(a)
    if nodata is not None and not (isinstance(nodata, float) and math.isnan(nodata)):
        v &= a != nodata
    return v


def _band_stats(a: np.ndarray, nodata, dtype: str) -> Dict[str, Any]:
    n = a.size
    nan = np.isnan(a)
    nd = np.zeros_like(nan) if nodata is None or (isinstance(nodata, float) and math.isnan(nodata)) \
        else (a == nodata)
    valid = _valid_mask(a, nodata)
    v = a[valid]
    st: Dict[str, Any] = {
        "sample_pixels": int(n),
        "valid_fraction": float(valid.sum() / n) if n else 0.0,
        "nan_fraction": float(nan.sum() / n) if n else 0.0,
        "nodata_fraction": float(nd.sum() / n) if n else 0.0,
        "fraction_equal_zero": float((a == 0).sum() / n) if n else 0.0,
    }
    if np.dtype(dtype).kind in "iu":
        mx = np.iinfo(np.dtype(dtype)).max
        st["fraction_at_dtype_max"] = float((a == mx).sum() / n) if n else 0.0
    else:
        st["fraction_at_dtype_max"] = 0.0
    if v.size:
        p = np.percentile(v, [1, 50, 99])
        st.update(min=float(v.min()), max=float(v.max()), mean=float(v.mean()),
                  std=float(v.std()), p1=float(p[0]), p50=float(p[1]), p99=float(p[2]))
    else:
        st.update(min=None, max=None, mean=None, std=None, p1=None, p50=None, p99=None)
    return st


def _analyze(path: PathLike, sample_max_pixels: int) -> Tuple[Dict[str, Any], List[np.ndarray]]:
    with rasterio.open(path) as ds:
        info = _crs_info(ds.crs)
        t = ds.transform
        rm = _res_metres(ds)
        comp = ds.profile.get("compress")
        if comp is None:
            comp = ds.tags(ns="IMAGE_STRUCTURE").get("COMPRESSION")
        prof: Dict[str, Any] = {
            "path": str(path), "driver": ds.driver,
            "crs": {k: info[k] for k in ("wkt", "epsg")},
            "crs_units": {"name": info["units"], "metres_per_unit": info["metres_per_unit"],
                          "angular_radians_per_unit": info.get("angular_radians_per_unit"),
                          "is_geographic": info["is_geographic"]},
            "width": ds.width, "height": ds.height, "count": ds.count,
            "transform": [t.a, t.b, t.c, t.d, t.e, t.f],
            "resolution": (abs(t.a), abs(t.e)),
            "resolution_in_metres": rm,
            "bounds": [ds.bounds.left, ds.bounds.bottom, ds.bounds.right, ds.bounds.top],
            "dtypes": list(ds.dtypes), "nodata": ds.nodata,
            "nodatavals": list(ds.nodatavals),
            "scales": list(ds.scales), "offsets": list(ds.offsets),
            "descriptions": list(ds.descriptions), "tags": ds.tags(),
            "band_tags": [ds.tags(i) for i in range(1, ds.count + 1)],
            "overviews": ds.overviews(1) if ds.count else [],
            "is_tiled": bool(ds.profile.get("tiled", False)),
            "blocksize": list(ds.block_shapes[0]) if ds.count else None,
            "compression": str(comp) if comp else None,
        }
        samples, stats = [], []
        oh, ow = _sample_shape(ds.height, ds.width, sample_max_pixels)
        for i in range(1, ds.count + 1):
            a = _read_sample(ds, i, sample_max_pixels)
            samples.append(a)
            s = _band_stats(a, ds.nodatavals[i - 1], ds.dtypes[i - 1])
            s["band"] = i
            stats.append(s)
        prof["stats"] = stats
        prof["sample_shape"] = [oh, ow]
        prof["decimation"] = [ds.height / oh, ds.width / ow]
    return prof, samples


def inspect_raster(path: PathLike, *, sample_max_pixels: int = 4_000_000) -> Dict[str, Any]:
    """Metadata + decimated value statistics profile of a raster (pure, bounded memory)."""
    return _analyze(path, sample_max_pixels)[0]


def _F(report: VerificationReport, check: str, sev: str, msg: str, ev: Dict[str, Any],
       repair: Optional[str] = None, rclass: Optional[str] = None) -> Finding:
    return report.add(Finding(check=check, severity=sev, message=msg, evidence=ev,
                              repair=repair, repair_class=rclass))


def _int_like(dtype: str) -> bool:
    return np.dtype(dtype).kind in "iu"


# ---------------------------------------------------------------------------
# verify_raster
# ---------------------------------------------------------------------------

def _stripe_amplitude(a: np.ndarray, valid: np.ndarray) -> Tuple[float, float]:
    """Relative amplitude of row- and column-wise stripes.

    Row means minus their 5-point running median remove smooth gradients; what
    remains is high-frequency line-to-line bias (striping).  Returned as a
    multiple of the pixel standard deviation.
    """
    from scipy.ndimage import median_filter
    b = np.where(valid, a, np.nan)
    sd = np.nanstd(b)
    if not np.isfinite(sd) or sd == 0:
        return 0.0, 0.0
    out = []
    for axis in (1, 0):
        with np.errstate(all="ignore"):
            m = np.nanmean(b, axis=axis)
        m = m[np.isfinite(m)]
        if m.size < 15:
            out.append(0.0)
            continue
        res = m - median_filter(m, size=5, mode="nearest")
        out.append(float(np.std(res) / sd))
    return out[0], out[1]


def verify_raster(path: PathLike, expectations: Optional[Dict[str, Any]] = None, *,
                  role: Optional[str] = None,
                  sample_max_pixels: int = 4_000_000) -> VerificationReport:
    """Verify one raster against metadata/data consistency and caller expectations."""
    ex = dict(expectations or {})
    prof, samples = _analyze(path, sample_max_pixels)
    rep = VerificationReport(subject=str(path), kind="raster", profile=prof)
    if role:
        prof["role"] = role
    scales, offsets = prof["scales"], prof["offsets"]
    nodata = prof["nodata"]
    dec = prof["decimation"]

    # --- CRS --------------------------------------------------------------
    if prof["crs"]["wkt"] is None:
        _F(rep, "raster.crs.undefined", "error",
           "Raster has no CRS; coordinates cannot be related to other layers.",
           {"transform": prof["transform"]})
    else:
        if prof["crs_units"]["is_geographic"] and (
                ex.get("expected_resolution_m") is not None or ex.get("expected_units") in ("metres", "meters")):
            rm = prof["resolution_in_metres"]
            _F(rep, "raster.crs.geographic_metric", "warning",
               f"Geographic CRS (units: {prof['crs_units']['name']}) but metric resolution is implied; "
               f"pixel is {prof['resolution'][0]:.6g} deg = ~{rm[0]:.1f} x {rm[1]:.1f} m (varies with latitude). "
               "Area/distance/slope computations need a projected CRS.",
               {"resolution_deg": prof["resolution"], "resolution_m_approx": rm,
                "epsg": prof["crs"]["epsg"]})
        if ex.get("expected_crs") is not None:
            import pyproj
            try:
                want = pyproj.CRS.from_user_input(ex["expected_crs"])
                have = pyproj.CRS.from_wkt(prof["crs"]["wkt"])
                same = want == have or (want.to_epsg() is not None and want.to_epsg() == have.to_epsg())
            except Exception:
                same = False
            if not same:
                _F(rep, "raster.crs.mismatch", "error",
                   f"CRS is EPSG:{prof['crs']['epsg']} but {ex['expected_crs']!r} was expected.",
                   {"epsg": prof["crs"]["epsg"], "expected": str(ex["expected_crs"])})

    # --- resolution -------------------------------------------------------
    if ex.get("expected_resolution_m") is not None and prof["resolution_in_metres"]:
        want = float(ex["expected_resolution_m"])
        have = float(np.mean(prof["resolution_in_metres"]))
        rel = abs(have - want) / want
        if rel > 0.05:
            _F(rep, "raster.resolution.mismatch", "error",
               f"Resolution is ~{have:.3f} m, expected {want:g} m ({rel*100:.1f}% off).",
               {"resolution_m": have, "expected_m": want, "relative_difference": rel})

    if ex.get("nodata_expected") is not None:
        want = ex["nodata_expected"]
        same = nodata is not None and (nodata == want or (np.isnan(nodata) and np.isnan(want)))
        if not same:
            _F(rep, "raster.nodata.mismatch", "error",
               f"nodata is {nodata} but {want} was expected.", {"nodata": nodata, "expected": want},
               repair="repair_define_nodata", rclass="semantics_preserving")

    expect_units = ex.get("expected_units")
    min_valid = ex.get("min_valid_fraction")
    erange = ex.get("expected_value_range")
    categorical = bool(ex.get("categorical", False))

    for i, (a, st) in enumerate(zip(samples, prof["stats"])):
        band = i + 1
        dt = prof["dtypes"][i]
        nd = prof["nodatavals"][i]
        sc, off = scales[i], offsets[i]
        tag = {"band": band, "dtype": dt}
        valid = _valid_mask(a, nd)

        # --- validity -----------------------------------------------------
        if st["valid_fraction"] == 0.0:
            _F(rep, "raster.all_invalid", "error",
               f"Band {band} has no valid pixels (NaN fraction {st['nan_fraction']:.3f}, "
               f"nodata fraction {st['nodata_fraction']:.3f}).",
               {**tag, "valid_fraction": 0.0, "nan_fraction": st["nan_fraction"],
                "nodata_fraction": st["nodata_fraction"]})
            continue
        thr = float(min_valid) if min_valid is not None else 0.05
        if st["valid_fraction"] < thr:
            _F(rep, "raster.valid_fraction.low", "error" if min_valid is not None else "warning",
               f"Band {band} valid fraction {st['valid_fraction']:.4f} < {thr:g}.",
               {**tag, "valid_fraction": st["valid_fraction"], "threshold": thr})
        if st["std"] == 0:
            _F(rep, "raster.constant", "warning",
               f"Band {band} is constant (value {st['min']:g} over {st['valid_fraction']*100:.1f}% valid pixels).",
               {**tag, "value": st["min"], "valid_fraction": st["valid_fraction"]})

        # --- nodata -------------------------------------------------------
        if nd is None:
            ev_s = {}
            for s in _SENTINELS:
                if np.dtype(dt).kind in "iu" and not (np.iinfo(dt).min <= s <= np.iinfo(dt).max):
                    continue
                if np.dtype(dt).kind == "f" and s == 65535.0:
                    continue  # 65535 is only a sentinel for unsigned ints
                fr = float((a == s).mean())
                if fr >= 0.001:
                    ev_s[s] = fr
            nanfr = st["nan_fraction"]
            if ev_s:
                worst = max(ev_s.values())
                _F(rep, "raster.nodata.undefined", "error" if worst >= 0.01 else "warning",
                   f"Band {band} has no nodata value but sentinel-looking values occupy "
                   + ", ".join(f"{k:g}: {v*100:.2f}%" for k, v in ev_s.items())
                   + "; they would be averaged as real data.",
                   {**tag, "sentinel_fractions": {str(k): v for k, v in ev_s.items()}},
                   repair="repair_define_nodata", rclass="semantics_preserving")
            elif nanfr > 0:
                _F(rep, "raster.nodata.undefined", "warning",
                   f"Band {band} contains NaN ({nanfr*100:.2f}%) but no nodata tag is defined.",
                   {**tag, "nan_fraction": nanfr}, repair="repair_define_nodata",
                   rclass="semantics_preserving")
            else:
                h, w = a.shape
                if h >= 4 and w >= 4:
                    edge = np.concatenate([a[0], a[-1], a[:, 0], a[:, -1]])
                    ez = float((edge == 0).mean())
                    if ez >= 0.5 and st["fraction_equal_zero"] >= 0.01:
                        _F(rep, "raster.nodata.undefined", "warning",
                           f"Band {band}: no nodata but {ez*100:.0f}% of edge pixels are 0 "
                           f"({st['fraction_equal_zero']*100:.1f}% of all) - looks like a zero fill border.",
                           {**tag, "edge_zero_fraction": ez,
                            "zero_fraction": st["fraction_equal_zero"]},
                           repair="repair_define_nodata", rclass="semantics_preserving")
        else:
            # collision: declared nodata pixels scattered inside valid data (speckle)
            # are statistically what valid pixels that happen to equal the sentinel look like.
            m = (a == nd) if not np.isnan(nd) else np.isnan(a)
            n = int(m.sum())
            frac = n / a.size
            if n >= 20 and frac < 0.2:
                from scipy.ndimage import uniform_filter
                nb = uniform_filter(m.astype("float32"), size=3, mode="constant") * 9 - m
                iso = float((m & (nb <= 1.5)).sum() / n)
                if iso > 0.5:
                    _F(rep, "raster.nodata.collision", "warning",
                       f"Band {band}: {iso*100:.0f}% of the {n} nodata ({nd:g}) pixels are isolated inside valid "
                       "data, so the sentinel probably collides with real values.",
                       {**tag, "nodata": nd, "isolated_fraction": iso, "nodata_fraction": frac})

        # --- dtype overflow -----------------------------------------------
        if np.dtype(dt).kind == "u":
            _F(rep, "raster.dtype.unsigned_arithmetic", "warning",
               f"Band {band} is {dt}: differences wrap around (e.g. 5-10 -> {np.iinfo(dt).max - 4}) and "
               "ratios truncate. Cast to float32 BEFORE differences/ratios.",
               {**tag, "dtype_max": int(np.iinfo(dt).max)},
               repair="cast_to_float32_before_arithmetic", rclass="semantics_preserving")

        # --- scale / offset -------------------------------------------------
        nontrivial = (sc not in (None, 1.0)) or (off not in (None, 0.0))
        s_, o_ = (sc if sc is not None else 1.0), (off if off is not None else 0.0)
        eff = lambda x: x * s_ + o_  # noqa: E731
        if nontrivial:
            ev = {**tag, "scale": sc, "offset": off, "raw_p1": st["p1"], "raw_p99": st["p99"],
                  "scaled_p1": eff(st["p1"]), "scaled_p99": eff(st["p99"])}
            if _int_like(dt):
                within = erange is not None and erange[0] <= st["p1"] and st["p99"] <= erange[1]
                _F(rep, "raster.scale_offset.unapplied", "warning" if within else "error",
                   f"Band {band} stores {dt} with scale={sc}, offset={off}; reading returns raw values "
                   f"(p1..p99 {st['p1']:g}..{st['p99']:g}) whereas physical values are "
                   f"{eff(st['p1']):.6g}..{eff(st['p99']):.6g}.",
                   ev, repair="repair_scale_offset", rclass="semantics_preserving")
            else:
                _F(rep, "raster.scale_offset.metadata_on_float", "info",
                   f"Band {band} is float but carries scale={sc}, offset={off}; verify they are not applied twice.", ev)

        # --- categorical ----------------------------------------------------
        v = a[valid]
        if categorical and v.size:
            fr = float((np.abs(v - np.round(v)) > 1e-6).mean())
            if fr > 0:
                _F(rep, "raster.categorical.non_integer", "error",
                   f"Band {band} is declared categorical but {fr*100:.2f}% of values are fractional "
                   "(interpolated class codes?).", {**tag, "fractional_fraction": fr})

        # --- value range vs units -------------------------------------------
        lo_p1 = eff(st["p1"]) if s_ >= 0 else eff(st["p99"])
        hi_p99 = eff(st["p99"]) if s_ >= 0 else eff(st["p1"])
        lo_min = min(eff(st["min"]), eff(st["max"]))
        hi_max = max(eff(st["min"]), eff(st["max"]))
        if isinstance(expect_units, str) and expect_units.lower() == "reflectance":
            # Reflectance is a dimensionless ratio, physically in [0, 1] (up to ~1.2 for
            # specular/bright targets and BRDF correction).  p99 well above that means raw
            # digital numbers; strongly negative means an unapplied additive offset.
            if hi_p99 > 1.5 and not nontrivial:
                k = math.ceil(math.log10(hi_p99 / 1.5))
                _F(rep, "raster.units.range_mismatch", "error",
                   f"Reflectance expected but p99={hi_p99:g} (max {hi_max:g}) and no scale metadata: "
                   f"probable DN needing scale (candidate scale 1e-{k}).",
                   {**tag, "p99": hi_p99, "max": hi_max, "candidate_scale": 10.0 ** -k},
                   repair="repair_scale_offset", rclass="semantics_preserving")
            elif hi_p99 > 1.5 or hi_max > 1.5:
                _F(rep, "raster.units.range_mismatch", "warning",
                   f"Reflectance expected but values reach {hi_max:g} (p99 {hi_p99:g}).",
                   {**tag, "p99": hi_p99, "max": hi_max})
            if lo_p1 < -0.1:
                _F(rep, "raster.units.negative_reflectance", "error",
                   f"Reflectance expected but p1={lo_p1:g} (min {lo_min:g}) < -0.1: probable unapplied "
                   "additive (BOA-style) offset.",
                   {**tag, "p1": lo_p1, "min": lo_min}, repair="repair_scale_offset",
                   rclass="semantics_preserving")
            elif lo_min < -0.1:
                _F(rep, "raster.units.negative_reflectance", "warning",
                   f"Reflectance min {lo_min:g} < -0.1 (p1 {lo_p1:g}).", {**tag, "min": lo_min, "p1": lo_p1})
        if erange is not None and v.size:
            ve = eff(v)
            out = float(((ve < erange[0]) | (ve > erange[1])).mean())
            if out > 0:
                _F(rep, "raster.range.outside_expected", "error" if out > 0.01 else "warning",
                   f"Band {band}: {out*100:.3f}% of valid values outside expected range {list(erange)} "
                   f"(observed {lo_min:g}..{hi_max:g}).",
                   {**tag, "outside_fraction": out, "expected_range": list(erange),
                    "min": lo_min, "max": hi_max})

        # --- saturation / striping -----------------------------------------
        if st["fraction_at_dtype_max"] > 0.01 and nd != np.iinfo(dt).max:
            _F(rep, "raster.saturation", "warning",
               f"Band {band}: {st['fraction_at_dtype_max']*100:.2f}% of pixels equal the {dt} maximum "
               f"({np.iinfo(dt).max}); sensor/storage saturation.",
               {**tag, "fraction_at_dtype_max": st["fraction_at_dtype_max"]})
        if min(a.shape) >= 15 and st["std"]:
            ra, ca = _stripe_amplitude(a, valid)
            if max(ra, ca) > 0.25:
                _F(rep, "raster.striping", "warning",
                   f"Band {band}: line-to-line bias {max(ra, ca):.2f} x pixel std (rows {ra:.2f}, cols {ca:.2f}); "
                   "striping artefact likely.", {**tag, "row_stripe": ra, "col_stripe": ca})
    return rep


# ---------------------------------------------------------------------------
# alignment
# ---------------------------------------------------------------------------

def verify_alignment(paths: Sequence[PathLike], *, tolerance_px: float = 0.01,
                     categorical: Optional[Sequence[bool]] = None,
                     min_overlap: Optional[float] = None) -> VerificationReport:
    """Check that rasters share CRS, resolution, grid origin, shape and extent."""
    rep = VerificationReport(subject=",".join(str(p) for p in paths), kind="alignment")
    infos = []
    for p in paths:
        with rasterio.open(p) as ds:
            infos.append(dict(path=str(p), crs=ds.crs, t=ds.transform, w=ds.width, h=ds.height,
                              b=tuple(ds.bounds), res_m=_res_metres(ds)))
    rep.profile = {"layers": [{"path": i["path"], "shape": [i["h"], i["w"]],
                               "resolution": [abs(i["t"].a), abs(i["t"].e)],
                               "resolution_m": i["res_m"], "bounds": list(i["b"]),
                               "crs": i["crs"].to_string() if i["crs"] else None} for i in infos]}
    if len(infos) < 2:
        return rep
    r = infos[0]
    cat = list(categorical) if categorical is not None else [False] * len(infos)
    same_crs_all = True
    for k, o in enumerate(infos[1:], 1):
        if (r["crs"] is None) != (o["crs"] is None) or (r["crs"] is not None and r["crs"] != o["crs"]):
            same_crs_all = False
            _F(rep, "raster.alignment.crs_mismatch", "error",
               f"CRS differs: {r['crs'].to_string() if r['crs'] else None} vs "
               f"{o['crs'].to_string() if o['crs'] else None}.",
               {"a": r["path"], "b": o["path"]}, repair="repair_align_to_reference",
               rclass="semantics_preserving")
            continue
        rx0, ry0, rx1, ry1 = abs(r["t"].a), abs(r["t"].e), abs(o["t"].a), abs(o["t"].e)
        same_res = abs(rx1 - rx0) / rx0 < 1e-3 and abs(ry1 - ry0) / ry0 < 1e-3
        if not same_res:
            m0 = r["res_m"][0] if r["res_m"] else rx0
            m1 = o["res_m"][0] if o["res_m"] else rx1
            method = recommend_resampling(bool(cat[k]), "down" if m1 > m0 else "up")
            _F(rep, "raster.alignment.mixed_resolution", "error",
               f"Mixed resolutions: {m0:.4g} vs {m1:.4g} "
               f"({'m' if r['res_m'] else 'CRS units'}); ratio {m1/m0:.3g}.",
               {"a": r["path"], "b": o["path"], "res_a": [rx0, ry0], "res_b": [rx1, ry1],
                "ratio": m1 / m0, "recommended_method_for_b": method},
               repair=f"resample b to a with {method}", rclass="semantics_preserving")
        else:
            fx = (o["t"].c - r["t"].c) / rx0
            fy = (o["t"].f - r["t"].f) / ry0
            ox, oy = fx - round(fx), fy - round(fy)
            if max(abs(ox), abs(oy)) > tolerance_px:
                _F(rep, "raster.alignment.grid_offset", "error",
                   f"Pixel grids offset by ({ox:+.3f}, {oy:+.3f}) px (tolerance {tolerance_px}).",
                   {"a": r["path"], "b": o["path"], "offset_px": [ox, oy], "tolerance_px": tolerance_px},
                   repair="repair_align_to_reference", rclass="semantics_preserving")
            if (o["h"], o["w"]) != (r["h"], r["w"]):
                _F(rep, "raster.alignment.shape_mismatch", "error",
                   f"Shape {o['h']}x{o['w']} differs from {r['h']}x{r['w']}.",
                   {"a": r["path"], "b": o["path"], "shape_a": [r["h"], r["w"]],
                    "shape_b": [o["h"], o["w"]]})
    # extent overlap
    if same_crs_all and all(i["crs"] is not None for i in infos) or all(i["crs"] is None for i in infos):
        boxes = []
        for i in infos:
            b = i["b"]
            if i["crs"] is not None and r["crs"] is not None and i["crs"] != r["crs"]:
                b = transform_bounds(i["crs"], r["crs"], *b)
            boxes.append(b)
        l, bt = max(b[0] for b in boxes), max(b[1] for b in boxes)
        rt, tp = min(b[2] for b in boxes), min(b[3] for b in boxes)
        inter = max(0.0, rt - l) * max(0.0, tp - bt)
        cov = [inter / ((b[2] - b[0]) * (b[3] - b[1])) for b in boxes]
        overlap = min(cov)
        rep.profile["overlap_fraction"] = overlap
        if overlap < 1 - 1e-6:
            sev = "error" if (min_overlap is not None and overlap < min_overlap) else "warning"
            _F(rep, "raster.alignment.partial_overlap", sev,
               f"Extents overlap only {overlap*100:.2f}% (per-layer coverage "
               + ", ".join(f"{c:.3f}" for c in cov) + ")."
               + (f" Required {min_overlap}." if min_overlap is not None else ""),
               {"overlap_fraction": overlap, "per_layer_coverage": cov, "min_overlap": min_overlap})
    return rep


# ---------------------------------------------------------------------------
# masks
# ---------------------------------------------------------------------------

def _mask_invalid(m: np.ndarray, invalid_values=None, bitmask=None) -> np.ndarray:
    inv = np.zeros(m.shape, dtype=bool)
    if invalid_values is not None:
        inv |= np.isin(m, np.asarray(list(invalid_values)))
    if bitmask is not None:
        bits = bitmask.get("bits", [bitmask["bit"]] if "bit" in bitmask else [])
        mi = np.nan_to_num(m, nan=0).astype("int64") if m.dtype.kind == "f" else m.astype("int64")
        for b in bits:
            inv |= ((mi >> int(b)) & 1).astype(bool)
    return inv


def apply_mask(array: np.ndarray, mask_array: np.ndarray, invalid_values=None,
               bitmask: Optional[Dict[str, Any]] = None) -> np.ma.MaskedArray:
    """Mask ``array`` where ``mask_array`` is invalid.  Never fills with 0.

    ``mask_array`` (H,W) broadcasts over a leading band axis of ``array``.
    """
    if invalid_values is None and bitmask is None:
        raise ValueError("apply_mask needs invalid_values and/or bitmask")
    inv = _mask_invalid(np.asarray(mask_array), invalid_values, bitmask)
    arr = np.asanyarray(array)
    inv = np.broadcast_to(inv, arr.shape)
    return np.ma.masked_array(arr, mask=inv | np.ma.getmaskarray(arr))


def _semantics_from_tags(tags: Dict[str, str]) -> Optional[Dict[str, Any]]:
    low = {k.lower(): v for k, v in tags.items()}
    sem: Dict[str, Any] = {}
    if "invalid_values" in low:
        raw = low["invalid_values"]
        try:
            val = json.loads(raw)
        except Exception:
            val = [float(x) for x in str(raw).replace(";", ",").split(",") if x.strip()]
        sem["invalid_values"] = val if isinstance(val, list) else [val]
    if "bitmask" in low:
        try:
            sem["bitmask"] = json.loads(low["bitmask"])
        except Exception:
            pass
    return sem or None


def verify_cloud_mask(mask_path_or_array, *, data_path: Optional[PathLike] = None,
                      mask_semantics: Optional[Dict[str, Any]] = None,
                      sample_max_pixels: int = 4_000_000) -> VerificationReport:
    """Verify a categorical/bit mask: semantics, grid alignment, residual valid fraction."""
    is_path = isinstance(mask_path_or_array, (str, os.PathLike))
    rep = VerificationReport(subject=str(mask_path_or_array) if is_path else "mask-array", kind="mask")
    sem = dict(mask_semantics or {})
    nodata = None
    mds = None
    if is_path:
        with rasterio.open(mask_path_or_array) as ds:
            m = _read_sample(ds, 1, sample_max_pixels)
            nodata = ds.nodata
            mgrid = dict(crs=ds.crs, shape=(ds.height, ds.width), t=ds.transform, dtype=ds.dtypes[0])
            if not sem:
                sem = _semantics_from_tags({**ds.tags(), **ds.tags(1)}) or {}
    else:
        m = np.asarray(mask_path_or_array).astype("float64")
        mgrid = None
    rep.profile = {"semantics": sem, "shape": list(m.shape)}
    finite = np.isfinite(m) & ((m != nodata) if nodata is not None else True)
    vals = m[finite]
    frac = float((np.abs(vals - np.round(vals)) > 1e-6).mean()) if vals.size else 0.0
    if frac > 0:
        _F(rep, "raster.mask.non_categorical_values", "error",
           f"{frac*100:.2f}% of mask values are fractional (e.g. {vals[np.abs(vals-np.round(vals))>1e-6][0]:.4g}): "
           "the mask was probably resampled with a non-nearest method.",
           {"fractional_fraction": frac, "n_unique": int(np.unique(vals).size)},
           repair="re-derive mask with nearest", rclass="semantics_preserving")
    if not sem.get("invalid_values") and not sem.get("bitmask"):
        _F(rep, "raster.mask.semantics_unknown", "warning",
           "No mask semantics supplied or found in tags; cannot say which codes are invalid.",
           {"unique_values": [float(x) for x in np.unique(vals)[:20]]})
        return rep
    inv = _mask_invalid(np.where(finite, m, 0), sem.get("invalid_values"), sem.get("bitmask"))
    inv |= ~finite  # undefined mask pixels are unknown -> treated as unusable
    mfrac = float(inv.mean())
    valid = ~inv
    ev: Dict[str, Any] = {"masked_fraction": mfrac}
    if data_path is not None:
        with rasterio.open(data_path) as dd:
            d_shape, d_crs, d_t = (dd.height, dd.width), dd.crs, dd.transform
            if mgrid is not None:
                same = (mgrid["shape"] == d_shape and mgrid["crs"] == d_crs and
                        all(abs(x - y) < 1e-9 * max(1.0, abs(x)) for x, y in zip(mgrid["t"][:6], d_t[:6])))
                if not same:
                    _F(rep, "raster.mask.grid_mismatch", "error",
                       f"Mask grid {mgrid['shape']} (res {abs(mgrid['t'].a):g}) differs from data grid "
                       f"{d_shape} (res {abs(d_t.a):g}).",
                       {"mask_shape": list(mgrid["shape"]), "data_shape": list(d_shape),
                        "mask_res": abs(mgrid["t"].a), "data_res": abs(d_t.a)},
                       repair="repair_align_to_reference(categorical=True)", rclass="semantics_preserving")
                else:
                    dv = _valid_mask(_read_sample(dd, 1, sample_max_pixels), dd.nodata)
                    if dv.shape == valid.shape:
                        valid = valid & dv
                        ev["data_valid_fraction_before_mask"] = float(dv.mean())
    vf = float(valid.mean())
    ev["valid_fraction_after_mask"] = vf
    thr = float(sem.get("min_valid_fraction", 0.1))
    ev["min_valid_fraction"] = thr
    rep.profile.update(ev)
    _F(rep, "raster.mask.coverage", "info", f"Mask flags {mfrac*100:.2f}% of pixels invalid.", ev)
    if vf < thr:
        _F(rep, "raster.mask.valid_fraction_low", "error",
           f"Applying the mask leaves {vf*100:.2f}% valid pixels (< {thr*100:g}%).", ev)
    return rep


# ---------------------------------------------------------------------------
# resampling
# ---------------------------------------------------------------------------

def recommend_resampling(categorical: bool, direction: str) -> str:
    """Categorical -> nearest (up/same) / mode (down); continuous -> bilinear (up/same) / average (down)."""
    if direction not in ("up", "down", "same"):
        raise ValueError("direction must be 'up', 'down' or 'same'")
    if categorical:
        return "mode" if direction == "down" else "nearest"
    return "average" if direction == "down" else "bilinear"


def verify_resampling(src_profile_or_path, dst_resolution, *, categorical: bool,
                      method: str) -> VerificationReport:
    """Validate a resampling choice.  ``dst_resolution`` (scalar or (x, y)) is in the same
    unit as the source profile's ``resolution_in_metres`` (metres) when available, else
    ``resolution`` (CRS units)."""
    prof = inspect_raster(src_profile_or_path, sample_max_pixels=10_000) \
        if isinstance(src_profile_or_path, (str, os.PathLike)) else src_profile_or_path
    rm = prof.get("resolution_in_metres")
    src = float(np.mean(rm if rm else prof["resolution"]))
    dst = float(np.mean(dst_resolution)) if np.ndim(dst_resolution) else float(dst_resolution)
    ratio = dst / src
    direction = "down" if ratio > 1.0001 else ("up" if ratio < 0.9999 else "same")
    rec = recommend_resampling(categorical, direction)
    rep = VerificationReport(subject="resampling", kind="resampling",
                             profile={"src_res": src, "dst_res": dst, "ratio": ratio,
                                      "direction": direction, "recommended": rec, "method": method})
    ev = {"method": method, "categorical": categorical, "src_res": src, "dst_res": dst,
          "ratio": ratio, "recommended": rec}
    if method not in _RESAMPLING_NAMES:
        _F(rep, "raster.resampling.unknown_method", "error", f"Unknown resampling method {method!r}.", ev)
        return rep
    if categorical and method not in _CATEGORICAL_OK:
        _F(rep, "raster.resampling.categorical_interpolation", "error",
           f"{method!r} interpolates class codes and creates non-existent classes; use {rec!r}.",
           ev, repair=f"use {rec}", rclass="semantics_preserving")
    if not categorical and method == "nearest" and direction == "down":
        _F(rep, "raster.resampling.aliasing", "warning",
           f"Downsampling by {ratio:.3g}x with 'nearest' discards {(1-1/ratio**2)*100:.0f}% of pixels (aliasing); "
           f"prefer {rec!r}.", ev, repair=f"use {rec}", rclass="method_changing")
    if ratio < 0.5:
        _F(rep, "raster.resampling.upsample_factor", "warning",
           f"Upsampling {1/ratio:.3g}x (> 2x): information is not created, only interpolated.", ev)
    return rep


# ---------------------------------------------------------------------------
# temporal
# ---------------------------------------------------------------------------

def verify_temporal_consistency(timestamps: Sequence[Union[str, _dt.datetime, None]], *,
                                max_span_days: Optional[float] = None,
                                labels: Optional[Sequence[str]] = None) -> VerificationReport:
    """Parse timestamps (ISO-8601), report the span, flag mixed tz-awareness/unparseable."""
    rep = VerificationReport(subject="timestamps", kind="temporal")
    labels = list(labels) if labels is not None else [f"t{i}" for i in range(len(timestamps))]
    parsed: List[Tuple[str, _dt.datetime]] = []
    bad = []
    for lab, t in zip(labels, timestamps):
        try:
            if t is None or (isinstance(t, str) and not t.strip()):
                raise ValueError("missing")
            d = t if isinstance(t, _dt.datetime) else _dt.datetime.fromisoformat(str(t).strip())
            parsed.append((lab, d))
        except Exception as e:
            bad.append({"label": lab, "value": None if t is None else str(t), "reason": str(e)})
    if bad:
        _F(rep, "raster.time.unparseable", "error",
           f"{len(bad)} of {len(timestamps)} timestamps missing/unparseable.", {"bad": bad})
    aware = [d.tzinfo is not None and d.utcoffset() is not None for _, d in parsed]
    if parsed and any(aware) and not all(aware):
        _F(rep, "raster.time.mixed_timezone", "warning",
           f"{sum(aware)} tz-aware and {len(aware)-sum(aware)} tz-naive timestamps mixed; naive treated as UTC.",
           {"n_aware": int(sum(aware)), "n_naive": int(len(aware) - sum(aware))})
    if parsed:
        utc = [(lab, d.astimezone(_dt.timezone.utc) if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc))
               for lab, d in parsed]
        lo = min(utc, key=lambda x: x[1])
        hi = max(utc, key=lambda x: x[1])
        span = (hi[1] - lo[1]).total_seconds() / 86400.0
        rep.profile = {"span_days": span, "earliest": lo[1].isoformat(), "latest": hi[1].isoformat(),
                       "n": len(utc)}
        ev = {"span_days": span, "earliest": lo[1].isoformat(), "earliest_label": lo[0],
              "latest": hi[1].isoformat(), "latest_label": hi[0], "max_span_days": max_span_days}
        if max_span_days is not None and span > max_span_days:
            _F(rep, "raster.time.span_exceeded", "warning",
               f"Acquisitions span {span:.2f} days (> {max_span_days:g}); scene may not be temporally consistent.", ev)
        else:
            _F(rep, "raster.time.span", "info", f"Acquisitions span {span:.2f} days.", ev)
    return rep


# ---------------------------------------------------------------------------
# DEM
# ---------------------------------------------------------------------------

def verify_dem(path: PathLike, *, reference_path: Optional[PathLike] = None,
               expectations: Optional[Dict[str, Any]] = None,
               sample_max_pixels: int = 4_000_000) -> VerificationReport:
    """Verify an elevation model (band 1)."""
    ex = dict(expectations or {})
    rep = VerificationReport(subject=str(path), kind="dem")
    with rasterio.open(path) as ds:
        z = _read_sample(ds, 1, sample_max_pixels)
        nd = ds.nodata
        tags = {**ds.tags(), **ds.tags(1)}
        crs = ds.crs
        rm = _res_metres(ds)
        oh, ow = z.shape
        fy, fx = ds.height / oh, ds.width / ow
        s_t = ds.transform * Affine.scale(fx, fy)
        info = _crs_info(crs)
        scale, offset = ds.scales[0], ds.offsets[0]
        ds_shape = (ds.height, ds.width)
    n = z.size
    declared = _valid_mask(z, nd)
    # void sentinels remaining inside data declared valid
    voids = {}
    for s in (-32768.0, -9999.0, -3.4028234663852886e38):
        c = int(((z == s) & declared).sum())
        if c:
            voids[str(s)] = c
    nan_c = int(np.isnan(z).sum())
    if voids or (nan_c and nd is None):
        tot = sum(voids.values())
        _F(rep, "raster.dem.void_sentinels", "error" if voids else "warning",
           f"DEM contains void sentinels in valid data: {voids}"
           + (f"; NaN {nan_c} px without nodata" if nan_c and nd is None else "")
           + f" ({tot/n*100:.3f}% of sampled pixels).",
           {"sentinel_counts": voids, "nan_count": nan_c, "nodata": nd, "sample_pixels": n},
           repair="repair_define_nodata", rclass="semantics_preserving")
    zc = np.where(declared, z, np.nan)
    for s in (-32768.0, -9999.0, -3.4028234663852886e38):
        zc[zc == s] = np.nan
    v = zc[np.isfinite(zc)]
    if scale not in (None, 1.0) or offset not in (None, 0.0):
        zc = zc * (scale or 1.0) + (offset or 0.0)
        v = zc[np.isfinite(zc)]
    if v.size == 0:
        _F(rep, "raster.all_invalid", "error", "DEM has no valid pixels.", {"sample_pixels": n})
        return rep
    lo, hi = ex.get("expected_value_range") or (-500.0, 9000.0)
    # Natural land/sea-floor-surface elevations on Earth fall between about -430 m (Dead Sea
    # shore) and 8849 m (Everest); -500..9000 gives margin for generic DEMs.
    out = float(((v < lo) | (v > hi)).mean())
    ev = {"min": float(v.min()), "max": float(v.max()), "expected_range": [lo, hi], "outside_fraction": out}
    if out > 0:
        _F(rep, "raster.dem.range", "error", f"Elevations {v.min():g}..{v.max():g} m outside [{lo:g}, {hi:g}] "
           f"({out*100:.3f}% of valid pixels).", ev)
    else:
        _F(rep, "raster.dem.range", "info", f"Elevations {v.min():g}..{v.max():g} m.", ev)
    unit_tags = {k: t for k, t in tags.items() if "unit" in k.lower()
                 and any(w in str(t).lower() for w in ("feet", "foot", "ft"))}
    if unit_tags:
        _F(rep, "raster.dem.vertical_units", "warning",
           f"Tags indicate vertical units in feet: {unit_tags}; metres expected.",
           {"tags": unit_tags, "factor": _M_PER_FOOT})
    # slope with metric pixel size
    if rm is not None and zc.shape[0] > 2 and zc.shape[1] > 2:
        dx, dy = rm[0] * fx, rm[1] * fy
        gy, gx = np.gradient(zc, dy, dx)
        slope = np.degrees(np.arctan(np.hypot(gx, gy)))
        sv = slope[np.isfinite(slope)]
        steep = float((sv >= 89.9).mean()) if sv.size else 0.0
        sev = "error" if steep > 0.01 else ("warning" if steep > 0 else "info")
        _F(rep, "raster.dem.slope", sev,
           f"Max slope {float(sv.max()):.2f} deg; {steep*100:.3f}% of pixels >= 89.9 deg "
           f"(sample pixel {dx:.2f} x {dy:.2f} m).",
           {"max_slope_deg": float(sv.max()), "fraction_ge_89_9": steep, "p99_slope_deg": float(np.percentile(sv, 99)),
            "pixel_m": [dx, dy]})
    elif rm is None:
        _F(rep, "raster.dem.slope", "warning", "Slope not checked: no CRS/metric pixel size.", {})
    if reference_path is not None:
        with rasterio.open(reference_path) as rd:
            ref = np.full(z.shape, np.nan, dtype="float32")
            if rd.crs is None or crs is None:
                _F(rep, "raster.dem.reference_agreement", "warning",
                   "Reference or DEM lacks a CRS; cannot compare.", {})
                return rep
            reproject(source=rasterio.band(rd, 1), destination=ref, dst_transform=s_t, dst_crs=crs,
                      src_nodata=rd.nodata, dst_nodata=np.nan, resampling=Resampling.bilinear)
        m = np.isfinite(zc) & np.isfinite(ref)
        if m.sum() < 10:
            _F(rep, "raster.dem.reference_agreement", "warning",
               "Fewer than 10 overlapping valid sample pixels with the reference.",
               {"n_pairs": int(m.sum())})
        else:
            e = (zc[m] - ref[m]).astype("float64")
            r_ = ref[m].astype("float64")
            big = np.abs(r_) > 50
            ratio = float(np.median(zc[m][big] / r_[big])) if big.sum() > 10 else None
            if ratio is not None and (abs(ratio / 3.28084 - 1) < 0.03 or abs(ratio / _M_PER_FOOT - 1) < 0.03):
                _F(rep, "raster.dem.vertical_units", "error",
                   f"DEM/reference median ratio {ratio:.4f} ~ {'3.28084' if ratio > 2 else '0.3048'}: "
                   "feet vs metres mix-up.", {"median_ratio": ratio},
                   repair="multiply by 0.3048 (or 1/3.28084)", rclass="semantics_preserving")
            bias = float(e.mean())
            _F(rep, "raster.dem.reference_agreement", "info",
               f"Agreement with the SUPPLIED reference DEM (not absolute accuracy): bias {bias:.3f} m, "
               f"RMSE {float(np.sqrt((e**2).mean())):.3f} m.",
               {"n_pairs": int(m.sum()), "bias": bias, "rmse": float(np.sqrt((e ** 2).mean())),
                "mae": float(np.abs(e).mean()),
                "nmad": float(1.4826 * np.median(np.abs(e - np.median(e)))),
                "le90": float(np.percentile(np.abs(e), 90)), "median_ratio": ratio,
                "reference": str(reference_path), "note": "agreement with supplied reference only"})
    return rep


# ---------------------------------------------------------------------------
# radiometry
# ---------------------------------------------------------------------------

_UNIT_REGIMES = {
    "reflectance": {"reflectance_0_1", "scaled_integer_reflectance"},
    "dn": {"digital_numbers"}, "digital_numbers": {"digital_numbers"},
    "index": {"normalized_index"}, "radiance": {"radiance"},
    "brightness_temperature": {"brightness_temperature"}, "kelvin": {"brightness_temperature"},
}


def _regime(st: Dict[str, Any], dtype: str, scale, offset) -> str:
    p1, p99, mn, mx = st["p1"], st["p99"], st["min"], st["max"]
    s_, o_ = (scale or 1.0), (offset or 0.0)
    if np.dtype(dtype).kind in "iu":
        e1, e99 = sorted((p1 * s_ + o_, p99 * s_ + o_))
        if (s_ != 1.0 or o_ != 0.0) and -0.5 <= e1 and e99 <= 1.5:
            return "scaled_integer_reflectance"
        return "digital_numbers"
    # float data
    if mn >= -1.0001 and mx <= 1.0001 and p1 < -0.1:
        return "normalized_index"   # signed ratio, e.g. (a-b)/(a+b), bounded by construction
    if p1 >= -0.1 and p99 <= 1.5:
        return "reflectance_0_1"
    if 150.0 <= p1 and p99 <= 400.0:
        return "brightness_temperature"   # kelvin-like magnitude for terrestrial scenes
    return "radiance"


def ratio_index_sensitivity(a, b, offset: float) -> Dict[str, Any]:
    """Error of the normalized difference (a-b)/(a+b) when an additive ``offset`` is ignored.

    ``a``/``b`` are the STORED values; the true values are ``a+offset``, ``b+offset``.
    Returns max/mean absolute error between the naive and the corrected index.
    """
    a = np.asarray(a, dtype="float64")
    b = np.asarray(b, dtype="float64")
    with np.errstate(all="ignore"):
        naive = (a - b) / (a + b)
        true = (a - b) / (a + b + 2.0 * offset)   # (a+o)-(b+o) = a-b
    m = np.isfinite(naive) & np.isfinite(true)
    if not m.any():
        return {"max_abs_error": None, "mean_abs_error": None, "n": 0, "offset": offset}
    d = np.abs(naive[m] - true[m])
    return {"max_abs_error": float(d.max()), "mean_abs_error": float(d.mean()),
            "n": int(m.sum()), "offset": float(offset)}


def verify_radiometry(path: PathLike, *, expectations: Optional[Dict[str, Any]] = None,
                      sample_max_pixels: int = 4_000_000) -> VerificationReport:
    """Classify the value regime of each band and compare with ``expected_units``."""
    ex = dict(expectations or {})
    prof, samples = _analyze(path, sample_max_pixels)
    rep = VerificationReport(subject=str(path), kind="radiometry", profile=prof)
    text = " ".join([str(d) for d in prof["descriptions"] if d] +
                    [f"{k} {v}" for k, v in prof["tags"].items()]).lower()
    hint = next((w for w in ("reflectance", "radiance", "temperature") if w in text), None)
    tag_off = [(k, v) for k, v in prof["tags"].items() if "offset" in k.lower()]
    want = ex.get("expected_units")
    for i, (a, st) in enumerate(zip(samples, prof["stats"])):
        if st["valid_fraction"] == 0 or st["min"] is None:
            continue
        dt = prof["dtypes"][i]
        reg = _regime(st, dt, prof["scales"][i], prof["offsets"][i])
        ev = {"band": i + 1, "regime": reg, "p1": st["p1"], "p99": st["p99"], "min": st["min"],
              "max": st["max"], "scale": prof["scales"][i], "offset": prof["offsets"][i],
              "dtype": dt, "metadata_hint": hint}
        _F(rep, "raster.radiometry.regime", "info",
           f"Band {i+1}: value regime '{reg}' (p1 {st['p1']:g}, p99 {st['p99']:g}).", ev)
        off = prof["offsets"][i] or 0.0
        cand = off
        applied_meta = off != 0.0
        if not cand and tag_off:
            try:
                cand = float(tag_off[0][1])
            except ValueError:
                cand = 0.0
        if cand and _int_like(dt):
            floor_hit = abs(st["min"] + cand) <= max(1.0, 0.02 * abs(cand))
            if floor_hit:
                _F(rep, "raster.radiometry.offset_floor", "warning" if not applied_meta else "info",
                   f"Band {i+1}: min valid value {st['min']:g} ~ -offset ({-cand:g}); the additive offset "
                   + ("is declared in band metadata (apply via scales/offsets)." if applied_meta else
                      f"({tag_off[0][0]}) lives only in tags and is likely unapplied."),
                   {**ev, "offset": cand, "metadata_only_in_tags": not applied_meta},
                   repair="repair_scale_offset", rclass="semantics_preserving")
        if want:
            key = str(want).lower()
            if key in _UNIT_REGIMES:
                ok = reg in _UNIT_REGIMES[key]
            elif key in ("degc", "celsius", "metres", "meters", "m"):
                ok = None
            else:
                ok = None
            if ok is False:
                _F(rep, "raster.radiometry.units_mismatch", "error",
                   f"Expected {want!r} but band {i+1} behaves like '{reg}' "
                   f"(p1 {st['p1']:g}, p99 {st['p99']:g}, dtype {dt}).", ev,
                   repair="repair_scale_offset" if reg in ("digital_numbers",) else None,
                   rclass="semantics_preserving" if reg == "digital_numbers" else None)
            elif ok is None:
                _F(rep, "raster.radiometry.units_unchecked", "info",
                   f"No regime rule for expected_units={want!r}; observed '{reg}'.", ev)
    return rep


# ---------------------------------------------------------------------------
# repairs (always write a NEW file)
# ---------------------------------------------------------------------------

def _guard_paths(src, out) -> None:
    if os.path.abspath(src) == os.path.abspath(out):
        raise ValueError("out_path must differ from the input; repairs never modify inputs")


def _per_band(v, n: int, default: float) -> List[float]:
    if v is None:
        return [default] * n
    if np.ndim(v) == 0:
        return [float(v)] * n
    if len(v) != n:
        raise ValueError(f"expected {n} per-band values, got {len(v)}")
    return [float(x) for x in v]


def repair_scale_offset(src_path: PathLike, out_path: PathLike, *, scale=None, offset=None,
                        nodata_in: Optional[float] = None,
                        nodata_out: float = float("nan")) -> Dict[str, Any]:
    """float32 out = in*scale + offset on valid pixels only, written blockwise.

    ``scale``/``offset`` default to the file's band scales/offsets.  Output nodata is
    ``nodata_out`` and the output carries scale=1, offset=0 (values are physical).
    """
    _guard_paths(str(src_path), str(out_path))
    with rasterio.open(src_path) as src:
        n = src.count
        sc = _per_band(scale, n, 1.0) if scale is not None else [s or 1.0 for s in src.scales]
        of = _per_band(offset, n, 0.0) if offset is not None else [o or 0.0 for o in src.offsets]
        if all(s == 1.0 for s in sc) and all(o == 0.0 for o in of):
            raise ValueError("scale=1 and offset=0: nothing to repair")
        nd_in = nodata_in if nodata_in is not None else src.nodata
        prof = src.profile.copy()
        bx = 256
        prof.update(driver="GTiff", dtype="float32", nodata=nodata_out, tiled=True,
                    blockxsize=bx, blockysize=bx, compress="deflate", predictor=3, count=n)
        prof.pop("photometric", None)
        n_valid = n_nodata = 0
        mn, mx = math.inf, -math.inf
        with rasterio.open(out_path, "w", **prof) as dst:
            dst.update_tags(**src.tags(), CALDREXA_REPAIR="scale_offset")
            for b in range(1, n + 1):
                dst.set_band_description(b, src.descriptions[b - 1])
                dst.update_tags(b, **src.tags(b))
            for b in range(1, n + 1):
                for _, win in src.block_windows(b):
                    a = src.read(b, window=win).astype("float64")
                    ok = np.isfinite(a)
                    if nd_in is not None and not np.isnan(nd_in):
                        ok &= a != nd_in
                    o = np.full(a.shape, nodata_out, dtype="float32")
                    o[ok] = (a[ok] * sc[b - 1] + of[b - 1]).astype("float32")
                    dst.write(o, b, window=win)
                    n_valid += int(ok.sum())
                    n_nodata += int((~ok).sum())
                    if ok.any():
                        mn, mx = min(mn, float(o[ok].min())), max(mx, float(o[ok].max()))
            dst.scales = (1.0,) * n
            dst.offsets = (0.0,) * n
    return {"repair": "scale_offset", "class": "semantics_preserving",
            "scale": sc, "offset": of, "nodata_in": nd_in, "nodata_out": nodata_out,
            "input": str(src_path), "output": str(out_path),
            "input_digest": file_digest(str(src_path)), "output_digest": file_digest(str(out_path)),
            "valid_pixels": n_valid, "nodata_pixels": n_nodata,
            "output_min": None if mn == math.inf else mn, "output_max": None if mx == -math.inf else mx}


def repair_align_to_reference(src_path: PathLike, ref_path: PathLike, out_path: PathLike, *,
                              categorical: bool, method: Optional[str] = None,
                              window_size: int = 1024) -> Dict[str, Any]:
    """Resample ``src`` onto the exact grid of ``ref`` (windowed warp)."""
    _guard_paths(str(src_path), str(out_path))
    with rasterio.open(src_path) as src, rasterio.open(ref_path) as ref:
        if src.crs is None or ref.crs is None:
            raise ValueError("both source and reference need a CRS to align")
        rs, rr = _res_metres(src), _res_metres(ref)
        ratio = float(np.mean(rr) / np.mean(rs))
        direction = "down" if ratio > 1.0001 else ("up" if ratio < 0.9999 else "same")
        if method is None:
            method = recommend_resampling(categorical, direction)
        check = verify_resampling({"resolution_in_metres": rs, "resolution": (abs(src.transform.a),) * 2},
                                  float(np.mean(rr)), categorical=categorical, method=method)
        bad = [f for f in check.findings if f.severity == "error"]
        if bad:
            raise ValueError(bad[0].message)
        dt = src.dtypes[0]
        integer = _int_like(dt)
        if categorical:
            out_dt = dt
        else:
            out_dt = dt if not integer else "float32"
        nd_src = src.nodata
        assigned = None
        if nd_src is not None:
            nd_out = nd_src if (out_dt == dt) else float("nan")
        elif np.dtype(out_dt).kind == "f":
            nd_out = float("nan")
        else:
            # choose a sentinel not present in a decimated sample of the data
            smp = np.unique(_read_sample(src, 1, 1_000_000))
            info = np.iinfo(out_dt)
            cands = [info.max, info.min if info.min < 0 else 0, info.max - 1]
            nd_out = next((c for c in cands if c not in smp), info.max)
            assigned = int(nd_out)
        prof = dict(driver="GTiff", dtype=out_dt, count=src.count, width=ref.width, height=ref.height,
                    crs=ref.crs, transform=ref.transform, nodata=nd_out, tiled=True,
                    blockxsize=256, blockysize=256, compress="deflate")
        if np.dtype(out_dt).kind == "f":
            prof["predictor"] = 3
        fx_inv = ~src.transform
        sb = src.bounds
        n_out = n_nodata_out = 0
        with rasterio.open(out_path, "w", **prof) as dst:
            dst.update_tags(**src.tags(), CALDREXA_REPAIR="align_to_reference")
            for b in range(1, src.count + 1):
                dst.set_band_description(b, src.descriptions[b - 1])
            for r0 in range(0, ref.height, window_size):
                for c0 in range(0, ref.width, window_size):
                    win = Window(c0, r0, min(window_size, ref.width - c0), min(window_size, ref.height - r0))
                    wt = _win_transform(win, ref.transform)
                    h, w = int(win.height), int(win.width)
                    for b in range(1, src.count + 1):
                        arr = np.full((h, w), nd_out, dtype=out_dt)
                        reproject(source=rasterio.band(src, b), destination=arr, src_transform=src.transform,
                                  src_crs=src.crs, src_nodata=nd_src, dst_transform=wt, dst_crs=ref.crs,
                                  dst_nodata=nd_out, resampling=_rs(method), init_dest_nodata=True)
                        dst.write(arr, b, window=win)
                        if b == 1:
                            bad_px = np.isnan(arr) if np.dtype(out_dt).kind == "f" and np.isnan(nd_out) \
                                else arr == nd_out
                            n_nodata_out += int(bad_px.sum())
                    n_out += h * w
        # pixels dropped by extent mismatch: ref pixel centres whose location lies outside the source raster
        outside = 0
        step = max(1, int(math.ceil(max(ref.height, ref.width) / 2000)))
        rows, cols = np.mgrid[0:ref.height:step, 0:ref.width:step]
        xs, ys = rasterio.transform.xy(ref.transform, rows.ravel(), cols.ravel(), offset="center")
        if ref.crs != src.crs:
            xs, ys = _warp_transform(ref.crs, src.crs, xs, ys)
        xs, ys = np.asarray(xs), np.asarray(ys)
        inside = (xs >= sb.left) & (xs <= sb.right) & (ys >= sb.bottom) & (ys <= sb.top) & \
            np.isfinite(xs) & np.isfinite(ys)
        outside_frac = float(1.0 - inside.mean())
        rb = transform_bounds(ref.crs, src.crs, *ref.bounds)
        li, bi = max(rb[0], sb.left), max(rb[1], sb.bottom)
        ri, ti = min(rb[2], sb.right), min(rb[3], sb.top)
        src_cov = max(0.0, ri - li) * max(0.0, ti - bi) / ((sb.right - sb.left) * (sb.top - sb.bottom))
    return {"repair": "align_to_reference", "class": "semantics_preserving",
            "method": method, "categorical": categorical, "direction": direction,
            "input": str(src_path), "reference": str(ref_path), "output": str(out_path),
            "input_digest": file_digest(str(src_path)), "output_digest": file_digest(str(out_path)),
            "reference_shape": [ref.height, ref.width] if False else [prof["height"], prof["width"]],
            "ref_pixels_outside_source_extent_fraction": outside_frac,
            "ref_pixels_outside_source_extent": int(round(outside_frac * n_out)),
            "output_nodata_pixels": n_nodata_out,
            "source_extent_fraction_covered_by_reference": src_cov,
            "nodata_out": None if (isinstance(nd_out, float) and math.isnan(nd_out)) else nd_out,
            "nodata_assigned": assigned, "dtype_in": dt, "dtype_out": out_dt}


def repair_define_nodata(src_path: PathLike, out_path: PathLike, nodata_value: float) -> Dict[str, Any]:
    """Copy blockwise and declare ``nodata_value``.  No pixel values change."""
    _guard_paths(str(src_path), str(out_path))
    with rasterio.open(src_path) as src:
        dt = np.dtype(src.dtypes[0])
        if dt.kind in "iu":
            if float(nodata_value) != int(nodata_value) or not (np.iinfo(dt).min <= nodata_value <= np.iinfo(dt).max):
                raise ValueError(f"nodata {nodata_value} not representable in {dt}")
        prof = src.profile.copy()
        prof.update(driver="GTiff", nodata=nodata_value, tiled=True, blockxsize=256, blockysize=256,
                    compress="deflate")
        prof.pop("photometric", None)
        count = 0
        nan = isinstance(nodata_value, float) and math.isnan(nodata_value)
        with rasterio.open(out_path, "w", **prof) as dst:
            dst.update_tags(**src.tags(), CALDREXA_REPAIR="define_nodata")
            for b in range(1, src.count + 1):
                dst.set_band_description(b, src.descriptions[b - 1])
                for _, win in src.block_windows(b):
                    a = src.read(b, window=win)
                    dst.write(a, b, window=win)
                    count += int(np.isnan(a).sum()) if nan else int((a == nodata_value).sum())
            dst.scales, dst.offsets = src.scales, src.offsets
        prev = src.nodata
    return {"repair": "define_nodata", "class": "semantics_preserving", "nodata_value": nodata_value,
            "previous_nodata": prev, "pixels_matching": count,
            "input": str(src_path), "output": str(out_path),
            "input_digest": file_digest(str(src_path)), "output_digest": file_digest(str(out_path))}


# ---------------------------------------------------------------------------
# aggregate
# ---------------------------------------------------------------------------

def aggregate_report(reports: Iterable[VerificationReport], subject: str = "raster-stack") -> VerificationReport:
    """Combine several reports; each finding keeps its origin in ``evidence['source']``."""
    agg = VerificationReport(subject=subject, kind="raster-stack")
    for r in reports:
        for f in r.findings:
            agg.findings.append(replace(f, evidence={**f.evidence, "source": r.subject, "source_kind": r.kind}))
        agg.repairs.extend(r.repairs)
        agg.profile[r.subject] = r.profile
    return agg
