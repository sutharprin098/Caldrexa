# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Vercel serverless entrypoint for the Caldrexa public web portal."""
from web_portal.app import app

__all__ = ["app"]
