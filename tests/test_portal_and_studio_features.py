# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import base64
import json
import os
import tempfile
import time

from fastapi.testclient import TestClient


def _user_cookie(email: str, name: str = "Test User") -> str:
    import web_portal.app as portal
    payload = {"email": email, "name": name, "picture": "", "exp": int(time.time()) + 3600}
    return portal._encode_session_cookie(payload)


def test_portal_account_admin_contact_and_oauth(monkeypatch):
    import web_portal.app as portal

    monkeypatch.setattr(portal, "_sb_request", lambda *a, **kw: [])
    client = TestClient(portal.app)

    # Pages serve 200
    assert client.get("/account").status_code == 200
    assert client.get("/admin").status_code == 200
    assert client.get("/contact").status_code == 200

    # Account page has no editPlan select
    acc_html = client.get("/account").text
    assert 'id="editPlan"' not in acc_html

    # Index & Pricing route enterprise inquiry to /contact
    assert "/contact?topic=Enterprise%20Pilot" in client.get("/").text
    assert "/contact?topic=Enterprise%20Pilot" in client.get("/pricing").text

    # Unauthenticated admin overview -> 401
    assert client.get("/api/admin/overview").status_code == 401

    # Security: forged unsigned cookie, tampered signature, expired token, and path traversal must all be rejected
    forged_b64 = base64.urlsafe_b64encode(json.dumps({"email": "sutharprince098@gmail.com", "exp": int(time.time()) + 3600}).encode()).decode()
    client.cookies.set("caldrexa_user", forged_b64)
    assert client.get("/api/admin/overview").status_code == 401
    client.cookies.set("caldrexa_user", f"{forged_b64}.deadbeefdeadbeefdeadbeef")
    assert client.get("/api/admin/overview").status_code == 401
    expired = portal._encode_session_cookie({"email": "sutharprince098@gmail.com", "exp": int(time.time()) - 10})
    client.cookies.set("caldrexa_user", expired)
    assert client.get("/api/admin/overview").status_code == 401
    client.cookies.clear()
    r_trav = client.get("/media/..%2Fapp.py", follow_redirects=False)
    assert r_trav.status_code in (302, 307, 404)
    assert "FastAPI" not in r_trav.text

    # Non-admin user -> 403 on admin endpoints, and cannot self-update plan
    client.cookies.set("caldrexa_user", _user_cookie("random.user@example.com"))
    assert client.get("/api/admin/overview").status_code == 403
    assert client.post("/api/admin/users/plan", json={"email": "random.user@example.com", "plan": "pro"}).status_code == 403

    r_acc = client.post("/api/account", json={"name": "Updated Name", "plan": "pro"})
    assert r_acc.status_code == 200
    assert "plan" not in (r_acc.json().get("patch") or {})
    assert client.delete("/api/account").status_code == 200
    assert "Completing Supabase Google sign-in" not in client.get("/api/auth/supabase/callback").text

    # Admin user -> 200 on admin overview & user management powers
    client.cookies.set("caldrexa_user", _user_cookie("sutharprince098@gmail.com", "Prince"))
    r_adm = client.get("/api/admin/overview")
    assert r_adm.status_code == 200
    assert r_adm.json()["system"]["contact_recipient"] == "sutharprince098@gmail.com"

    # Admin can add, role-update, ban, unban, delete users; cannot ban/delete self
    assert client.post("/api/admin/users/add", json={"email": "new@example.com", "name": "New", "plan": "pro", "role": "vip"}).status_code == 200
    assert client.post("/api/admin/users/role", json={"email": "new@example.com", "role": "pilot"}).status_code == 200
    assert client.post("/api/admin/users/ban", json={"email": "new@example.com", "is_banned": True, "ban_reason": "Abuse"}).status_code == 200
    assert client.post("/api/admin/users/ban", json={"email": "sutharprince098@gmail.com", "is_banned": True}).status_code == 400
    assert client.delete("/api/admin/users", params={"email": "new@example.com"}).status_code == 200
    assert client.delete("/api/admin/users", params={"email": "sutharprince098@gmail.com"}).status_code == 400
    assert client.post("/api/chat-logs", json={"user_email": "new@example.com", "role": "user", "message": "hello gis"}).status_code == 200
    assert "chat_logs" in r_adm.json()

    # SMTP config strips spaces from passcode and defaults recipient to sutharprince098@gmail.com
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcd efgh ijkl mnop")
    user, pw, rcpt = portal._smtp_cfg()
    assert pw == "abcdefghijklmnop"
    assert rcpt == "sutharprince098@gmail.com"

    # Supabase Google OAuth when AUTH_MODE=supabase
    client.cookies.clear()
    monkeypatch.setenv("AUTH_MODE", "supabase")
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key")
    r_login = client.get("/api/auth/google/login?next=/admin", follow_redirects=False)
    assert r_login.status_code in (302, 307)
    assert "https://demo.supabase.co/auth/v1/authorize?provider=google" in r_login.headers["location"]


