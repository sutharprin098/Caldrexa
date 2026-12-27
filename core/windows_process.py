# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Small cross-platform helpers for launching background worker processes.

Windows console applications can briefly flash a cmd window when only
CREATE_NO_WINDOW is supplied (notably npm.cmd and the Python launcher).  Keep
the complete startup configuration in one place so every node-side helper has
the same behaviour.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any, Dict


def hidden_process_kwargs() -> Dict[str, Any]:
    """Return subprocess kwargs that keep helper processes completely hidden."""
    if os.name != "nt":
        return {}

    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {
        "creationflags": subprocess.CREATE_NO_WINDOW,
        "startupinfo": startupinfo,
        # Prevent inherited console/std handles from making a child visible.
        "close_fds": True,
    }
