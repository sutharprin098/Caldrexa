# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Live, metadata-driven STAC dataset discovery and scoring.

Nothing here names a dataset, collection id or per-product band list.  Candidate
collections are enumerated from a catalog's ``/collections`` listing at runtime and
scored purely from their own STAC metadata against a :class:`Requirements` object.
No LLM is involved: the output is data for an upstream planner to choose from.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
import warnings
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

import requests

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE_DIR = _REPO_ROOT / "data" / "cache" / "stac"
COLLECTIONS_TTL_S = 24 * 3600
HTTP_TIMEOUT_S = 30

# Catalog *service* roots (not datasets).  A full URL may be passed instead.
ENDPOINTS = {
    "planetary_computer": "https://planetarycomputer.microsoft.com/api/stac/v1",
    "earth_search": "https://earth-search.aws.element84.com/v1",
}

#: Relative weights of the collection score components (overridable per call).
COLLECTION_WEIGHTS: dict[str, float] = {
    "spatial_resolution": 0.20,
    "spectral": 0.20,
    "temporal": 0.15,
    "quality": 0.10,
    "suitability": 0.30,
    "license": 0.05,
}
#: Relative weights of the item score components (overridable per call).
ITEM_WEIGHTS: dict[str, float] = {
    "coverage": 0.40,
    "cloud": 0.25,
    "temporal": 0.15,
    "quality": 0.10,
    "bands": 0.10,
}
BM25_K1 = 1.2
BM25_B = 0.75
MOSAIC_TARGET_COVERAGE = 0.99

_STOP = frozenset(
    "a an and are as at be by for from has have in is it its of on or that the this to was with "
    "data dataset product products image images collection".split()
)
_OPEN_LICENSE = re.compile(r"cc0|cc-by|cc by|mit\b|apache|pddl|odbl|odc|public.?domain|open|bsd|gpl|cdla", re.I)
_RESTRICTED_LICENSE = re.compile(r"proprietary|restricted|commercial|non-?commercial|nc\b|various", re.I)
_SR_POS = re.compile(r"\bl2a?\b|level[- ]?2|surface reflectance|bottom[- ]of[- ]atmosphere|\bboa\b|analysis ready", re.I)
_SR_NEG = re.compile(r"top[- ]of[- ]atmosphere|\btoa\b|\bl1[a-z]?\b|level[- ]?1|radiance", re.I)


class StacError(RuntimeError):
    """Raised on catalog/network failure; carries the URL and HTTP status."""

    def __init__(self, message: str, url: str = "", status: Optional[int] = None):
        super().__init__(f"{message} (url={url}, status={status})")
        self.url = url
        self.status = status


# --------------------------------------------------------------------------- Requirements
@dataclass
class Requirements:
    """What the analysis needs; all fields optional (absent = unconstrained)."""

    bands_common_names: list[str] = field(default_factory=list)
    max_gsd_m: Optional[float] = None
    min_gsd_m: Optional[float] = None
    datetime_range: Optional[tuple[str, str]] = None
    bbox: Optional[tuple[float, float, float, float]] = None
    max_cloud_cover: Optional[float] = None
    needs_surface_reflectance: Optional[bool] = None
    keywords: list[str] = field(default_factory=list)
    variable: Optional[str] = None
    prefer_open_license: bool = True

    def to_dict(self) -> dict[str, Any]:
        return json.loads(json.dumps(self.__dict__, default=list))


# --------------------------------------------------------------------------- text helpers
def tokenize(text: str) -> list[str]:
    """Lowercase alphanumeric tokens with stop-words removed and trivial plural stemming."""
    out = []
    for t in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if t in _STOP or len(t) < 2:
            continue
        if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
            t = t[:-1]
        out.append(t)
    return out


def _parse_dt(value: Any) -> Optional[datetime]:
    if value in (None, "", ".."):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    s = str(value).strip().replace("Z", "+00:00")
    if re.fullmatch(r"\d{4}", s):
        s += "-01-01"
    elif re.fullmatch(r"\d{4}-\d{2}", s):
        s += "-01"
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        d = datetime.fromisoformat(s[:10])
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _band_common_names(obj: dict) -> set[str]:
    """Common names from eo:bands / unified `bands` of any STAC object chunk."""
    names: set[str] = set()
    for key in ("eo:bands", "bands"):
        for b in obj.get(key) or []:
            if isinstance(b, dict):
                cn = b.get("common_name") or b.get("eo:common_name")
                if cn:
                    names.add(str(cn).lower())
    return names


