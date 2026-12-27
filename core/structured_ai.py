# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Small, strict helpers for provider responses that claim to be JSON."""

import json
from typing import Any, Callable, Optional


def parse_json_document(raw: Any) -> Any:
    """Decode the first complete JSON document without greedy regex extraction."""
    if isinstance(raw, (dict, list)):
        return raw
    text = str(raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char not in "[{":
            continue
        try:
            value, end = decoder.raw_decode(text[index:])
            if text[index + end:].strip().strip("`").strip():
                continue
            return value
        except json.JSONDecodeError:
            continue
    raise ValueError("AI response did not contain one complete JSON document")


def validated_json(raw: Any, validator: Optional[Callable[[Any], Any]] = None) -> Any:
    value = parse_json_document(raw)
    if validator is not None:
        value = validator(value)
    return value
