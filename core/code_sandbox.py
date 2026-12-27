# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Static policy and bounded execution for user/LLM Python nodes."""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from typing import Any, Dict, Optional


class CodePolicyError(ValueError):
    pass


_BLOCKED_IMPORTS = {"subprocess", "ctypes", "multiprocessing", "socket", "signal", "resource", "pickle", "marshal"}
_BLOCKED_CALLS = {"eval", "exec", "compile", "__import__", "breakpoint"}
_BLOCKED_OS_CALLS = {"system", "popen", "remove", "unlink", "rmdir", "rename", "replace"}
_SAFE_IMPORTS = {"json", "math", "statistics", "datetime", "collections", "re", "itertools", "functools", "operator", "decimal", "fractions", "random", "time"}


def _allowed_imports(extra: Optional[list] = None) -> set:
    configured = {str(item).split(".", 1)[0].strip() for item in (extra or []) if str(item).strip()}
    configured.update({item.strip().split(".", 1)[0] for item in os.environ.get("CALDREXA_ALLOWED_IMPORTS", "").split(",") if item.strip()})
    return _SAFE_IMPORTS | configured


def validate_user_code(source: str, allowed_imports: Optional[list] = None) -> None:
    try:
        tree = ast.parse(str(source or ""), mode="exec")
    except SyntaxError as exc:
        raise CodePolicyError(f"Python code is invalid: {exc.msg}") from exc
    allowed = _allowed_imports(allowed_imports)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name.split(".", 1)[0] for alias in node.names]
            blocked = next((name for name in names if name in _BLOCKED_IMPORTS or name not in allowed), None)
            if blocked:
                raise CodePolicyError(f"Import '{blocked}' is not allowed in isolated workflow code")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root in _BLOCKED_IMPORTS or root not in allowed:
                raise CodePolicyError(f"Import '{root}' is not allowed in isolated workflow code")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _BLOCKED_CALLS:
                raise CodePolicyError(f"Call '{node.func.id}' is not allowed in a workflow node")
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "os" and node.func.attr in _BLOCKED_OS_CALLS:
                    raise CodePolicyError(f"os.{node.func.attr} is not allowed in workflow node")


def execute_isolated_python(source: str, inputs: Optional[Dict[str, Any]] = None, config: Optional[Dict[str, Any]] = None, user_files: Optional[list] = None, timeout_seconds: float = 20.0, work_dir: Optional[str] = None, allowed_imports: Optional[list] = None, package_paths: Optional[list] = None) -> Dict[str, Any]:
    """Execute custom node code in a short-lived process with a hard timeout."""
    validate_user_code(source, allowed_imports=allowed_imports)
    timeout = max(1.0, min(float(timeout_seconds or 20), 300.0))
    wrapper = r'''import builtins, json, sys, traceback
payload = json.loads(sys.stdin.read())
allowed = set(payload.get("allowed_imports") or [])
for path in payload.get("package_paths") or []:
    if isinstance(path, str) and path and path not in sys.path:
        sys.path.insert(0, path)
real_import = builtins.__import__
def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = str(name).split(".", 1)[0]
    if root not in allowed:
        raise ImportError("Import is not allowed in isolated workflow code: " + root)
    return real_import(name, globals, locals, fromlist, level)
safe_builtins = dict(builtins.__dict__)
safe_builtins["__import__"] = safe_import
for name in ("open", "exec", "eval", "compile", "input", "breakpoint"):
    safe_builtins.pop(name, None)
logs = []
class Context:
    def log(self, message, level="info"):
        logs.append({"level": str(level), "message": str(message)})
    def is_cancelled(self):
        return False
namespace = {"__builtins__": safe_builtins}
try:
    exec(compile(payload["source"], "<isolated-workflow-node>", "exec"), namespace)
    fn = namespace.get("run") or namespace.get("main") or namespace.get("execute_node")
    if not callable(fn):
        raise RuntimeError("Workflow code must define run(), main(), or execute_node()")
    if fn.__name__ == "execute_node":
        value = fn(payload.get("inputs") or {}, payload.get("user_files") or [], payload.get("config") or {})
    else:
        try:
            value = fn(payload.get("inputs") or {}, payload.get("config") or {}, Context())
        except TypeError:
            value = fn()
    print(json.dumps({"ok": True, "result": value, "logs": logs}, default=str))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc), "traceback": traceback.format_exc(), "logs": logs}))
'''
    managed_root = os.path.realpath(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data"))
    work_root = os.path.realpath(work_dir) if work_dir and os.path.isdir(work_dir) else managed_root
    safe_paths = []
    for raw_path in list(package_paths or []):
        candidate = os.path.realpath(str(raw_path))
        if not (candidate == managed_root or candidate.startswith(managed_root + os.sep) or candidate == work_root or candidate.startswith(work_root + os.sep)):
            raise CodePolicyError("Package paths must remain inside Caldrexa managed storage")
        safe_paths.append(candidate)
    package_paths = safe_paths
    payload = json.dumps({"source": str(source), "inputs": inputs or {}, "config": config or {}, "user_files": user_files or [], "allowed_imports": sorted(_allowed_imports(allowed_imports)), "package_paths": package_paths}, default=str)
    try:
        completed = subprocess.run([sys.executable, "-I", "-c", wrapper], input=payload, capture_output=True, text=True, cwd=work_dir if work_dir and os.path.isdir(work_dir) else None, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"Workflow Python exceeded {timeout:g}s timeout") from exc
    lines = (completed.stdout or "").strip().splitlines()
    if not lines:
        raise RuntimeError((completed.stderr or "isolated workflow exited without output").strip())
    try:
        result = json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise RuntimeError("Isolated workflow returned invalid JSON") from exc
    if not result.get("ok"):
        raise RuntimeError(result.get("error") or "Isolated workflow failed")
    return result