def collection_band_names(coll: dict) -> set[str]:
    """All band common names a collection advertises (summaries + item_assets)."""
    names = _band_common_names(coll.get("summaries") or {})
    for a in (coll.get("item_assets") or {}).values():
        if isinstance(a, dict):
            names |= _band_common_names(a)
    return names


def collection_gsds(coll: dict) -> list[float]:
    """GSD values (m) advertised in summaries, per-band eo:bands and item_assets."""
    vals: list[float] = []

    def add(g: Any) -> None:
        if isinstance(g, (int, float)) and g > 0:
            vals.append(float(g))
        elif isinstance(g, (list, tuple)):
            for x in g:
                add(x)
        elif isinstance(g, dict):
            for k in ("minimum", "maximum"):
                add(g.get(k))

    s = coll.get("summaries") or {}
    add(s.get("gsd"))
    for b in s.get("eo:bands") or []:
        if isinstance(b, dict):
            add(b.get("gsd"))
    for a in (coll.get("item_assets") or {}).values():
        if isinstance(a, dict):
            add(a.get("gsd"))
            for b in a.get("eo:bands") or []:
                if isinstance(b, dict):
                    add(b.get("gsd"))
    return sorted(set(vals))


def _collection_text(coll: dict) -> str:
    """Searchable text; title/keywords/id weighted by repetition."""
    s = coll.get("summaries") or {}
    parts = [str(coll.get("title") or "")] * 3
    parts += [" ".join(map(str, coll.get("keywords") or []))] * 3
    parts += [str(coll.get("id") or "").replace("-", " ").replace("_", " ")] * 2
    parts.append(str(coll.get("description") or ""))
    for k in ("platform", "instruments", "constellation", "processing:level", "mission"):
        v = s.get(k)
        if v:
            parts.append(json.dumps(v) if not isinstance(v, str) else v)
    for b in s.get("eo:bands") or []:
        if isinstance(b, dict):
            parts.append(f"{b.get('name', '')} {b.get('common_name', '')} {b.get('description', '')}")
    for a in (coll.get("item_assets") or {}).values():
        if isinstance(a, dict):
            parts.append(f"{a.get('title', '')} {a.get('description', '')}")
    return " ".join(parts)


def bm25_idf(docs_tokens: Sequence[Sequence[str]]) -> dict[str, float]:
    """BM25 idf table over a corpus of token lists."""
    n = len(docs_tokens)
    df: dict[str, int] = {}
    for d in docs_tokens:
        for t in set(d):
            df[t] = df.get(t, 0) + 1
    return {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}


def bm25_match(query: Sequence[str], doc: Sequence[str], idf: Optional[dict[str, float]] = None,
               avgdl: Optional[float] = None) -> tuple[float, list[str]]:
    """Normalised (0..1) BM25 score of `doc` for `query` and the matched query terms.

    Normalised by the score a document containing every query term once at average
    length would obtain, so a full single-term match is 1.0.
    """
    q = list(dict.fromkeys(query))
    if not q:
        return 0.0, []
    dl = len(doc) or 1
    avg = avgdl or dl
    tf: dict[str, int] = {}
    for t in doc:
        tf[t] = tf.get(t, 0) + 1
    num = den = 0.0
    hit = []
    for t in q:
        w = (idf or {}).get(t, 1.0)
        f = tf.get(t, 0)
        den += w * (BM25_K1 + 1) / (1 + BM25_K1)  # tf=1, dl=avg reference
        if f:
            hit.append(t)
            num += w * f * (BM25_K1 + 1) / (f + BM25_K1 * (1 - BM25_B + BM25_B * dl / avg))
    return (min(1.0, num / den) if den else 0.0), hit


def _norm_weights(weights: Optional[dict[str, float]], default: dict[str, float]) -> dict[str, float]:
    w = dict(default)
    if weights:
        w.update(weights)
    return w


def _weighted_total(components: dict[str, Optional[float]], weights: dict[str, float]) -> float:
    num = den = 0.0
    for k, v in components.items():
        if v is None:
            continue
        num += weights.get(k, 0.0) * v
        den += weights.get(k, 0.0)
    return round(num / den, 4) if den else 0.0


