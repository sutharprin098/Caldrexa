# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import json
import logging
import os
from typing import Optional

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(PROJECT_ROOT, "data")
CONNECTIONS_FILE = os.path.join(DATA_DIR, "user_connections.json")
DEFAULT_KEY_PATH = os.path.join(DATA_DIR, "gee_credentials.json")
logger = logging.getLogger(__name__)


def load_dotenv(env_path: Optional[str] = None):
    if not env_path:
        env_path = os.path.join(PROJECT_ROOT, ".env")
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())


def _saved_connections() -> dict:
    if not os.path.exists(CONNECTIONS_FILE):
        return {}
    try:
        with open(CONNECTIONS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Unable to read GEE connection settings: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("GEE connection settings must contain a JSON object.")
    return data


def get_gee_credentials():
    load_dotenv()
    saved = _saved_connections()

    env_key_path = os.environ.get("EE_SERVICE_ACCOUNT_KEY_PATH")
    saved_key_path = saved.get("gee_key_path")
    key_path = env_key_path or saved_key_path or DEFAULT_KEY_PATH
    key_path = os.path.expandvars(os.path.expanduser(str(key_path)))
    if not os.path.isabs(key_path):
        key_path = os.path.join(PROJECT_ROOT, key_path)
    key_path = os.path.abspath(key_path)
    if not env_key_path and saved_key_path:
        try:
            data_dir = os.path.realpath(DATA_DIR)
            key_path = os.path.realpath(key_path)
            is_app_data_path = os.path.commonpath([data_dir, key_path]) == data_dir
        except ValueError:
            is_app_data_path = False
        if not is_app_data_path:
            raise RuntimeError("Saved GEE key path must be inside Caldrexa's data directory.")

    service_account = os.environ.get("EE_SERVICE_ACCOUNT") or saved.get("gee_service_account") or ""
    project = os.environ.get("EE_PROJECT_ID") or saved.get("gee_project_id") or ""
    if os.path.isfile(key_path):
        try:
            with open(key_path, "r", encoding="utf-8") as f:
                key_data = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Unable to read Google service-account key file: {exc}") from exc
        service_account = service_account or key_data.get("client_email", "")
        project = project or key_data.get("project_id", "")

    return str(service_account).strip(), key_path, str(project).strip()


def initialize_gee(raise_errors: bool = False) -> bool:
    try:
        import ee

        service_account, key_path, project = get_gee_credentials()
        if not os.path.isfile(key_path):
            raise RuntimeError(f"GEE service-account key file not found: {key_path}")
        if not service_account:
            raise RuntimeError("GEE service-account email is missing from Connections or the key file.")
        if not project:
            raise RuntimeError("GEE project ID is missing from Connections or the key file.")

        credentials = ee.ServiceAccountCredentials(service_account, key_path)
        ee.Initialize(credentials, project=project)
        return True
    except Exception as exc:
        logger.warning("Google Earth Engine initialization failed: %s", exc)
        if raise_errors:
            raise RuntimeError(f"Google Earth Engine initialization failed: {exc}") from exc
        return False


def is_gee_configured() -> bool:
    return initialize_gee()
