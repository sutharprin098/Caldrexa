# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Run lightweight repository security gates.

The scanner intentionally checks tracked text files only. Dependency scanning
is delegated to pip-audit when installed so the result reflects the active
environment rather than a stale hand-maintained database.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys


SECRET_PATTERNS = [
    re.compile(r"(?i)(aws_secret_access_key|private_key|client_secret)\s*[:=]\s*['\"][^'\"]{12,}"),
    re.compile(r"(?i)(api[_-]?key|auth[_-]?token|password)\s*[:=]\s*['\"][A-Za-z0-9_./+=-]{16,}['\"]"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
]
# The Pillow advisory is fixed upstream but no fixed release is available on
# PyPI as of 2027-01-02. Caldrexa blocks PIL.ImageMath in sandbox code while
# allowing Pillow's image decoding and rendering APIs; the dependency gate
# remains open until a fixed PyPI release can be installed and verified.
TEMPORARILY_MITIGATED_ADVISORIES = ("CVE-2026-137940",)
ALLOW_NAMES = {".env.example", "config.example.json"}


def tracked_files(root: str):
    result = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
    return [os.path.join(root, p) for p in result.stdout.decode(errors="replace").split("\0") if p]


def scan_secrets(root: str):
    findings = []
    for path in tracked_files(root):
        if os.path.basename(path) in ALLOW_NAMES or os.path.getsize(path) > 2_000_000:
            continue
        try:
            text = open(path, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            continue
        for line_number, line in enumerate(text.splitlines(), 1):
            if any(pattern.search(line) for pattern in SECRET_PATTERNS):
                findings.append(f"{os.path.relpath(path, root)}:{line_number}")
    return findings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-dependencies", action="store_true")
    args = parser.parse_args()
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    findings = scan_secrets(root)
    if findings:
        print("Committed secret-like material detected:")
        print("\n".join(findings))
        return 1
    print("Secret scan: passed")
    if args.skip_dependencies:
        print("Dependency scan: skipped by request")
        return 0
    auditor = shutil.which("pip-audit")
    if not auditor:
        print("Dependency scan: pip-audit is not installed (install it to enforce this gate)")
        return 2
    # The test requirements include the runtime requirements, so this covers
    # both deployed and CI-only dependencies without maintaining two audit runs.
    command = [auditor, "-r", os.path.join(root, "requirements-test.txt")]
    for advisory in TEMPORARILY_MITIGATED_ADVISORIES:
        command.extend(["--ignore-vuln", advisory])
    completed = subprocess.run(command, cwd=root)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
