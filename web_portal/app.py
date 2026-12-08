# Copyright (c) 2026 Caldrexa. All rights reserved.
import base64
import hashlib
import hmac
import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

BASE_DIR = Path(__file__).resolve().parent
app = FastAPI(title="Caldrexa Web & Auth Broker", docs_url=None, redoc_url=None)


def _google_cfg():
    return (
        (os.environ.get("GOOGLE_CLIENT_ID") or "").strip(),
        (os.environ.get("GOOGLE_CLIENT_SECRET") or "").strip(),
    )


def _is_safe_local_callback(url: str) -> bool:
    try:
        u = urllib.parse.urlparse(url)
        return u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost") and u.path.startswith("/api/auth/broker-callback")
    except Exception:
        return False


def _sign(raw_b64: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), raw_b64.encode("utf-8"), hashlib.sha256).hexdigest()[:24]


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "caldrexa-web-auth"}


@app.get("/logo.png")
def logo_png():
    return FileResponse(BASE_DIR / "logo.png")


@app.get("/hero_bg.jpg")
def hero_bg():
    return FileResponse(BASE_DIR / "hero_bg.jpg")


@app.get("/hero_loop.mp4")
def hero_loop():
    return FileResponse(BASE_DIR / "hero_loop.mp4", media_type="video/mp4")


@app.get("/hero_loop.webm")
def hero_loop_webm():
    return FileResponse(BASE_DIR / "hero_loop.webm", media_type="video/webm")


@app.get("/media/{filename}")
def serve_media(filename: str):
    safe = os.path.basename(filename)
    p = BASE_DIR / "media" / safe
    if p.exists() and p.is_file():
        return FileResponse(p)
    return JSONResponse({"detail": "Not found"}, status_code=404)


@app.get("/privacy", response_class=HTMLResponse)
def privacy_policy():
    return HTMLResponse("""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/><title>Privacy Policy — Caldrexa</title><link rel="icon" href="/favicon.ico"/><script src="https://cdn.tailwindcss.com"></script></head><body class="bg-[#f5f5f2] text-[#171717] antialiased"><div class="max-w-3xl mx-auto px-6 py-14 space-y-6"><a href="/" class="inline-flex items-center gap-2 text-sm font-semibold text-[#527d29]">&larr; Back to Caldrexa</a><h1 class="text-4xl font-bold tracking-tight">Privacy Policy</h1><p class="text-sm text-[#65685e]">Effective Date: December 8, 2026</p><div class="bg-white border border-[#dedfdb] rounded-2xl p-7 space-y-4 text-sm leading-relaxed text-[#262323]"><h2 class="font-bold text-lg">1. Google User Data &amp; OAuth Scope</h2><p>When you click <strong>Continue with Google</strong>, Caldrexa requests only basic identity scopes (<code>openid</code>, <code>email</code>, and <code>profile</code>) to display your name, email address, and profile avatar inside Caldrexa. We do not access your Gmail, Google Drive, Calendar, or Contacts.</p><h2 class="font-bold text-lg">2. Local-First Execution &amp; Zero-Leak Architecture</h2><p>All workflows, Python nodes, AI models, and project files inside <strong>CaldrexaStudio.exe</strong> execute locally on your Windows PC. Your API keys and secrets are stored locally in an encrypted vault on your machine and are never uploaded to our auth server.</p><h2 class="font-bold text-lg">3. Data Sharing &amp; Retention</h2><p>We do not sell, rent, or share your Google profile data with third parties. Your session cookie is stored only in your browser/desktop session and can be cleared anytime by clicking <strong>Logout</strong>.</p><h2 class="font-bold text-lg">4. Contact</h2><p>For privacy questions or data deletion requests, contact <a href="mailto:official.princesuthar@gmail.com" class="underline text-[#4087f2]">official.princesuthar@gmail.com</a>.</p></div></div></body></html>""")


@app.get("/terms", response_class=HTMLResponse)
def terms_of_service():
    return HTMLResponse("""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/><title>Terms of Service — Caldrexa</title><link rel="icon" href="/favicon.ico"/><script src="https://cdn.tailwindcss.com"></script></head><body class="bg-[#f5f5f2] text-[#171717] antialiased"><div class="max-w-3xl mx-auto px-6 py-14 space-y-6"><a href="/" class="inline-flex items-center gap-2 text-sm font-semibold text-[#527d29]">&larr; Back to Caldrexa</a><h1 class="text-4xl font-bold tracking-tight">Terms of Service</h1><p class="text-sm text-[#65685e]">Effective Date: December 8, 2026</p><div class="bg-white border border-[#dedfdb] rounded-2xl p-7 space-y-4 text-sm leading-relaxed text-[#262323]"><h2 class="font-bold text-lg">1. Acceptance of Terms</h2><p>By downloading or using Caldrexa Studio (.exe) or the Caldrexa web portal, you agree to these Terms of Service.</p><h2 class="font-bold text-lg">2. License &amp; Permitted Use</h2><p>Caldrexa Studio is provided free during the New Year Launch period for building local data, GIS, Python, and AI automation workflows. You retain 100% ownership of your workflows, code, and outputs.</p><h2 class="font-bold text-lg">3. Third-Party Services &amp; APIs</h2><p>Workflows that connect to third-party APIs (e.g., Open-Meteo, USGS, Render, OpenRouter) are subject to those providers' terms and rate limits.</p><h2 class="font-bold text-lg">4. Disclaimer</h2><p>Caldrexa is provided &ldquo;as is&rdquo; without warranty of any kind. Critical hazard or operational decisions should be independently verified.</p></div></div></body></html>""")