# --------------------------------------------------------------------------- collection scoring
def score_collection(collection: dict, req: Requirements, *, weights: Optional[dict[str, float]] = None,
                     idf: Optional[dict[str, float]] = None, avgdl: Optional[float] = None) -> dict[str, Any]:
    """Score a STAC collection dict against `req` using only its own metadata.

    Returns ``{total, components, reasons, missing, weights}``.  Components that the
    request does not constrain are reported as ``None`` and excluded from the total
    (renormalised), so unconstrained requests do not inflate scores.  A component
    whose evidence is absent from the metadata scores low and is listed in `missing`.
    """
    w = _norm_weights(weights, COLLECTION_WEIGHTS)
    reasons: list[str] = []
    missing: list[str] = []
    comp: dict[str, Optional[float]] = {}
    text = _collection_text(collection)
    text_l = text.lower()

    # spatial resolution
    gsds = collection_gsds(collection)
    if req.max_gsd_m is None and req.min_gsd_m is None:
        comp["spatial_resolution"] = None
    elif not gsds:
        comp["spatial_resolution"] = 0.3
        missing.append("gsd (no summaries.gsd / eo:bands gsd)")
    else:
        s = 1.0
        if req.max_gsd_m is not None:
            if min(gsds) <= req.max_gsd_m:
                reasons.append(f"spatial_resolution: finest gsd {min(gsds):g} m <= required {req.max_gsd_m:g} m")
            else:
                s = req.max_gsd_m / min(gsds)
                reasons.append(f"spatial_resolution: finest gsd {min(gsds):g} m is coarser than required {req.max_gsd_m:g} m")
        if req.min_gsd_m is not None:
            if max(gsds) >= req.min_gsd_m:
                reasons.append(f"spatial_resolution: has gsd {max(gsds):g} m >= min {req.min_gsd_m:g} m")
            else:
                s = min(s, max(gsds) / req.min_gsd_m)
                reasons.append(f"spatial_resolution: all gsd (max {max(gsds):g} m) finer than min {req.min_gsd_m:g} m")
        comp["spatial_resolution"] = round(s, 4)

    # spectral
    if not req.bands_common_names:
        comp["spectral"] = None
    else:
        have = collection_band_names(collection)
        want = {b.lower() for b in req.bands_common_names}
        if not have:
            comp["spectral"] = 0.0
            missing.append("eo:bands common_name (collection advertises no band metadata)")
        else:
            got = want & have
            comp["spectral"] = round(len(got) / len(want), 4)
            reasons.append(f"spectral: {len(got)}/{len(want)} requested bands present ({sorted(got)})")
            if want - have:
                missing.append(f"bands not advertised: {sorted(want - have)}")

    # temporal
    if req.datetime_range is None:
        comp["temporal"] = None
    else:
        iv = (((collection.get("extent") or {}).get("temporal") or {}).get("interval") or [[None, None]])[0]
        try:
            c0 = _parse_dt(iv[0]) or datetime.min.replace(tzinfo=timezone.utc)
            c1 = _parse_dt(iv[1]) or datetime.now(timezone.utc)
            r0, r1 = _parse_dt(req.datetime_range[0]), _parse_dt(req.datetime_range[1])
            r0 = r0 or c0
            r1 = r1 or datetime.now(timezone.utc)
            span = max((r1 - r0).total_seconds(), 1.0)
            ov = max(0.0, (min(c1, r1) - max(c0, r0)).total_seconds())
            comp["temporal"] = round(min(1.0, ov / span), 4)
            reasons.append(f"temporal: collection extent {iv[0]}..{iv[1]} covers {comp['temporal']:.0%} of requested range")
        except Exception:
            comp["temporal"] = 0.0
            missing.append("extent.temporal.interval unparseable")

    # quality
    q: list[float] = []
    summ = collection.get("summaries") or {}
    if req.max_cloud_cover is not None:
        cc = summ.get("eo:cloud_cover")
        has_cc = cc is not None or any("eo:cloud_cover" in (a or {}) for a in (collection.get("item_assets") or {}).values()) \
            or "cloud" in text_l
        if cc is None and not has_cc:
            q.append(0.2)
            missing.append("eo:cloud_cover not advertised")
        else:
            lo = cc.get("minimum") if isinstance(cc, dict) else None
            if lo is not None and lo > req.max_cloud_cover:
                q.append(0.2)
                reasons.append(f"quality: advertised min cloud cover {lo} > allowed {req.max_cloud_cover}")
            else:
                q.append(1.0)
                reasons.append("quality: cloud cover metadata available for filtering")
    if req.needs_surface_reflectance is not None:
        pos, neg = bool(_SR_POS.search(text)), bool(_SR_NEG.search(text))
        want = req.needs_surface_reflectance
        if pos and not neg:
            q.append(1.0 if want else 0.5)
            reasons.append("quality: text indicates surface-reflectance / level-2 processing")
        elif neg and not pos:
            q.append(0.1 if want else 1.0)
            reasons.append("quality: text indicates top-of-atmosphere / level-1 processing")
        elif pos and neg:
            q.append(0.6)
            reasons.append("quality: text mentions both level-1 and level-2 processing")
        else:
            q.append(0.4)
            missing.append("processing level (no L2A / surface reflectance / TOA hint in text)")
    comp["quality"] = round(sum(q) / len(q), 4) if q else None

    # suitability (keyword / variable relevance)
    qt = tokenize(" ".join(req.keywords) + " " + (req.variable or ""))
    if not qt:
        comp["suitability"] = None
    else:
        s, hit = bm25_match(qt, tokenize(text), idf, avgdl)
        comp["suitability"] = round(s, 4)
        reasons.append(f"suitability: BM25-normalised {s:.2f}; matched terms {hit}")
        miss = sorted(set(qt) - set(hit))
        if miss:
            missing.append(f"query terms absent from metadata: {miss}")

    # license
    if not req.prefer_open_license:
        comp["license"] = None
    else:
        lic = str(collection.get("license") or "")
        if not lic:
            comp["license"] = 0.3
            missing.append("license")
        elif _RESTRICTED_LICENSE.search(lic) and not re.search(r"cc0|cc-by", lic, re.I):
            comp["license"] = 0.2
            reasons.append(f"license: '{lic}' looks restricted/unspecified")
        elif _OPEN_LICENSE.search(lic):
            comp["license"] = 1.0
            reasons.append(f"license: '{lic}' looks open")
        else:
            comp["license"] = 0.5
            reasons.append(f"license: '{lic}' not recognised as open")

    return {"total": _weighted_total(comp, w), "components": comp, "reasons": reasons,
            "missing": missing, "weights": w}


