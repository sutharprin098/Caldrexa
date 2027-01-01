# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Validate live scholarly discovery, ranking, metadata, and cache behavior."""
from __future__ import annotations

import argparse
import difflib
import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.scientific_literature import ScientificLiteratureEngine
from core.api_client import request_json

QUERIES = [
    "soil moisture drought remote sensing crop yield",
    "urban heat island satellite public health",
    "malaria spatial epidemiology climate",
]
REQUIRED_PROVIDERS = {"openalex", "crossref", "europe_pmc", "arxiv"}


def retrieve_first_open_access_candidate(engine, candidates: list[dict], timeout: float):
    """Try verified OA candidates in order and retain diagnostics when all fail."""
    attempts = []
    first_result = None
    first_candidate = None
    for candidate in candidates:
        result = engine.retrieve_open_access_text(candidate, timeout=timeout)
        attempts.append({
            "doi": candidate.get("doi"),
            "status": result.get("status"),
            "reason": result.get("reason"),
        })
        if first_result is None:
            first_result = result
            first_candidate = candidate
        if result.get("status") == "retrieved":
            return result, candidate, attempts
    return first_result, first_candidate, attempts


def audit_succeeded(query_results: list[dict], all_providers: set[str], arxiv_text: dict) -> bool:
    """Require the live discovery, citation, caching, and OA retrieval gates."""
    return (
        all(item["result_count"] > 0 and item["valid_metadata"] and item["cache_hit_on_repeat"] for item in query_results)
        and REQUIRED_PROVIDERS.issubset(all_providers)
        and arxiv_text.get("status") == "retrieved"
        and all(
            (item.get("open_access_retrieval") or {}).get("status") == "retrieved"
            and bool(item.get("citation_verification", {}).get("doi_match"))
            and bool(item.get("citation_verification", {}).get("title_match"))
            and item.get("citation_verification", {}).get("author_match") is not False
            for item in query_results
        )
    )


