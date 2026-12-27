# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import unittest

from fastapi.testclient import TestClient

from backend.server import app


class TestLandingAssets(unittest.TestCase):
    def test_landing_brand_and_media_assets_are_served(self):
        client = TestClient(app)
        for asset_path in (
            "/assets/brand/favicon.ico",
            "/assets/brand/hero_bg.jpg",
            "/media/uc_carbon.jpg",
            "/media/real_studio_nodes.png",
        ):
            with self.subTest(asset_path=asset_path):
                response = client.get(asset_path)
                self.assertEqual(response.status_code, 200, asset_path)
                self.assertGreater(len(response.content), 0, asset_path)


if __name__ == "__main__":
    unittest.main()