# --------------------------------------------------------------------------- catalog
class StacCatalog:
    """Thin STAC client: cached collection listing, local ranking, item search."""

    def __init__(self, endpoint: str = "planetary_computer", cache_dir: Optional[str | Path] = None,
                 timeout: float = HTTP_TIMEOUT_S):
        self.name = endpoint
        self.url = ENDPOINTS.get(endpoint, endpoint).rstrip("/")
        self.is_pc = "planetarycomputer" in self.url
        cd = Path(cache_dir) if cache_dir else DEFAULT_CACHE_DIR
        self.cache_dir = cd if cd.is_absolute() else _REPO_ROOT / cd
        self.timeout = timeout

    # -- http
    def _get_json(self, url: str) -> dict:
        try:
            r = requests.get(url, timeout=self.timeout, headers={"Accept": "application/json"})
        except requests.RequestException as e:
            raise StacError(f"request failed: {e}", url) from e
        if r.status_code != 200:
            raise StacError("unexpected HTTP status", url, r.status_code)
        try:
            return r.json()
        except ValueError as e:
            raise StacError("response is not JSON", url, r.status_code) from e

    def collections(self, refresh: bool = False) -> list[dict]:
        """All collections of the catalog (follows `next` links), cached on disk for 24 h."""
        key = hashlib.sha256(self.url.encode()).hexdigest()[:16]
        path = self.cache_dir / f"collections_{key}.json"
        if not refresh and path.exists() and time.time() - path.stat().st_mtime < COLLECTIONS_TTL_S:
            try:
                return json.loads(path.read_text(encoding="utf-8"))["collections"]
            except (ValueError, KeyError):
                pass
        out: list[dict] = []
        url: Optional[str] = f"{self.url}/collections"
        seen = set()
        while url and url not in seen and len(seen) < 100:
            seen.add(url)
            page = self._get_json(url)
            out.extend(page.get("collections") or [])
            url = next((l["href"] for l in page.get("links") or [] if l.get("rel") == "next"), None)
        if not out:
            raise StacError("catalog returned no collections", f"{self.url}/collections", 200)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"fetched_utc": datetime.now(timezone.utc).isoformat(), "endpoint": self.url,
                                   "collections": out}), encoding="utf-8")
        tmp.replace(path)
        return out

    def search_collections(self, text: str, bbox: Optional[Sequence[float]] = None,
                           datetime: Optional[tuple[str, str]] = None, limit: int = 10) -> list[dict]:
        """BM25-rank collections for free text, optionally filtered by bbox / time overlap."""
        colls = self.collections()
        docs = [tokenize(_collection_text(c)) for c in colls]
        idf = bm25_idf(docs)
        avgdl = sum(map(len, docs)) / max(len(docs), 1)
        qt = tokenize(text)
        rows = []
        for c, d in zip(colls, docs):
            if bbox is not None and not _bbox_overlaps(c, bbox):
                continue
            if datetime is not None and not _time_overlaps(c, datetime):
                continue
            s, hit = bm25_match(qt, d, idf, avgdl)
            if s > 0:
                rows.append({"endpoint": self.url, "id": c.get("id"), "title": c.get("title"),
                             "relevance": round(s, 4), "matched_terms": hit, "collection": c})
        rows.sort(key=lambda r: -r["relevance"])
        return rows[:limit]

    def client(self):
        """pystac_client.Client (PC hrefs are signed automatically on access)."""
        from pystac_client import Client
        kw = {}
        if self.is_pc:
            import planetary_computer
            kw["modifier"] = planetary_computer.sign_inplace
        try:
            return Client.open(self.url, timeout=self.timeout, **kw)
        except Exception as e:
            raise StacError(f"cannot open STAC API: {e}", self.url) from e

    def search_items(self, collection: str, bbox: Sequence[float], datetime: Optional[str] = None,
                     max_cloud: Optional[float] = None, limit: int = 50) -> list:
        """Search items (paginated by pystac_client) and return up to `limit` pystac Items."""
        kw: dict[str, Any] = {}
        if max_cloud is not None:
            kw["query"] = {"eo:cloud_cover": {"lte": max_cloud}}
        try:
            search = self.client().search(collections=[collection], bbox=list(bbox), datetime=datetime,
                                          max_items=limit, limit=min(limit, 100), **kw)
            return list(search.items())
        except StacError:
            raise
        except Exception as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            raise StacError(f"item search failed: {e}", f"{self.url}/search", status) from e


