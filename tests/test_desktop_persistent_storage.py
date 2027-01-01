# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

"""Desktop one-file builds must keep writable state outside _MEIPASS."""

import json
import os
import subprocess
import sys


def test_api_and_projects_use_configured_persistent_storage(tmp_path):
    data_dir = tmp_path / "Caldrexa" / "data"
    projects_dir = tmp_path / "Caldrexa" / "projects"
    env = os.environ.copy()
    env["CALDREXA_DATA_DIR"] = str(data_dir)
    env.pop("CALDREXA_PROJECTS_DIR", None)
    script = """
import json
import os
import sys
sys.frozen = True
from backend import server
from core import project_store, secrets_vault
project_file = os.path.join(project_store.get_projects_root(), 'persistent-test.tif')
open(project_file, 'wb').close()
print(json.dumps({
    'uploads': server.UPLOAD_DIR,
    'exports': server.EXPORTS_DIR,
    'active_flow': server.ACTIVE_FLOW_FILE,
    'projects': project_store.get_projects_root(),
    'safe_project_raster': server._safe_raster_path(project_file),
    'vault': secrets_vault.DATA_DIR,
}))
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=os.path.dirname(os.path.dirname(__file__)),
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )

    paths = json.loads(result.stdout.strip().splitlines()[-1])
    assert paths["uploads"] == str(data_dir / "user_uploads")
    assert paths["exports"] == str(data_dir / "exports")
    assert paths["active_flow"] == str(data_dir / "active_flow.json")
    assert paths["projects"] == str(projects_dir)
    assert paths["safe_project_raster"] == str(projects_dir / "persistent-test.tif")
    assert paths["vault"] == str(data_dir)
