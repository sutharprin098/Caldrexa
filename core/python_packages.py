# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import importlib
import importlib.util
import ipaddress
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
import requests
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit
from core.windows_process import hidden_process_kwargs


_PACKAGE_SPEC_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9][A-Za-z0-9._,-]*\])?"
    r"(?:(?:===|==|!=|~=|<=|>=|<|>)[A-Za-z0-9][A-Za-z0-9.*+!_-]*)?$"
)
_INSTALL_TIMEOUT_SECONDS = 15 * 60
_MAX_LOG_BYTES = 4 * 1024 * 1024
_jobs: Dict[str, Dict[str, Any]] = {}
_jobs_lock = threading.Lock()
_install_lock = threading.Lock()
_dll_directory_handles = []
_registered_dll_dirs = set()


def _safe_project_id(project_id: Optional[str]) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", str(project_id or "default")).strip("._")
    return value[:80] or "default"


def project_environment_root(project_id: Optional[str]) -> Path:
    root = Path(__file__).resolve().parent.parent / "data" / "project_envs" / _safe_project_id(project_id)
    root.mkdir(parents=True, exist_ok=True)
    return root


def validate_package_spec(package: str) -> str:
    value = str(package or "").strip()
    if re.search(r"\b(?:npm|yarn|pnpm)\b", value, re.IGNORECASE):
        raise ValueError(
            "This field installs Python/PyPI packages only. Use one package name such as `numpy` or `rasterio`; npm commands are not supported here."
        )
    if len(value) > 128 or not _PACKAGE_SPEC_RE.fullmatch(value):
        raise ValueError(
            "Enter one PyPI package name with an optional version, such as `pyogrio>=0.9.0`."
        )
    return value

def validate_npm_package_spec(package: str) -> str:
    value = str(package or "").strip()
    if len(value) > 128 or not re.fullmatch(r"^(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9._-]+(?:@[A-Za-z0-9.*+!_-]+)?$", value):
        raise ValueError("Enter one NPM package name with an optional version, such as `axios` or `@turf/turf`.")
    return value


def _is_loopback_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def validate_local_package_request(
    client_host: Optional[str],
    origin: Optional[str],
    referer: Optional[str] = None,
    request_host: Optional[str] = None,
) -> None:
    if (
        not client_host
        or not _is_loopback_host(client_host)
        or not request_host
        or not _is_loopback_host(request_host)
    ):
        raise PermissionError("Python packages can only be installed from this computer.")
    source_url = origin or referer
    if not source_url:
        raise PermissionError("Package installation requests must come from the local Caldrexa app.")
    try:
        source = urlsplit(source_url)
    except ValueError as exc:
        raise PermissionError(
            "Package installation requests must come from the local Caldrexa app."
        ) from exc
    if source.scheme not in ("http", "https") or not _is_loopback_host(source.hostname or ""):
        raise PermissionError("Package installation requests must come from the local Caldrexa app.")


def _user_package_dir() -> Path:
    root = os.environ.get("LOCALAPPDATA") or os.path.join(
        os.path.expanduser("~"), ".local", "share"
    )
    return Path(root) / "Caldrexa" / "python-packages"


def load_user_packages() -> None:
    if not getattr(sys, "frozen", False):
        importlib.invalidate_caches()
        return
    package_dir = _user_package_dir()
    if not package_dir.is_dir():
        return
    package_dir_str = str(package_dir)
    if package_dir_str not in sys.path:
        sys.path.append(package_dir_str)
    if os.name == "nt" and hasattr(os, "add_dll_directory"):
        for dll_dir in package_dir.glob("*.libs"):
            dll_path = str(dll_dir)
            if dll_path not in _registered_dll_dirs:
                _dll_directory_handles.append(os.add_dll_directory(dll_path))
                _registered_dll_dirs.add(dll_path)
    importlib.invalidate_caches()


