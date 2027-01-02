# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Bandwidth-frugal raster access: AOI window reads from (remote) COGs with a disk cache."""
from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import numpy as np
import psutil
import rasterio
import requests
from rasterio.enums import Resampling
from rasterio.transform import Affine
from rasterio.warp import transform_bounds
from rasterio.windows import Window, from_bounds

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE = "data/cache/cog"
HEAD_TIMEOUT_S = 15

GDAL_ENV = dict(
    GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
    CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif,.tiff",
    GDAL_HTTP_MULTIPLEX="YES",
    VSI_CACHE="TRUE",
    GDAL_HTTP_MAX_RETRY="3",
    GDAL_HTTP_RETRY_DELAY="1",
    GDAL_HTTP_TIMEOUT="30",
    GDAL_HTTP_CONNECTTIMEOUT="15",
)
_RESAMPLING = {"nearest": Resampling.nearest, "bilinear": Resampling.bilinear, "average": Resampling.average}


class CogReadError(RuntimeError):
    """Raised when a raster cannot be opened/read; carries href (SAS stripped) and status."""

    def __init__(self, message: str, href: str = "", status: Optional[int] = None):
        super().__init__(f"{message} (href={strip_query(href)}, status={status})")
        self.href = strip_query(href)
        self.status = status


class AOIOutsideRaster(CogReadError):
    """The AOI does not intersect the raster extent."""


def strip_query(href: str) -> str:
    """href without query string / fragment (removes SAS tokens)."""
    return str(href).split("?", 1)[0].split("#", 1)[0]


def is_remote(href: str) -> bool:
    return str(href).lower().startswith(("http://", "https://", "s3://", "gs://", "/vsi"))


