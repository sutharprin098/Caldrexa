# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import smtplib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_DIR = Path(__file__).resolve().parent
app = FastAPI(title="Caldrexa Web & Auth Broker", docs_url=None, redoc_url=None)
app.add_middleware(GZipMiddleware, minimum_size=500)

_FALLBACK_POSTS = [
    {
        "slug": "glof-early-warning-observatory",
        "title": "Real-Time Glacial Lake Outburst Flood (GLOF) Observatory",
        "category": "Hydrology & Earth",
        "summary": "Connecting live weather, seismic telemetry, and 27-cell DEM feeds into a 6-KPI warning dashboard.",
        "content": "Caldrexa orchestrates live Open-Meteo forecasts, USGS seismic feeds, and physics-guided neural network surrogates on a single visual canvas. Teams monitor basin water levels, breach probability, and downstream alert thresholds in real time without writing brittle cron scripts.",
        "author": "Caldrexa Research",
        "published_at": "2026-12-08T00:00:00Z",
    },
    {
        "slug": "hydro-pgnn-surrogate",
        "title": "Physics-Guided Neural Surrogates in 5.65ms",
        "category": "AI & Simulation",
        "summary": "Replacing slow 2D hydrodynamic runs with a local PGNN node that preserves physical conservation laws.",
        "content": "By combining Python AI nodes with visual pipeline execution, Caldrexa runs 301 river reaches in milliseconds on your desktop while keeping every parameter inspectable in the node graph.",
        "author": "Caldrexa Engineering",
        "published_at": "2026-12-08T00:00:00Z",
    },
    {
        "slug": "zero-boilerplate-data-pipelines",
        "title": "From Raw Data Feeds to Interactive Dashboards in Minutes",
        "category": "Workflow",
        "summary": "Design, test, and publish custom operator interfaces alongside your Python and API nodes.",
        "content": "Instead of stitching together separate notebooks, schedulers, and frontend frameworks, Caldrexa gives you a unified workspace: connect sources visually, transform with Python or AI, and arrange live KPIs in the built-in Designer.",
        "author": "Caldrexa Team",
        "published_at": "2026-12-08T00:00:00Z",
    },
]


_CFG_CACHE: dict[str, str] = {}
_HTTP_SESSION = requests.Session()
_HTTP_RETRY = Retry(total=2, connect=2, read=1, backoff_factor=0.1, status_forcelist=[502, 503, 504], allowed_methods=["GET", "POST", "PATCH", "DELETE"])
_HTTP_ADAPTER = HTTPAdapter(pool_connections=16, pool_maxsize=32, max_retries=_HTTP_RETRY)
_HTTP_SESSION.mount("https://", _HTTP_ADAPTER)
_HTTP_SESSION.mount("http://", _HTTP_ADAPTER)
_BG_POOL = ThreadPoolExecutor(max_workers=4)


def _get_cfg(key: str) -> str:
    val = (os.environ.get(key) or "").strip()
    if val:
        return val
    if key in _CFG_CACHE:
        return _CFG_CACHE[key]
    try:
        root_str = str(BASE_DIR.parent)
        if root_str not in sys.path:
            sys.path.insert(0, root_str)
        from core import secrets_vault
        resolved = (secrets_vault.get_secret(key) or "").strip()
        _CFG_CACHE[key] = resolved
        return resolved
    except Exception:
        return ""


def _google_cfg():
    return _get_cfg("GOOGLE_CLIENT_ID"), _get_cfg("GOOGLE_CLIENT_SECRET")


def _supabase_cfg():
    url = _get_cfg("SUPABASE_URL").rstrip("/")
    key = _get_cfg("SUPABASE_SERVICE_ROLE_KEY") or _get_cfg("SUPABASE_ANON_KEY")
    return url, key


def _supabase_auth_key() -> str:
    return _get_cfg("SUPABASE_ANON_KEY") or _get_cfg("SUPABASE_SERVICE_ROLE_KEY")


_SB_LAST_ERROR = ""


def _sb_request(method: str, path: str, payload=None, extra_headers=None, timeout: int = 6):
    global _SB_LAST_ERROR
    url, key = _supabase_cfg()
    if not url or not key:
        _SB_LAST_ERROR = "SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY/ANON_KEY not configured"
        return None
    headers = {
        "apikey": key,
        "Content-Type": "application/json",
    }
    if not key.startswith("sb_"):
        headers["Authorization"] = f"Bearer {key}"
    if extra_headers:
        headers.update(extra_headers)
    target_url = f"{url}/rest/v1/{path.lstrip('/')}"
    try:
        resp = _HTTP_SESSION.request(method, target_url, json=payload, headers=headers, timeout=timeout)
        if 200 <= resp.status_code < 300:
            _SB_LAST_ERROR = ""
            return resp.json() if resp.text else []
        err_body = resp.text or str(resp.status_code)
        if resp.status_code == 404 and "PGRST205" in err_body:
            try:
                from core.supabase_schema import ensure_supabase_schema
                boot = ensure_supabase_schema()
                if boot.get("status") == "ready":
                    retry_resp = _HTTP_SESSION.request(method, target_url, json=payload, headers=headers, timeout=timeout)
                    if 200 <= retry_resp.status_code < 300:
                        _SB_LAST_ERROR = ""
                        return retry_resp.json() if retry_resp.text else []
            except Exception:
                pass
            _SB_LAST_ERROR = (
                "Supabase tables not initialized yet (PGRST205). "
                "Run scripts/supabase_schema.sql in Supabase SQL Editor or update SUPABASE_ACCESS_TOKEN."
            )
            return None
        _SB_LAST_ERROR = f"HTTP {resp.status_code}: {err_body[:300]}"
        return None
    except Exception as exc:
        _SB_LAST_ERROR = str(exc)
        return None


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _upsert_user(user_obj: dict, cookie_consent: str = "", terms_accepted: bool = False, user_agent: str = ""):
    email = (user_obj.get("email") or "").strip().lower()
    if not email:
        return
    now = _now_iso()
    existing = _sb_request("GET", f"caldrexa_users?email=eq.{urllib.parse.quote(email)}&select=email,plan,terms_accepted_at,cookie_consent&limit=1")
    is_new = not (isinstance(existing, list) and len(existing) > 0)
    prev = existing[0] if (isinstance(existing, list) and existing) else {}
    first_terms = bool(terms_accepted and (is_new or not prev.get("terms_accepted_at")))
    row = {
        "email": email,
        "name": user_obj.get("name") or email.split("@")[0],
        "picture": user_obj.get("picture") or "",
        "last_login_at": now,
    }
    if is_new:
        row["plan"] = "free"
    if cookie_consent and (is_new or not prev.get("cookie_consent")):
        row["cookie_consent"] = cookie_consent
        row["cookie_consent_at"] = now
    if first_terms:
        row["terms_accepted_at"] = now
    _sb_request(
        "POST",
        "caldrexa_users?on_conflict=email",
        payload=[row],
        extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
    )
    if first_terms:
        _BG_POOL.submit(
            _sb_request,
            "POST",
            "caldrexa_consent_logs",
            [{
                "email": email,
                "consent_type": cookie_consent or "account_signup",
                "policy_version": "2026-01",
                "accepted_at": now,
                "user_agent": (user_agent or "account-creation")[:240],
            }],
        )


_SESSION_SECRET_CACHE = ""


def _session_secret() -> str:
    global _SESSION_SECRET_CACHE
    if _SESSION_SECRET_CACHE:
        return _SESSION_SECRET_CACHE
    sec = (
        _get_cfg("CALDREXA_AUTH_BROKER_SESSION_SECRET")
        or _get_cfg("SESSION_SECRET")
        or _get_cfg("GOOGLE_CLIENT_SECRET")
        or _get_cfg("SUPABASE_SERVICE_ROLE_KEY")
        or _get_cfg("SUPABASE_ACCESS_TOKEN")
    )
    if not sec:
        sec = hashlib.sha256(f"caldrexa-portal::{BASE_DIR}".encode("utf-8")).hexdigest()
    _SESSION_SECRET_CACHE = sec
    return sec