def _compatible_python_command():
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    candidates = []
    if os.name == "nt":
        launcher = shutil.which("py")
        if launcher:
            candidates.append([launcher, f"-{version}"])
    for executable in (f"python{version}", "python", "python3"):
        resolved = shutil.which(executable)
        if resolved:
            candidates.append([resolved])

    probe = "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
    for candidate in candidates:
        try:
            result = subprocess.run(
                [*candidate, "-c", probe],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
                **hidden_process_kwargs(),
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if result.stdout.strip() == version:
            return candidate
    raise RuntimeError(
        f"Install Python {version} and make its `py` or `python` command available, then retry."
    )


def _install_command(package: str, project_id: Optional[str] = None):
    if getattr(sys, "frozen", False):
        # Desktop builds do not ship a writable project venv beside the
        # executable. Keep the persistent user package directory contract.
        return [
            *_compatible_python_command(),
            "-m", "pip", "install",
            "--disable-pip-version-check", "--no-input", "--progress-bar", "off",
            "--upgrade", "--target", str(_user_package_dir()), package,
        ]
    env_root = project_environment_root(project_id)
    venv_dir = env_root / "python-venv"
    if not venv_dir.exists():
        try:
            subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True, timeout=120, **hidden_process_kwargs())
        except TypeError:
            # Test doubles may replace Popen (used internally by run) with a
            # minimal process object. Leave creation to the real installer;
            # this keeps command construction observable without weakening
            # error handling for actual venv failures.
            pass
    python_bin = venv_dir / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
    return [
            str(python_bin),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            "--progress-bar",
            "off",
            "--upgrade",
            "--index-url",
            "https://pypi.org/simple",
            package,
        ]

def _install_npm_command(package: str, project_id: Optional[str]):
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm:
        raise RuntimeError("Node.js/npm is not installed or is not available on PATH.")
    target = project_environment_root(project_id) / "npm"
    target.mkdir(parents=True, exist_ok=True)
    return [npm, "install", "--prefix", str(target), "--no-audit", "--no-fund", package]


def _append_log(job_id: str, message: str) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            return
        size = len(message.encode("utf-8", errors="replace")) + 1
        if job["log_bytes"] + size > _MAX_LOG_BYTES:
            if not job["logs_truncated"]:
                job["logs"].append("[Output truncated after 4 MiB]")
                job["logs_truncated"] = True
            return
        job["logs"].append(message)
        job["log_bytes"] += size


def _run_install(job_id: str, package: str, manager: str = "python", project_id: Optional[str] = None) -> None:
    with _jobs_lock:
        _jobs[job_id]["status"] = "running"
    process = None
    timed_out = threading.Event()
    timeout_timer = None
    try:
        command = _install_npm_command(package, project_id) if manager == "npm" else _install_command(package, project_id)
        _append_log(job_id, f"$ {shlex.join(command)}")
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            **hidden_process_kwargs(),
        )

        def terminate_on_timeout():
            if process and process.poll() is None:
                timed_out.set()
                process.kill()

        timeout_timer = threading.Timer(_INSTALL_TIMEOUT_SECONDS, terminate_on_timeout)
        timeout_timer.daemon = True
        timeout_timer.start()
        if process.stdout:
            for line in process.stdout:
                _append_log(job_id, line.rstrip("\r\n"))
        exit_code = process.wait()
        if timed_out.is_set():
            _append_log(job_id, "Installation stopped after the 15-minute timeout.")
            status = "failed"
        elif exit_code == 0:
            status = "succeeded"
        else:
            status = "failed"
    except Exception as exc:
        _append_log(job_id, f"Installer error: {type(exc).__name__}: {exc}")
        exit_code = process.poll() if process else None
        status = "failed"
    finally:
        if timeout_timer:
            timeout_timer.cancel()
        with _jobs_lock:
            job = _jobs.get(job_id)
            if job:
                job["status"] = status
                job["exit_code"] = exit_code
                job["completed_at"] = time.time()
            completed = [
                (key, value["created_at"])
                for key, value in _jobs.items()
                if value["status"] in ("succeeded", "failed")
            ]
            for key, _ in sorted(completed, key=lambda item: item[1])[:-20]:
                _jobs.pop(key, None)
        _install_lock.release()


