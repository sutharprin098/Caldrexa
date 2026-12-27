# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Live scientific literature discovery using OpenAlex and Crossref APIs.

Never returns hardcoded or fabricated citations. When external APIs are
unreachable, returns an empty list with structured error diagnostics.
"""
from __future__ import annotations

import logging
import urllib.parse
from typing import Any, Dict, List, Optional

from core.api_client import request_json

logger = logging.getLogger(__name__)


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
        results = self._search_openalex(q, limit=limit, timeout=timeout)
        if not results:
            results = self._search_crossref(q, limit=limit, timeout=timeout)
        return results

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
                        "abstract": "",
                    }
                )
            return [r for r in out if r["title"]]
        except Exception as exc:
            logger.warning("Crossref literature search failed for %r: %s", query, exc)
            return []