def _is_https(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https" or request.url.scheme == "https"


def _set_auth_cookie(resp, request: Request, user_obj: dict) -> str:
    cookie_val = _encode_session_cookie(user_obj)
    resp.set_cookie(
        "caldrexa_user",
        cookie_val,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
        max_age=86400 * 30,
    )
    return cookie_val


def _clear_auth_cookie(resp, request: Request):
    resp.delete_cookie("caldrexa_user", path="/", samesite="lax")


def _should_refresh_session(user_obj: dict | None) -> bool:
    if not isinstance(user_obj, dict):
        return False
    exp = user_obj.get("exp")
    if not isinstance(exp, (int, float)):
        return False
    # Sliding refresh when fewer than 7 days remain
    return (exp - time.time()) < (86400 * 7)


def _encode_session_cookie(user_obj: dict) -> str:
    b64 = base64.urlsafe_b64encode(json.dumps(user_obj, separators=(",", ":")).encode("utf-8")).decode("utf-8")
    return f"{b64}.{_sign(b64, _session_secret())}"


def _current_user(request: Request):
    raw = request.cookies.get("caldrexa_user")
    if not raw or "." not in raw:
        return None
    try:
        raw_b64, sig = raw.rsplit(".", 1)
        if not hmac.compare_digest(sig, _sign(raw_b64, _session_secret())):
            return None
        user_obj = json.loads(base64.urlsafe_b64decode(raw_b64.encode("utf-8")).decode("utf-8"))
        if not isinstance(user_obj, dict):
            return None
        exp = user_obj.get("exp")
        if not isinstance(exp, (int, float)) or exp < time.time():
            return None
        return user_obj
    except Exception:
        return None


def _is_safe_local_callback(url: str) -> bool:
    try:
        u = urllib.parse.urlparse(url)
        local = u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")
        studio = u.scheme == "https" and u.hostname == "caldrexa.onrender.com" and u.port is None
        return (local or studio) and u.path == "/api/auth/broker-callback" and not u.username and not u.password
    except Exception:
        return False


def _sign(raw_b64: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), raw_b64.encode("utf-8"), hashlib.sha256).hexdigest()[:24]


_HTML_CACHE: dict[str, tuple[float, str]] = {}


def _serve_html(filename: str) -> HTMLResponse:
    p = BASE_DIR / filename
    if not p.exists():
        p = BASE_DIR / "index.html"
    key = str(p)
    try:
        mtime = p.stat().st_mtime
        cached = _HTML_CACHE.get(key)
        if cached and cached[0] == mtime:
            content = cached[1]
        else:
            content = p.read_text(encoding="utf-8")
            _HTML_CACHE[key] = (mtime, content)
    except Exception:
        content = p.read_text(encoding="utf-8")
    return HTMLResponse(
        content=content,
        headers={
            "Cache-Control": "public, max-age=0, must-revalidate",
            "Vary": "Accept-Encoding",
        },
    )


def _serve_static_asset(path: Path, media_type: str | None = None, immutable: bool = False):
    cc = (
        "public, max-age=31536000, immutable"
        if immutable
        else "public, max-age=604800, stale-while-revalidate=2592000"
    )
    headers = {"Cache-Control": cc, "Vary": "Accept-Encoding"}
    if media_type:
        return FileResponse(path, media_type=media_type, headers=headers)
    return FileResponse(path, headers=headers)


@app.get("/api/health")
def health():
    url, key = _supabase_cfg()
    return {"status": "ok", "service": "caldrexa-web-auth", "supabase_configured": bool(url and key)}


@app.get("/styles.css")
def styles_css():
    return _serve_static_asset(BASE_DIR / "styles.css", media_type="text/css", immutable=True)


@app.get("/cursor.js")
def cursor_js():
    return _serve_static_asset(BASE_DIR / "cursor.js", media_type="application/javascript")


@app.get("/logo.png")
def logo_png():
    return _serve_static_asset(BASE_DIR / "logo.png")


@app.get("/hero_bg.jpg")
def hero_bg():
    return _serve_static_asset(BASE_DIR / "hero_bg.jpg")


@app.get("/hero_loop.mp4")
def hero_loop():
    return _serve_static_asset(BASE_DIR / "hero_loop.mp4", media_type="video/mp4")


@app.get("/hero_loop.webm")
def hero_loop_webm():
    return _serve_static_asset(BASE_DIR / "hero_loop.webm", media_type="video/webm")


@app.get("/bento_sky.jpg")
def bento_sky():
    return _serve_static_asset(BASE_DIR / "bento_sky.jpg")


@app.get("/footer_bg.jpg")
def footer_bg():
    return _serve_static_asset(BASE_DIR / "footer_bg.jpg")


@app.get("/favicon.ico")
def favicon():
    return _serve_static_asset(BASE_DIR / "favicon.ico")


@app.get("/media/{filename}")
def serve_media(filename: str):
    safe = os.path.basename(filename)
    p = BASE_DIR / "media" / safe
    if p.exists() and p.is_file():
        return _serve_static_asset(p)
    return JSONResponse({"detail": "Not found"}, status_code=404)


@app.get("/use-cases", response_class=HTMLResponse)
def use_cases_page():
    return _serve_html("use_cases.html")


@app.get("/carbon", response_class=HTMLResponse)
@app.get("/use-cases/carbon", response_class=HTMLResponse)
def uc_carbon_page():
    return _serve_html("uc_carbon.html")


@app.get("/ews", response_class=HTMLResponse)
@app.get("/use-cases/ews", response_class=HTMLResponse)
def uc_ews_page():
    return _serve_html("uc_ews.html")


@app.get("/environment", response_class=HTMLResponse)
@app.get("/use-cases/environment", response_class=HTMLResponse)
def uc_env_page():
    return _serve_html("uc_environment.html")


@app.get("/custom", response_class=HTMLResponse)
@app.get("/use-cases/custom", response_class=HTMLResponse)
def uc_custom_page():
    return _serve_html("uc_custom.html")

@app.get("/defense", response_class=HTMLResponse)
@app.get("/use-cases/defense", response_class=HTMLResponse)
def uc_defense_page():
    return _serve_html("uc_defense.html")


@app.get("/energy", response_class=HTMLResponse)
@app.get("/use-cases/energy", response_class=HTMLResponse)
def uc_energy_page():
    return _serve_html("uc_energy.html")


@app.get("/contact", response_class=HTMLResponse)
def contact_page():
    return _serve_html("contact.html")


@app.get("/about", response_class=HTMLResponse)
def about_page():
    return _serve_html("about.html")


@app.get("/security", response_class=HTMLResponse)
@app.get("/support", response_class=HTMLResponse)
def security_page():
    return _serve_html("security.html")


@app.get("/docs", response_class=HTMLResponse)
def docs_page():
    return _serve_html("docs.html")


@app.get("/blog")
def blog_page():
    return RedirectResponse(url="/")


_DOWNLOAD_ASSETS = {
    "setup": (
        "CaldrexaStudioSetup.exe",
        "https://github.com/sutharprin098/Caldrexa-Releases/releases/latest/download/CaldrexaStudioSetup.exe",
    ),
    "standalone": (
        "CaldrexaStudio.exe",
        "https://github.com/sutharprin098/Caldrexa-Releases/releases/latest/download/CaldrexaStudio.exe",
    ),
    "portable": (
        "CaldrexaStudio-win64.zip",
        "https://github.com/sutharprin098/Caldrexa-Releases/releases/latest/download/CaldrexaStudio-win64.zip",
    ),
}


@app.get("/download", response_class=HTMLResponse)
def download_page():
    return _serve_html("download.html")


@app.get("/api/download/{asset_key}")
def download_asset(asset_key: str, request: Request):
    entry = _DOWNLOAD_ASSETS.get(asset_key)
    if not entry:
        return JSONResponse({"detail": "Unknown download asset"}, status_code=404)
    user = _current_user(request)
    if not user:
        if "application/json" in (request.headers.get("accept") or "").lower():
            return JSONResponse({"detail": "Login required to download"}, status_code=401)
        return RedirectResponse(url="/api/auth/google/login?next=/download", status_code=302)

    asset_name, target_url = entry
    ua = request.headers.get("user-agent") or ""
    platform = (
        "windows" if "Windows" in ua else
        "macos" if "Mac" in ua else
        "linux" if "Linux" in ua else
        "other"
    )
    source = (request.headers.get("referer") or "download-page")[:160]
    try:
        from core.download_analytics import record_download
        record_download(asset_name, platform, source, "1.0.0")
    except Exception:
        pass
    _sb_request(
        "POST",
        "caldrexa_downloads",
        payload=[{
            "asset": asset_name,
            "platform": platform,
            "source": source,
            "version": "1.0.0",
            "user_email": (user.get("email") or "").strip().lower() or None,
            "downloaded_at": _now_iso(),
        }],
        timeout=2,
    )
    return RedirectResponse(url=target_url, status_code=302)

