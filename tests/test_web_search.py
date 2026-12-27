# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from unittest.mock import MagicMock, patch

from core.web_search import (
    _parse_ddg_html,
    build_web_context,
    format_fallback_reply,
    search_web,
    should_search_web,
)


def test_should_search_web_detects_queries_and_skips_greetings():
    # Deprecated keyword gate always returns False; web search is opt-in or tool-driven.
    assert should_search_web("hi") is False
    assert should_search_web("hello") is False
    assert should_search_web("kaise ho") is False
    assert should_search_web("search online for Sentinel-2 resolution") is False
    assert should_search_web("latest news about ISRO") is False
    assert should_search_web("aaj ka weather delhi") is False
    assert should_search_web("search NVIDIA NIM rate limits") is False


def test_parse_ddg_html_extracts_clean_urls_titles_and_snippets():
    sample_html = """
    <div class="result">
      <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fdocs">Example &amp; Docs</a>
      <a class="result__snippet">Detailed <b>guide</b> for users.</a>
    </div>
    """
    results = _parse_ddg_html(sample_html, max_results=5)
    assert len(results) == 1
    assert results[0]["title"] == "Example & Docs"
    assert results[0]["url"] == "https://example.com/docs"
    assert results[0]["snippet"] == "Detailed guide for users."


def test_search_web_uses_tavily_when_key_present():
    mock_resp = MagicMock()
    mock_resp.content = b"{}"
    mock_resp.json.return_value = {
        "answer": "Paris is the capital of France.",
        "results": [
            {"title": "France", "url": "https://example.com/france", "content": "Capital is Paris."}
        ],
    }
    with patch("core.web_search._get_tavily_key", return_value="tvly-test-key"), patch(
        "core.web_search.requests.post", return_value=mock_resp
    ) as mock_post:
        results = search_web("capital of France", max_results=3)

    assert mock_post.called
    assert len(results) == 2
    assert results[0]["snippet"] == "Paris is the capital of France."
    assert results[1]["url"] == "https://example.com/france"


def test_search_web_falls_back_to_duckduckgo_and_handles_errors():
    with patch("core.web_search._get_tavily_key", return_value=""), patch(
        "core.web_search.requests.post", side_effect=RuntimeError("network down")
    ):
        assert search_web("latest weather") == []


def test_build_web_context_and_fallback_reply():
    fake_results = [
        {"title": "ISRO", "url": "https://isro.gov.in", "snippet": "Indian Space Research Organisation"}
    ]
    with patch("core.web_search.search_web", return_value=fake_results):
        ctx, raw = build_web_context("ISRO latest")

    assert raw == fake_results
    assert "Live Web Search Results:" in ctx
    assert "https://isro.gov.in" in ctx
    fallback = format_fallback_reply(raw)
    assert "**ISRO**" in fallback
    assert "https://isro.gov.in" in fallback


def test_chat_ask_mode_injects_web_search_results():
    from backend.server import ChatMessageRequest, _process_chat_message

    fake_results = [
        {"title": "Weather Delhi", "url": "https://weather.example", "snippet": "24C and clear"}
    ]
    with patch("core.web_search.search_web", return_value=fake_results), patch(
        "backend.server.openrouter.is_configured", return_value=True
    ), patch(
        "backend.server.openrouter.chat_completion", return_value="Delhi is 24C (https://weather.example)."
    ) as mock_llm:
        res = _process_chat_message(
            ChatMessageRequest(message="today weather in Delhi", mode="ask", web_search=True)
        )

    assert res["status"] == "success"
    assert "24C" in res["reply"]
    assert res["web_sources"] == fake_results
    sent_messages = mock_llm.call_args.kwargs["messages"]
    assert "Live Web Search Results:" in sent_messages[-1]["content"]