def _bbox_overlaps(coll: dict, bbox: Sequence[float]) -> bool:
    boxes = ((coll.get("extent") or {}).get("spatial") or {}).get("bbox") or []
    if not boxes:
        return True
    for b in boxes:
        if len(b) == 4 and not (b[2] < bbox[0] or b[0] > bbox[2] or b[3] < bbox[1] or b[1] > bbox[3]):
            return True
    return False


def _time_overlaps(coll: dict, rng: Sequence[str]) -> bool:
    iv = (((coll.get("extent") or {}).get("temporal") or {}).get("interval") or [[None, None]])[0]
    try:
        c0 = _parse_dt(iv[0]) or datetime.min.replace(tzinfo=timezone.utc)
        c1 = _parse_dt(iv[1]) or datetime.now(timezone.utc)
        r0 = _parse_dt(rng[0]) or c0
        r1 = _parse_dt(rng[1]) or datetime.now(timezone.utc)
        return c0 <= r1 and r0 <= c1
    except Exception:
        return True


# --------------------------------------------------------------------------- items
def _item_dict(item: Any) -> dict:
    return item.to_dict() if hasattr(item, "to_dict") else item


def _aoi_geom(aoi: Any):
    from shapely.geometry import box, shape
    if hasattr(aoi, "geom_type"):
        return aoi
    if isinstance(aoi, dict):
        return shape(aoi.get("geometry", aoi))
    return box(*aoi)


def _to_equal_area(geom):
    from pyproj import Transformer
    from shapely.ops import transform
    t = Transformer.from_crs(4326, 6933, always_xy=True)
    return transform(t.transform, geom)


def _item_geom(item: dict):
    from shapely.geometry import box, shape
    if item.get("geometry"):
        return shape(item["geometry"])
    if item.get("bbox"):
        return box(*item["bbox"][:4])
    return None


