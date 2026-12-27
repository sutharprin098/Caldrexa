# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Vercel serverless entrypoint for the Caldrexa web portal."""
import os
import sys

_portal_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _portal_dir not in sys.path:
    sys.path.insert(0, _portal_dir)

from app import app

__all__ = ["app"]
