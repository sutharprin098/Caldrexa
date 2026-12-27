# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import analytics_store


class TestAnalyticsStore(unittest.TestCase):
    def test_sanitize_strips_attachments_pdfs_base64_and_secrets(self):
        raw = (
            "Build a flood map for Lahore using Bearer secret_token_1234567890 "
            "and sbp_abcdefghijklmnop\n\n"
            "Uploaded attachments:\n- report.pdf (pdf): <binary>\n"
            "[Attached files: doc.docx (docx)]\n"
            "data:application/pdf;base64,JVBERi0xLjQK"
        )
        cleaned = analytics_store.sanitize_chat_for_analytics(raw)
        self.assertIn("Build a flood map for Lahore", cleaned)
        self.assertNotIn("report.pdf", cleaned)
        self.assertNotIn("doc.docx", cleaned)
        self.assertNotIn("secret_token_1234567890", cleaned)
        self.assertNotIn("sbp_abcdefghijklmnop", cleaned)
        self.assertNotIn("JVBERi0xLjQK", cleaned)

    def test_isolated_session_and_chat_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = Path(tmp) / "analytics"
            with patch.object(analytics_store, "_ANALYTICS_DIR", adir), \
                 patch.object(analytics_store, "_SESSIONS_FILE", adir / "sessions.json"), \
                 patch.object(analytics_store, "_CHATS_FILE", adir / "chat_logs.jsonl"), \
                 patch.object(analytics_store, "_LEGACY_SESSIONS_FILE", Path(tmp) / "missing.json"):
                analytics_store.record_session_heartbeat({
                    "session_id": "sess-1",
                    "email": "user@example.com",
                    "active_seconds": 185,
                    "app_version": "1.0.0",
                    "os_name": "Windows",
                    "last_seen_at": "2026-12-24T16:00:00Z",
                })
                sessions = analytics_store.list_session_heartbeats()
                self.assertEqual(len(sessions), 1)
                self.assertEqual(sessions[0]["active_seconds"], 185)
                self.assertEqual(sessions[0]["email"], "user@example.com")

                analytics_store.record_chat_log({
                    "user_email": "user@example.com",
                    "project_id": "010",
                    "role": "user",
                    "mode": "action",
                    "message": "Need Sentinel-2 NDVI dashboard\n[Attached files: secret.pdf (pdf)]",
                    "created_at": "2026-12-24T16:00:05Z",
                })
                chats = analytics_store.list_chat_logs()
                self.assertEqual(len(chats), 1)
                self.assertEqual(chats[0]["message"], "Need Sentinel-2 NDVI dashboard")
                self.assertNotIn("secret.pdf", chats[0]["message"])


if __name__ == "__main__":
    unittest.main()
