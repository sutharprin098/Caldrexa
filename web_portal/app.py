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