def score_item(item: Any, req: Requirements, aoi_geometry: Any, *, weights: Optional[dict[str, float]] = None,
               target_date: Optional[str] = None) -> dict[str, Any]:
    """Score one STAC item (dict or pystac.Item) for an AOI (WGS84 geometry/GeoJSON/bbox).

    Components: coverage (fraction of AOI inside the footprint, equal-area), cloud
    (eo:cloud_cover vs max), temporal (proximity to the target date, default the middle
    of ``req.datetime_range``), quality (nodata/no-data percentage properties) and
    bands (assets exposing the requested common names).  Inapplicable components are None.
    """
    it = _item_dict(item)
    props = it.get("properties") or {}
    w = _norm_weights(weights, ITEM_WEIGHTS)
    reasons: list[str] = []
    missing: list[str] = []
    comp: dict[str, Optional[float]] = {}

    aoi = _aoi_geom(aoi_geometry)
    fp = _item_geom(it)
    cov = 0.0
    if fp is None:
        missing.append("item geometry")
    else:
        a_ea, f_ea = _to_equal_area(aoi), _to_equal_area(fp)
        cov = (a_ea.intersection(f_ea).area / a_ea.area) if a_ea.area > 0 else 0.0
        reasons.append(f"coverage: footprint covers {cov:.1%} of AOI")
    comp["coverage"] = round(cov, 4)

    cc = props.get("eo:cloud_cover")
    if req.max_cloud_cover is None and cc is None:
        comp["cloud"] = None
    elif cc is None:
        comp["cloud"] = 0.5
        missing.append("eo:cloud_cover")
    else:
        comp["cloud"] = round(max(0.0, 1.0 - float(cc) / 100.0), 4)
        if req.max_cloud_cover is not None and cc > req.max_cloud_cover:
            comp["cloud"] = round(comp["cloud"] * 0.5, 4)
            reasons.append(f"cloud: {cc:.1f}% exceeds max {req.max_cloud_cover}%")
        else:
            reasons.append(f"cloud: eo:cloud_cover {cc:.1f}%")

    td = _parse_dt(target_date) if target_date else None
    if td is None and req.datetime_range:
        a, b = _parse_dt(req.datetime_range[0]), _parse_dt(req.datetime_range[1])
        if a and b:
            td = a + (b - a) / 2
    idt = _parse_dt(props.get("datetime") or props.get("start_datetime"))
    if td is None:
        comp["temporal"] = None
    elif idt is None:
        comp["temporal"] = 0.0
        missing.append("item datetime")
    else:
        days = abs((idt - td).total_seconds()) / 86400
        comp["temporal"] = round(1.0 / (1.0 + days / 30.0), 4)
        reasons.append(f"temporal: {days:.1f} days from target")

    nd = [(k, props[k]) for k in props if "nodata" in k.lower() and isinstance(props[k], (int, float))
          and not isinstance(props[k], bool)]
    if nd:
        k, v = nd[0]
        comp["quality"] = round(max(0.0, 1.0 - float(v) / 100.0), 4)
        reasons.append(f"quality: {k}={v}")
    else:
        comp["quality"] = None

    if not req.bands_common_names:
        comp["bands"] = None
    else:
        want = {b.lower() for b in req.bands_common_names}
        have: set[str] = set()
        for a in (it.get("assets") or {}).values():
            have |= _band_common_names(a)
        have |= _band_common_names(props)
        got = want & have
        comp["bands"] = round(len(got) / len(want), 4)
        reasons.append(f"bands: assets provide {sorted(got)}")
        if want - have:
            missing.append(f"bands without asset: {sorted(want - have)}")

    return {"id": it.get("id"), "collection": it.get("collection"), "total": _weighted_total(comp, w),
            "components": comp, "coverage": round(cov, 4), "reasons": reasons, "missing": missing,
            "datetime": props.get("datetime")}