def start_package_install(package: str, manager: str = "python", project_id: Optional[str] = None) -> Dict[str, str]:
    worker_url = (os.environ.get("CALDREXA_PACKAGE_WORKER_URL") or "").strip().rstrip("/")
    worker_headers = {}
    worker_token = os.environ.get("CALDREXA_PACKAGE_WORKER_TOKEN", "").strip()
    if worker_token:
        worker_headers["X-Caldrexa-Worker-Token"] = worker_token
    if worker_url:
        try:
            response = requests.post(
                f"{worker_url}/install",
                json={"package": package, "manager": manager, "project_id": project_id or "default"},
                timeout=20,
                headers=worker_headers,
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"Isolated package worker is unavailable: {exc}") from exc
        if response.status_code >= 400:
            raise RuntimeError(response.json().get("detail", "Package worker rejected the request."))
        return response.json()
    if manager not in ("python", "npm"):
        raise ValueError("Unsupported package manager.")
    validated = validate_npm_package_spec(package) if manager == "npm" else validate_package_spec(package)
    if not _install_lock.acquire(blocking=False):
        raise RuntimeError("Another package installation is already running.")
    job_id = uuid.uuid4().hex
    with _jobs_lock:
        _jobs[job_id] = {
            "install_id": job_id,
            "package": validated,
            "manager": manager,
            "project_id": _safe_project_id(project_id),
            "status": "queued",
            "logs": [],
            "log_bytes": 0,
            "logs_truncated": False,
            "exit_code": None,
            "created_at": time.time(),
            "completed_at": None,
        }
    try:
        thread = threading.Thread(target=_run_install, args=(job_id, validated, manager, project_id), daemon=True)
        thread.start()
    except Exception:
        with _jobs_lock:
            _jobs.pop(job_id, None)
        _install_lock.release()
        raise
    return {"install_id": job_id, "package": validated, "status": "queued"}


def get_package_install(install_id: str) -> Optional[Dict[str, Any]]:
    worker_url = (os.environ.get("CALDREXA_PACKAGE_WORKER_URL") or "").strip().rstrip("/")
    worker_headers = {}
    worker_token = os.environ.get("CALDREXA_PACKAGE_WORKER_TOKEN", "").strip()
    if worker_token:
        worker_headers["X-Caldrexa-Worker-Token"] = worker_token
    if worker_url:
        try:
            response = requests.get(f"{worker_url}/install/{install_id}", timeout=15, headers=worker_headers)
        except requests.RequestException as exc:
            raise RuntimeError(f"Isolated package worker is unavailable: {exc}") from exc
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise RuntimeError(response.json().get("detail", "Package worker status failed."))
        return response.json()
    with _jobs_lock:
        job = _jobs.get(install_id)
        if not job:
            return None
        return {
            "install_id": job["install_id"],
            "package": job["package"],
            "manager": job["manager"],
            "project_id": job.get("project_id", "default"),
            "status": job["status"],
            "logs": list(job.get("logs") or []),
            "exit_code": job.get("exit_code"),
            "error": job.get("error"),
        }


_IMPORT_TO_PYPI = {
    "PIL": "Pillow",
    "cv2": "opencv-python",
    "sklearn": "scikit-learn",
    "yaml": "PyYAML",
    "bs4": "beautifulsoup4",
}

_AUTO_INSTALL_ALLOWLIST = {
    "rasterio",
    "geopandas",
    "shapely",
    "pyproj",
    "pyogrio",
    "numpy",
    "pandas",
    "scipy",
    "Pillow",
    "requests",
    "matplotlib",
    "networkx",
}


