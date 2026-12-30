# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""API registry records exposed to models never contain stored credentials."""

import json
import urllib.parse

from core.api_registry import DynamicApiRegistry


def test_registry_search_redacts_legacy_api_keys_and_url_query_values(tmp_path):
    registry = DynamicApiRegistry()
    registry.file_path = str(tmp_path / "apis.json")
    registry._save_apis([{
        "api_id": "legacy-weather",
        "title": "Verified Weather API",
        "url": "https://api.example.test/weather?api_key=QUERY_SECRET&city=Delhi",
        "api_key": "ROW_SECRET",
        "description": "Access uses ROW_SECRET at this service",
        "status": "Probe failed: upstream echoed QUERY_SECRET",
        "verified_at": "2026-01-01T00:00:00Z",
    }])

    rows = registry.find_matching_apis("weather api for Delhi")

    assert len(rows) == 1
    rendered = json.dumps(rows)
    assert "ROW_SECRET" not in rendered
    assert "QUERY_SECRET" not in rendered
    assert rows[0]["api_key"] is None
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(rows[0]["url"]).query)["api_key"] == ["[redacted]"]


def test_register_api_vaults_query_credentials_before_saving(tmp_path, monkeypatch):
    registry = DynamicApiRegistry()
    registry.file_path = str(tmp_path / "apis.json")
    saved_secrets = {}
    monkeypatch.setattr("core.secrets_vault.set_secret", lambda name, value: saved_secrets.update({name: value}))
    monkeypatch.setattr(registry, "probe_endpoint", lambda *args, **kwargs: {
        "status": "HTTP 200 Active", "format": "REST JSON", "schema_keys": ["items"],
    })

    result = registry.register_api(
        title="Air Quality",
        url="https://api.example.test/air?token=QUERY_SECRET&city=Delhi",
    )

    saved_file = (tmp_path / "apis.json").read_text(encoding="utf-8")
    assert "QUERY_SECRET" not in saved_file
    assert "QUERY_SECRET" not in json.dumps(result)
    assert "{{API_URL_" in saved_file
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(result["url"]).query)["token"] == ["[redacted]"]
    assert list(saved_secrets.values()) == ["QUERY_SECRET"]


def test_register_api_rejects_userinfo_credentials(tmp_path):
    registry = DynamicApiRegistry()
    registry.file_path = str(tmp_path / "apis.json")

    try:
        registry.register_api("Private API", "https://user:USERINFO_SECRET@api.example.test/data")
    except ValueError as exc:
        assert "user-info" in str(exc)
    else:
        raise AssertionError("Credentials in URL user-info must be rejected.")
    saved_file = tmp_path / "apis.json"
    assert not saved_file.exists() or "USERINFO_SECRET" not in saved_file.read_text(encoding="utf-8")


def test_probe_error_metadata_redacts_url_and_header_credentials(monkeypatch):
    registry = DynamicApiRegistry()

    def fail_probe(*args, **kwargs):
        raise RuntimeError("upstream echoed URL_SECRET and HEADER_SECRET")

    monkeypatch.setattr("core.api_client.request_json", fail_probe)
    result = registry.probe_endpoint(
        "https://api.example.test/data?token=URL_SECRET",
        auth_type="bearer",
        api_key="HEADER_SECRET",
    )

    assert "URL_SECRET" not in json.dumps(result)
    assert "HEADER_SECRET" not in json.dumps(result)
    assert "[redacted]" in result["status"]