def test_supabase_desktop_handoff_keeps_broker_token_out_of_callback_url(monkeypatch):
    import urllib.request
    import web_portal.app as portal

    class FakeResponse:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return json.dumps({"email": "desktop@example.com", "user_metadata": {"full_name": "Desktop User"}}).encode()

    monkeypatch.setattr(portal, "_supabase_cfg", lambda: ("https://demo.supabase.co", "anon"))
    monkeypatch.setattr(portal, "_upsert_user", lambda *args, **kwargs: None)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *args, **kwargs: FakeResponse())
    client = TestClient(portal.app)
    callback = "http://127.0.0.1:8765/api/auth/broker-callback"
    response = client.post("/api/auth/supabase/session", json={
        "access_token": "test-access-token",
        "desktop_redirect": callback,
    })

    assert response.status_code == 200
    payload = response.json()
    assert payload["redirect"] == callback
    assert "?" not in payload["redirect"]
    assert payload["broker_token"].count(".") == 1
    assert portal._is_safe_local_callback(callback)
    assert not portal._is_safe_local_callback("https://caldrexa.onrender.com.evil.example/api/auth/broker-callback")
    assert not portal._is_safe_local_callback("https://caldrexa.onrender.com:8443/api/auth/broker-callback")


def test_studio_ai_providers_and_local_access(monkeypatch):
    import backend.server as srv

    monkeypatch.setattr(srv, "_require_local_project_workspace", lambda request: None)
    client = TestClient(srv.app)

    # AI providers list includes anthropic, openai, gemini, freellmapi
    r_list = client.get("/api/ai/providers")
    assert r_list.status_code == 200
    ids = {p["id"] for p in r_list.json()["providers"]}
    assert {"freellmapi", "openai", "anthropic", "gemini"}.issubset(ids)

    # Secrets Vault UI hides internal OAuth/Supabase/AI/Session keys
    r_sec = client.get("/api/secrets")
    assert r_sec.status_code == 200
    sec_names = {s["name"] for s in r_sec.json()["secrets"]}
    assert "GOOGLE_CLIENT_ID" not in sec_names
    assert "GOOGLE_CLIENT_SECRET" not in sec_names
    assert "CALDREXA_DESKTOP_SESSION" not in sec_names

    # Local FS write, read, list
    with tempfile.TemporaryDirectory() as tmp:
        fpath = os.path.join(tmp, "hello.txt")
        r_w = client.post("/api/local/fs/write", json={"path": fpath, "content": "caldrexa-local-ok"})
        assert r_w.status_code == 200
        assert r_w.json()["status"] == "saved"

        r_r = client.get("/api/local/fs/read", params={"path": fpath})
        assert r_r.status_code == 200
        assert r_r.json()["content"] == "caldrexa-local-ok"

        r_ls = client.get("/api/local/fs/list", params={"path": tmp})
        assert r_ls.status_code == 200
        assert any(e["name"] == "hello.txt" for e in r_ls.json()["entries"])

    # Studio UI includes enterprise splash & guided tour, and removed Publish modal, Test Replicate, and terminal
    ui_html = client.get("/").text
    assert 'id="caldrexaIntroSplash"' in ui_html
    assert 'id="clxTourOverlay"' in ui_html
    assert 'id="publishModal"' not in ui_html
    assert 'id="btnPublish"' not in ui_html
    assert 'Test Replicate' not in ui_html
    assert 'id="localCmdInput"' not in ui_html
    assert '[overflow-wrap:anywhere]' in ui_html

    # Document Q&A in default mode reads uploaded .md/.docx/.pdf instead of building an unrelated workflow
    r_up = client.post("/api/chat/upload", files={"file": ("notes_very_long_filename_without_spaces.md", b"# Caldrexa GLOF Study\nThis paper analyzes glacial lake breach risk.", "text/markdown")})
    assert r_up.status_code == 200
    att = r_up.json()
    def _mock_chat(messages, **kw):
        sys_txt = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
        usr_txt = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user").lower()
        if "Classify the user" in sys_txt:
            if "publish" in usr_txt:
                return '{"intent":"publish","confidence":0.95,"reason":"publish"}'
            return '{"intent":"question","confidence":0.95,"reason":"doc qa"}'
        return "This markdown file is about a Caldrexa GLOF Study analyzing glacial lake breach risk."
    monkeypatch.setattr(srv.openrouter, "chat_completion", _mock_chat)
    r_doc = client.post("/api/chat/message", json={"message": "what is this", "mode": "action", "attachments": [att]})
    assert r_doc.status_code == 200
    assert r_doc.json()["action"] == "reply"
    assert "GLOF Study" in r_doc.json()["reply"]

    # AI Chat Publish: guides user when Vault keys are missing, and deploys when present
    import core.secrets_vault as sv
    monkeypatch.setattr(sv, "get_secret", lambda k, default="": "")
    r_pub_missing = client.post("/api/chat/message", json={"message": "publish app", "project_id": "demo_proj"})
    assert r_pub_missing.status_code == 200
    assert r_pub_missing.json()["status"] == "needs_config"
    assert "Secrets Vault" in r_pub_missing.json()["reply"]

    monkeypatch.setattr(sv, "get_secret", lambda k, default="": {
        "RENDER_API_KEY": "rnd_test",
        "SUPABASE_ACCESS_TOKEN": "sbp_test",
        "SUPABASE_PROJECT_REF": "demo_ref",
    }.get(k, default))
    monkeypatch.setattr(srv, "api_cloud_deploy_one_click", lambda payload: {"status": "creating", "render": {"service_url": "https://demo.onrender.com"}})
    r_pub_ok = client.post("/api/chat/message", json={"message": "publish app confirm paid worker", "project_id": "demo_proj"})
    assert r_pub_ok.status_code == 200
    assert r_pub_ok.json()["status"] == "success"
    assert "https://demo.onrender.com" in r_pub_ok.json()["reply"]