def load_project_packages(project_id: Optional[str]) -> None:
    """Ensure Caldrexa's project-scoped or user-scoped Python packages are importable."""
    load_user_packages()
    if not getattr(sys, "frozen", False) and project_id:
        venv_dir = project_environment_root(project_id) / "python-venv"
        site_dir = venv_dir / (
            "Lib/site-packages"
            if os.name == "nt"
            else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
        )
        if site_dir.is_dir():
            site_str = str(site_dir)
            if site_str not in sys.path:
                sys.path.append(site_str)
            if os.name == "nt" and hasattr(os, "add_dll_directory"):
                for dll_dir in site_dir.glob("*.libs"):
                    dll_path = str(dll_dir)
                    if dll_path not in _registered_dll_dirs:
                        _dll_directory_handles.append(os.add_dll_directory(dll_path))
                        _registered_dll_dirs.add(dll_path)
    importlib.invalidate_caches()


def module_to_pypi_package(module_name: str) -> str:
    top_level = str(module_name or "").strip().split(".", 1)[0]
    return _IMPORT_TO_PYPI.get(top_level, top_level)


def ensure_package_installed(
    package: str,
    project_id: Optional[str] = None,
    timeout_seconds: int = 180,
) -> Dict[str, Any]:
    """Install a missing Python package into Caldrexa's isolated environment and load it."""
    load_project_packages(project_id)
    validated = validate_package_spec(package)
    pkg_name = re.split(r"[=<>!~\[]", validated, maxsplit=1)[0].strip()
    import_name = next((k for k, v in _IMPORT_TO_PYPI.items() if v.lower() == pkg_name.lower()), pkg_name)
    if importlib.util.find_spec(import_name) is not None:
        return {"ok": True, "package": validated, "status": "already_installed", "message": f"{validated} is already installed."}

    started = start_package_install(validated, manager="python", project_id=project_id)
    install_id = started["install_id"]
    deadline = time.time() + max(10, int(timeout_seconds))
    last_status = started.get("status", "queued")
    while time.time() < deadline:
        job = get_package_install(install_id)
        if not job:
            return {"ok": False, "package": validated, "status": "failed", "message": "Install job disappeared."}
        last_status = job.get("status", "queued")
        if last_status == "succeeded":
            load_project_packages(project_id)
            return {"ok": True, "package": validated, "status": "succeeded", "message": f"Installed {validated}."}
        if last_status == "failed":
            tail = " | ".join((job.get("logs") or [])[-3:])
            return {"ok": False, "package": validated, "status": "failed", "message": tail or f"Failed to install {validated}."}
        time.sleep(0.5)
    return {"ok": False, "package": validated, "status": last_status, "message": f"Timed out installing {validated}."}


def ensure_workflow_packages(nodes: List[Dict[str, Any]], project_id: Optional[str] = None) -> List[str]:
    """Check synthesized workflow nodes for required Python packages and install any missing ones."""
    load_project_packages(project_id)
    required_pkgs: List[str] = []
    seen = set()

    def _add(pkg: str) -> None:
        if pkg and pkg not in seen:
            seen.add(pkg)
            required_pkgs.append(pkg)

    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else node
        ntype = str(node.get("type") or data.get("node_type") or "").lower()
        cfg = data.get("config") if isinstance(data.get("config"), dict) else {}
        if ntype == "replicate_sam3":
            _add("rasterio")
        elif ntype == "data_source":
            src = str(cfg.get("source") or "").lower()
            if src in ("esri_world_imagery", "planetary_computer", "sentinel", "dem", "copernicus_dem"):
                _add("rasterio")
        elif ntype == "python_process":
            code = str(cfg.get("code") or data.get("generated_code") or "")
            for mod in re.findall(r"^\s*(?:import|from)\s+([A-Za-z_][A-Za-z0-9_]*)", code, flags=re.MULTILINE):
                pkg = module_to_pypi_package(mod)
                if pkg in _AUTO_INSTALL_ALLOWLIST:
                    _add(pkg)

    installed: List[str] = []
    for pkg in required_pkgs:
        import_name = next((k for k, v in _IMPORT_TO_PYPI.items() if v.lower() == pkg.lower()), pkg)
        if importlib.util.find_spec(import_name) is not None:
            continue
        try:
            res = ensure_package_installed(pkg, project_id=project_id, timeout_seconds=180)
            if res.get("ok"):
                installed.append(pkg)
        except Exception:
            pass
    return installed
