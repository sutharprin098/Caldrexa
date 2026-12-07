# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
from typing import Optional

def load_dotenv(env_path: Optional[str] = None):
    if not env_path:
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env_path = os.path.join(base_dir, ".env")
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ[k.strip()] = v.strip()

def get_gee_credentials():
    load_dotenv()
    service_account = os.environ.get("EE_SERVICE_ACCOUNT", "autogis-gee@terraai-486617.iam.gserviceaccount.com")
    default_key_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "gee_credentials.json")
    key_path = os.environ.get("EE_SERVICE_ACCOUNT_KEY_PATH", default_key_path)
    project = os.environ.get("EE_PROJECT_ID", "terraai-486617")
    return service_account, key_path, project

def initialize_gee() -> bool:
    try:
        import ee
        service_account, key_path, project = get_gee_credentials()
        if os.path.exists(key_path):
            credentials = ee.ServiceAccountCredentials(service_account, key_path)
            ee.Initialize(credentials, project=project)
            return True
        return False
    except Exception:
        return False
