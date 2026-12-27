# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Redact credential-shaped values before durable logging."""
from __future__ import annotations

import re


_PATTERNS = (
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)([?&](?:api[_-]?key|token|password|secret|access_token)=)[^&\s]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(api[_-]?key|token|password|secret|access_token)\s*[:=]\s*([^\s,;]+)"), r"\1=[REDACTED]"),
)


def redact_log_message(message: str) -> str:
    value = str(message or "")
    for pattern, replacement in _PATTERNS:
        value = pattern.sub(replacement, value)
    return value[:10000]
