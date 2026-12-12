"""Vercel serverless entrypoint for the Caldrexa public web portal."""
from web_portal.app import app

__all__ = ["app"]