def run(output: Path, timeout: float = 8.0) -> int:
    query_results = []
    all_providers: set[str] = set()
    with tempfile.TemporaryDirectory(prefix="caldrexa_live_literature_") as temp_dir:
        engine = ScientificLiteratureEngine(
            project_id="live-validation",
            cache_db=str(Path(temp_dir) / "literature.sqlite3"),
        )
        provider_methods = {
            name: getattr(engine, f"_search_{name}")
            for name in ("openalex", "crossref", "europe_pmc", "arxiv")
        }
        for query in QUERIES:
            provider_batches: dict[str, list[dict]] = {}
            for provider_name in ("openalex", "crossref", "europe_pmc", "arxiv"):
                method_name = f"_search_{provider_name}"
                provider_search = provider_methods[provider_name]

                def capture_provider(query_text: str, limit: int, timeout: float, *, _name=provider_name, _search=provider_search):
                    rows = _search(query_text, limit=limit, timeout=timeout)
                    provider_batches[_name] = rows
                    return rows

                setattr(engine, method_name, capture_provider)
            started = time.monotonic()
            records = engine.search_literature(query, limit=8, timeout=timeout)
            elapsed = time.monotonic() - started
            providers = sorted({str(row.get("provider") or "unknown") for row in records})
            provider_counts = {name: len(rows) for name, rows in provider_batches.items()}
            all_providers.update(name for name, count in provider_counts.items() if count > 0)
            valid = all(
                bool(str(row.get("title") or "").strip())
                and bool(str(row.get("doi") or row.get("url") or "").strip())
                and isinstance(row.get("relevance_score"), (int, float))
                for row in records
            )
            cached_started = time.monotonic()
            cached_records = engine.search_literature(query, limit=8, timeout=timeout)
            cache_latency = time.monotonic() - cached_started
            oa_candidates = [
                row for row in provider_batches.get("europe_pmc", [])
                if row.get("provider") == "europe_pmc"
                and row.get("is_open_access")
                and row.get("full_text_url")
            ]
            oa_retrieval = None
            if oa_candidates:
                retrieval_started = time.monotonic()
                retrieval, oa_candidate, attempts = retrieve_first_open_access_candidate(
                    engine, oa_candidates, timeout
                )
                oa_retrieval = {
                    "status": retrieval.get("status"),
                    "provider": oa_candidate.get("provider"),
                    "doi": oa_candidate.get("doi"),
                    "license": retrieval.get("license") or oa_candidate.get("oa_license"),
                    "text_characters": len(retrieval.get("text") or ""),
                    "reason": retrieval.get("reason"),
                    "candidate_attempts": attempts,
                    "latency_s": round(time.monotonic() - retrieval_started, 3),
                }
            citation_verification = None
            if records and records[0].get("doi"):
                doi = str(records[0]["doi"]).strip()
                verification_started = time.monotonic()
                try:
                    citation = request_json(
                        f"https://api.crossref.org/works/{urllib.parse.quote(doi, safe='/')}",
                        timeout=timeout,
                        retries=1,
                        max_response_bytes=256_000,
                    )
                    registered = (citation.get("data") or {}).get("message") or {}
                    registered_title = str((registered.get("title") or [""])[0])
                    normalized = lambda value: " ".join("".join(ch.casefold() if ch.isalnum() else " " for ch in value).split())
                    title_similarity = difflib.SequenceMatcher(
                        None, normalized(str(records[0].get("title") or "")), normalized(registered_title)
                    ).ratio()
                    source_authors = str(records[0].get("authors") or "").split(",", 1)[0].strip()
                    registered_authors = registered.get("author") or []
                    registered_first_author = " ".join(str((registered_authors[0].get(key) or "")).strip() for key in ("given", "family")).strip() if registered_authors else ""
                    source_author_norm = normalized(source_authors)
                    registered_author_norm = normalized(registered_first_author)
                    author_match = (
                        None if not source_author_norm or not registered_author_norm
                        else source_author_norm == registered_author_norm
                        or source_author_norm in registered_author_norm
                        or registered_author_norm in source_author_norm
                        or source_author_norm.split()[-1:] == registered_author_norm.split()[-1:]
                    )
                    doi_match = str(registered.get("DOI") or "").casefold() == doi.casefold()
                    citation_verification = {
                        "doi": doi,
                        "registered": bool(registered),
                        "doi_match": doi_match,
                        "title_similarity": round(title_similarity, 4),
                        "title_match": title_similarity >= 0.8,
                        "source_first_author": source_authors,
                        "registered_first_author": registered_first_author,
                        "author_match": author_match,
                        "latency_s": round(time.monotonic() - verification_started, 3),
                    }
                except Exception as exc:
                    citation_verification = {
                        "doi": doi,
                        "registered": False,
                        "error": str(exc)[:200],
                        "latency_s": round(time.monotonic() - verification_started, 3),
                    }
            query_results.append({
                "query": query,
                "latency_s": round(elapsed, 3),
                "result_count": len(records),
                "providers": providers,
                "provider_counts": provider_counts,
                "valid_metadata": valid,
                "cache_hit_on_repeat": engine.last_cache_hit,
                "cached_result_count": len(cached_records),
                "cached_latency_s": round(cache_latency, 4),
                "open_access_retrieval": oa_retrieval,
                "citation_verification": citation_verification,
                "records": [
                    {key: row.get(key) for key in (
                        "provider", "title", "authors", "journal", "year", "doi", "url", "full_text_url", "oa_url",
                        "is_open_access", "abstract_only", "is_preprint", "oa_license", "relevance_score",
                    )}
                    for row in records
                ],
            })
        arxiv_text = None
        arxiv_started = time.monotonic()
        for paper in engine._search_arxiv("geostatistical interpolation", limit=3, timeout=timeout):
            retrieval = engine.retrieve_open_access_text(paper, timeout=timeout)
            if retrieval.get("status") == "retrieved":
                arxiv_text = {
                    "status": "retrieved",
                    "title": paper.get("title"),
                    "doi": paper.get("doi"),
                    "text_characters": len(retrieval.get("text") or ""),
                    "latency_s": round(time.monotonic() - arxiv_started, 3),
                }
                break
        if arxiv_text is None:
            arxiv_text = {"status": "unavailable", "latency_s": round(time.monotonic() - arxiv_started, 3)}
    ok = audit_succeeded(query_results, all_providers, arxiv_text)
    payload = {
        "started_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "surface": "live OpenAlex, Crossref, Europe PMC, and arXiv APIs",
        "ranking": "deterministic title/abstract query-term coverage; not semantic similarity",
        "required_providers": sorted(REQUIRED_PROVIDERS),
        "observed_providers": sorted(all_providers),
        "europe_pmc_open_access_retrieved": any((item.get("open_access_retrieval") or {}).get("status") == "retrieved" for item in query_results),
        "open_access_full_text_retrieved": (
            any((item.get("open_access_retrieval") or {}).get("status") == "retrieved" for item in query_results)
            or arxiv_text.get("status") == "retrieved"
        ),
        "arxiv_open_access_retrieval": arxiv_text,
        "ok": ok,
        "queries": query_results,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(output)
    print(json.dumps({
        "ok": ok,
        "observed_providers": sorted(all_providers),
        "arxiv_open_access_retrieval": arxiv_text,
        "queries": [{key: item.get(key) for key in (
            "query", "latency_s", "result_count", "providers", "provider_counts", "cache_hit_on_repeat",
            "open_access_retrieval", "citation_verification",
        )} for item in query_results],
    }, ensure_ascii=False))
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=8.0)
    parser.add_argument(
        "--output", type=Path,
        default=ROOT / "docs/validation_artifacts/scientific_literature_live.json",
    )
    args = parser.parse_args()
    if not 1 <= args.timeout <= 30:
        parser.error("--timeout must be between 1 and 30 seconds")
    return run(args.output.resolve(), args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
