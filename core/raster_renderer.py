# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import io
import math
import os
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

_COLORMAP_STOPS: Dict[str, List[Tuple[int, int, int]]] = {
    "viridis": [(68, 1, 84), (59, 82, 139), (33, 145, 140), (94, 201, 98), (253, 231, 37)],
    "terrain": [(51, 51, 153), (0, 153, 102), (204, 204, 102), (153, 102, 51), (245, 245, 245)],
    "rdylgn": [(165, 0, 38), (244, 109, 67), (255, 255, 191), (102, 189, 99), (0, 104, 55)],
    "inferno": [(0, 0, 4), (87, 16, 110), (188, 55, 84), (249, 142, 9), (252, 255, 164)],
    "blues": [(247, 251, 255), (198, 219, 239), (107, 174, 214), (33, 113, 181), (8, 48, 107)],
    "grayscale": [(16, 16, 16), (128, 128, 128), (245, 245, 245)],
}


@lru_cache(maxsize=16)
def _build_lut(cmap_name: str) -> np.ndarray:
    stops = _COLORMAP_STOPS.get((cmap_name or "viridis").lower(), _COLORMAP_STOPS["viridis"])
    n = len(stops)
    xp = np.linspace(0, 255, n)
    x = np.arange(256)
    r = np.interp(x, xp, [s[0] for s in stops]).astype(np.uint8)
    g = np.interp(x, xp, [s[1] for s in stops]).astype(np.uint8)
    b = np.interp(x, xp, [s[2] for s in stops]).astype(np.uint8)
    return np.stack([r, g, b], axis=1)


def _compute_out_shape(width: int, height: int, max_dim: int) -> Tuple[int, int]:
    if width <= 0 or height <= 0:
        return 1, 1
    scale = min(1.0, float(max_dim) / float(max(width, height)))
    return max(1, int(round(height * scale))), max(1, int(round(width * scale)))


@lru_cache(maxsize=32)
def _cached_band_range(fp: str, mtime: float, band_key: str) -> Tuple[float, float]:
    import rasterio
    from rasterio.enums import Resampling

    with rasterio.open(fp) as src:
        oh, ow = _compute_out_shape(src.width, src.height, 256)
        if band_key == "rgb":
            return 0.0, 255.0
        b_idx = min(max(1, int(band_key)), src.count)
        arr = src.read(b_idx, out_shape=(oh, ow), resampling=Resampling.nearest, masked=True)
        valid = arr.compressed() if hasattr(arr, "compressed") else arr.ravel()
        valid = valid[np.isfinite(valid)]
        if valid.size == 0:
            return 0.0, 1.0
        lo = float(np.percentile(valid, 2))
        hi = float(np.percentile(valid, 98))
        if hi <= lo:
            lo, hi = float(np.min(valid)), float(np.max(valid))
        if hi <= lo:
            hi = lo + 1.0
        return lo, hi