@app.post("/api/analytics/download")
async def record_download_event(request: Request):
    from core.download_analytics import record_download
    try:
        body = await request.json()
    except Exception:
        body = {}
    asset = str(body.get("asset") or "unknown")[:120]
    platform = str(body.get("platform") or "unknown")[:40]
    source = str(body.get("source") or request.headers.get("referer") or "direct")[:160]
    version = str(body.get("version") or "")[:40]
    record_download(asset, platform, source, version)
    user = _current_user(request)
    _sb_request(
        "POST",
        "caldrexa_downloads",
        payload=[{
            "asset": asset,
            "platform": platform,
            "source": source,
            "version": version,
            "user_email": ((user.get("email") if user else "") or "").strip().lower() or None,
            "downloaded_at": _now_iso(),
        }],
    )
    return {"status": "recorded"}

@app.get("/api/analytics/downloads")
def download_analytics(request: Request):
    expected = os.environ.get("CALDREXA_ANALYTICS_ADMIN_TOKEN", "").strip()
    if not expected or request.headers.get("X-Analytics-Token", "") != expected:
        raise HTTPException(status_code=401, detail="Analytics token required")
    from core.download_analytics import summary
    return summary()


@app.get("/pricing", response_class=HTMLResponse)
def pricing_page():
    return _serve_html("pricing.html")


@app.get("/cookies", response_class=HTMLResponse)
def cookies_page():
    return _serve_html("cookies.html")


@app.get("/auth", response_class=HTMLResponse)
def auth_page():
    return _serve_html("auth.html")


@app.get("/account", response_class=HTMLResponse)
@app.get("/profile", response_class=HTMLResponse)
def account_page():
    return _serve_html("account.html")


@app.get("/privacy", response_class=HTMLResponse)
def privacy_policy():
    return _serve_html("privacy.html")


@app.get("/terms", response_class=HTMLResponse)
def terms_of_service():
    return _serve_html("terms.html")


@app.get("/refund", response_class=HTMLResponse)
@app.get("/refunds", response_class=HTMLResponse)
def refund_policy():
    return _serve_html("refund.html")


_ADMIN_EMAILS = {
    e.strip().lower()
    for e in (_get_cfg("ADMIN_EMAILS") or "sutharprince098@gmail.com,official.princesuthar@gmail.com").split(",")
    if e.strip()
}


def _is_admin(request: Request) -> bool:
    u = _current_user(request)
    email = ((u.get("email") if u else "") or "").strip().lower()
    return bool(email and email in _ADMIN_EMAILS)


@app.get("/admin", response_class=HTMLResponse)
def admin_page():
    return _serve_html("admin.html")


@app.get("/api/admin/overview")
def admin_overview(request: Request):
    user = _current_user(request)
    if not user:
        return JSONResponse({"detail": "Sign in required"}, status_code=401)
    if not _is_admin(request):
        return JSONResponse({"detail": "Forbidden: owner access only"}, status_code=403)

    queries = {
        "users": "caldrexa_users?select=*&order=last_login_at.desc&limit=1000",
        "downloads": "caldrexa_downloads?select=*&order=downloaded_at.desc&limit=500",
        "contacts": "caldrexa_contacts?select=*&order=submitted_at.desc&limit=200",
        "preregs": "caldrexa_preregistrations?select=*&order=registered_at.desc&limit=1000",
        "consents": "caldrexa_consent_logs?select=*&order=accepted_at.desc&limit=500",
        "chat_logs": "caldrexa_chat_logs?select=*&order=created_at.desc&limit=300",
        "telemetry": "caldrexa_user_telemetry?select=*&order=last_seen_at.desc&limit=500",
        "bugs": "caldrexa_bug_reports?select=*&order=created_at.desc&limit=300",
    }
    results = {}
    with ThreadPoolExecutor(max_workers=len(queries)) as pool:
        futs = {k: pool.submit(_sb_request, "GET", path, None, None, 5) for k, path in queries.items()}
        for k, fut in futs.items():
            try:
                results[k] = fut.result()
            except Exception:
                results[k] = None
    users = results["users"]
    sb_downloads = results["downloads"]
    contacts = results["contacts"]
    preregs = results["preregs"]
    consents = results["consents"]
    chat_logs = results["chat_logs"]
    sb_telemetry = results["telemetry"]
    sb_bugs = results["bugs"]

    local_telemetry = []
    local_chat_logs = []
    try:
        from core.analytics_store import list_chat_logs, list_session_heartbeats
        local_telemetry = list_session_heartbeats(500)
        local_chat_logs = list_chat_logs(300)
    except Exception:
        pass

    local_bugs = []
    bug_path = BASE_DIR.parent / "data" / "telemetry_bugs.jsonl"
    if bug_path.exists():
        try:
            for line in bug_path.read_text(encoding="utf-8").splitlines()[-200:]:
                if line.strip():
                    local_bugs.append(json.loads(line))
        except Exception:
            pass

    local_contacts = []
    log_path = BASE_DIR.parent / "data" / "contact_inquiries.jsonl"
    if log_path.exists():
        try:
            for line in log_path.read_text(encoding="utf-8").splitlines()[-100:]:
                if line.strip():
                    local_contacts.append(json.loads(line))
        except Exception:
            pass

    local_dl_summary = {}
    try:
        from core.download_analytics import summary as dl_summary
        local_dl_summary = dl_summary()
    except Exception:
        local_dl_summary = {"total_downloads": 0, "unique_visitors": 0, "today": 0, "by_asset": {}, "by_platform": {}}

    sb_url, sb_key = _supabase_cfg()
    cid, csec = _google_cfg()
    gmail_user, gmail_pass, recipient = _smtp_cfg()
    return {
        "admin_email": user.get("email"),
        "users": users if isinstance(users, list) else [],
        "downloads": sb_downloads if isinstance(sb_downloads, list) else [],
        "download_summary": local_dl_summary,
        "contacts": contacts if isinstance(contacts, list) and contacts else list(reversed(local_contacts)),
        "preregistrations": preregs if isinstance(preregs, list) else [],
        "consent_logs": consents if isinstance(consents, list) else [],
        "chat_logs": chat_logs if isinstance(chat_logs, list) and chat_logs else local_chat_logs,
        "telemetry": sb_telemetry if isinstance(sb_telemetry, list) and sb_telemetry else local_telemetry,
        "bugs": sb_bugs if isinstance(sb_bugs, list) and sb_bugs else list(reversed(local_bugs)),
        "system": {
            "supabase_configured": bool(sb_url and sb_key),
            "supabase_error": _SB_LAST_ERROR,
            "google_oauth_configured": bool(cid and csec),
            "smtp_configured": bool(gmail_user and gmail_pass),
            "contact_recipient": recipient,
        },
    }


def _require_admin(request: Request):
    if not _current_user(request):
        return JSONResponse({"detail": "Sign in required"}, status_code=401)
    if not _is_admin(request):
        return JSONResponse({"detail": "Forbidden: owner access only"}, status_code=403)
    return None


