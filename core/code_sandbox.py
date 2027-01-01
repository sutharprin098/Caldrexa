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


_SENSITIVE_PAYLOAD_FIELDS = ("secret", "api_key", "apikey", "token", "password", "credential", "authorization")


def _sandbox_safe_payload(value: Any) -> Any:
    """Remove credential-shaped fields recursively before code enters the child process."""
    if isinstance(value, dict):
        return {
            str(key): _sandbox_safe_payload(item)
            for key, item in value.items()
            if not any(marker in str(key).lower() for marker in _SENSITIVE_PAYLOAD_FIELDS)
        }
    if isinstance(value, (list, tuple)):
        return [_sandbox_safe_payload(item) for item in value]
    if isinstance(value, str):
        return value
    return value


_BLOCKED_IMPORTS = {
    "subprocess", "ctypes", "multiprocessing", "socket", "signal",
    "resource", "pickle", "marshal", "shutil", "importlib",
}
_BLOCKED_CALLS = {
    "eval", "exec", "compile", "__import__", "breakpoint",
    "getattr", "setattr", "delattr", "vars", "globals", "locals", "type",
}
_BLOCKED_OS_CALLS = {
    "system", "popen", "remove", "unlink", "rmdir", "rename", "replace",
    "execv", "execl", "spawnl", "stat", "lstat", "access", "listdir", "scandir", "readlink",
}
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
    os_aliases = {
        alias.asname or alias.name.split(".", 1)[0]
        for item in ast.walk(tree) if isinstance(item, ast.Import)
        for alias in item.names if alias.name.split(".", 1)[0] == "os"
    }
    # In scientific_mode, explicitly allow safe scientific os/pathlib usage (still blocking destructive os calls).
    blocked_imports = _BLOCKED_IMPORTS
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name == "PIL.ImageMath" for alias in node.names):
                raise CodePolicyError("PIL.ImageMath is temporarily blocked because the installed Pillow release has an upstream integer-division vulnerability")
            names = [alias.name.split(".", 1)[0] for alias in node.names]
            blocked = next((name for name in names if name in blocked_imports or name not in allowed), None)
            if blocked:
                raise CodePolicyError(f"Import '{blocked}' is not allowed in isolated workflow code")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root in blocked_imports or root not in allowed:
                raise CodePolicyError(f"Import '{root}' is not allowed in isolated workflow code")
            if (node.module or "") == "PIL.ImageMath" or (node.module or "").startswith("PIL") and any(alias.name == "ImageMath" for alias in node.names):
                raise CodePolicyError("PIL.ImageMath is temporarily blocked because the installed Pillow release has an upstream integer-division vulnerability")
            if root == "os" and any(alias.name in _BLOCKED_OS_CALLS for alias in node.names):
                raise CodePolicyError("Direct filesystem inspection through os is not allowed in workflow code")
        elif isinstance(node, ast.Attribute):
            if node.attr in _FORBIDDEN_ATTRS:
                raise CodePolicyError(f"Access to attribute '{node.attr}' is not allowed in isolated workflow code")
            if node.attr == "ImageMath":
                raise CodePolicyError("PIL.ImageMath is temporarily blocked because the installed Pillow release has an upstream integer-division vulnerability")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _BLOCKED_CALLS:
                raise CodePolicyError(f"Call '{node.func.id}' is not allowed in a workflow node")
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                if node.func.value.id in os_aliases and node.func.attr in _BLOCKED_OS_CALLS:
                    raise CodePolicyError(f"os.{node.func.attr} is not allowed in workflow node")
            if (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "path"
                and isinstance(node.func.value.value, ast.Name)
                and node.func.value.value.id in os_aliases
                and node.func.attr in {"exists", "isfile", "isdir", "getsize", "getmtime", "getatime", "getctime"}
            ):
                raise CodePolicyError("Filesystem metadata inspection through os.path is not allowed in workflow code")


