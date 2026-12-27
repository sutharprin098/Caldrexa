# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Isolated Python/NPM package installer for cloud deployments.

Run this only as a separate container. The main API delegates to it through
CALDREXA_PACKAGE_WORKER_URL; production dependencies are never modified.
"""
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from core.python_packages import validate_npm_package_spec, validate_package_spec, project_environment_root

app = FastAPI(title="Caldrexa Isolated Package Worker", docs_url=None, redoc_url=None)
JOBS: Dict[str, Dict[str, Any]] = {}
LOCK = threading.Lock()
INSTALL_LOCK = threading.Lock()

class InstallRequest(BaseModel):
    package: str
    manager: str = "python"
    project_id: str = "default"


@app.middleware("http")
async def worker_auth(request: Request, call_next):
    configured = os.environ.get("CALDREXA_PACKAGE_WORKER_TOKEN", "").strip()
    if configured and request.url.path != "/health":
        supplied = request.headers.get("x-caldrexa-worker-token", "")
        if not secrets.compare_digest(supplied, configured):
            return JSONResponse({"detail": "Package worker authentication required"}, status_code=401)
    return await call_next(request)

def _run(job_id: str, req: InstallRequest):
    job = JOBS[job_id]; job["status"] = "running"
    try:
        if req.manager == "python":
            package = validate_package_spec(req.package)
            env = project_environment_root(req.project_id) / "python-venv"
            python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            if not python.exists():
                subprocess.run([shutil.which("python") or "python", "-m", "venv", str(env)], check=True, timeout=180)
            command = [str(python), "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--no-cache-dir", "--upgrade", package]
        elif req.manager == "npm":
            package = validate_npm_package_spec(req.package)
            npm = shutil.which("npm") or shutil.which("npm.cmd")
            if not npm:
                raise RuntimeError("npm is not installed in the package-worker image")
            target = project_environment_root(req.project_id) / "npm"
            target.mkdir(parents=True, exist_ok=True)
            command = [npm, "install", "--prefix", str(target), "--no-audit", "--no-fund", package]
        else:
            raise ValueError("manager must be python or npm")
        proc = subprocess.run(command, capture_output=True, text=True, timeout=900)
        job["logs"] = ((proc.stdout or "") + (proc.stderr or ""))[-4_000_000:]
        job["exit_code"] = proc.returncode
        job["status"] = "succeeded" if proc.returncode == 0 else "failed"
    except Exception as exc:
        job["status"] = "failed"; job["exit_code"] = None; job["logs"] = f"{type(exc).__name__}: {exc}"
    finally:
        job["completed_at"] = time.time()
        INSTALL_LOCK.release()

@app.post("/install")
def install(req: InstallRequest):
    if len(req.package) > 128 or not req.project_id or not re.fullmatch(r"[A-Za-z0-9._-]+", req.project_id):
        raise HTTPException(422, "Invalid package or project id")
    try:
        package = validate_npm_package_spec(req.package) if req.manager == "npm" else validate_package_spec(req.package)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if req.manager not in {"python", "npm"}:
        raise HTTPException(422, "manager must be python or npm")
    if not INSTALL_LOCK.acquire(blocking=False):
        raise HTTPException(409, "Another package installation is already running")
    job_id = uuid.uuid4().hex
    try:
        normalized = req.model_copy(update={"package": package})
        JOBS[job_id] = {"install_id": job_id, "package": package, "manager": req.manager, "project_id": req.project_id, "status": "queued", "logs": [], "exit_code": None}
        threading.Thread(target=_run, args=(job_id, normalized), daemon=True).start()
        return {"install_id": job_id, "package": package, "manager": req.manager, "project_id": req.project_id, "status": "queued"}
    except Exception:
        INSTALL_LOCK.release()
        JOBS.pop(job_id, None)
        raise

@app.get("/install/{job_id}")
def status(job_id: str):
    if job_id not in JOBS:
        raise HTTPException(404, "Package installation job not found")
    return JOBS[job_id]

@app.get("/health")
def health():
    return {"status": "online", "service": "isolated-package-worker"}