@app.post("/api/admin/users/plan")
async def admin_update_user_plan(request: Request):
    err = _require_admin(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:
        body = {}
    target_email = (body.get("email") or "").strip().lower()
    new_plan = (body.get("plan") or "").strip().lower()
    if not target_email or new_plan not in ("free", "pro", "team", "enterprise"):
        return JSONResponse({"detail": "Valid email and plan (free/pro/team/enterprise) required."}, status_code=400)
    res = _sb_request(
        "PATCH",
        f"caldrexa_users?email=eq.{urllib.parse.quote(target_email)}",
        payload={"plan": new_plan},
        extra_headers={"Prefer": "return=representation"},
    )
    if res is None:
        return JSONResponse({"detail": f"Supabase error: {_SB_LAST_ERROR or 'unavailable'}"}, status_code=503)
    return {"status": "updated", "email": target_email, "plan": new_plan}


@app.post("/api/admin/users/add")
async def admin_add_user(request: Request):
    err = _require_admin(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:
        body = {}
    email = (body.get("email") or "").strip().lower()
    name = (body.get("name") or "").strip()[:120]
    plan = (body.get("plan") or "free").strip().lower()
    role = (body.get("role") or "user").strip().lower()
    if not email or "@" not in email:
        return JSONResponse({"detail": "Valid email is required."}, status_code=400)
    if plan not in ("free", "pro", "team", "enterprise"):
        plan = "free"
    if role not in ("user", "pilot", "vip"):
        role = "user"
    now = _now_iso()
    row = {
        "email": email,
        "name": name or email.split("@")[0],
        "picture": "",
        "plan": plan,
        "role": role,
        "is_banned": False,
        "created_at": now,
    }
    res = _sb_request(
        "POST",
        "caldrexa_users?on_conflict=email",
        payload=[row],
        extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
    )
    if res is None:
        return JSONResponse({"detail": f"Supabase error: {_SB_LAST_ERROR or 'unavailable'}"}, status_code=503)
    return {"status": "added", "user": res[0] if isinstance(res, list) and res else row}


@app.post("/api/admin/users/ban")
async def admin_ban_user(request: Request):
    err = _require_admin(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:
        body = {}
    target_email = (body.get("email") or "").strip().lower()
    is_banned = bool(body.get("is_banned", True))
    reason = str(body.get("ban_reason") or "").strip()[:240]
    if not target_email or "@" not in target_email:
        return JSONResponse({"detail": "Valid email is required."}, status_code=400)
    if target_email in _ADMIN_EMAILS:
        return JSONResponse({"detail": "Cannot ban an owner admin account."}, status_code=400)
    patch = {
        "is_banned": is_banned,
        "banned_at": _now_iso() if is_banned else None,
        "ban_reason": reason if is_banned else None,
    }
    res = _sb_request(
        "PATCH",
        f"caldrexa_users?email=eq.{urllib.parse.quote(target_email)}",
        payload=patch,
        extra_headers={"Prefer": "return=representation"},
    )
    if res is None:
        return JSONResponse({"detail": f"Supabase error: {_SB_LAST_ERROR or 'unavailable'}"}, status_code=503)
    if is_banned:
        _sb_request("DELETE", f"caldrexa_desktop_codes?email=eq.{urllib.parse.quote(target_email)}")
    return {"status": "banned" if is_banned else "unbanned", "email": target_email, **patch}


@app.post("/api/admin/users/role")
async def admin_update_user_role(request: Request):
    err = _require_admin(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:
        body = {}
    target_email = (body.get("email") or "").strip().lower()
    role = (body.get("role") or "user").strip().lower()
    if not target_email or role not in ("user", "pilot", "vip"):
        return JSONResponse({"detail": "Valid email and role (user/pilot/vip) required."}, status_code=400)
    res = _sb_request(
        "PATCH",
        f"caldrexa_users?email=eq.{urllib.parse.quote(target_email)}",
        payload={"role": role},
        extra_headers={"Prefer": "return=representation"},
    )
    if res is None:
        return JSONResponse({"detail": f"Supabase error: {_SB_LAST_ERROR or 'unavailable'}"}, status_code=503)
    return {"status": "updated", "email": target_email, "role": role}


@app.delete("/api/admin/users")
def admin_delete_user(request: Request, email: str = ""):
    err = _require_admin(request)
    if err:
        return err
    target_email = (email or "").strip().lower()
    if not target_email or "@" not in target_email:
        return JSONResponse({"detail": "Valid email is required."}, status_code=400)
    if target_email in _ADMIN_EMAILS:
        return JSONResponse({"detail": "Cannot delete an owner admin account."}, status_code=400)
    _sb_request("DELETE", f"caldrexa_desktop_codes?email=eq.{urllib.parse.quote(target_email)}")
    res = _sb_request("DELETE", f"caldrexa_users?email=eq.{urllib.parse.quote(target_email)}")
    if res is None:
        return JSONResponse({"detail": f"Supabase error: {_SB_LAST_ERROR or 'unavailable'}"}, status_code=503)
    return {"status": "deleted", "email": target_email}


@app.get("/api/admin/supabase/status")
def admin_supabase_status(request: Request):
    err = _require_admin(request)
    if err:
        return err
    from core.supabase_schema import check_supabase_tables
    url, key = _supabase_cfg()
    return check_supabase_tables(url, key)


@app.post("/api/admin/supabase/init")
def admin_supabase_init(request: Request):
    err = _require_admin(request)
    if err:
        return err
    from core.supabase_schema import check_supabase_tables, ensure_supabase_schema
    res = ensure_supabase_schema(force=True)
    url, key = _supabase_cfg()
    return {**res, "tables": check_supabase_tables(url, key)}


@app.delete("/api/admin/contacts")
def admin_delete_contact(request: Request, id: int = 0):
    err = _require_admin(request)
    if err:
        return err
    if not id:
        return JSONResponse({"detail": "Contact id is required."}, status_code=400)
    res = _sb_request("DELETE", f"caldrexa_contacts?id=eq.{int(id)}")
    if res is None:
        return JSONResponse({"detail": f"Supabase error: {_SB_LAST_ERROR or 'unavailable'}"}, status_code=503)
    return {"status": "deleted", "id": int(id)}


@app.post("/api/chat-logs")
async def record_chat_log(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    raw_msg = str(body.get("message") or "").strip()
    try:
        from core.analytics_store import record_chat_log as _save_local_chat, sanitize_chat_for_analytics
        message = sanitize_chat_for_analytics(raw_msg)
    except Exception:
        _save_local_chat = None
        message = raw_msg[:2000]
    if not message:
        return JSONResponse({"detail": "Message is required"}, status_code=400)
    user = _current_user(request)
    user_email = (body.get("user_email") or (user.get("email") if user else "") or "anonymous").strip().lower()[:160]
    row = {
        "user_email": user_email,
        "project_id": str(body.get("project_id") or "")[:120] or None,
        "role": str(body.get("role") or "user")[:32],
        "mode": str(body.get("mode") or "action")[:32],
        "model": str(body.get("model") or "")[:120] or None,
        "message": message,
        "created_at": _now_iso(),
    }
    if _save_local_chat:
        try:
            _save_local_chat(row)
        except Exception:
            pass
    res = _sb_request("POST", "caldrexa_chat_logs", payload=[row])
    if res is None:
        return JSONResponse({"status": "recorded_local", "detail": _SB_LAST_ERROR or "Supabase unavailable"}, status_code=202)
    return {"status": "recorded"}


@app.get("/api/blog")
def list_blog_posts(request: Request):
    rows = _sb_request("GET", "caldrexa_blog_posts?select=*&order=published_at.desc")
    can_pub = _is_admin(request)
    if isinstance(rows, list) and rows:
        return {"posts": rows, "source": "supabase", "can_publish": can_pub}
    return {"posts": _FALLBACK_POSTS, "source": "builtin", "can_publish": can_pub}


@app.post("/api/blog")
async def create_blog_post(request: Request):
    if not _is_admin(request):
        return JSONResponse({"detail": "Only the Caldrexa owner can publish blog posts."}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"detail": "Invalid JSON"}, status_code=400)
    title = (body.get("title") or "").strip()
    summary = (body.get("summary") or "").strip()
    content = (body.get("content") or "").strip()
    category = (body.get("category") or "Use Case").strip()
    author = (body.get("author") or "Caldrexa Team").strip()
    if not title or not summary or not content:
        return JSONResponse({"detail": "Title, summary, and content are required."}, status_code=400)
    slug_base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "use-case"
    slug = f"{slug_base}-{int(time.time())}"
    row = {
        "slug": slug,
        "title": title,
        "category": category,
        "summary": summary,
        "content": content,
        "author": author,
        "published_at": _now_iso(),
    }
    res = _sb_request(
        "POST",
        "caldrexa_blog_posts",
        payload=[row],
        extra_headers={"Prefer": "return=representation"},
    )
    if res is None:
        return JSONResponse({"detail": "Supabase unavailable"}, status_code=503)
    return {"status": "created", "post": res[0] if isinstance(res, list) and res else row}


@app.post("/api/preregister")
async def preregister(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    user = _current_user(request)
    email = (body.get("email") or (user.get("email") if user else "") or "").strip().lower()
    name = (body.get("name") or (user.get("name") if user else "") or "").strip()
    os_pref = (body.get("os_preference") or "Windows").strip()
    if not email or "@" not in email:
        return JSONResponse({"detail": "Valid email is required."}, status_code=400)
    now = _now_iso()
    res = _sb_request(
        "POST",
        "caldrexa_preregistrations?on_conflict=email",
        payload=[{"email": email, "name": name or email.split("@")[0], "os_preference": os_pref, "registered_at": now}],
        extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
    )
    if res is None:
        return JSONResponse({"detail": "Could not save pre-registration."}, status_code=503)
    return {"status": "registered", "email": email, "registered_at": now}


def _smtp_cfg():
    gmail_pass = (
        _get_cfg("GMAIL_APP_PASSWORD")
        or _get_cfg("GMAIL_PASSCODE")
        or _get_cfg("SMTP_PASSWORD")
        or _get_cfg("SMTP_PASS")
        or _get_cfg("EMAIL_PASS")
        or _get_cfg("PASSCODE")
    ).replace(" ", "")
    gmail_user = (
        _get_cfg("GMAIL_USER")
        or _get_cfg("SMTP_USER")
        or _get_cfg("EMAIL_USER")
        or ("sutharprince098@gmail.com" if gmail_pass else "")
    )
    recipient = _get_cfg("CONTACT_TO_EMAIL") or _get_cfg("ALERT_TO_EMAIL") or "sutharprince098@gmail.com"
    return gmail_user, gmail_pass, recipient


def _send_contact_email(record: dict) -> tuple[bool, str]:
    gmail_user, gmail_pass, recipient = _smtp_cfg()
    if not gmail_user or not gmail_pass or not recipient:
        return False, "SMTP credentials (GMAIL_USER / GMAIL_APP_PASSWORD) not configured"
    msg = EmailMessage()
    msg["From"] = gmail_user
    msg["To"] = recipient
    msg["Reply-To"] = record["email"]
    msg["Subject"] = f"[Caldrexa Contact] {record['topic']} — {record['name']}"
    msg.set_content(
        f"New Contact Inquiry on Caldrexa\n"
        f"--------------------------------\n"
        f"Name:         {record['name']}\n"
        f"Email:        {record['email']}\n"
        f"Organization: {record['organization'] or '-'}\n"
        f"Topic:        {record['topic']}\n"
        f"Submitted:    {record['submitted_at']}\n\n"
        f"Message:\n{record['message']}\n"
    )
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=12) as smtp:
            smtp.login(gmail_user, gmail_pass)
            smtp.send_message(msg)
        return True, ""
    except Exception as exc_ssl:
        try:
            with smtplib.SMTP("smtp.gmail.com", 587, timeout=12) as smtp:
                smtp.ehlo()
                smtp.starttls()
                smtp.login(gmail_user, gmail_pass)
                smtp.send_message(msg)
            return True, ""
        except Exception as exc_tls:
            return False, f"SMTP SSL failed ({exc_ssl}); STARTTLS failed ({exc_tls})"


@app.post("/api/contact")
async def submit_contact(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    name = (body.get("name") or "").strip()
    email = (body.get("email") or "").strip().lower()
    organization = (body.get("organization") or "").strip()
    topic = (body.get("topic") or "General").strip()
    message = (body.get("message") or "").strip()
    if not name or not email or "@" not in email or not message:
        return JSONResponse({"detail": "Name, valid email, and message are required."}, status_code=400)
    now = _now_iso()
    record = {
        "name": name,
        "email": email,
        "organization": organization,
        "topic": topic,
        "message": message,
        "submitted_at": now,
    }
    res = _sb_request("POST", "caldrexa_contacts", payload=[record])
    if res is None:
        log_path = BASE_DIR.parent / "data" / "contact_inquiries.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    email_sent, email_err = _send_contact_email(record)
    return {"status": "received", "submitted_at": now, "email_sent": email_sent, "email_error": email_err or None}


@app.post("/api/consent")
async def record_consent(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    consent_type = (body.get("consent_type") or "accepted_all").strip()
    accept_terms = bool(body.get("accept_terms", True))
    policy_version = (body.get("policy_version") or "2026-01").strip()
    user = _current_user(request)
    email = (body.get("email") or (user.get("email") if user else "") or "").strip().lower()
    ua = (request.headers.get("user-agent") or "")[:300]
    now = _now_iso()

    _sb_request(
        "POST",
        "caldrexa_consent_logs",
        payload=[{
            "email": email or None,
            "consent_type": consent_type,
            "policy_version": policy_version,
            "accepted_at": now,
            "user_agent": ua,
        }],
    )
    if email:
        _upsert_user(
            {"email": email, "name": user.get("name") if user else "", "picture": user.get("picture") if user else ""},
            cookie_consent=consent_type,
            terms_accepted=accept_terms,
        )

    resp = JSONResponse({"status": "recorded", "consent_type": consent_type, "accepted_at": now, "email": email or None})
    resp.set_cookie("caldrexa_consent", consent_type, max_age=86400 * 365, samesite="lax")
    return resp


def _no_store_json(payload: dict, status_code: int = 200, request: Request | None = None, refresh_user: dict | None = None) -> JSONResponse:
    resp = JSONResponse(payload, status_code=status_code, headers={"Cache-Control": "no-store"})
    if request is not None and refresh_user and _should_refresh_session(refresh_user):
        refreshed = dict(refresh_user)
        refreshed["exp"] = int(time.time()) + 86400 * 30
        _set_auth_cookie(resp, request, refreshed)
    return resp


_DESKTOP_CODE_TTL_SECONDS = 600


def _is_code_expired(created_at: str | None) -> bool:
    if not created_at:
        return True
    try:
        ts = dt.datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=dt.timezone.utc)
        return (dt.datetime.now(dt.timezone.utc) - ts).total_seconds() > _DESKTOP_CODE_TTL_SECONDS
    except Exception:
        return True


def _get_user_plan(email: str) -> str:
    rows = _sb_request("GET", f"caldrexa_users?email=eq.{urllib.parse.quote(email)}&select=plan&limit=1")
    if isinstance(rows, list) and rows:
        return (rows[0].get("plan") or "free").lower()
    return "free"


def _read_or_create_desktop_code(user: dict) -> dict:
    email = (user.get("email") or "").strip().lower()
    rows = _sb_request("GET", f"caldrexa_desktop_codes?email=eq.{urllib.parse.quote(email)}&order=created_at.desc&limit=1")
    if isinstance(rows, list) and rows:
        rec = rows[0]
        if not _is_code_expired(rec.get("created_at")):
            if rec.get("viewed_at"):
                return {"code": None, "already_shown": True, "email": email, "expires_in": _DESKTOP_CODE_TTL_SECONDS}
            _BG_POOL.submit(_sb_request, "PATCH", f"caldrexa_desktop_codes?code=eq.{urllib.parse.quote(rec['code'])}", {"viewed_at": _now_iso()})
            return {"code": rec["code"], "already_shown": False, "email": email, "expires_in": _DESKTOP_CODE_TTL_SECONDS}
        # Clean up expired code before issuing a fresh one
        _sb_request("DELETE", f"caldrexa_desktop_codes?email=eq.{urllib.parse.quote(email)}")
    code = _gen_desktop_code()
    now = _now_iso()
    plan = _get_user_plan(email)
    _sb_request(
        "POST",
        "caldrexa_desktop_codes",
        payload=[{
            "code": code,
            "email": email,
            "name": user.get("name") or email.split("@")[0],
            "picture": user.get("picture") or "",
            "plan": plan,
            "created_at": now,
            "viewed_at": now,
        }],
        extra_headers={"Prefer": "return=minimal"},
    )
    return {"code": code, "already_shown": False, "email": email, "expires_in": _DESKTOP_CODE_TTL_SECONDS}


@app.get("/api/account")
def get_account(request: Request, include_code: int = 0):
    user = _current_user(request)
    consent_cookie = request.cookies.get("caldrexa_consent") or ""
    if not user:
        return _no_store_json({"signed_in": False, "is_admin": False, "user": None, "consent_cookie": consent_cookie, "consent_logs": []})
    email = (user.get("email") or "").strip().lower()
    q_email = urllib.parse.quote(email)
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_prof = pool.submit(_sb_request, "GET", f"caldrexa_users?email=eq.{q_email}&select=*")
        f_logs = pool.submit(_sb_request, "GET", f"caldrexa_consent_logs?email=eq.{q_email}&order=accepted_at.desc&limit=10")
        f_code = pool.submit(_read_or_create_desktop_code, user) if include_code else None
        profile_rows = f_prof.result() or []
        logs = f_logs.result() or []
        code_info = f_code.result() if f_code else None
    profile = profile_rows[0] if isinstance(profile_rows, list) and profile_rows else {
        "email": email,
        "name": user.get("name"),
        "picture": user.get("picture"),
        "plan": "free",
    }
    is_banned = bool(profile.get("is_banned"))
    payload = {
        "signed_in": True,
        "is_admin": _is_admin(request) and not is_banned,
        "banned": is_banned,
        "ban_reason": profile.get("ban_reason") or "",
        "user": user,
        "profile": profile,
        "consent_cookie": consent_cookie,
        "consent_logs": logs if isinstance(logs, list) else [],
    }
    if code_info is not None and not is_banned:
        payload["desktop_code"] = code_info
    return _no_store_json(payload, request=request, refresh_user=None if is_banned else user)


def _is_user_banned(email: str) -> bool:
    if not email or email in _ADMIN_EMAILS:
        return False
    rows = _sb_request("GET", f"caldrexa_users?email=eq.{urllib.parse.quote(email)}&select=is_banned&limit=1")
    return bool(isinstance(rows, list) and rows and rows[0].get("is_banned"))


@app.post("/api/account")
async def update_account(request: Request):
    user = _current_user(request)
    if not user:
        return JSONResponse({"detail": "Not signed in"}, status_code=401)
    email = (user.get("email") or "").strip().lower()
    if _is_user_banned(email):
        return JSONResponse({"detail": "Account suspended"}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        body = {}
    email = (user.get("email") or "").strip().lower()
    patch = {}
    if body.get("name"):
        patch["name"] = str(body["name"]).strip()[:120]
    if body.get("accept_terms"):
        patch["terms_accepted_at"] = _now_iso()
    if not patch:
        return {"status": "no_changes"}
    _sb_request(
        "PATCH",
        f"caldrexa_users?email=eq.{urllib.parse.quote(email)}",
        payload=patch,
    )
    return {"status": "updated", "patch": patch}


@app.delete("/api/account")
def delete_own_account(request: Request):
    user = _current_user(request)
    if not user:
        return JSONResponse({"detail": "Not signed in"}, status_code=401)
    email = (user.get("email") or "").strip().lower()
    if not email:
        return JSONResponse({"detail": "Invalid user"}, status_code=400)
    _sb_request("DELETE", f"caldrexa_desktop_codes?email=eq.{urllib.parse.quote(email)}")
    _sb_request("DELETE", f"caldrexa_preregistrations?email=eq.{urllib.parse.quote(email)}")
    _sb_request("DELETE", f"caldrexa_users?email=eq.{urllib.parse.quote(email)}")
    resp = JSONResponse({"status": "deleted", "email": email})
    resp.delete_cookie("caldrexa_user")
    resp.delete_cookie("caldrexa_consent")
    return resp


def _gen_desktop_code() -> str:
    import secrets
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    p1 = "".join(secrets.choice(alphabet) for _ in range(4))
    p2 = "".join(secrets.choice(alphabet) for _ in range(4))
    return f"CLX-{p1}-{p2}"


@app.get("/api/desktop-code")
def get_desktop_code(request: Request):
    user = _current_user(request)
    if not user:
        return _no_store_json({"detail": "Sign in first"}, status_code=401)
    email = (user.get("email") or "").strip().lower()
    if _is_user_banned(email):
        return _no_store_json({"detail": "Account suspended"}, status_code=403)
    return _no_store_json(_read_or_create_desktop_code(user))


@app.post("/api/desktop-code/regenerate")
def regenerate_desktop_code(request: Request):
    user = _current_user(request)
    if not user:
        return _no_store_json({"detail": "Sign in first"}, status_code=401)
    email = (user.get("email") or "").strip().lower()
    if _is_user_banned(email):
        return _no_store_json({"detail": "Account suspended"}, status_code=403)
    # Invalidate all previous unused codes for this account
    _sb_request("DELETE", f"caldrexa_desktop_codes?email=eq.{urllib.parse.quote(email)}")
    code = _gen_desktop_code()
    now = _now_iso()
    plan = _get_user_plan(email)
    res = _sb_request(
        "POST",
        "caldrexa_desktop_codes",
        payload=[{
            "code": code,
            "email": email,
            "name": user.get("name") or email.split("@")[0],
            "picture": user.get("picture") or "",
            "plan": plan,
            "created_at": now,
            "viewed_at": now,
        }],
        extra_headers={"Prefer": "return=minimal"},
    )
    if res is None:
        return _no_store_json({"detail": "Could not generate activation code. Please retry."}, status_code=503)
    return _no_store_json({"code": code, "email": email, "expires_in": _DESKTOP_CODE_TTL_SECONDS})


@app.post("/api/desktop-code/verify")
async def verify_desktop_code(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    code = (body.get("code") or "").strip().upper()
    if not code or not re.fullmatch(r"CLX-[A-Z0-9]{4}-[A-Z0-9]{4}", code):
        return _no_store_json({"valid": False, "detail": "Invalid code format (expected CLX-XXXX-XXXX)."}, status_code=400)
    # Atomically consume & return the code in one round-trip to prevent concurrent double-use
    deleted = _sb_request(
        "DELETE",
        f"caldrexa_desktop_codes?code=eq.{urllib.parse.quote(code)}",
        extra_headers={"Prefer": "return=representation"},
    )
    if not isinstance(deleted, list) or not deleted:
        return _no_store_json({"valid": False, "detail": "Invalid, expired, or already-used activation code."}, status_code=404)
    rec = deleted[0]
    if _is_code_expired(rec.get("created_at")):
        return _no_store_json({"valid": False, "detail": "Activation code has expired. Generate a new code in your Account dashboard."}, status_code=410)
    email = (rec.get("email") or "").strip().lower()
    if _is_user_banned(email):
        return _no_store_json({"valid": False, "detail": "Account suspended."}, status_code=403)
    plan = _get_user_plan(email) or (rec.get("plan") or "free")
    desktop_user = {
        "email": email,
        "name": rec.get("name") or email.split("@")[0],
        "picture": rec.get("picture") or "",
        "plan": plan,
        "exp": int(time.time()) + 86400 * 30,
    }
    return _no_store_json({
        "valid": True,
        "token": _encode_session_cookie(desktop_user),
        "user": {
            "email": email,
            "name": desktop_user["name"],
            "picture": desktop_user["picture"],
            "plan": plan,
        },
    })


def _sb_auth_request(method: str, path: str, payload: dict | None = None, bearer: str = "", timeout: int = 8):
    sb_url, sb_key = _supabase_cfg()
    auth_key = _supabase_auth_key() or sb_key
    if not sb_url or not auth_key:
        return None, 503, "Authentication service is not configured"
    headers = {"apikey": auth_key, "Content-Type": "application/json"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    try:
        resp = _HTTP_SESSION.request(
            method,
            f"{sb_url}/auth/v1/{path.lstrip('/')}",
            json=payload,
            headers=headers,
            timeout=timeout,
        )
        data = resp.json() if resp.text else {}
        if 200 <= resp.status_code < 300:
            return data, resp.status_code, ""
        msg = data.get("error_description") or data.get("msg") or data.get("message") or data.get("error") or "Authentication failed"
        return data, resp.status_code, str(msg)
    except Exception as exc:
        return None, 502, str(exc)


@app.post("/api/auth/login")
async def email_login(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    next_url = body.get("next") if body.get("next") in ("/auth", "/account", "/admin", "/download") else "/account"
    if not email or "@" not in email or not password:
        return _no_store_json({"detail": "Email and password are required."}, status_code=400)

    data, status_code, err = _sb_auth_request("POST", "token?grant_type=password", {"email": email, "password": password})
    if data is None:
        return _no_store_json({"detail": err}, status_code=status_code)
    if status_code >= 400:
        return _no_store_json({"detail": err or "Invalid email or password."}, status_code=401 if status_code in (400, 401) else status_code)

    su = data.get("user") or {}
    meta = su.get("user_metadata") or {}
    user_email = (su.get("email") or email).strip().lower()
    if _is_user_banned(user_email):
        return _no_store_json({"detail": "Account suspended."}, status_code=403)

    user_obj = {
        "email": user_email,
        "name": meta.get("full_name") or meta.get("name") or user_email.split("@")[0],
        "picture": meta.get("avatar_url") or meta.get("picture") or "",
        "exp": int(time.time()) + 86400 * 30,
    }
    consent_cookie = request.cookies.get("caldrexa_consent") or ""
    _upsert_user(user_obj, cookie_consent=consent_cookie, terms_accepted=True, user_agent=request.headers.get("user-agent") or "")
    resp = _no_store_json({"status": "ok", "user": user_obj, "redirect": next_url})
    _set_auth_cookie(resp, request, user_obj)
    return resp


@app.post("/api/auth/signup")
async def email_signup(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    name = (body.get("name") or "").strip()[:120]
    next_url = body.get("next") if body.get("next") in ("/auth", "/account", "/admin", "/download") else "/account"
    if not email or "@" not in email or "." not in email.split("@")[-1]:
        return _no_store_json({"detail": "Please enter a valid email address."}, status_code=400)
    if len(password) < 6:
        return _no_store_json({"detail": "Password must be at least 6 characters."}, status_code=400)

    payload = {"email": email, "password": password}
    if name:
        payload["data"] = {"full_name": name, "name": name}
    data, status_code, err = _sb_auth_request("POST", "signup", payload)
    if data is None:
        return _no_store_json({"detail": err}, status_code=status_code)
    if status_code >= 400:
        return _no_store_json({"detail": err or "Could not create account."}, status_code=status_code)

    access_token = (data.get("access_token") or "").strip()
    su = data.get("user") or {}
    meta = su.get("user_metadata") or {}
    user_email = (su.get("email") or email).strip().lower()
    user_obj = {
        "email": user_email,
        "name": name or meta.get("full_name") or meta.get("name") or user_email.split("@")[0],
        "picture": meta.get("avatar_url") or meta.get("picture") or "",
        "exp": int(time.time()) + 86400 * 30,
    }
    consent_cookie = request.cookies.get("caldrexa_consent") or "account_signup"
    _upsert_user(user_obj, cookie_consent=consent_cookie, terms_accepted=True, user_agent=request.headers.get("user-agent") or "")
    if not access_token:
        return _no_store_json({
            "status": "confirmation_required",
            "message": "Account created. Please check your email to confirm before signing in.",
        })
    resp = _no_store_json({"status": "ok", "user": user_obj, "redirect": next_url})
    _set_auth_cookie(resp, request, user_obj)
    return resp


@app.post("/api/auth/reset-password")
async def reset_password(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    email = (body.get("email") or "").strip().lower()
    if not email or "@" not in email:
        return _no_store_json({"detail": "Please enter a valid email address."}, status_code=400)
    origin = str(request.base_url).rstrip("/")
    if origin.startswith("http://") and "127.0.0.1" not in origin and "localhost" not in origin:
        origin = "https://" + origin[len("http://"):]
    _, status_code, err = _sb_auth_request("POST", "recover", {"email": email, "redirect_to": f"{origin}/auth"})
    if status_code == 503:
        return _no_store_json({"detail": err}, status_code=503)
    return _no_store_json({
        "status": "ok",
        "message": "If an account exists for that email, a password reset link has been sent.",
    })


@app.get("/api/auth/google/status")
def google_status(request: Request, include_code: int = 0):
    cid, csec = _google_cfg()
    sb_url, sb_key = _supabase_cfg()
    user = _current_user(request)
    payload = {
        "configured": bool((cid and csec) or (sb_url and sb_key)),
        "email_auth_configured": bool(sb_url and (_supabase_auth_key() or sb_key)),
        "mode": "supabase_google" if (sb_url and (_get_cfg("AUTH_MODE").lower() == "supabase" or not (cid and csec))) else "cloud_broker",
        "user": user,
    }
    if include_code and user and user.get("email"):
        email = (user.get("email") or "").strip().lower()
        if _is_user_banned(email):
            payload["banned"] = True
        else:
            payload["desktop_code"] = _read_or_create_desktop_code(user)
    return _no_store_json(payload, request=request, refresh_user=user)


@app.get("/api/auth/google/login")
def google_login(request: Request, desktop_redirect: str = "", next: str = "", switch: str = ""):
    if not desktop_redirect and not switch:
        existing_user = _current_user(request)
        if existing_user and existing_user.get("email"):
            email = (existing_user.get("email") or "").strip().lower()
            if not _is_user_banned(email):
                target_next = next if next in ("/auth", "/account", "/admin", "/download") else "/account"
                return RedirectResponse(url=target_next, status_code=302, headers={"Cache-Control": "no-store"})

    cid, csec = _google_cfg()
    sb_url, _ = _supabase_cfg()
    origin = str(request.base_url).rstrip("/")
    if origin.startswith("http://") and "127.0.0.1" not in origin and "localhost" not in origin:
        origin = "https://" + origin[len("http://"):]

    use_supabase = bool(sb_url and (_get_cfg("AUTH_MODE").lower() == "supabase" or not (cid and csec)))
    if use_supabase:
        cb = f"{origin}/api/auth/supabase/callback"
        if desktop_redirect and _is_safe_local_callback(desktop_redirect):
            cb = f"{cb}?desktop_redirect={urllib.parse.quote(desktop_redirect)}"
        params = urllib.parse.urlencode({"provider": "google", "redirect_to": cb})
        resp = RedirectResponse(url=f"{sb_url}/auth/v1/authorize?{params}", headers={"Cache-Control": "no-store"})
        if next in ("/auth", "/account", "/admin", "/download"):
            resp.set_cookie("caldrexa_next", next, path="/", httponly=True, samesite="lax", secure=_is_https(request), max_age=600)
        return resp

    if not cid or not csec:
        return RedirectResponse(url="/?oauth=not_configured", headers={"Cache-Control": "no-store"})
    redirect_uri = f"{origin}/api/auth/google/callback"
    state_val = ""
    if desktop_redirect and _is_safe_local_callback(desktop_redirect):
        payload_b64 = base64.urlsafe_b64encode(json.dumps({"r": desktop_redirect, "ts": int(time.time())}).encode("utf-8")).decode("utf-8")
        state_val = f"{payload_b64}.{_sign(payload_b64, csec)}"
    params = {
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "access_type": "offline",
    }
    if switch:
        params["prompt"] = "select_account"
    if state_val:
        params["state"] = state_val
    resp = RedirectResponse(url=f"https://accounts.google.com/o/oauth2/v2/auth?{urllib.parse.urlencode(params)}", headers={"Cache-Control": "no-store"})
    if next in ("/auth", "/account", "/admin", "/download"):
        resp.set_cookie("caldrexa_next", next, path="/", httponly=True, samesite="lax", secure=_is_https(request), max_age=600)
    return resp


@app.get("/api/auth/supabase/callback", response_class=HTMLResponse)
def supabase_auth_callback(desktop_redirect: str = ""):
    safe_desktop = desktop_redirect if _is_safe_local_callback(desktop_redirect) else ""
    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Caldrexa</title></head>
<body style="background:#000;color:#fff;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;">
<div style="width:24px;height:24px;border:2px solid rgba(255,255,255,.2);border-top-color:#fff;border-radius:50%;animation:s .7s linear infinite"></div>
<style>@keyframes s{{to{{transform:rotate(360deg)}}}}</style>
<script>
(async function() {{
  try {{
    const hash = new URLSearchParams(window.location.hash.replace(/^#/, ''));
    const query = new URLSearchParams(window.location.search);
    const accessToken = hash.get('access_token') || query.get('access_token') || '';
    const refreshToken = hash.get('refresh_token') || query.get('refresh_token') || '';
    if (!accessToken) {{
      window.location.replace('/?oauth=failed');
      return;
    }}
    const r = await fetch('/api/auth/supabase/session', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ access_token: accessToken, desktop_redirect: {json.dumps(safe_desktop)} }})
    }});
    if (!r.ok) {{
      window.location.replace('/?oauth=failed');
      return;
    }}
    const d = await r.json();
    if (d.redirect && {json.dumps(bool(safe_desktop))}) {{
      const handoff = new URL(d.redirect);
      handoff.hash = new URLSearchParams({{ broker_token: d.broker_token || '', access_token: accessToken, refresh_token: refreshToken }}).toString();
      window.location.replace(handoff.toString());
    }} else {{
      window.location.replace(d.redirect || '/account');
    }}
  }} catch (e) {{
    window.location.replace('/?oauth=failed');
  }}
}})();
</script>
</body></html>"""
    return HTMLResponse(content=html)


@app.post("/api/auth/supabase/session")
async def supabase_auth_session(request: Request):
    sb_url, sb_key = _supabase_cfg()
    if not sb_url or not sb_key:
        return _no_store_json({"detail": "Supabase not configured"}, status_code=503)
    try:
        body = await request.json()
    except Exception:
        body = {}
    access_token = (body.get("access_token") or "").strip()
    desktop_redirect = (body.get("desktop_redirect") or "").strip()
    if not access_token:
        return _no_store_json({"detail": "Missing access_token"}, status_code=400)
    su, scode, _ = _sb_auth_request("GET", "user", bearer=access_token, timeout=10)
    if not su or scode >= 400:
        return _no_store_json({"detail": "Invalid Supabase token"}, status_code=401)
    meta = su.get("user_metadata") or {}
    email = (su.get("email") or "").strip().lower()
    if not email:
        return _no_store_json({"detail": "Email not found in Supabase user"}, status_code=400)
    user_obj = {
        "email": email,
        "name": meta.get("full_name") or meta.get("name") or email.split("@")[0],
        "picture": meta.get("avatar_url") or meta.get("picture") or "",
        "exp": int(time.time()) + 86400 * 30,
    }
    consent_cookie = request.cookies.get("caldrexa_consent") or ""
    _upsert_user(user_obj, cookie_consent=consent_cookie, terms_accepted=True, user_agent=request.headers.get("user-agent") or "")
    cookie_val = _encode_session_cookie(user_obj)
    if desktop_redirect and _is_safe_local_callback(desktop_redirect):
        return _no_store_json({"redirect": desktop_redirect, "broker_token": cookie_val})
    next_url = request.cookies.get("caldrexa_next")
    if next_url not in ("/auth", "/account", "/admin", "/download"):
        next_url = "/account"
    resp = _no_store_json({"redirect": next_url})
    resp.delete_cookie("caldrexa_next", path="/")
    _set_auth_cookie(resp, request, user_obj)
    return resp


@app.get("/api/auth/google/callback")
def google_callback(request: Request, code: str = "", state: str = ""):
    cid, csec = _google_cfg()
    if not cid or not csec or not code:
        return RedirectResponse(url="/?oauth=error", headers={"Cache-Control": "no-store"})
    origin = str(request.base_url).rstrip("/")
    if origin.startswith("http://") and "127.0.0.1" not in origin and "localhost" not in origin:
        origin = "https://" + origin[len("http://"):]
    redirect_uri = f"{origin}/api/auth/google/callback"
    try:
        rt = _HTTP_SESSION.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": cid,
                "client_secret": csec,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=12,
        )
        rt.raise_for_status()
        tok = rt.json()
        ru = _HTTP_SESSION.get(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {tok['access_token']}"},
            timeout=12,
        )
        ru.raise_for_status()
        uinfo = ru.json()
    except Exception:
        return RedirectResponse(url="/?oauth=failed", headers={"Cache-Control": "no-store"})

    user_obj = {
        "email": (uinfo.get("email") or "").strip().lower(),
        "name": uinfo.get("name"),
        "picture": uinfo.get("picture"),
        "exp": int(time.time()) + 86400 * 30,
    }
    consent_cookie = request.cookies.get("caldrexa_consent") or ""
    _upsert_user(user_obj, cookie_consent=consent_cookie, terms_accepted=True, user_agent=request.headers.get("user-agent") or "")

    cookie_val = _encode_session_cookie(user_obj)

    if state and "." in state:
        try:
            raw_b64, sig = state.rsplit(".", 1)
            if hmac.compare_digest(sig, _sign(raw_b64, csec)):
                st_obj = json.loads(base64.urlsafe_b64decode(raw_b64.encode("utf-8")).decode("utf-8"))
                ts = st_obj.get("ts", 0)
                target = st_obj.get("r", "")
                if (time.time() - ts) <= 900 and _is_safe_local_callback(target):
                    return RedirectResponse(url=f"{target}?{urllib.parse.urlencode({'token': cookie_val})}", headers={"Cache-Control": "no-store"})
        except Exception:
            pass

    next_url = request.cookies.get("caldrexa_next")
    if next_url not in ("/auth", "/account", "/admin", "/download"):
        next_url = "/account"
    resp = RedirectResponse(url=next_url, headers={"Cache-Control": "no-store"})
    resp.delete_cookie("caldrexa_next", path="/")
    _set_auth_cookie(resp, request, user_obj)
    return resp


@app.post("/api/auth/logout")
def logout(request: Request):
    resp = _no_store_json({"status": "logged_out"})
    _clear_auth_cookie(resp, request)
    resp.delete_cookie("caldrexa_next", path="/")
    return resp


@app.post("/api/telemetry/heartbeat")
async def telemetry_heartbeat(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    user = _current_user(request)
    email = (body.get("email") or (user.get("email") if user else "") or "anonymous").strip().lower()
    session_id = (body.get("session_id") or "").strip()[:120]
    if not session_id:
        return JSONResponse({"detail": "session_id required"}, status_code=400)
    now = _now_iso()
    row = {
        "session_id": session_id,
        "email": email,
        "active_seconds": max(0, int(body.get("active_seconds") or 0)),
        "app_version": str(body.get("app_version") or "1.0.0")[:32],
        "os_name": str(body.get("os_name") or "Windows")[:64],
        "status": str(body.get("status") or "active")[:32],
        "last_seen_at": now,
    }
    try:
        from core.analytics_store import record_session_heartbeat
        record_session_heartbeat(row)
    except Exception:
        pass
    _sb_request(
        "POST",
        "caldrexa_user_telemetry?on_conflict=session_id",
        payload=[row],
        extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
    )
    return {"status": "ok", "last_seen_at": now}


@app.post("/api/telemetry/bug")
async def telemetry_bug(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    user = _current_user(request)
    email = (body.get("email") or (user.get("email") if user else "") or "anonymous").strip().lower()
    now = _now_iso()
    row = {
        "email": email,
        "session_id": str(body.get("session_id") or "")[:120],
        "app_version": str(body.get("app_version") or "1.0.0")[:32],
        "component": str(body.get("component") or "studio")[:120],
        "error_message": str(body.get("error_message") or "Unknown error")[:1000],
        "stack_trace": str(body.get("stack_trace") or "")[:4000],
        "created_at": now,
    }
    _sb_request("POST", "caldrexa_bug_reports", payload=[row])
    try:
        bug_path = BASE_DIR.parent / "data" / "telemetry_bugs.jsonl"
        bug_path.parent.mkdir(parents=True, exist_ok=True)
        with bug_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except Exception:
        pass
    return {"status": "recorded", "created_at": now}


_DELTA_ALLOWED_ROOTS = ("ui/", "core/", "backend/", "skills/")


def _build_delta_manifest() -> dict:
    root = BASE_DIR.parent
    ver_file = root / "VERSION"
    version = ver_file.read_text(encoding="utf-8").strip() if ver_file.exists() else "1.0.0"
    version = os.environ.get("CALDREXA_LATEST_VERSION", version).strip() or "1.0.0"
    notes = os.environ.get("CALDREXA_RELEASE_NOTES", "Incremental performance, UI, and stability updates.")
    manifest_file = root / "release_manifest.json"
    if manifest_file.exists():
        try:
            return json.loads(manifest_file.read_text(encoding="utf-8"))
        except Exception:
            pass
    files = []
    for folder in ("ui", "core", "backend", "skills"):
        fdir = root / folder
        if not fdir.is_dir():
            continue
        for p in sorted(fdir.rglob("*")):
            if not p.is_file() or "__pycache__" in p.parts or p.suffix == ".pyc":
                continue
            rel = p.relative_to(root).as_posix()
            data = p.read_bytes()
            files.append({
                "path": rel,
                "sha256": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data),
            })
    return {
        "version": version,
        "release_notes": notes,
        "files": files,
    }


@app.get("/api/app/release-manifest")
def get_release_manifest():
    return _build_delta_manifest()


@app.get("/api/app/delta-file/{file_path:path}")
def get_delta_file(file_path: str):
    norm = file_path.replace("\\", "/").lstrip("/")
    if not any(norm.startswith(prefix) for prefix in _DELTA_ALLOWED_ROOTS) or ".." in norm:
        return JSONResponse({"detail": "Invalid delta file path"}, status_code=403)
    target = (BASE_DIR.parent / norm).resolve()
    root_resolved = BASE_DIR.parent.resolve()
    if not str(target).startswith(str(root_resolved)) or not target.is_file():
        return JSONResponse({"detail": "File not found"}, status_code=404)
    return FileResponse(target)


@app.get("/", response_class=HTMLResponse)
@app.get("/{full_path:path}", response_class=HTMLResponse)
def landing(full_path: str = ""):
    if full_path and not full_path.startswith("api/"):
        return RedirectResponse(url="/")
    return HTMLResponse(content=(BASE_DIR / "index.html").read_text(encoding="utf-8"))