def inspect_raster_lightweight(fp: str, band: str = "1", max_sample_dim: int = 512) -> Dict[str, Any]:
    """Read a decimated overview of a raster so even multi-GB GeoTIFFs load in <50ms with minimal RAM."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.warp import transform_bounds

    band_str = str(band or "1").strip().lower()
    is_rgb = band_str == "rgb"

    with rasterio.open(fp) as src:
        b_idx = 1 if is_rgb else min(max(1, int(band_str) if band_str.isdigit() else 1), src.count)
        oh, ow = _compute_out_shape(src.width, src.height, max_sample_dim)
        arr = src.read(b_idx, out_shape=(oh, ow), resampling=Resampling.nearest, masked=True)
        valid = arr.compressed() if hasattr(arr, "compressed") else arr.ravel()
        valid = valid[np.isfinite(valid)]

        r_min = float(np.min(valid)) if valid.size else 0.0
        r_max = float(np.max(valid)) if valid.size else 0.0
        r_mean = float(np.mean(valid)) if valid.size else 0.0
        r_std = float(np.std(valid)) if valid.size else 0.0

        hist_vals, hist_edges = np.histogram(valid, bins=10) if valid.size else (np.zeros(10), np.linspace(0, 1, 11))
        chart = {
            "label": f"Band {b_idx} Distribution (Sampled {ow}x{oh})",
            "labels": [f"{hist_edges[i]:.2f}" for i in range(len(hist_vals))],
            "values": [int(v) for v in hist_vals],
        }

        bounds = src.bounds
        crs_str = str(src.crs) if src.crs else "EPSG:4326"
        try:
            if src.crs:
                b4326 = transform_bounds(src.crs, "EPSG:4326", bounds.left, bounds.bottom, bounds.right, bounds.top)
            else:
                b4326 = (bounds.left, bounds.bottom, bounds.right, bounds.top)
        except Exception:
            b4326 = (bounds.left, bounds.bottom, bounds.right, bounds.top)

        minx, miny, maxx, maxy = [float(v) for v in b4326]
        file_mb = round(os.path.getsize(fp) / (1024 * 1024), 2)
        raster_meta = {
            "file_path": fp,
            "filename": os.path.basename(fp),
            "file_size_mb": file_mb,
            "width": int(src.width),
            "height": int(src.height),
            "sample_shape": f"{ow}x{oh}",
            "bands": int(src.count),
            "band_read": "rgb" if (is_rgb and src.count >= 3) else int(b_idx),
            "crs": crs_str,
            "dtype": str(src.dtypes[b_idx - 1]),
            "bounds_4326": [minx, miny, maxx, maxy],
            "min": round(r_min, 4),
            "max": round(r_max, 4),
            "mean": round(r_mean, 4),
            "std": round(r_std, 4),
            "valid_sample_pixels": int(valid.size),
        }
        return {"raster_meta": raster_meta, "chart": chart}


def _array_to_png_bytes(rgba: np.ndarray) -> bytes:
    img = Image.fromarray(rgba, mode="RGBA")
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False, compress_level=3)
    return buf.getvalue()


def _colorize_single_band(arr: np.ma.MaskedArray, vmin: float, vmax: float, cmap: str) -> np.ndarray:
    data = np.asarray(arr.data, dtype=np.float32)
    mask = np.ma.getmaskarray(arr) | (~np.isfinite(data))
    span = vmax - vmin if vmax > vmin else 1.0
    norm = np.clip((data - vmin) / span, 0.0, 1.0)
    idx = np.clip((norm * 255.0).astype(np.uint8), 0, 255)
    lut = _build_lut(cmap)
    rgb = lut[idx]
    alpha = np.where(mask, 0, 230).astype(np.uint8)
    return np.dstack([rgb, alpha])


def _colorize_rgb(arr3: np.ma.MaskedArray) -> np.ndarray:
    # arr3 shape: (3, H, W)
    channels = []
    mask = np.zeros(arr3.shape[1:], dtype=bool)
    for c in range(3):
        band = np.asarray(arr3.data[c], dtype=np.float32)
        bmask = np.ma.getmaskarray(arr3[c]) | (~np.isfinite(band))
        mask |= bmask
        valid = band[~bmask]
        if valid.size:
            lo = float(np.percentile(valid, 2))
            hi = float(np.percentile(valid, 98))
            span = hi - lo if hi > lo else 1.0
            norm = np.clip((band - lo) / span * 255.0, 0, 255).astype(np.uint8)
        else:
            norm = np.zeros(band.shape, dtype=np.uint8)
        channels.append(norm)
    alpha = np.where(mask, 0, 240).astype(np.uint8)
    return np.dstack([channels[0], channels[1], channels[2], alpha])


@lru_cache(maxsize=24)
def _render_preview_cached(fp: str, mtime: float, band: str, cmap: str, max_dim: int) -> bytes:
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT

    band_str = str(band or "1").strip().lower()
    with rasterio.open(fp) as src:
        use_vrt = src.crs is not None and str(src.crs).upper() != "EPSG:4326"
        ds = WarpedVRT(src, crs="EPSG:4326", resampling=Resampling.bilinear) if use_vrt else src
        try:
            oh, ow = _compute_out_shape(ds.width, ds.height, max_dim)
            if band_str == "rgb" and ds.count >= 3:
                arr3 = ds.read([1, 2, 3], out_shape=(3, oh, ow), resampling=Resampling.bilinear, masked=True)
                rgba = _colorize_rgb(arr3)
            else:
                b_idx = min(max(1, int(band_str) if band_str.isdigit() else 1), ds.count)
                vmin, vmax = _cached_band_range(fp, mtime, str(b_idx))
                arr = ds.read(b_idx, out_shape=(oh, ow), resampling=Resampling.bilinear, masked=True)
                rgba = _colorize_single_band(arr, vmin, vmax, cmap)
        finally:
            if use_vrt:
                ds.close()
    return _array_to_png_bytes(rgba)


def render_raster_preview_png(fp: str, band: str = "1", cmap: str = "viridis", max_dim: int = 1024) -> bytes:
    max_dim = max(128, min(1536, int(max_dim)))
    mtime = os.path.getmtime(fp)
    return _render_preview_cached(fp, mtime, str(band or "1"), str(cmap or "viridis"), max_dim)


def _tile_bounds_3857(z: int, x: int, y: int) -> Tuple[float, float, float, float]:
    world = 20037508.342789244
    n = 2.0 ** z
    res = (2.0 * world) / n
    left = -world + x * res
    right = -world + (x + 1) * res
    top = world - y * res
    bottom = world - (y + 1) * res
    return left, bottom, right, top


_EMPTY_TILE_PNG: Optional[bytes] = None


def _empty_tile() -> bytes:
    global _EMPTY_TILE_PNG
    if _EMPTY_TILE_PNG is None:
        buf = io.BytesIO()
        Image.new("RGBA", (1, 1), (0, 0, 0, 0)).save(buf, format="PNG")
        _EMPTY_TILE_PNG = buf.getvalue()
    return _EMPTY_TILE_PNG


def render_raster_tile_png(fp: str, z: int, x: int, y: int, band: str = "1", cmap: str = "viridis") -> bytes:
    """Stream a single 256x256 XYZ WebMercator tile via WarpedVRT windowed read (tiny RAM)."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import from_bounds as transform_from_bounds
    from rasterio.vrt import WarpedVRT
    from rasterio.warp import transform_bounds

    t_left, t_bottom, t_right, t_top = _tile_bounds_3857(z, x, y)
    mtime = os.path.getmtime(fp)
    band_str = str(band or "1").strip().lower()

    with rasterio.open(fp) as src:
        try:
            b3857 = transform_bounds(src.crs or "EPSG:4326", "EPSG:3857", *src.bounds)
        except Exception:
            b3857 = (-20037508.34, -20037508.34, 20037508.34, 20037508.34)
        if t_right < b3857[0] or t_left > b3857[2] or t_top < b3857[1] or t_bottom > b3857[3]:
            return _empty_tile()

        tile_transform = transform_from_bounds(t_left, t_bottom, t_right, t_top, 256, 256)
        with WarpedVRT(src, crs="EPSG:3857", transform=tile_transform, width=256, height=256, resampling=Resampling.bilinear) as vrt:
            if band_str == "rgb" and vrt.count >= 3:
                arr3 = vrt.read([1, 2, 3], masked=True)
                rgba = _colorize_rgb(arr3)
            else:
                b_idx = min(max(1, int(band_str) if band_str.isdigit() else 1), vrt.count)
                vmin, vmax = _cached_band_range(fp, mtime, str(b_idx))
                arr = vrt.read(b_idx, masked=True)
                rgba = _colorize_single_band(arr, vmin, vmax, cmap)
    return _array_to_png_bytes(rgba)