@dataclass
class ReadResult:
    """Outcome of a window read.  ``array`` is a masked array (mask = nodata)."""

    array: np.ma.MaskedArray
    transform: Affine
    crs: str
    window: Window
    native_resolution_m: float
    actual_resolution_m: float
    bytes_estimated_window: int
    bytes_native_window: int
    source_size_bytes: Optional[int]
    elapsed_s: float
    cache_hit: bool
    path: Optional[str] = None
    nodata: Optional[float] = None
    href: str = ""

    @property
    def avoided_bytes(self) -> Optional[int]:
        """source size minus bytes estimated for the window (None if source size unknown)."""
        if self.source_size_bytes is None:
            return None
        return max(0, self.source_size_bytes - self.bytes_estimated_window)

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe summary (array omitted)."""
        w = self.window
        return {
            "href": self.href, "shape": list(self.array.shape), "dtype": str(self.array.dtype),
            "transform": list(self.transform)[:6], "crs": self.crs,
            "window": [int(w.col_off), int(w.row_off), int(w.width), int(w.height)],
            "native_resolution_m": self.native_resolution_m, "actual_resolution_m": self.actual_resolution_m,
            "bytes_estimated_window": self.bytes_estimated_window, "bytes_native_window": self.bytes_native_window,
            "source_size_bytes": self.source_size_bytes, "avoided_bytes": self.avoided_bytes,
            "elapsed_s": round(self.elapsed_s, 4), "cache_hit": self.cache_hit, "path": self.path,
            "nodata": self.nodata,
        }


def _res_m(transform: Affine, crs, lat: float) -> float:
    """Mean pixel size in metres (degrees converted at latitude `lat`)."""
    xs, ys = abs(transform.a), abs(transform.e)
    if crs is not None and getattr(crs, "is_geographic", False):
        return float((xs * 111320.0 * math.cos(math.radians(lat)) + ys * 110574.0) / 2)
    return float((xs + ys) / 2)


def _is_403(exc: BaseException) -> bool:
    s = str(exc)
    return "403" in s or "Forbidden" in s or "AuthorizationFailure" in s or "Server failed to authenticate" in s


def _fill(arr: np.ma.MaskedArray, nodata: Optional[float]):
    if nodata is None:
        return np.ma.getdata(arr)
    return arr.filled(nodata)


class AOIReader:
    """Reads only the AOI window of a raster; content-addressed disk cache with LRU purge."""

    def __init__(self, cache_dir: str | Path = DEFAULT_CACHE, sign_fn: Optional[Callable[[str], str]] = None):
        p = Path(cache_dir)
        self.cache_dir = p if p.is_absolute() else _REPO_ROOT / p
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.cache_dir / "index.json"
        self.sign_fn = sign_fn
        self._lock = threading.RLock()
        self._size_memo: dict[str, Optional[int]] = {}

    # ------------------------------------------------------------ index
    def _load_index(self) -> dict:
        try:
            return json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_index(self, idx: dict) -> None:
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(idx), encoding="utf-8")
        tmp.replace(self.index_path)

    @staticmethod
    def _key(href: str, window: Sequence[int], band: int, res: Optional[float], resampling: str,
             grid: Any = None, bounds: Any = None) -> str:
        payload = json.dumps([strip_query(href), list(window), band, res, resampling, grid,
                              [round(b, 9) for b in bounds] if bounds else None], sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()[:32]

    def cache_stats(self) -> dict[str, Any]:
        """Entry count, total bytes (files on disk) and per-entry sizes."""
        with self._lock:
            idx = self._load_index()
            entries = {k: {"size": v.get("size", 0), "href": v.get("href"), "last_access": v.get("last_access")}
                       for k, v in idx.items()}
        return {"entries": len(entries), "total_bytes": sum(e["size"] for e in entries.values()),
                "cache_dir": str(self.cache_dir), "items": entries}

    def purge(self, max_bytes: int = 0) -> dict[str, int]:
        """Evict least-recently-used entries until total size <= max_bytes."""
        with self._lock:
            idx = self._load_index()
            total = sum(v.get("size", 0) for v in idx.values())
            removed = freed = 0
            for k in sorted(idx, key=lambda k: idx[k].get("last_access", 0)):
                if total <= max_bytes:
                    break
                f = self.cache_dir / f"{k}.tif"
                size = idx[k].get("size", 0)
                try:
                    f.unlink()
                except FileNotFoundError:
                    pass
                total -= size
                freed += size
                removed += 1
                del idx[k]
            self._save_index(idx)
        return {"removed": removed, "freed_bytes": freed, "remaining_bytes": total}

    # ------------------------------------------------------------ source info
    def _source_size(self, href: str) -> Optional[int]:
        base = strip_query(href)
        if base in self._size_memo:
            return self._size_memo[base]
        size: Optional[int] = None
        if not is_remote(href):
            try:
                size = os.path.getsize(href)
            except OSError:
                size = None
        elif href.lower().startswith(("http://", "https://")):
            try:
                r = requests.head(href, allow_redirects=True, timeout=HEAD_TIMEOUT_S)
                if r.status_code == 403 and self.sign_fn:
                    r = requests.head(self.sign_fn(href), allow_redirects=True, timeout=HEAD_TIMEOUT_S)
                cl = r.headers.get("Content-Length")
                size = int(cl) if r.status_code == 200 and cl else None
            except (requests.RequestException, ValueError):
                size = None
        self._size_memo[base] = size
        return size

    # ------------------------------------------------------------ reading
    def read_window(self, href: str, aoi_bounds_wgs84: Sequence[float], *, band: int = 1,
                    target_resolution_m: Optional[float] = None, resampling: str = "nearest",
                    out_path: Optional[str | Path] = None, budget_approved: bool = False,
                    _grid: Optional[dict] = None) -> ReadResult:
        """Read the AOI window of `band` from a local or remote raster.

        `aoi_bounds_wgs84` = (west, south, east, north).  The window is the AOI
        transformed to the raster CRS, rounded outward and clipped to the dataset.  If
        `target_resolution_m` is coarser than native the read is decimated via
        ``out_shape`` so GDAL uses overviews.  Result is cached as a tiled deflate
        GeoTIFF preserving nodata, scale/offset, tags and band description.
        Cached files without a nodata value cannot carry an internal source mask other
        than as a dataset mask, which is written when masked pixels exist.
        Reads that fail with 403 are retried once after ``sign_fn(href)``.
        """
        if resampling not in _RESAMPLING:
            raise ValueError(f"resampling must be one of {sorted(_RESAMPLING)}")
        t0 = time.perf_counter()
        bounds = tuple(float(b) for b in aoi_bounds_wgs84)
        if len(bounds) != 4 or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
            raise ValueError("aoi_bounds_wgs84 must be (west, south, east, north) with west<east, south<north")

        # cache lookup is keyed on AOI bounds (the window needs the dataset to be derived)
        ckey = self._key(href, [], band, target_resolution_m, resampling, _grid, bounds)
        hit = self._cache_open(ckey)
        if hit is not None:
            res = self._from_cache(hit, ckey, href, t0)
            if out_path:
                self._copy_out(self.cache_dir / f"{ckey}.tif", out_path)
                res.path = str(out_path)
            return res

        cur = href
        from core.data_lake import ResourceBudgetExceeded, _VSI_NETWORK_STATS_LOCK
        for attempt in (0, 1):
            try:
                if is_remote(cur):
                    # Keep process-global GDAL network counters isolated from
                    # a concurrent data-lake COG read that records byte usage.
                    with _VSI_NETWORK_STATS_LOCK:
                        res = self._read_uncached(cur, bounds, band, target_resolution_m, resampling, _grid, budget_approved=budget_approved)
                else:
                    res = self._read_uncached(cur, bounds, band, target_resolution_m, resampling, _grid, budget_approved=budget_approved)
                break
            except (CogReadError, ResourceBudgetExceeded):
                raise
            except Exception as e:
                if attempt == 0 and self.sign_fn and _is_403(e):
                    cur = self.sign_fn(strip_query(href))
                    self._size_memo.pop(strip_query(href), None)
                    continue
                st = 403 if _is_403(e) else None
                raise CogReadError(f"raster read failed: {e}", href, st) from e
        arr, transform, crs, window, nat_res, act_res, nodata, meta = res
        cache_path = self.cache_dir / f"{ckey}.tif"
        self._write_tif(cache_path, arr, transform, crs, nodata, meta)
        src_size = self._source_size(cur)
        with self._lock:
            idx = self._load_index()
            idx[ckey] = {"href": strip_query(href), "size": cache_path.stat().st_size, "last_access": time.time(),
                         "created": time.time(), "band": band, "resolution_m": target_resolution_m,
                         "resampling": resampling, "window": [int(window.col_off), int(window.row_off),
                                                              int(window.width), int(window.height)],
                         "native_resolution_m": nat_res, "actual_resolution_m": act_res,
                         "bytes_native_window": int(window.width * window.height * arr.dtype.itemsize),
                         "source_size_bytes": src_size}
            self._save_index(idx)
        if out_path:
            self._copy_out(cache_path, out_path)
        return ReadResult(
            array=arr, transform=transform, crs=crs, window=window, native_resolution_m=nat_res,
            actual_resolution_m=act_res, bytes_estimated_window=int(arr.nbytes),
            bytes_native_window=int(window.width * window.height * arr.dtype.itemsize),
            source_size_bytes=src_size, elapsed_s=time.perf_counter() - t0, cache_hit=False,
            path=str(out_path or cache_path), nodata=nodata, href=strip_query(href))

    def _copy_out(self, src: Path, dst: str | Path) -> None:
        import shutil
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)

    def _cache_open(self, ckey: str) -> Optional[dict]:
        with self._lock:
            idx = self._load_index()
            ent = idx.get(ckey)
            if ent and (self.cache_dir / f"{ckey}.tif").exists():
                ent["last_access"] = time.time()
                self._save_index(idx)
                return ent
        return None

    def _from_cache(self, ent: dict, ckey: str, href: str, t0: float) -> ReadResult:
        path = self.cache_dir / f"{ckey}.tif"
        with rasterio.open(path) as ds:
            arr = ds.read(1, masked=True)
            transform, crs, nodata = ds.transform, ds.crs.to_string(), ds.nodata
        w = ent["window"]
        return ReadResult(
            array=arr, transform=transform, crs=crs, window=Window(*w),
            native_resolution_m=ent["native_resolution_m"], actual_resolution_m=ent["actual_resolution_m"],
            bytes_estimated_window=int(arr.nbytes), bytes_native_window=ent["bytes_native_window"],
            source_size_bytes=ent.get("source_size_bytes"), elapsed_s=time.perf_counter() - t0,
            cache_hit=True, path=str(path), nodata=nodata, href=strip_query(href))

    def _read_uncached(self, href: str, bounds, band: int, target_res: Optional[float], resampling: str,
                       grid: Optional[dict], budget_approved: bool = False):
        from core.data_lake import ResourceBudgetExceeded, _budget_limits
        rs = _RESAMPLING[resampling]
        env = rasterio.Env(**GDAL_ENV)
        with env:
            try:
                src = rasterio.open(href)
            except rasterio.errors.RasterioIOError as e:
                if _is_403(e):
                    raise
                raise CogReadError(f"cannot open raster: {e}", href) from e
            with src:
                if not 1 <= band <= src.count:
                    raise CogReadError(f"band {band} out of range (count={src.count})", href)
                lat = (bounds[1] + bounds[3]) / 2
                nat_res = _res_m(src.transform, src.crs, lat)
                nodata = src.nodata
                meta = {"tags": src.tags(), "band_tags": src.tags(band),
                        "description": src.descriptions[band - 1], "scale": src.scales[band - 1],
                        "offset": src.offsets[band - 1]}
                limits = _budget_limits()
                itemsize = np.dtype(src.dtypes[band - 1]).itemsize
                if grid is not None:
                    gh, gw = int(grid["shape"][0]), int(grid["shape"][1])
                    gpixels = gh * gw
                    gbytes = gpixels * itemsize
                    if not budget_approved and gpixels > limits["max_pixels"]:
                        raise ResourceBudgetExceeded(
                            f"Requested COG grid ({gpixels} pixels) exceeds pixel budget ({limits['max_pixels']} pixels); explicit approval required.",
                            {"requested_pixels": gpixels, "limit_pixels": limits["max_pixels"], "budget": "pixel_count"},
                        )
                    if not budget_approved and gbytes > limits["max_download_bytes"]:
                        raise ResourceBudgetExceeded(
                            f"Requested COG grid ({gbytes} bytes) exceeds download budget ({limits['max_download_bytes']} bytes); explicit approval required.",
                            {"requested_bytes": gbytes, "limit_bytes": limits["max_download_bytes"], "budget": "download_bytes"},
                        )
                    return self._read_on_grid(src, band, rs, grid, nat_res, nodata, meta)
                if src.crs is None:
                    raise CogReadError("raster has no CRS", href)
                l, b, r, t = transform_bounds("EPSG:4326", src.crs, *bounds, densify_pts=21)
                full = Window(0, 0, src.width, src.height)
                win = from_bounds(l, b, r, t, transform=src.transform)
                win = win.round_offsets(op="floor").round_lengths(op="ceil")
                try:
                    win = win.intersection(full)
                except rasterio.errors.WindowError:
                    raise AOIOutsideRaster("AOI does not intersect raster", href)
                if win.width < 1 or win.height < 1:
                    raise AOIOutsideRaster("AOI does not intersect raster", href)
                win = Window(int(win.col_off), int(win.row_off), int(win.width), int(win.height))
                out_shape = (int(win.height), int(win.width))
                if target_res and target_res > nat_res * 1.0001:
                    f = target_res / nat_res
                    out_shape = (max(1, round(win.height / f)), max(1, round(win.width / f)))
                req_pixels = int(out_shape[0]) * int(out_shape[1])
                req_bytes = req_pixels * itemsize
                if not budget_approved and req_pixels > limits["max_pixels"]:
                    raise ResourceBudgetExceeded(
                        f"Requested COG window ({req_pixels} pixels) exceeds pixel budget ({limits['max_pixels']} pixels); explicit approval required.",
                        {"requested_pixels": req_pixels, "limit_pixels": limits["max_pixels"], "budget": "pixel_count"},
                    )
                if not budget_approved and req_bytes > limits["max_download_bytes"]:
                    raise ResourceBudgetExceeded(
                        f"Requested COG window ({req_bytes} bytes) exceeds download budget ({limits['max_download_bytes']} bytes); explicit approval required.",
                        {"requested_bytes": req_bytes, "limit_bytes": limits["max_download_bytes"], "budget": "download_bytes"},
                    )
                arr = src.read(band, window=win, out_shape=out_shape, masked=True, resampling=rs)
                wt = src.window_transform(win)
                transform = wt * Affine.scale(win.width / out_shape[1], win.height / out_shape[0])
                act = _res_m(transform, src.crs, lat)
                return arr, transform, src.crs.to_string(), win, nat_res, act, nodata, meta

    def _read_on_grid(self, src, band, rs, grid: dict, nat_res, nodata, meta):
        from rasterio.crs import CRS
        from rasterio.vrt import WarpedVRT
        transform = Affine(*grid["transform"])
        crs = CRS.from_string(grid["crs"])
        h, w = grid["shape"]
        with WarpedVRT(src, crs=crs, transform=transform, width=w, height=h, resampling=rs,
                       src_nodata=nodata, nodata=nodata) as vrt:
            arr = vrt.read(band, masked=True)
            win = Window(0, 0, w, h)
        return arr, transform, crs.to_string(), win, nat_res, _res_m(transform, crs, 0.0), nodata, meta

    def _write_tif(self, path: Path, arr: np.ma.MaskedArray, transform, crs: str, nodata, meta: dict) -> None:
        h, w = arr.shape
        prof = dict(driver="GTiff", height=h, width=w, count=1, dtype=arr.dtype, crs=crs, transform=transform,
                    nodata=nodata, compress="deflate", BIGTIFF="IF_SAFER")
        if h >= 16 and w >= 16:
            prof.update(tiled=True, blockxsize=min(256, (w // 16) * 16), blockysize=min(256, (h // 16) * 16))
        if arr.dtype.kind == "f":
            prof["predictor"] = 3
        elif arr.dtype.kind in "iu" and arr.dtype.itemsize <= 4:
            prof["predictor"] = 2
        tmp = path.with_suffix(".part")
        with rasterio.Env(**GDAL_ENV):
            with rasterio.open(tmp, "w", **prof) as dst:
                dst.write(_fill(arr, nodata), 1)
                if nodata is None and np.ma.getmaskarray(arr).any():
                    dst.write_mask((~np.ma.getmaskarray(arr)).astype("uint8") * 255)
                if meta.get("tags"):
                    dst.update_tags(**{str(k): str(v) for k, v in meta["tags"].items()})
                if meta.get("band_tags"):
                    dst.update_tags(1, **{str(k): str(v) for k, v in meta["band_tags"].items()})
                if meta.get("description"):
                    dst.set_band_description(1, meta["description"])
                dst.scales = (meta.get("scale") or 1.0,)
                dst.offsets = (meta.get("offset") or 0.0,)
        tmp.replace(path)

    # ------------------------------------------------------------ multi-band
    def read_many(self, hrefs: Sequence[str], aoi_bounds_wgs84: Sequence[float], *, band: int = 1,
                  categorical: bool = False, target_resolution_m: Optional[float] = None,
                  on_grid_of: Optional[str] = None, resampling: Optional[str] = None) -> list[ReadResult]:
        """Read several rasters for one AOI on ONE common grid.

        Grid = AOI window of `on_grid_of` if given, else of the finest-resolution input.
        Resampling is nearest when `categorical`, else `resampling` (default bilinear).
        Only the AOI window (resampled onto the grid via a warped VRT) is read.
        """
        if not hrefs:
            return []
        rs = "nearest" if categorical else (resampling or "bilinear")
        ref = on_grid_of
        if ref is None:
            best, ref = None, hrefs[0]
            for h in hrefs:
                try:
                    with rasterio.Env(**GDAL_ENV), rasterio.open(h) as ds:
                        r = _res_m(ds.transform, ds.crs, (aoi_bounds_wgs84[1] + aoi_bounds_wgs84[3]) / 2)
                except Exception as e:
                    raise CogReadError(f"cannot probe raster: {e}", h) from e
                if best is None or r < best:
                    best, ref = r, h
        ref_res = self.read_window(ref, aoi_bounds_wgs84, band=band, target_resolution_m=target_resolution_m,
                                   resampling="nearest" if categorical else (resampling or "bilinear"))
        grid = {"transform": list(ref_res.transform)[:6], "crs": ref_res.crs, "shape": list(ref_res.array.shape)}
        out = []
        for h in hrefs:
            if h == ref and on_grid_of is None:
                out.append(ref_res)
            else:
                out.append(self.read_window(h, aoi_bounds_wgs84, band=band, resampling=rs, _grid=grid,
                                            target_resolution_m=target_resolution_m))
        return out


# --------------------------------------------------------------------------- TransferMeter
class TransferMeter:
    """Context manager measuring network bytes, wall time and peak RSS over a block.

    Network bytes come from ``psutil.net_io_counters()`` deltas and are SYSTEM-WIDE
    (all processes / interfaces), so they over-estimate when other traffic is
    running.  Peak RSS is of this process only, sampled every 50 ms on a thread.
    """

    def __init__(self, interval_s: float = 0.05):
        self.interval_s = interval_s
        self.bytes_recv = self.bytes_sent = 0
        self.elapsed_s = 0.0
        self.peak_rss_bytes = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _sample(self) -> None:
        p = psutil.Process()
        while not self._stop.is_set():
            self.peak_rss_bytes = max(self.peak_rss_bytes, p.memory_info().rss)
            self._stop.wait(self.interval_s)

    def __enter__(self) -> "TransferMeter":
        self._n0 = psutil.net_io_counters()
        self._t0 = time.perf_counter()
        self.peak_rss_bytes = psutil.Process().memory_info().rss
        self._stop.clear()
        self._thread = threading.Thread(target=self._sample, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.elapsed_s = time.perf_counter() - self._t0
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
        self.peak_rss_bytes = max(self.peak_rss_bytes, psutil.Process().memory_info().rss)
        n1 = psutil.net_io_counters()
        self.bytes_recv = max(0, n1.bytes_recv - self._n0.bytes_recv)
        self.bytes_sent = max(0, n1.bytes_sent - self._n0.bytes_sent)

    def to_dict(self) -> dict[str, Any]:
        return {"bytes_recv_system_wide": self.bytes_recv, "bytes_sent_system_wide": self.bytes_sent,
                "elapsed_s": round(self.elapsed_s, 4), "peak_rss_bytes": self.peak_rss_bytes}
