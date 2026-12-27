# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Tests for proprietary licensing and automated copyright header compliance."""
from __future__ import annotations

from pathlib import Path

from scripts.check_copyright import check_repo


REPO_ROOT = Path(__file__).resolve().parent.parent


def test_proprietary_license_and_third_party_notices_exist():
    license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    notices_text = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")

    assert "PROPRIETARY SOFTWARE LICENSE AGREEMENT" in license_text
    assert "Copyright (c) 2026 Caldrexa (Prince Suthar). All rights reserved." in license_text
    assert "THIS IS NOT OPEN-SOURCE SOFTWARE" in license_text
    assert "Geospatial Agentic Services" in notices_text
    assert "VeriGeo" in notices_text


def test_all_first_party_source_files_have_copyright_headers():
    missing, misclaimed = check_repo(str(REPO_ROOT))
    assert not missing, f"Missing copyright headers: {missing}"
    assert not misclaimed, f"Third-party files with erroneous Caldrexa headers: {misclaimed}"