def select_items(items: Iterable[Any], req: Requirements, aoi: Any, k: int = 3, *,
                 weights: Optional[dict[str, float]] = None, target_date: Optional[str] = None,
                 target_coverage: float = MOSAIC_TARGET_COVERAGE) -> dict[str, Any]:
    """Pick the best `k` items and a greedy minimal mosaic set covering the AOI.

    Returns ``{best, best_single_coverage, mosaic, mosaic_coverage, full_coverage,
    note}``.  ``full_coverage`` is True only if the *measured* union of selected
    footprints covers >= `target_coverage` of the AOI; otherwise the achieved
    fraction is reported and the note says so.
    """
    aoi_g = _aoi_geom(aoi)
    a_ea = _to_equal_area(aoi_g)
    scored = []
    for item in items:
        d = _item_dict(item)
        fp = _item_geom(d)
        s = score_item(d, req, aoi_g, weights=weights, target_date=target_date)
        s["_fp"] = _to_equal_area(fp).intersection(a_ea) if fp is not None else None
        scored.append(s)
    ranked = sorted(scored, key=lambda s: (-s["total"], s["id"] or ""))

    covered = None
    mosaic: list[dict] = []
    remaining = [s for s in scored if s["_fp"] is not None and not s["_fp"].is_empty]
    achieved = 0.0
    while remaining and achieved < target_coverage:
        best, best_gain, best_key = None, 0.0, -1.0
        for s in remaining:
            part = s["_fp"] if covered is None else s["_fp"].difference(covered)
            gain = part.area / a_ea.area if a_ea.area else 0.0
            key = gain * (0.7 + 0.3 * s["total"])
            if gain > 1e-4 and key > best_key:
                best, best_gain, best_key = s, gain, key
        if best is None:
            break
        covered = best["_fp"] if covered is None else covered.union(best["_fp"])
        achieved = covered.area / a_ea.area
        mosaic.append({k2: v for k2, v in best.items() if k2 != "_fp"} | {"marginal_gain": round(best_gain, 4),
                                                                          "cumulative_coverage": round(achieved, 4)})
        remaining.remove(best)

    full = achieved >= target_coverage
    clean = [{k2: v for k2, v in s.items() if k2 != "_fp"} for s in ranked[:k]]
    return {
        "best": clean,
        "best_single_coverage": clean[0]["coverage"] if clean else 0.0,
        "mosaic": mosaic,
        "mosaic_coverage": round(achieved, 4),
        "full_coverage": bool(full),
        "note": (f"mosaic of {len(mosaic)} item(s) covers {achieved:.1%} of the AOI"
                 + ("" if full else f" - below the {target_coverage:.0%} target; AOI NOT fully covered")),
        "n_candidates": len(scored),
    }


# --------------------------------------------------------------------------- dataset ranking
def rank_datasets(req: Requirements, endpoints: Sequence[str] = ("planetary_computer", "earth_search"),
                  top: int = 5, *, weights: Optional[dict[str, float]] = None) -> list[dict]:
    """Score every collection of every endpoint against `req`; return the best `top`.

    Each row: ``{endpoint, endpoint_url, collection_id, title, score, components,
    reasons, missing}``.  Pure metadata discovery; an unreachable endpoint emits a
    warning, and if *all* endpoints fail a :class:`StacError` is raised.
    """
    rows: list[dict] = []
    errors: list[str] = []
    qt = tokenize(" ".join(req.keywords) + " " + (req.variable or ""))
    for ep in endpoints:
        cat = StacCatalog(ep)
        try:
            colls = cat.collections()
        except StacError as e:
            errors.append(str(e))
            warnings.warn(f"endpoint {ep} unavailable: {e}")
            continue
        docs = [tokenize(_collection_text(c)) for c in colls]
        idf = bm25_idf(docs)
        avgdl = sum(map(len, docs)) / max(len(docs), 1)
        for c in colls:
            if req.bbox is not None and not _bbox_overlaps(c, req.bbox):
                continue
            sc = score_collection(c, req, weights=weights, idf=idf, avgdl=avgdl)
            if qt and not (sc["components"].get("suitability") or 0) and not req.bands_common_names:
                continue  # no textual relevance and nothing else to match on
            rows.append({"endpoint": ep, "endpoint_url": cat.url, "collection_id": c.get("id"),
                         "title": c.get("title"), "score": sc["total"], "components": sc["components"],
                         "reasons": sc["reasons"], "missing": sc["missing"]})
    if not rows and errors and len(errors) == len(tuple(endpoints)):
        raise StacError("all endpoints failed: " + " | ".join(errors))
    rows.sort(key=lambda r: (-r["score"], r["collection_id"] or ""))
    return rows[:top]