@app.get("/bento_sky.jpg")
def bento_sky():
    return FileResponse(BASE_DIR / "bento_sky.jpg")


@app.get("/footer_bg.jpg")
def footer_bg():
    return FileResponse(BASE_DIR / "footer_bg.jpg")


@app.get("/favicon.ico")
def favicon():
    return FileResponse(BASE_DIR / "favicon.ico")


@app.get("/api/auth/google/status")
def google_status(request: Request):
    cid, csec = _google_cfg()
    user = None
    raw = request.cookies.get("caldrexa_user")
    if raw:
        try:
            user = json.loads(base64.urlsafe_b64decode(raw.encode("utf-8")).decode("utf-8"))
        except Exception:
            user = None
    return {"configured": bool(cid and csec), "mode": "cloud_broker", "user": user}


@app.get("/api/auth/google/login")
def google_login(request: Request, desktop_redirect: str = ""):
    cid, csec = _google_cfg()
    if not cid or not csec:
        return RedirectResponse(url="/?oauth=not_configured")
    origin = str(request.base_url).rstrip("/")
    # Render terminates TLS at proxy; ensure https for non-localhost
    if origin.startswith("http://") and "127.0.0.1" not in origin and "localhost" not in origin:
        origin = "https://" + origin[len("http://"):]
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
        "prompt": "select_account",
    }
    if state_val:
        params["state"] = state_val
    return RedirectResponse(url=f"https://accounts.google.com/o/oauth2/v2/auth?{urllib.parse.urlencode(params)}")


@app.get("/api/auth/google/callback")
def google_callback(request: Request, code: str = "", state: str = ""):
    cid, csec = _google_cfg()
    if not cid or not csec or not code:
        return RedirectResponse(url="/?oauth=error")
    origin = str(request.base_url).rstrip("/")
    if origin.startswith("http://") and "127.0.0.1" not in origin and "localhost" not in origin:
        origin = "https://" + origin[len("http://"):]
    redirect_uri = f"{origin}/api/auth/google/callback"
    body = urllib.parse.urlencode({
        "code": code,
        "client_id": cid,
        "client_secret": csec,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode("utf-8")
    try:
        req_tok = urllib.request.Request("https://oauth2.googleapis.com/token", data=body, method="POST")
        with urllib.request.urlopen(req_tok, timeout=15) as rt:
            tok = json.loads(rt.read().decode("utf-8"))
        req_usr = urllib.request.Request(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {tok['access_token']}"},
        )
        with urllib.request.urlopen(req_usr, timeout=15) as ru:
            uinfo = json.loads(ru.read().decode("utf-8"))
    except Exception:
        return RedirectResponse(url="/?oauth=failed")

    user_obj = {
        "email": uinfo.get("email"),
        "name": uinfo.get("name"),
        "picture": uinfo.get("picture"),
        "exp": int(time.time()) + 86400 * 7,
    }
    b64 = base64.urlsafe_b64encode(json.dumps(user_obj).encode("utf-8")).decode("utf-8")

    if state and "." in state:
        try:
            raw_b64, sig = state.rsplit(".", 1)
            if hmac.compare_digest(sig, _sign(raw_b64, csec)):
                st_obj = json.loads(base64.urlsafe_b64decode(raw_b64.encode("utf-8")).decode("utf-8"))
                target = st_obj.get("r", "")
                if _is_safe_local_callback(target):
                    return RedirectResponse(url=f"{target}?{urllib.parse.urlencode({'token': b64})}")
        except Exception:
            pass

    resp = RedirectResponse(url="/")
    resp.set_cookie("caldrexa_user", b64, httponly=True, samesite="lax", max_age=86400 * 7)
    return resp


@app.post("/api/auth/logout")
def logout():
    resp = JSONResponse({"status": "logged_out"})
    resp.delete_cookie("caldrexa_user")
    return resp


@app.get("/", response_class=HTMLResponse)
@app.get("/{full_path:path}", response_class=HTMLResponse)
def landing(full_path: str = ""):
    if full_path and not full_path.startswith("api/"):
        return RedirectResponse(url="/")
    return HTMLResponse(content=(BASE_DIR / "index.html").read_text(encoding="utf-8"))
