# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

"""Local project file management; workflow execution stays in the unified runtime."""

import json
import os
import time
from typing import Dict, List, Optional


class ProjectWorkspaceManager:
    """Manage user-selected local project files without executing project code."""

    def __init__(self, base_projects_dir: str):
        self.base_projects_dir = os.path.abspath(base_projects_dir)
        os.makedirs(self.base_projects_dir, exist_ok=True)

    def _safe_project_path(self, project_path: str) -> str:
        if not project_path or not project_path.strip():
            raise ValueError("Project path cannot be empty")
        raw = project_path.strip()
        if not os.path.isabs(raw):
            raw = os.path.join(self.base_projects_dir, raw)
        return os.path.abspath(raw)

    def open_or_create_project(self, project_path: str, name: Optional[str] = None) -> Dict[str, object]:
        target = self._safe_project_path(project_path)
        for sub in ("src", "models", "pages", "tests", "data"):
            os.makedirs(os.path.join(target, sub), exist_ok=True)

        manifest_path = os.path.join(target, "caldrexa_project.json")
        if os.path.exists(manifest_path):
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = json.load(f)
        else:
            manifest = {
                "name": name or os.path.basename(target),
                "path": target,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "apis": [],
                "models": [],
                "status": "initialized",
            }
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(manifest, f, indent=2)

        return {"status": "success", "project": manifest, "files": self.list_files(target)}

    def list_files(self, project_path: str) -> List[Dict[str, object]]:
        target = self._safe_project_path(project_path)
        if not os.path.exists(target):
            return []
        items: List[Dict[str, object]] = []
        for root, dirs, files in os.walk(target):
            dirs[:] = [d for d in sorted(dirs) if d not in ("__pycache__", ".git", "node_modules")]
            rel_root = os.path.relpath(root, target)
            for fname in sorted(files):
                full_p = os.path.join(root, fname)
                rel_p = fname if rel_root == "." else os.path.join(rel_root, fname).replace("\\", "/")
                items.append({"name": fname, "rel_path": rel_p, "full_path": full_p, "size": os.path.getsize(full_p)})
        return items

    def read_file(self, project_path: str, rel_path: str) -> str:
        target = self._safe_project_path(project_path)
        full_p = os.path.abspath(os.path.join(target, rel_path))
        try:
            inside = os.path.commonpath([target, full_p]) == target
        except ValueError:
            inside = False
        if not inside:
            raise PermissionError("Access outside project directory is blocked")
        if not os.path.exists(full_p):
            raise FileNotFoundError(f"File not found: {rel_path}")
        with open(full_p, "r", encoding="utf-8", errors="replace") as f:
            return f.read()

    def write_file(self, project_path: str, rel_path: str, content: str) -> Dict[str, str]:
        target = self._safe_project_path(project_path)
        full_p = os.path.abspath(os.path.join(target, rel_path))
        try:
            inside = os.path.commonpath([target, full_p]) == target
        except ValueError:
            inside = False
        if not inside:
            raise PermissionError("Write outside project directory is blocked")
        os.makedirs(os.path.dirname(full_p), exist_ok=True)
        with open(full_p, "w", encoding="utf-8") as f:
            f.write(content)
        return {"status": "saved", "rel_path": rel_path.replace("\\", "/"), "full_path": full_p}
