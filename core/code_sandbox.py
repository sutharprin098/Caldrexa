"""Static policy checks for user/LLM supplied Python node code.

This is a guardrail before execution, not a replacement for OS-level sandboxing.
Deployments handling untrusted tenants must run custom nodes in the isolated
worker service/container with network and filesystem restrictions.
"""
from __future__ import annotations

import ast


class CodePolicyError(ValueError):
    pass


_BLOCKED_IMPORTS = {"subprocess", "ctypes", "multiprocessing", "socket", "signal", "resource", "pickle", "marshal"}
_BLOCKED_CALLS = {"eval", "exec", "compile", "__import__", "breakpoint"}
_BLOCKED_OS_CALLS = {"system", "popen", "remove", "unlink", "rmdir", "rename", "replace"}


def validate_user_code(source: str) -> None:
    try:
        tree = ast.parse(str(source or ""), mode="exec")
    except SyntaxError as exc:
        raise CodePolicyError(f"Python code is invalid: {exc.msg}") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name.split(".", 1)[0] for alias in node.names]
            blocked = next((name for name in names if name in _BLOCKED_IMPORTS), None)
            if blocked:
                raise CodePolicyError(f"Import '{blocked}' is not allowed in a workflow node")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root in _BLOCKED_IMPORTS:
                raise CodePolicyError(f"Import '{root}' is not allowed in a workflow node")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _BLOCKED_CALLS:
                raise CodePolicyError(f"Call '{node.func.id}' is not allowed in a workflow node")
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "os" and node.func.attr in _BLOCKED_OS_CALLS:
                    raise CodePolicyError(f"os.{node.func.attr} is not allowed in a workflow node")