def test_download_requires_login(monkeypatch):
    import web_portal.app as portal

    monkeypatch.setattr(portal, "_sb_request", lambda *a, **kw: [])
    client = TestClient(portal.app)

    dl_html = client.get("/download").text
    assert 'id="downloadAuthGate"' in dl_html
    assert "/api/download/setup" in dl_html
    assert "Caldrexa-Releases" not in dl_html

    # Unauthenticated browser request redirects to Google login with next=/download
    r_unauth = client.get("/api/download/setup", follow_redirects=False)
    assert r_unauth.status_code in (302, 307)
    assert r_unauth.headers["location"] == "/api/auth/google/login?next=/download"

    # Unauthenticated JSON request returns 401
    r_unauth_json = client.get("/api/download/setup", headers={"Accept": "application/json"}, follow_redirects=False)
    assert r_unauth_json.status_code == 401

    # Unknown asset returns 404
    assert client.get("/api/download/nonexistent", follow_redirects=False).status_code == 404

    # Authenticated user is redirected to the official release asset
    client.cookies.set("caldrexa_user", _user_cookie("pilot@example.com"))
    r_auth = client.get("/api/download/setup", follow_redirects=False)
    assert r_auth.status_code in (302, 307)
    assert r_auth.headers["location"].endswith("/CaldrexaStudioSetup.exe")
