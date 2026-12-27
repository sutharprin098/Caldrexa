# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Automated copyright and proprietary license compliance checker for Caldrexa."""
from __future__ import annotations

import os
import subprocess
import sys

REQUIRED_LINES = (
    "Copyright © 2026 Caldrexa. All rights reserved.",
    "Proprietary and confidential software.",
    "Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.",
)

SOURCE_EXTENSIONS = {
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".html",
    ".htm",
    ".css",
    ".cs",
    ".ps1",
    ".sh",
    ".spec",
}

THIRD_PARTY_PREFIXES = (
    "services/gas/",
    "third_party/",
    "core/verigeo/upstream/",
)


def _tracked_files(root: str) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        capture_output=True,
        check=True,
    )
    return [p for p in result.stdout.decode("utf-8", errors="replace").split("\0") if p]


def is_first_party_source(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    if any(norm.startswith(prefix) for prefix in THIRD_PARTY_PREFIXES):
        return False
    _, ext = os.path.splitext(norm)
    return ext.lower() in SOURCE_EXTENSIONS


def check_repo(root: str) -> tuple[list[str], list[str]]:
    missing_headers: list[str] = []
    third_party_misclaimed: list[str] = []

    for required_doc in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        if not os.path.isfile(os.path.join(root, required_doc)):
            missing_headers.append(f"{required_doc} (missing required root file)")

    for rel in _tracked_files(root):
        norm = rel.replace("\\", "/")
        full = os.path.join(root, rel)
        if not os.path.isfile(full):
            continue
        try:
            with open(full, "r", encoding="utf-8") as fh:
                head = "".join(fh.readline() for _ in range(15))
        except (OSError, UnicodeDecodeError):
            continue

        if norm.startswith("services/gas/"):
            if "Caldrexa Inc." in head or "Copyright © 2026 Caldrexa" in head:
                third_party_misclaimed.append(norm)
            continue

        if is_first_party_source(norm):
            if not all(line in head for line in REQUIRED_LINES):
                missing_headers.append(norm)

    return missing_headers, third_party_misclaimed


def main() -> int:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    missing, misclaimed = check_repo(root)
    if missing:
        print("First-party files missing required Caldrexa proprietary copyright header:")
        for item in missing:
            print(f"  - {item}")
    if misclaimed:
        print("Third-party files in services/gas/ with erroneous Caldrexa copyright header:")
        for item in misclaimed:
            print(f"  - {item}")
    if missing or misclaimed:
        return 1
    print("Copyright & license compliance check: passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