def _sanitized_env(work_dir: Optional[str] = None) -> Dict[str, str]:
    keep_keys = (
        "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
        "TEMP", "TMP", "HOME", "USERPROFILE", "LOCALAPPDATA",
        "GDAL_DATA", "PROJ_LIB", "PROJ_DATA", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE",
    )
    env = {k: os.environ[k] for k in keep_keys if k in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONNOUSERSITE"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if work_dir:
        env["CALDREXA_PROJECT_DIR"] = str(work_dir)
        env["TEMP"] = str(work_dir)
        env["TMP"] = str(work_dir)
    return env


def _bounded_limit(value: Optional[int], env_name: str, default: int, minimum: int, maximum: int) -> int:
    raw: Any = value if value is not None else os.environ.get(env_name, "")
    try:
        number = int(raw) if str(raw).strip() else default
    except (TypeError, ValueError):
        number = default
    return max(minimum, min(number, maximum))


def execute_isolated_python(
    source: str,
    inputs: Optional[Dict[str, Any]] = None,
    config: Optional[Dict[str, Any]] = None,
    user_files: Optional[list] = None,
    timeout_seconds: float = 20.0,
    work_dir: Optional[str] = None,
    memory_limit_mb: Optional[int] = None,
    cpu_limit_seconds: Optional[int] = None,
    output_limit_bytes: Optional[int] = None,
    allowed_imports: Optional[list] = None,
    package_paths: Optional[list] = None,
    scientific_mode: bool = False,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Execute custom node code in a short-lived isolated subprocess with sanitized env and sentinel framing."""
    validate_user_code(source, allowed_imports=allowed_imports, scientific_mode=scientific_mode)
    timeout = max(1.0, min(float(timeout_seconds or 20), 300.0))
    memory_limit_mb = _bounded_limit(memory_limit_mb, "CALDREXA_SANDBOX_MEMORY_MB", 2048, 128, 8192)
    cpu_limit_seconds = _bounded_limit(cpu_limit_seconds, "CALDREXA_SANDBOX_CPU_SECONDS", 120, 1, 300)
    output_limit_bytes = _bounded_limit(output_limit_bytes, "CALDREXA_SANDBOX_OUTPUT_BYTES", 8_388_608, 65_536, 67_108_864)
    wrapper = r'''import builtins, inspect, json, sys, traceback
SENTINEL = "__CALDREXA_RESULT_JSON__:"
payload = json.loads(sys.stdin.read())
allowed = set(payload.get("allowed_imports") or [])
scientific_mode = bool(payload.get("scientific_mode"))
import os as _os
import pathlib as _pathlib
project_roots = [_os.path.realpath(p) for p in (payload.get("allowed_fs_roots") or []) if p]
package_roots = [_os.path.realpath(p) for p in sys.path if p and _os.path.isdir(p)]
read_roots = project_roots + package_roots
blocked_names = {"secrets.vault.json", ".vault.key", ".env", "secrets.json", "credentials.json"}

def _inside(path, roots):
    try:
        target = _os.path.realpath(_os.fsdecode(_os.fspath(path)))
    except (TypeError, ValueError, OSError):
        return False
    for root in roots:
        try:
            if _os.path.commonpath([target, root]) == root:
                return True
        except (ValueError, OSError):
            pass
    return False

def _check_file_path(path, *, write=False):
    if isinstance(path, int):
        raise PermissionError("Access through inherited file descriptors is blocked in sandbox.")
    try:
        target = _os.path.realpath(_os.fsdecode(_os.fspath(path)))
    except (TypeError, ValueError, OSError):
        raise PermissionError("Unrecognized filesystem path is blocked in sandbox.")
    components = {part.lower() for part in target.replace("\\", "/").split("/")}
    if components & blocked_names:
        raise PermissionError("Access to secret/credential files is blocked in sandbox.")
    roots = project_roots if write else read_roots
    if not _inside(target, roots):
        raise PermissionError("File access outside allowed project/data workspace is blocked in sandbox.")

def _audit(event, args):
    if event.startswith("socket."):
        raise PermissionError("Network access is blocked in isolated workflow code.")
    if event in {"subprocess.Popen", "os.system", "os.fork", "os.forkpty", "os.posix_spawn", "os.spawn", "os.exec"}:
        raise PermissionError("Process creation is blocked in isolated workflow code.")
    if event == "open":
        path = args[0] if args else None
        mode = str(args[1] or "") if len(args) > 1 else ""
        flags = args[2] if len(args) > 2 else 0
        write = any(flag in mode for flag in "wax+")
        try:
            write = write or bool(flags & (_os.O_WRONLY | _os.O_RDWR | _os.O_CREAT | _os.O_TRUNC | _os.O_APPEND))
        except (TypeError, AttributeError):
            pass
        _check_file_path(path, write=write)
    elif event in {"os.listdir", "os.scandir", "os.stat", "os.lstat", "os.access", "os.readlink"} and args:
        _check_file_path(args[0])
    elif event in {"os.remove", "os.unlink", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.truncate"} and args:
        _check_file_path(args[0], write=True)
    elif event in {"os.rename", "os.replace", "os.link", "os.symlink"}:
        for path in args[:2]:
            _check_file_path(path, write=True)

sys.addaudithook(_audit)
_path_read_methods = {
    "open", "read_bytes", "read_text", "stat", "lstat", "exists", "is_file", "is_dir",
    "iterdir", "glob", "rglob", "resolve", "samefile",
}
_path_write_methods = {
    "write_bytes", "write_text", "mkdir", "touch", "unlink", "rename", "replace", "rmdir",
    "chmod", "symlink_to", "hardlink_to",
}
for _method_name in _path_read_methods | _path_write_methods:
    _original_method = getattr(_pathlib.Path, _method_name, None)
    if _original_method is None:
        continue
    def _guard_path_method(method_name, original):
        def _guarded(self, *args, **kwargs):
            writing = method_name in _path_write_methods
            if method_name == "open":
                mode = str(args[0] if args else kwargs.get("mode", "r"))
                writing = any(flag in mode for flag in "wax+")
            _check_file_path(self, write=writing)
            if method_name == "samefile" and args:
                _check_file_path(args[0])
            if method_name in {"rename", "replace", "symlink_to", "hardlink_to"} and args:
                _check_file_path(args[0], write=True)
            return original(self, *args, **kwargs)
        return _guarded
    setattr(_pathlib.Path, _method_name, _guard_path_method(_method_name, _original_method))

def _guard_local_resource(value):
    if not isinstance(value, (str, bytes, _os.PathLike)):
        return
    resource = _os.fsdecode(_os.fspath(value)).strip().lower()
    if "://" in resource or resource.startswith(("/vsi", "vsicurl", "vsis3", "vsigs", "vsiaz", "vsioss")):
        raise PermissionError("Network access is blocked in isolated workflow code; retrieve remote data through a Data Node.")

def _harden_module(root, module):
    guarded = {
        "rasterio": {"open": (0, "fp")},
        "fiona": {"open": (0, "fp")},
        "geopandas": {"read_file": (0, "filename"), "to_file": (1, "filename")},
        "pyogrio": {"read_dataframe": (0, "path_or_buffer"), "read_arrow": (0, "path_or_buffer")},
        "xarray": {"open_dataset": (0, "filename_or_obj"), "open_dataarray": (0, "filename_or_obj"), "open_mfdataset": (0, "paths")},
    }.get(root, {})
    for function_name, (position, keyword) in guarded.items():
        original_function = getattr(module, function_name, None)
        if not callable(original_function):
            continue
        def _wrap(function, arg_position, arg_name):
            def _local_only(*args, **kwargs):
                value = args[arg_position] if len(args) > arg_position else kwargs.get(arg_name)
                if isinstance(value, (list, tuple)):
                    for item in value:
                        _guard_local_resource(item)
                else:
                    _guard_local_resource(value)
                return function(*args, **kwargs)
            return _local_only
        setattr(module, function_name, _wrap(original_function, position, keyword))
    if root == "geopandas" and hasattr(module, "GeoDataFrame"):
        original_to_file = getattr(module.GeoDataFrame, "to_file", None)
        if callable(original_to_file):
            def _local_only_to_file(self, filename, *args, **kwargs):
                _guard_local_resource(filename)
                return original_to_file(self, filename, *args, **kwargs)
            module.GeoDataFrame.to_file = _local_only_to_file

for path in payload.get("package_paths") or []:
    if isinstance(path, str) and path and path not in sys.path:
        sys.path.insert(0, path)

def _make_safe_importer():
    _orig = builtins.__import__
    def _imp(name, globals=None, locals=None, fromlist=(), level=0):
        root = str(name).split(".", 1)[0]
        if root not in allowed:
            raise ImportError("Import is not allowed in isolated workflow code: " + root)
        if str(name) == "pyarrow.fs" or (root == "pyarrow" and "fs" in (fromlist or ())):
            raise ImportError("Remote filesystem access is not allowed in isolated workflow code")
        module = _orig(name, globals, locals, fromlist, level)
        _harden_module(root, sys.modules.get(root, module))
        return module
    return _imp

safe_builtins = dict(builtins.__dict__)
safe_builtins["__import__"] = _make_safe_importer()
blocked_builtins = ["exec", "eval", "compile", "input", "breakpoint", "vars", "globals", "locals"]
if not scientific_mode:
    blocked_builtins.append("open")
else:
    _orig_open = builtins.open
    def _safe_open(file, mode="r", *args, **kwargs):
        _check_file_path(file, write=any(flag in str(mode) for flag in "wax+"))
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
    from core.secrets_vault import redact_secrets
    sanitized_config = redact_secrets(_sandbox_safe_payload(config or {}))
    sanitized_inputs = redact_secrets(_sandbox_safe_payload(inputs or {}))
    allowed_fs_roots = [managed_root, work_root]
    for uf in (user_files or []):
        if isinstance(uf, str) and uf.strip():
            allowed_fs_roots.append(os.path.realpath(os.path.dirname(uf) if os.path.isfile(uf) else uf))
    payload = json.dumps(
        {
            "source": str(source),
            "inputs": sanitized_inputs,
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
    output_limit_exceeded = threading.Event()

    def _reader(pipe, dest):
        try:
            chunks: List[str] = []
            total = 0
            while True:
                chunk = pipe.read(65536)
                if not chunk:
                    break
                total += len(chunk.encode("utf-8", "replace"))
                if total > output_limit_bytes:
                    output_limit_exceeded.set()
                    break
                chunks.append(chunk)
            dest.append("".join(chunks))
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
    limit_error = ""
    try:
        import psutil
        child_process = psutil.Process(proc.pid)
    except Exception as exc:
        proc.kill()
        proc.wait(timeout=5)
        raise RuntimeError("Process resource monitoring is unavailable for isolated workflow execution") from exc

    def _process_tree():
        """Return the launcher and its descendants (Windows venvs use a launcher child)."""
        try:
            return [child_process, *child_process.children(recursive=True)]
        except psutil.NoSuchProcess:
            return []

    def _kill_process_tree():
        try:
            descendants = child_process.children(recursive=True)
        except psutil.Error:
            descendants = []
        for descendant in reversed(descendants):
            try:
                descendant.kill()
            except psutil.Error:
                pass
        try:
            child_process.kill()
        except psutil.Error:
            pass
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    while proc.poll() is None:
        if callable(cancel_check) and cancel_check():
            _kill_process_tree()
            limit_error = "Isolated workflow Python execution was cancelled"
            break
        if time.monotonic() > deadline:
            _kill_process_tree()
            limit_error = f"Workflow Python exceeded {timeout:g}s timeout"
            break
        if output_limit_exceeded.is_set():
            _kill_process_tree()
            limit_error = f"Workflow Python exceeded the {output_limit_bytes}-byte output limit"
            break
        try:
            processes = _process_tree()
            memory_bytes = sum(process.memory_info().rss for process in processes)
            cpu_seconds = sum(
                float(cpu.user + cpu.system)
                for process in processes
                for cpu in (process.cpu_times(),)
            )
            if memory_bytes > memory_limit_mb * 1024 * 1024:
                _kill_process_tree()
                limit_error = f"Workflow Python exceeded the {memory_limit_mb} MiB memory limit"
                break
            if cpu_seconds > cpu_limit_seconds:
                _kill_process_tree()
                limit_error = f"Workflow Python exceeded the {cpu_limit_seconds}s CPU limit"
                break
        except psutil.NoSuchProcess:
            break
        except psutil.Error as exc:
            _kill_process_tree()
            raise RuntimeError("Process resource monitoring failed for isolated workflow execution") from exc
        time.sleep(0.05)

    t_out.join(timeout=2)
    t_err.join(timeout=2)
    if limit_error:
        raise RuntimeError(limit_error)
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
