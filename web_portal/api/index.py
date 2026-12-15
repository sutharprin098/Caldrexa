"""Vercel serverless entrypoint for the Caldrexa web portal."""
import os
import sys

_portal_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _portal_dir not in sys.path:
    sys.path.insert(0, _portal_dir)

from app import app

__all__ = ["app"]
