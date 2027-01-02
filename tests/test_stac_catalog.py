# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from pathlib import Path

import planetary_computer
from pystac_client import Client

from core.geoai.stac_catalog import StacCatalog


def test_runtime_requirements_include_stac_client_and_planetary_signer():
    requirements = (Path(__file__).resolve().parents[1] / "requirements.txt").read_text(encoding="utf-8")
    assert "pystac-client>=0.9.1,<1.0" in requirements
    assert "planetary-computer>=1.0,<2.0" in requirements


def test_planetary_computer_stac_client_applies_asset_signer(monkeypatch):
    observed = {}

    def fake_open(url, **kwargs):
        observed["url"] = url
        observed.update(kwargs)
        return object()

    monkeypatch.setattr(Client, "open", fake_open)
    result = StacCatalog("planetary_computer", timeout=3.0).client()

    assert result is not None
    assert observed["url"] == "https://planetarycomputer.microsoft.com/api/stac/v1"
    assert observed["timeout"] == 3.0
    assert observed["modifier"] is planetary_computer.sign_inplace
