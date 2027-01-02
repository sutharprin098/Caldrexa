# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Assign legacy hosted projects from an explicit, administrator-verified mapping.

The script never guesses project owners and never overwrites an existing owner.
Preview is the default; pass --apply only after checking the mapping source.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple


def export_owner_mapping_template(projects_root: str) -> Dict[str, str]:
    """List unowned project directories with blank owner values; never infer identities."""
    root = Path(projects_root).resolve()
    if not root.is_dir():
        raise ValueError("Projects root does not exist.")
    from core.project_store import sanitize_project_id

    template: Dict[str, str] = {}
    for entry in sorted(root.iterdir(), key=lambda path: path.name.casefold()):
        if not entry.is_dir() or entry.name.startswith(".") or entry.name == "__pycache__":
            continue
        resolved = entry.resolve()
        if resolved.parent != root or sanitize_project_id(entry.name, "") != entry.name:
            continue
        # Skip any existing marker, including malformed ones; an administrator
        # must resolve those explicitly instead of the template implying ownership.
        if (resolved / ".owner.json").exists():
            continue
        template[entry.name] = ""
    return template


def migrate_project_owners(
    mapping: Dict[str, str], projects_root: str, apply: bool = False
) -> Tuple[List[Dict[str, Any]], bool]:
    """Validate all entries first, then optionally assign owners atomically."""
    root = Path(projects_root).resolve()
    if not root.is_dir():
        return [{"status": "error", "detail": "Projects root does not exist."}], False
    if not isinstance(mapping, dict) or not mapping:
        return [{"status": "error", "detail": "Mapping must be a non-empty JSON object."}], False

    entries: List[Dict[str, Any]] = []
    invalid = False
    from core.project_store import get_project_owner, sanitize_project_id

    previous_root = os.environ.get("CALDREXA_PROJECTS_DIR")
    os.environ["CALDREXA_PROJECTS_DIR"] = str(root)
    try:
        for raw_id, raw_email in sorted(mapping.items()):
            project_id = str(raw_id)
            email = str(raw_email or "").strip().lower()
            if sanitize_project_id(project_id, "") != project_id or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                entries.append({"project_id": project_id, "status": "error", "detail": "Invalid project ID or account email."})
                invalid = True
                continue
            path = (root / project_id).resolve()
            if path.parent != root or not path.is_dir():
                entries.append({"project_id": project_id, "status": "error", "detail": "Project directory is missing or outside the projects root."})
                invalid = True
                continue
            marker = path / ".owner.json"
            if os.path.lexists(marker) and (marker.is_symlink() or not marker.is_file()):
                entries.append({"project_id": project_id, "email": email, "status": "conflict", "detail": "Existing owner marker is not a regular file."})
                invalid = True
                continue
            owner = get_project_owner(project_id)
            if marker.exists() and not owner:
                entries.append({"project_id": project_id, "email": email, "status": "conflict", "detail": "Existing owner marker is malformed or has no account email."})
                invalid = True
            elif owner and owner != email:
                entries.append({"project_id": project_id, "email": email, "status": "conflict", "existing_owner": owner})
                invalid = True
            elif owner:
                entries.append({"project_id": project_id, "email": email, "status": "already_assigned"})
            else:
                entries.append({"project_id": project_id, "email": email, "status": "would_assign"})

        if invalid or not apply:
            return entries, not invalid

        from core.project_store import claim_project_owner
        for entry in entries:
            if entry["status"] == "would_assign":
                if not claim_project_owner(entry["project_id"], entry["email"]):
                    entry["status"] = "conflict"
                    entry["detail"] = "Owner changed while migration was running; no overwrite was made."
                    return entries, False
                entry["status"] = "assigned"
        return entries, True
    finally:
        if previous_root is None:
            os.environ.pop("CALDREXA_PROJECTS_DIR", None)
        else:
            os.environ["CALDREXA_PROJECTS_DIR"] = previous_root


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action_group = parser.add_mutually_exclusive_group(required=True)
    action_group.add_argument("--mapping", help="JSON object mapping project IDs to verified account emails")
    action_group.add_argument("--export-template", help="Write a blank owner map for currently unowned project directories")
    parser.add_argument("--projects-root", help="Project storage root; defaults to the configured Caldrexa root")
    parser.add_argument("--apply", action="store_true", help="Write owner markers; without this flag the command only previews")
    args = parser.parse_args(argv)
    try:
        from core.project_store import get_projects_root
        root = args.projects_root or get_projects_root()
        if args.export_template:
            if args.apply:
                parser.error("--apply cannot be combined with --export-template.")
            mapping = export_owner_mapping_template(root)
            target = Path(args.export_template).expanduser().resolve()
            if target.exists():
                raise FileExistsError(f"Template output already exists: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(mapping, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({
                "mode": "template",
                "projects_root": str(Path(root).resolve()),
                "mapping_file": str(target),
                "project_count": len(mapping),
                "owners_assigned": 0,
            }, indent=2))
            return 0
        mapping = json.loads(Path(args.mapping).read_text(encoding="utf-8"))
        entries, valid = migrate_project_owners(mapping, root, apply=args.apply)
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        print(json.dumps({"status": "error", "detail": str(exc)}, indent=2))
        return 2
    print(json.dumps({"mode": "apply" if args.apply else "preview", "projects_root": str(Path(root).resolve()), "entries": entries}, indent=2))
    return 0 if valid else 2


if __name__ == "__main__":
    raise SystemExit(main())
