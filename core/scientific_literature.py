# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Live scientific literature discovery across open scholarly metadata APIs.

Never returns hardcoded or fabricated citations. When external APIs are
unreachable, returns an empty list with structured error diagnostics.
"""
from __future__ import annotations

import logging
import os
import hashlib
import html
import json
import re
import sqlite3
import threading
import time
from contextlib import closing
import urllib.request
import xml.etree.ElementTree as ET
import urllib.parse
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional

from core.api_client import request_bytes, request_json

logger = logging.getLogger(__name__)

_RESEARCH_STOPWORDS = {
    "about", "across", "after", "among", "and", "are", "based", "between", "for", "from",
    "into", "methods", "near", "over", "research", "study", "the", "their", "this", "through",
    "using", "with", "within",
}


def _relevance_score(query: str, record: Dict[str, Any]) -> float:
    """Rank papers by observed query-term coverage in title and abstract.

    This deterministic lexical score is not a claim of semantic similarity.
    Provider ranking remains the stable tie-breaker when text is unavailable.
    """
    terms = {
        token for token in re.findall(r"[\w]+", (query or "").casefold(), flags=re.UNICODE)
        if len(token) >= 2 and token not in _RESEARCH_STOPWORDS
    }
    if not terms:
        return 0.0
    title = str(record.get("title") or "").casefold()
    abstract = str(record.get("abstract") or "").casefold()
    title_terms = set(re.findall(r"[\w]+", title, flags=re.UNICODE))
    abstract_terms = set(re.findall(r"[\w]+", abstract, flags=re.UNICODE))
    matched_terms = sum(term in title_terms or term in abstract_terms for term in terms)
    if matched_terms < min(2, len(terms)):
        return 0.0
    coverage = sum(1.0 if term in title_terms else 0.45 if term in abstract_terms else 0.0 for term in terms)
    score = coverage / len(terms)
    normalized_query = " ".join((query or "").casefold().split())
    if len(normalized_query) >= 8 and normalized_query in " ".join(title.split()):
        score += 0.1
    return round(min(1.0, score), 4)


class _VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag.lower() in {"script", "style", "noscript", "svg"}:
            self._hidden += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript", "svg"} and self._hidden:
            self._hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self._hidden and data.strip():
            self.parts.append(data.strip())


def _reconstruct_abstract(inverted_index: Optional[Dict[str, List[int]]]) -> str:
    if not isinstance(inverted_index, dict) or not inverted_index:
        return ""
    max_pos = max((max(pos) for pos in inverted_index.values() if pos), default=-1)
    if max_pos < 0 or max_pos > 2000:
        return ""
    words = [""] * (max_pos + 1)
    for token, positions in inverted_index.items():
        for idx in positions:
            if 0 <= idx <= max_pos:
                words[idx] = token
    return " ".join(w for w in words if w).strip()


class ScientificLiteratureEngine:
    """Dynamic scholarly literature search backed by OpenAlex and Crossref."""

    OPENALEX_URL = "https://api.openalex.org/works"
    CROSSREF_URL = "https://api.crossref.org/works"
    EUROPE_PMC_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
    ARXIV_URL = "https://export.arxiv.org/api/query"
    UNPAYWALL_URL = "https://api.unpaywall.org/v2"

    def __init__(self, project_id: Optional[str] = None, cache_db: Optional[str] = None, cache_ttl_seconds: Optional[int] = None):
        from core.memory_store import DEFAULT_MEMORY_DB
        self.project_id = str(project_id or "").strip()[:128]
        self.cache_db = os.path.abspath(cache_db or DEFAULT_MEMORY_DB)
        configured_ttl = cache_ttl_seconds if cache_ttl_seconds is not None else os.environ.get("CALDREXA_LITERATURE_CACHE_TTL_SECONDS", "86400")
        try:
            ttl = int(configured_ttl)
        except (TypeError, ValueError):
            ttl = 86400
        self.cache_ttl_seconds = max(60, min(ttl, 30 * 86400))
        self.last_cache_hit = False
        self._cache_lock = threading.Lock()
        os.makedirs(os.path.dirname(self.cache_db), exist_ok=True)
        with self._cache_lock, closing(sqlite3.connect(self.cache_db, timeout=30)) as conn, conn:
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS scientific_literature_cache (
                    project_id TEXT NOT NULL,
                    cache_key TEXT NOT NULL,
                    results_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (project_id, cache_key)
                )"""
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_scientific_literature_expiry ON scientific_literature_cache(expires_at)")

    def _cache_key(self, query: str, limit: int) -> str:
        normalized = " ".join(query.casefold().split())
        unpaywall_mode = bool(os.environ.get("UNPAYWALL_EMAIL", "").strip())
        material = f"literature-v1\0{self.project_id}\0{limit}\0{int(unpaywall_mode)}\0{normalized}"
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def _load_cached(self, query: str, limit: int) -> Optional[List[Dict[str, Any]]]:
        key = self._cache_key(query, limit)
        now = time.time()
        with self._cache_lock, closing(sqlite3.connect(self.cache_db, timeout=30)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=30000")
            row = conn.execute(
                "SELECT results_json, expires_at FROM scientific_literature_cache WHERE project_id = ? AND cache_key = ?",
                (self.project_id, key),
            ).fetchone()
            if not row:
                return None
            if float(row["expires_at"]) <= now:
                conn.execute(
                    "DELETE FROM scientific_literature_cache WHERE project_id = ? AND cache_key = ?",
                    (self.project_id, key),
                )
                return None
            try:
                cached = json.loads(row["results_json"])
            except (TypeError, json.JSONDecodeError):
                conn.execute(
                    "DELETE FROM scientific_literature_cache WHERE project_id = ? AND cache_key = ?",
                    (self.project_id, key),
                )
                return None
            return cached if isinstance(cached, list) and all(isinstance(item, dict) for item in cached) else None

    def _store_cached(self, query: str, limit: int, results: List[Dict[str, Any]]) -> None:
        if not results:
            return
        key = self._cache_key(query, limit)
        now = time.time()
        try:
            payload = json.dumps(results, ensure_ascii=False, separators=(",", ":"))
            with self._cache_lock, closing(sqlite3.connect(self.cache_db, timeout=30)) as conn, conn:
                conn.execute("PRAGMA busy_timeout=30000")
                conn.execute(
                    """INSERT INTO scientific_literature_cache(project_id, cache_key, results_json, created_at, expires_at)
                       VALUES(?, ?, ?, ?, ?)
                       ON CONFLICT(project_id, cache_key) DO UPDATE SET
                         results_json=excluded.results_json,
                         created_at=excluded.created_at,
                         expires_at=excluded.expires_at""",
                    (self.project_id, key, payload, now, now + self.cache_ttl_seconds),
                )
        except (sqlite3.Error, TypeError, ValueError) as exc:
            logger.warning("Scientific literature cache write failed: %s", exc)

    def search_literature(
        self,
        query: str,
        limit: int = 5,
        timeout: float = 10.0,
    ) -> List[Dict[str, Any]]:
        """Search peer-reviewed literature live from OpenAlex with Crossref fallback."""
        q = (query or "").strip()
        if not q:
            return []
        limit = max(1, min(int(limit), 25))
        try:
            cached = self._load_cached(q, limit)
            if cached is not None:
                self.last_cache_hit = True
                return cached
        except sqlite3.Error as exc:
            logger.warning("Scientific literature cache read failed: %s", exc)
        self.last_cache_hit = False
        by_provider: List[List[Dict[str, Any]]] = []
        for search in (self._search_openalex, self._search_crossref, self._search_europe_pmc, self._search_arxiv):
            by_provider.append(search(q, limit=limit, timeout=timeout))
        results = [row for batch in by_provider for row in batch]
        unique: Dict[str, Dict[str, Any]] = {}
        for row in results:
            doi = str(row.get("doi") or "").lower().strip()
            key = f"doi:{doi}" if doi else f"title:{' '.join(str(row.get('title') or '').lower().split())}"
            if key == "title:":
                continue
            if key not in unique:
                row.setdefault("source_providers", [str(row.get("provider") or "unknown")])
                unique[key] = row
            else:
                existing = unique[key]
                source = str(row.get("provider") or "unknown")
                sources = existing.setdefault("source_providers", [str(existing.get("provider") or "unknown")])
                if source not in sources:
                    sources.append(source)
                for field in ("abstract", "full_text_url", "oa_url", "oa_license", "is_open_access", "oa_status"):
                    if not existing.get(field) and row.get(field):
                        existing[field] = row[field]
                        if field == "abstract":
                            existing["abstract_provider"] = source
        # Round-robin providers so the first source cannot consume the entire
        # result budget; retain deterministic provider priority for ties.
        rows: List[Dict[str, Any]] = []
        for index in range(max((len(batch) for batch in by_provider), default=0)):
            for batch in by_provider:
                if index < len(batch):
                    candidate = batch[index]
                    doi = str(candidate.get("doi") or "").lower().strip()
                    key = f"doi:{doi}" if doi else f"title:{' '.join(str(candidate.get('title') or '').lower().split())}"
                    if key in unique and unique[key] is candidate:
                        rows.append(candidate)
        email = os.environ.get("UNPAYWALL_EMAIL", "").strip()
        if email:
            for row in rows:
                if row.get("doi"):
                    row.update(self._unpaywall(str(row["doi"]), email, timeout))
        for row in rows:
            row["is_open_access"] = bool(row.get("is_open_access"))
            row["abstract_only"] = not bool(row["is_open_access"] and (row.get("full_text_url") or row.get("oa_url")))
            row["relevance_score"] = _relevance_score(q, row)
        rows = [row for row in rows if row["relevance_score"] > 0.0]
        rows.sort(key=lambda row: float(row.get("relevance_score") or 0.0), reverse=True)
        rows = rows[:limit]
        self._store_cached(q, limit, rows)
        return rows

    def _search_europe_pmc(self, query: str, limit: int, timeout: float) -> List[Dict[str, Any]]:
        params = urllib.parse.urlencode({"query": query, "format": "json", "resultType": "core", "pageSize": limit})
        try:
            resp = request_json(f"{self.EUROPE_PMC_URL}?{params}", timeout=timeout, retries=1, max_response_bytes=512_000)
            payload = resp.get("data") or {}
            records = ((payload.get("resultList") or {}).get("result") or [])
            normalized = []
            for x in records:
                if not x.get("title"):
                    continue
                oa_links = ((x.get("fullTextUrlList") or {}).get("fullTextUrl") or [])
                oa_links = [link for link in oa_links if link.get("availabilityCode") == "OA" and link.get("url")]
                pmcid = str(x.get("pmcid") or "").strip()
                full_text_url = (f"https://www.ebi.ac.uk/europepmc/webservices/rest/PMC/{pmcid}/fullTextXML"
                                 if pmcid and x.get("isOpenAccess") == "Y" else None)
                normalized.append({"provider": "europe_pmc", "title": html.unescape(x.get("title") or ""), "authors": x.get("authorString") or "",
                                   "journal": x.get("journalTitle") or "", "year": x.get("pubYear"), "doi": x.get("doi") or "",
                                   "url": f"https://europepmc.org/article/{x.get('source','')}/{x.get('id','')}",
                                   "abstract": x.get("abstractText") or "", "is_open_access": bool(oa_links) or x.get("isOpenAccess") == "Y",
                                   "abstract_only": not bool(full_text_url), "full_text_url": full_text_url,
                                   "oa_url": oa_links[0].get("url") if oa_links else None,
                                   "oa_license": x.get("license"),
                                   "pmcid": pmcid,
                                   "is_preprint": str(x.get("pubType") or "").lower().find("preprint") >= 0})
            return normalized
        except Exception as exc:
            logger.warning("Europe PMC search failed for %r: %s", query, exc)
            return []

    def _search_arxiv(self, query: str, limit: int, timeout: float) -> List[Dict[str, Any]]:
        params = urllib.parse.urlencode({"search_query": f"all:{query}", "start": 0, "max_results": limit})
        try:
            request = urllib.request.Request(f"{self.ARXIV_URL}?{params}", headers={"User-Agent": "CaldrexaResearchAgent/1.0 (research metadata client)"})
            xml = ""
            for attempt in range(3):
                try:
                    with urllib.request.urlopen(request, timeout=timeout) as response:
                        xml = response.read(512_001).decode("utf-8")
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code != 429 or attempt == 2:
                        raise
                    time.sleep(min(2 ** attempt, 4))
            if len(xml.encode("utf-8")) > 512_000:
                raise ValueError("arXiv response exceeded size limit")
            ns = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
            root = ET.fromstring(xml)
            return [{"provider": "arxiv", "title": " ".join((e.findtext("a:title", default="", namespaces=ns)).split()),
                     "authors": ", ".join(a.findtext("a:name", default="", namespaces=ns) for a in e.findall("a:author", ns)[:8]),
                     "journal": "arXiv preprint", "year": (e.findtext("a:published", default="", namespaces=ns)[:4] or None),
                     "doi": e.findtext("arxiv:doi", default="", namespaces=ns),
                     "oa_license": e.findtext("arxiv:license", default="", namespaces=ns) or None,
                     "url": e.findtext("a:id", default="", namespaces=ns).replace("http://arxiv.org/", "https://arxiv.org/"),
                     "abstract": " ".join((e.findtext("a:summary", default="", namespaces=ns)).split()), "is_open_access": True,
                     "abstract_only": False,
                     "full_text_url": e.findtext("a:id", default="", namespaces=ns).replace("http://arxiv.org/", "https://arxiv.org/").replace("/abs/", "/pdf/"),
                     "is_preprint": True} for e in root.findall("a:entry", ns)]
        except Exception as exc:
            logger.warning("arXiv search failed for %r: %s", query, exc)
            return []

    def _unpaywall(self, doi: str, email: str, timeout: float) -> Dict[str, Any]:
        try:
            url = f"{self.UNPAYWALL_URL}/{urllib.parse.quote(doi, safe='/')}?{urllib.parse.urlencode({'email': email})}"
            response = request_json(url, timeout=timeout, retries=1, max_response_bytes=128_000)
            data = response.get("data") or {}
            best = data.get("best_oa_location") or {}
            is_oa = bool(data.get("is_oa"))
            return {"is_open_access": is_oa, "abstract_only": not is_oa, "oa_status": data.get("oa_status"),
                    "oa_url": best.get("url_for_pdf") or best.get("url"), "oa_license": best.get("license"),
                    "full_text_url": best.get("url_for_pdf") or best.get("url"),
                    "oa_host_type": best.get("host_type"), "unpaywall_checked": True}
        except Exception as exc:
            logger.debug("Unpaywall lookup failed for DOI %s: %s", doi, exc)
            return {"unpaywall_checked": False}

    def retrieve_open_access_text(self, record: Dict[str, Any], timeout: float = 15.0) -> Dict[str, Any]:
        """Fetch text only from a record explicitly marked OA with a source URL."""
        if not isinstance(record, dict) or record.get("abstract_only") is not False or not record.get("is_open_access"):
            return {"status": "abstract_only", "text": None, "reason": "No verified open full-text location was supplied."}
        if record.get("provider") == "arxiv":
            pdf_url = str(record.get("full_text_url") or "").strip()
            parsed_pdf = urllib.parse.urlparse(pdf_url)
            if parsed_pdf.scheme != "https" or parsed_pdf.hostname not in {"arxiv.org", "export.arxiv.org"}:
                return {"status": "unavailable", "text": None, "reason": "The arXiv record did not supply a trusted HTTPS PDF URL."}
            try:
                downloaded = request_bytes(
                    pdf_url,
                    headers={"Accept": "application/pdf"},
                    timeout=timeout,
                    max_response_bytes=8 * 1024 * 1024,
                    retries=1,
                )
                pdf_data = downloaded.get("data") or b""
                if not isinstance(pdf_data, bytes) or not pdf_data.startswith(b"%PDF"):
                    return {"status": "unavailable", "text": None, "reason": "The arXiv endpoint did not return a PDF document."}
                import io
                from pypdf import PdfReader
                reader = PdfReader(io.BytesIO(pdf_data), strict=False)
                parts = []
                for page in reader.pages[:100]:
                    try:
                        part = (page.extract_text() or "").strip()
                    except Exception:
                        part = ""
                    if part:
                        parts.append(part)
                    if sum(map(len, parts)) >= 1_000_000:
                        break
                text = "\n".join(parts)
                if text:
                    return {"status": "retrieved", "text": text[:1_000_000],
                            "source_url": downloaded.get("url") or pdf_url,
                            "license": record.get("oa_license"), "provider": "arxiv",
                            "doi": record.get("doi"), "truncated": len(text) > 1_000_000}
                return {"status": "unavailable", "text": None, "reason": "The arXiv PDF contained no extractable text in the first 100 pages."}
            except Exception as exc:
                logger.warning("Open-access arXiv PDF retrieval failed: %s", exc)
                return {"status": "unavailable", "text": None, "reason": str(exc)[:240]}
        pmcid = str(record.get("pmcid") or "").strip()
        if record.get("provider") == "europe_pmc" and pmcid.startswith("PMC"):
            try:
                url = f"https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/{urllib.parse.quote(pmcid, safe='')}/unicode"
                response = request_json(url, timeout=timeout, retries=1, max_response_bytes=2_000_000)
                data = response.get("data") or []
                documents = [
                    nested for collection in data if isinstance(collection, dict)
                    for nested in collection.get("documents", []) if isinstance(nested, dict)
                ] if isinstance(data, list) else []
                if not documents and isinstance(data, list):
                    documents = [collection for collection in data if isinstance(collection, dict)]
                passages = [
                    str(passage.get("text") or "").strip()
                    for document in documents
                    for passage in document.get("passages", []) if isinstance(passage, dict)
                ]
                text = " ".join(part for part in passages if part)
                if text:
                    return {"status": "retrieved", "text": text[:1_000_000],
                            "source_url": url, "license": record.get("oa_license"),
                            "provider": record.get("provider"), "doi": record.get("doi"),
                            "truncated": len(text) > 1_000_000}
            except Exception as exc:
                logger.debug("PMC OA BioC retrieval failed for %s: %s", pmcid, exc)
        urls = [str(record.get(key) or "").strip() for key in ("full_text_url", "oa_url")]
        urls = list(dict.fromkeys(url for url in urls if url))
        if not urls:
            return {"status": "unavailable", "text": None, "reason": "The open record has no full-text URL."}
        last_error = "No readable open full text was returned."
        try:
            for url in urls:
                try:
                    response = request_json(url, timeout=timeout, retries=1, max_response_bytes=2_000_000)
                    payload = response.get("data") or {}
                    raw_text = payload.get("text") if isinstance(payload, dict) else None
                    if not isinstance(raw_text, str) or not raw_text.strip():
                        last_error = "The source did not return readable text."
                        continue
                    if "fullTextXML" in url or raw_text.lstrip().startswith("<article"):
                        root = ET.fromstring(raw_text)
                        text = " ".join(part.strip() for part in root.itertext() if part.strip())
                    elif "text/html" in str(response.get("content_type") or "") or "europepmc.org/articles/" in url:
                        parser = _VisibleTextParser()
                        parser.feed(raw_text)
                        text = " ".join(parser.parts)
                    else:
                        last_error = "The open location was not a recognized XML or HTML full-text source."
                        continue
                    if text.strip():
                        return {"status": "retrieved", "text": text[:1_000_000], "source_url": url,
                                "license": record.get("oa_license"), "provider": record.get("provider"),
                                "doi": record.get("doi"), "truncated": len(text) > 1_000_000}
                except Exception as exc:
                    last_error = str(exc)[:240]
            return {"status": "unavailable", "text": None, "reason": last_error}
        except Exception as exc:
            logger.warning("Open-access text retrieval failed for DOI %s: %s", record.get("doi"), exc)
            return {"status": "unavailable", "text": None, "reason": str(exc)[:240]}

    def _search_openalex(self, query: str, limit: int, timeout: float) -> List[Dict[str, Any]]:
        params = urllib.parse.urlencode({"search": query, "per-page": limit})
        url = f"{self.OPENALEX_URL}?{params}"
        try:
            resp = request_json(
                url,
                headers={"User-Agent": "CaldrexaResearchAgent/1.0 (mailto:official.princesuthar@gmail.com)"},
                timeout=timeout,
                retries=1,
                max_response_bytes=512_000,
            )
            payload = resp.get("data") or {}
            works = payload.get("results") or []
            out: List[Dict[str, Any]] = []
            for w in works:
                authorships = w.get("authorships") or []
                authors = [
                    (a.get("author") or {}).get("display_name", "")
                    for a in authorships
                    if (a.get("author") or {}).get("display_name")
                ]
                primary_loc = w.get("primary_location") or {}
                source = primary_loc.get("source") or {}
                open_access = w.get("open_access") or {}
                best_oa = w.get("best_oa_location") or {}
                is_oa = bool(open_access.get("is_oa") or best_oa)
                full_text_url = (best_oa.get("pdf_url") or best_oa.get("landing_page_url")) if is_oa else None
                out.append(
                    {
                        "provider": "openalex",
                        "title": w.get("display_name") or w.get("title") or "",
                        "authors": ", ".join(authors[:8]),
                        "journal": source.get("display_name") or "",
                        "year": w.get("publication_year"),
                        "doi": (w.get("doi") or "").replace("https://doi.org/", ""),
                        "url": w.get("doi") or w.get("id") or "",
                        "cited_by_count": w.get("cited_by_count"),
                        "abstract": _reconstruct_abstract(w.get("abstract_inverted_index")),
                        "is_open_access": is_oa,
                        "abstract_only": not bool(full_text_url),
                        "full_text_url": full_text_url,
                        "oa_url": best_oa.get("landing_page_url") if is_oa else None,
                        "oa_license": best_oa.get("license") if is_oa else None,
                        "oa_host_type": best_oa.get("host_type") if is_oa else None,
                    }
                )
            return [r for r in out if r["title"]]
        except Exception as exc:
            logger.warning("OpenAlex literature search failed for %r: %s", query, exc)
            return []

    def _search_crossref(self, query: str, limit: int, timeout: float) -> List[Dict[str, Any]]:
        params = urllib.parse.urlencode({"query": query, "rows": limit})
        url = f"{self.CROSSREF_URL}?{params}"
        try:
            resp = request_json(
                url,
                headers={"User-Agent": "CaldrexaResearchAgent/1.0 (mailto:official.princesuthar@gmail.com)"},
                timeout=timeout,
                retries=1,
                max_response_bytes=512_000,
            )
            items = ((resp.get("data") or {}).get("message") or {}).get("items") or []
            out: List[Dict[str, Any]] = []
            for item in items:
                titles = item.get("title") or []
                authors_raw = item.get("author") or []
                authors = [
                    " ".join(part for part in (a.get("given"), a.get("family")) if part)
                    for a in authors_raw
                ]
                issued = (item.get("issued") or {}).get("date-parts") or [[]]
                year = issued[0][0] if issued and issued[0] else None
                journals = item.get("container-title") or []
                doi = item.get("DOI") or ""
                abstract_parser = _VisibleTextParser()
                abstract_parser.feed(str(item.get("abstract") or ""))
                abstract = " ".join(abstract_parser.parts).strip()
                out.append(
                    {
                        "provider": "crossref",
                        "title": titles[0] if titles else "",
                        "authors": ", ".join(authors[:8]),
                        "journal": journals[0] if journals else "",
                        "year": year,
                        "doi": doi,
                        "url": f"https://doi.org/{doi}" if doi else (item.get("URL") or ""),
                        "cited_by_count": item.get("is-referenced-by-count"),
                        "abstract": abstract,
                    }
                )
            return [r for r in out if r["title"]]
        except Exception as exc:
            logger.warning("Crossref literature search failed for %r: %s", query, exc)
            return []
