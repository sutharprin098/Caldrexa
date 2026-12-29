# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Static policy and hardened isolated subprocess execution for user/LLM Python nodes."""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional


class CodePolicyError(ValueError):
    pass


class IsolatedExecutionError(RuntimeError):
    def __init__(
        self,
        message: str,
        logs: Optional[List[Dict[str, Any]]] = None,
        error_type: str = "",
        remote_traceback: str = "",
    ):
        super().__init__(message)
        self.logs: List[Dict[str, Any]] = list(logs or [])
        self.error_type = error_type
        self.remote_traceback = remote_traceback


_BLOCKED_IMPORTS = {
    "subprocess", "ctypes", "multiprocessing", "socket", "signal",
    "resource", "pickle", "marshal", "shutil", "importlib",
}
_BLOCKED_CALLS = {
    "eval", "exec", "compile", "__import__", "breakpoint",
    "getattr", "setattr", "delattr", "vars", "globals", "locals", "type",
}
_BLOCKED_OS_CALLS = {"system", "popen", "remove", "unlink", "rmdir", "rename", "replace", "execv", "execl", "spawnl"}
_SAFE_IMPORTS = {
    "json", "math", "statistics", "datetime", "collections", "re",
    "itertools", "functools", "operator", "decimal", "fractions", "random", "time",
}
_SCIENTIFIC_IMPORTS = {
    "numpy", "pandas", "geopandas", "shapely", "rasterio", "pyproj",
    "scipy", "sklearn", "xarray", "PIL", "matplotlib", "skimage",
    "pystac", "pystac_client", "planetary_computer", "pyogrio", "pyarrow",
    "os", "pathlib", "io", "csv", "tempfile",
}
_FORBIDDEN_ATTRS = {
    "__class__", "__base__", "__bases__", "__mro__", "__subclasses__",
    "__globals__", "__closure__", "__builtins__", "__dict__", "__import__",
    "__code__", "__func__", "__self__", "cell_contents", "func_globals",
}
_RESULT_SENTINEL = "__CALDREXA_RESULT_JSON__:"


def _allowed_imports(extra: Optional[list] = None, scientific_mode: bool = False) -> set:
    configured = {str(item).split(".", 1)[0].strip() for item in (extra or []) if str(item).strip()}
    configured.update({item.strip().split(".", 1)[0] for item in os.environ.get("CALDREXA_ALLOWED_IMPORTS", "").split(",") if item.strip()})
    allowed = _SAFE_IMPORTS | configured
    if scientific_mode:
        allowed |= _SCIENTIFIC_IMPORTS
    return allowed


def validate_user_code(
    source: str,
    allowed_imports: Optional[list] = None,
    scientific_mode: bool = False,
) -> None:
    try:
        tree = ast.parse(str(source or ""), mode="exec")
    except SyntaxError as exc:
        raise CodePolicyError(f"Python code is invalid: {exc.msg}") from exc
    allowed = _allowed_imports(allowed_imports, scientific_mode=scientific_mode)
    # In scientific_mode, explicitly allow safe scientific os/pathlib usage (still blocking destructive os calls).
    blocked_imports = _BLOCKED_IMPORTS
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name.split(".", 1)[0] for alias in node.names]
            blocked = next((name for name in names if name in blocked_imports or name not in allowed), None)
            if blocked:
                raise CodePolicyError(f"Import '{blocked}' is not allowed in isolated workflow code")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root in blocked_imports or root not in allowed:
                raise CodePolicyError(f"Import '{root}' is not allowed in isolated workflow code")
        elif isinstance(node, ast.Attribute):
            if node.attr in _FORBIDDEN_ATTRS:
                raise CodePolicyError(f"Access to attribute '{node.attr}' is not allowed in isolated workflow code")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _BLOCKED_CALLS:
                raise CodePolicyError(f"Call '{node.func.id}' is not allowed in a workflow node")
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "os" and node.func.attr in _BLOCKED_OS_CALLS:
                    raise CodePolicyError(f"os.{node.func.attr} is not allowed in workflow node")


