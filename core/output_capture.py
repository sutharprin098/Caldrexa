# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Capture node output per thread without redirecting other workers' output."""
from __future__ import annotations

import contextlib
import sys
import threading


_lock = threading.RLock()
_local = threading.local()
_streams = {}


class _ThreadStream:
    def __init__(self, name, original):
        self.name = name
        self.original = original

    def _target(self):
        stacks = getattr(_local, "stacks", {})
        stack = stacks.get(self.name, ())
        return stack[-1] if stack else self.original

    def write(self, value):
        return self._target().write(value)

    def flush(self):
        return self._target().flush()

    def __getattr__(self, name):
        return getattr(self._target(), name)


@contextlib.contextmanager
def capture_thread_output(stdout, stderr):
    """Route the calling thread's stdout/stderr to the supplied streams.

    Concurrent captures share a proxy but keep distinct, nestable targets.
    Other threads continue writing to the streams that were active on entry.
    """
    targets = {"stdout": stdout, "stderr": stderr}
    with _lock:
        stacks = getattr(_local, "stacks", None)
        if stacks is None:
            stacks = _local.stacks = {}
        for name, target in targets.items():
            state = _streams.get(name)
            if state is None:
                original = getattr(sys, name)
                state = {"proxy": _ThreadStream(name, original), "active": 0}
                _streams[name] = state
                setattr(sys, name, state["proxy"])
            state["active"] += 1
            stacks.setdefault(name, []).append(target)
    try:
        yield
    finally:
        with _lock:
            for name in targets:
                stacks[name].pop()
                state = _streams[name]
                state["active"] -= 1
                if not state["active"]:
                    if getattr(sys, name) is state["proxy"]:
                        setattr(sys, name, state["proxy"].original)
                    del _streams[name]
