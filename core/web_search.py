# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Lightweight built-in web search for Caldrexa AI Assistant.

Supports:
1. Tavily Search API when ``TAVILY_API_KEY`` is configured (env or secrets vault).
2. DuckDuckGo HTML/Instant-Answer fallback with no API key required.
"""

from __future__ import annotations

import html
import os
import re
import logging
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

import requests

from core.secrets_vault import get_secret

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 10
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

_GREETINGS = {
    "hi", "hii", "hello", "helo", "hey", "namaste", "good morning",
    "good evening", "kaise ho", "kya haal", "test", "ping", "thanks",
    "thank you", "ok", "okay",
}

_SEARCH_TRIGGERS = (
    "search online",
    "web search",
    "online search",
    "search karo",
    "search on web",
    "google",
    "look up",
    "lookup",
    "find online",
    "internet",
    "latest",
    "current",
    "today",
    "news",
    "weather",
    "price of",
    "live ",
    "recent ",
    "2025",
    "2026",
    "taaza",
    "aaj ka",
    "online batao",
    "who is",
    "what is the",
    "when is",
    "where is",
)


def should_search_web(prompt: str) -> bool:
    """Return True when the user prompt likely needs live/online web data."""
    text = (prompt or "").strip().lower()
    if not text or text in _GREETINGS:
        return False
    if text.startswith("search ") or " search " in text:
        return True
    return any(trigger in text for trigger in _SEARCH_TRIGGERS)


def _get_tavily_key() -> str:
    return (
        get_secret("TAVILY_API_KEY")
        or os.environ.get("TAVILY_API_KEY", "")
    ).strip()


def _search_tavily(query: str, max_results: int = 5, timeout: int = _DEFAULT_TIMEOUT) -> List[Dict[str, str]]:
    api_key = _get_tavily_key()
    if not api_key:
        return []
    resp = requests.post(
        "https://api.tavily.com/search",
        json={
            "api_key": api_key,
            "query": query,
            "max_results": max_results,
            "include_answer": True,
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json() if resp.content else {}
    results: List[Dict[str, str]] = []
    answer = str(data.get("answer") or "").strip()
    if answer:
        results.append({
            "title": "Tavily Summary",
            "url": "",
            "snippet": answer,
        })
    for item in data.get("results") or []:
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        snippet = str(item.get("content") or "").strip()
        if title or snippet:
            results.append({"title": title, "url": url, "snippet": snippet})
        if len(results) >= max_results:
            break
    return results


def _clean_ddg_url(raw_url: str) -> str:
    url = html.unescape(raw_url or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    parsed = urlparse(url)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        uddg = parse_qs(parsed.query).get("uddg")
        if uddg:
            return unquote(uddg[0])
    return url


def _strip_tags(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    cleaned = html.unescape(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _parse_ddg_html(page_html: str, max_results: int = 5) -> List[Dict[str, str]]:
    results: List[Dict[str, str]] = []
    link_matches = list(
        re.finditer(
            r'<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            page_html,
            re.IGNORECASE | re.DOTALL,
        )
    )
    snippet_matches = list(
        re.finditer(
            r'<(?:a|div|span)[^>]*class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|span)>',
            page_html,
            re.IGNORECASE | re.DOTALL,
        )
    )
    for idx, match in enumerate(link_matches[:max_results]):
        url = _clean_ddg_url(match.group(1))
        title = _strip_tags(match.group(2))
        snippet = _strip_tags(snippet_matches[idx].group(1)) if idx < len(snippet_matches) else ""
        if title or snippet:
            results.append({"title": title, "url": url, "snippet": snippet})
    return results


def _search_duckduckgo(query: str, max_results: int = 5, timeout: int = _DEFAULT_TIMEOUT) -> List[Dict[str, str]]:
    resp = requests.post(
        "https://html.duckduckgo.com/html/",
        data={"q": query},
        headers={"User-Agent": _USER_AGENT},
        timeout=timeout,
    )
    resp.raise_for_status()
    results = _parse_ddg_html(resp.text, max_results=max_results)
    if results:
        return results

    # Fallback to DuckDuckGo Instant Answer JSON API if HTML returned nothing
    ia_resp = requests.get(
        "https://api.duckduckgo.com/",
        params={"q": query, "format": "json", "no_html": 1, "skip_disambig": 1},
        headers={"User-Agent": _USER_AGENT},
        timeout=timeout,
    )
    ia_resp.raise_for_status()
    data = ia_resp.json() if ia_resp.content else {}
    abstract = str(data.get("AbstractText") or "").strip()
    abstract_url = str(data.get("AbstractURL") or "").strip()
    if abstract:
        results.append({
            "title": str(data.get("Heading") or query).strip(),
            "url": abstract_url,
            "snippet": abstract,
        })
    for topic in data.get("RelatedTopics") or []:
        if isinstance(topic, dict) and topic.get("Text"):
            results.append({
                "title": str(topic.get("Text", ""))[:80],
                "url": str(topic.get("FirstURL") or ""),
                "snippet": str(topic.get("Text") or ""),
            })
        if len(results) >= max_results:
            break
    return results[:max_results]


def search_web(query: str, max_results: int = 5, timeout: int = _DEFAULT_TIMEOUT) -> List[Dict[str, str]]:
    """Search the web using Tavily (if configured) or DuckDuckGo."""
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return []
    try:
        tavily_results = _search_tavily(cleaned_query, max_results=max_results, timeout=timeout)
        if tavily_results:
            return tavily_results
    except Exception as exc:
        logger.warning("Tavily search unavailable: %s", exc)
        pass
    try:
        return _search_duckduckgo(cleaned_query, max_results=max_results, timeout=timeout)
    except Exception as exc:
        logger.warning("DuckDuckGo search unavailable: %s", exc)
        return []


def build_web_context(query: str, max_results: int = 5) -> Tuple[str, List[Dict[str, str]]]:
    """Run web search and return ``(formatted_context_for_llm, raw_results)``."""
    results = search_web(query, max_results=max_results)
    if not results:
        return "", []
    lines = ["Live Web Search Results:"]
    for i, item in enumerate(results, start=1):
        title = item.get("title") or "Result"
        url = item.get("url") or ""
        snippet = item.get("snippet") or ""
        entry = f"[{i}] {title}"
        if url:
            entry += f" ({url})"
        if snippet:
            entry += f": {snippet}"
        lines.append(entry)
    return "\n".join(lines), results


def format_fallback_reply(results: List[Dict[str, str]]) -> str:
    """Format search results cleanly when no LLM is configured."""
    if not results:
        return ""
    lines = ["### Live Web Search Results"]
    for i, item in enumerate(results, start=1):
        title = (item.get("title") or "Result").strip()
        url = (item.get("url") or "").strip()
        raw_snip = (item.get("snippet") or "").strip()
        clean_snip = re.sub(r"#+\s*", "", raw_snip)
        clean_snip = re.sub(r"\s+", " ", clean_snip).strip()
        if len(clean_snip) > 260 and i > 1:
            clean_snip = clean_snip[:257].rstrip() + "..."
        line = f"{i}. **{title}**"
        if clean_snip:
            line += f"\n{clean_snip}"
        if url:
            line += f"\n{url}"
        lines.append(line)
    return "\n\n".join(lines)