def _sanitized_env(work_dir: Optional[str] = None) -> Dict[str, str]:
    keep_keys = (
        "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
        "TEMP", "TMP", "HOME", "USERPROFILE", "LOCALAPPDATA",
        "GDAL_DATA", "PROJ_LIB", "PROJ_DATA", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE",
    )
    env = {k: os.environ[k] for k in keep_keys if k in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONNOUSERSITE"] = "0"
    if work_dir:
        env["CALDREXA_PROJECT_DIR"] = str(work_dir)
    return env


def execute_isolated_python(
    source: str,
    inputs: Optional[Dict[str, Any]] = None,
    config: Optional[Dict[str, Any]] = None,
    user_files: Optional[list] = None,
    timeout_seconds: float = 20.0,
    work_dir: Optional[str] = None,
    allowed_imports: Optional[list] = None,
    package_paths: Optional[list] = None,
    scientific_mode: bool = False,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Execute custom node code in a short-lived isolated subprocess with sanitized env and sentinel framing."""
    validate_user_code(source, allowed_imports=allowed_imports, scientific_mode=scientific_mode)
    timeout = max(1.0, min(float(timeout_seconds or 20), 300.0))
    wrapper = r'''import builtins, inspect, json, sys, traceback
SENTINEL = "__CALDREXA_RESULT_JSON__:"
payload = json.loads(sys.stdin.read())
allowed = set(payload.get("allowed_imports") or [])
scientific_mode = bool(payload.get("scientific_mode"))
for path in payload.get("package_paths") or []:
    if isinstance(path, str) and path and path not in sys.path:
        sys.path.insert(0, path)

def _make_safe_importer():
    _orig = builtins.__import__
    def _imp(name, globals=None, locals=None, fromlist=(), level=0):
        root = str(name).split(".", 1)[0]
        if root not in allowed:
            raise ImportError("Import is not allowed in isolated workflow code: " + root)
        return _orig(name, globals, locals, fromlist, level)
    return _imp

safe_builtins = dict(builtins.__dict__)
safe_builtins["__import__"] = _make_safe_importer()
blocked_builtins = ["exec", "eval", "compile", "input", "breakpoint", "vars", "globals", "locals"]
if not scientific_mode:
    blocked_builtins.append("open")
else:
    _orig_open = builtins.open
    _allowed_roots = [p for p in (payload.get("allowed_fs_roots") or []) if p]
    _blocked_names = {"secrets.vault.json", ".vault.key", ".env", "secrets.json", "credentials.json"}
    def _safe_open(file, mode="r", *args, **kwargs):
        import os as _os
        target = _os.path.realpath(str(file))
        if _os.path.basename(target).lower() in _blocked_names:
            raise PermissionError("Access to secret/credential files is blocked in sandbox.")
        if _allowed_roots and not any(_os.path.commonpath([target, r]) == r for r in _allowed_roots):
            raise PermissionError("File access outside allowed project/data workspace is blocked in sandbox.")
        return _orig_open(file, mode, *args, **kwargs)
    safe_builtins["open"] = _safe_open
for name in blocked_builtins:
    safe_builtins.pop(name, None)

logs = []
class _LogStream:
    def __init__(self, level):
        self.level = level
        self._buf = ""
    def write(self, text):
        self._buf += str(text)
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line != "":
                logs.append({"level": self.level, "message": line})
        return len(str(text))
    def flush(self):
        if self._buf != "":
            logs.append({"level": self.level, "message": self._buf})
            self._buf = ""

_orig_stdout = sys.stdout
_orig_stderr = sys.stderr
_out_stream = _LogStream("info")
_err_stream = _LogStream("error")

class Context:
    def log(self, message, level="info"):
        logs.append({"level": str(level), "message": str(message)})
    def is_cancelled(self):
        return False

namespace = {"__builtins__": safe_builtins}
try:
    sys.stdout = _out_stream
    sys.stderr = _err_stream
    exec(compile(payload["source"], "<isolated-workflow-node>", "exec"), namespace)
    fn = namespace.get("run") or namespace.get("main") or namespace.get("execute_node")
    if callable(fn):
        if fn.__name__ == "execute_node":
            value = fn(payload.get("inputs") or {}, payload.get("user_files") or [], payload.get("config") or {})
        else:
            sig = inspect.signature(fn)
            params = list(sig.parameters.values())
            has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
            positional = [p for p in params if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
            if has_varargs or len(positional) >= 3:
                value = fn(payload.get("inputs") or {}, payload.get("config") or {}, Context())
            elif len(positional) == 2:
                value = fn(payload.get("inputs") or {}, payload.get("config") or {})
            elif len(positional) == 1:
                value = fn(payload.get("inputs") or {})
            else:
                value = fn()
    elif "result" in namespace:
        value = namespace["result"]
    else:
        raise RuntimeError("Workflow code must define run(), main(), or execute_node()")
    _out_stream.flush()
    _err_stream.flush()
    sys.stdout = _orig_stdout
    sys.stderr = _orig_stderr
    _orig_stdout.write("\n" + SENTINEL + json.dumps({"ok": True, "result": value, "logs": logs}, default=str) + "\n")
    _orig_stdout.flush()
except Exception as exc:
    _out_stream.flush()
    _err_stream.flush()
    sys.stdout = _orig_stdout
    sys.stderr = _orig_stderr
    _orig_stdout.write("\n" + SENTINEL + json.dumps({"ok": False, "error": str(exc), "error_type": type(exc).__name__, "traceback": traceback.format_exc(), "logs": logs}) + "\n")
    _orig_stdout.flush()
'''
    managed_root = os.path.realpath(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data"))
    work_root = os.path.realpath(work_dir) if work_dir and os.path.isdir(work_dir) else managed_root
    safe_paths: List[str] = []
    for raw_path in list(package_paths or []):
        candidate = os.path.realpath(str(raw_path))
        if not (candidate == managed_root or candidate.startswith(managed_root + os.sep) or candidate == work_root or candidate.startswith(work_root + os.sep)):
            raise CodePolicyError("Package paths must remain inside Caldrexa managed storage")
        safe_paths.append(candidate)

    # Strip secrets from config forwarded into isolated subprocess.
    sanitized_config = {
        k: v for k, v in (config or {}).items()
        if not any(tok in k.lower() for tok in ("secret", "api_key", "token", "password"))
    }
    allowed_fs_roots = [managed_root, work_root]
    for uf in (user_files or []):
        if isinstance(uf, str) and uf.strip():
            allowed_fs_roots.append(os.path.realpath(os.path.dirname(uf) if os.path.isfile(uf) else uf))
    payload = json.dumps(
        {
            "source": str(source),
            "inputs": inputs or {},
            "config": sanitized_config,
            "user_files": user_files or [],
            "allowed_imports": sorted(_allowed_imports(allowed_imports, scientific_mode=scientific_mode)),
            "package_paths": safe_paths,
            "allowed_fs_roots": allowed_fs_roots,
            "scientific_mode": bool(scientific_mode),
        },
        default=str,
    )
    cwd = work_dir if work_dir and os.path.isdir(work_dir) else None
    env = _sanitized_env(cwd)

    proc = subprocess.Popen(
        [sys.executable, "-I", "-c", wrapper],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
        env=env,
        encoding="utf-8",
        errors="replace",
    )
    stdout_chunks: List[str] = []
    stderr_chunks: List[str] = []

    def _reader(pipe, dest):
        try:
            dest.append(pipe.read())
        except Exception:
            pass

    t_out = threading.Thread(target=_reader, args=(proc.stdout, stdout_chunks), daemon=True)
    t_err = threading.Thread(target=_reader, args=(proc.stderr, stderr_chunks), daemon=True)
    t_out.start()
    t_err.start()
    try:
        if proc.stdin:
            proc.stdin.write(payload)
            proc.stdin.close()
    except BrokenPipeError:
        pass

    deadline = time.monotonic() + timeout
    while proc.poll() is None:
        if callable(cancel_check) and cancel_check():
            proc.kill()
            proc.wait(timeout=5)
            raise RuntimeError("Isolated workflow Python execution was cancelled")
        if time.monotonic() > deadline:
            proc.kill()
            proc.wait(timeout=5)
            raise TimeoutError(f"Workflow Python exceeded {timeout:g}s timeout")
        time.sleep(0.05)

    t_out.join(timeout=2)
    t_err.join(timeout=2)
    stdout = "".join(stdout_chunks)
    stderr = "".join(stderr_chunks)

    marker_idx = stdout.rfind(_RESULT_SENTINEL)
    if marker_idx == -1:
        raise RuntimeError((stderr or stdout or "isolated workflow exited without output").strip())
    json_line = stdout[marker_idx + len(_RESULT_SENTINEL):].splitlines()[0].strip()
    try:
        result = json.loads(json_line)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Isolated workflow returned invalid JSON") from exc
    from core.secrets_vault import redact_secrets
    if not result.get("ok"):
        raise IsolatedExecutionError(
            redact_secrets(result.get("error") or "Isolated workflow failed"),
            logs=redact_secrets(result.get("logs") or []),
            error_type=str(result.get("error_type") or ""),
            remote_traceback=redact_secrets(str(result.get("traceback") or "")),
        )
    result["logs"] = redact_secrets(result.get("logs") or [])
    return result
