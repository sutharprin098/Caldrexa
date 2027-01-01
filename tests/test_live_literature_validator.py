# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Tests for live literature validation fallback behavior."""

from unittest.mock import Mock

from scripts.validate_live_literature import audit_succeeded, retrieve_first_open_access_candidate


def test_open_access_validation_tries_next_candidate_after_failure():
    first = {"doi": "10.1/blocked"}
    second = {"doi": "10.1/available"}
    engine = Mock()
    engine.retrieve_open_access_text.side_effect = [
        {"status": "unavailable", "reason": "HTTP 403"},
        {"status": "retrieved", "text": "licensed full text", "license": "cc by"},
    ]

    result, selected, attempts = retrieve_first_open_access_candidate(engine, [first, second], 2)

    assert result["status"] == "retrieved"
    assert selected is second
    assert [attempt["doi"] for attempt in attempts] == ["10.1/blocked", "10.1/available"]
    assert engine.retrieve_open_access_text.call_count == 2


def test_open_access_validation_preserves_first_failure_when_all_candidates_fail():
    candidates = [{"doi": "10.1/a"}, {"doi": "10.1/b"}]
    engine = Mock()
    engine.retrieve_open_access_text.side_effect = [
        {"status": "unavailable", "reason": "HTTP 403"},
        {"status": "unavailable", "reason": "not found"},
    ]

    result, selected, attempts = retrieve_first_open_access_candidate(engine, candidates, 2)

    assert result["reason"] == "HTTP 403"
    assert selected is candidates[0]
    assert len(attempts) == 2


def test_literature_audit_fails_if_any_query_has_no_retrieved_open_access_text():
    query_results = [{
        "result_count": 8,
        "valid_metadata": True,
        "cache_hit_on_repeat": True,
        "open_access_retrieval": {"status": "unavailable"},
        "citation_verification": {"doi_match": True, "title_match": True, "author_match": True},
    }]

    assert not audit_succeeded(query_results, {"openalex", "crossref", "europe_pmc", "arxiv"}, {"status": "retrieved"})


def test_literature_audit_passes_when_every_required_gate_is_met():
    query_results = [{
        "result_count": 8,
        "valid_metadata": True,
        "cache_hit_on_repeat": True,
        "open_access_retrieval": {"status": "retrieved"},
        "citation_verification": {"doi_match": True, "title_match": True, "author_match": True},
    }]

    assert audit_succeeded(query_results, {"openalex", "crossref", "europe_pmc", "arxiv"}, {"status": "retrieved"})
