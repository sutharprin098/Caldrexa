# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import io
import urllib.error
from unittest.mock import patch

import pytest

from core import data_lake


def test_full_download_refreshes_rejected_sas(tmp_path, monkeypatch):
    monkeypatch.setattr(data_lake, "get_project_root", lambda _: str(tmp_path))
    url = "https://sentinel2l2a01.blob.core.windows.net/data/B04.tif"
    response = io.BytesIO(b"raster")
    response.headers = {"Content-Length": "6"}
    denied = urllib.error.HTTPError(url, 403, "Expired SAS", {}, None)
    with patch("core.api_client.validate_url", return_value=None), patch.object(
        data_lake, "_sign_planetary_computer_url", side_effect=[url + "?v=1", url + "?v=2"]
    ) as sign, patch("urllib.request.urlopen", side_effect=[denied, response]) as fetch:
        manifest = data_lake.download_asset("test", url)
    assert sign.call_count == 2
    assert [call.args[0].full_url for call in fetch.call_args_list] == [url + "?v=1", url + "?v=2"]
    assert manifest["size_bytes"] == 6


def test_truncated_asset_never_becomes_verified(tmp_path, monkeypatch):
    monkeypatch.setattr(data_lake, "get_project_root", lambda _: str(tmp_path))
    response = io.BytesIO(b"some")
    response.headers = {"Content-Length": "10"}
    with patch("core.api_client.validate_url", return_value=None), patch("urllib.request.urlopen", return_value=response), pytest.raises(IOError, match="Incomplete asset"):
        data_lake.download_asset("test", "https://example.test/scene.tif")
    assert not list((tmp_path / "data/raw").iterdir())
    assert not data_lake.list_manifests("test")
