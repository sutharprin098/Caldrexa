# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Dynamic user- and AI-created Custom Node Registry.

Allows both users (from the Studio UI) and the Autonomous AI Engine to define,
persist, inspect, execute, and delete reusable custom nodes without cluttering
the six universal core nodes. Every custom node executes inside Caldrexa's
hardened isolated Python sandbox and participates in VeriGeo runtime checks.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Type

from core.nodes.base import (
    BaseNode,
    ExecutionContext,
    NodeConfigField,
    NodePort,
    NodeRegistry,
    NodeResult,
    PortType,
)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CUSTOM_NODES_Lock = threading.Lock()

DEFAULT_CUSTOM_NODE_CODE = '''def run(inputs, config, ctx):
    """Custom node execution entrypoint."""
    data = inputs.get("data") or inputs.get("result") or {}
    return {
        "outputs": {"result": data},
        "metrics": {"processed": True},
        "summary": "Custom node executed.",
    }
'''


def _custom_nodes_path() -> str:
    env_path = (os.environ.get("CALDREXA_CUSTOM_NODES_FILE") or "").strip()
    if env_path:
        return env_path
    return os.path.join(PROJECT_ROOT, "data", "custom_nodes.json")


def sanitize_custom_node_type(raw_name: str) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", str(raw_name or "").strip().lower()).strip("_")
    if not slug:
        raise ValueError("Custom node_type cannot be empty.")
    if slug in NodeRegistry.CORE_NODE_TYPES:
        slug = f"custom_{slug}"
    if not slug.startswith("custom_"):
        slug = f"custom_{slug}"
    return slug[:48]


def _parse_ports(raw_ports: Any, default_name: str, required_default: bool = False) -> List[NodePort]:
    if not isinstance(raw_ports, list) or not raw_ports:
        return [NodePort(name=default_name, port_type=PortType.ANY, required=required_default)]
    ports: List[NodePort] = []
    for p in raw_ports:
        if isinstance(p, str) and p.strip():
            ports.append(NodePort(name=p.strip(), port_type=PortType.ANY, required=required_default))
        elif isinstance(p, dict) and str(p.get("name") or "").strip():
            pt_raw = str(p.get("port_type") or "any").strip().lower()
            pt = PortType(pt_raw) if pt_raw in {e.value for e in PortType} else PortType.ANY
            ports.append(
                NodePort(
                    name=str(p["name"]).strip(),
                    port_type=pt,
                    required=bool(p.get("required", required_default)),
                    description=str(p.get("description") or ""),
                )
            )
    return ports or [NodePort(name=default_name, port_type=PortType.ANY, required=required_default)]


def _parse_config_schema(raw_fields: Any, default_code: str) -> List[NodeConfigField]:
    fields: List[NodeConfigField] = []
    if isinstance(raw_fields, list):
        for f in raw_fields:
            if not isinstance(f, dict) or not str(f.get("name") or "").strip():
                continue
            fields.append(
                NodeConfigField(
                    name=str(f["name"]).strip(),
                    label=str(f.get("label") or f["name"]).strip(),
                    field_type=str(f.get("field_type") or f.get("type") or "text").strip(),
                    default=f.get("default"),
                    options=[str(o) for o in (f.get("options") or [])],
                    placeholder=str(f.get("placeholder") or ""),
                    description=str(f.get("description") or ""),
                )
            )
    if not any(f.name == "code" for f in fields):
        fields.append(
            NodeConfigField(
                name="code",
                label="Custom Node Python Code",
                field_type="code",
                default=default_code,
                description="Sandboxed Python run(inputs, config, ctx) implementation.",
            )
        )
    return fields


def build_custom_node_class(spec: Dict[str, Any]) -> Type[BaseNode]:
    node_type_val = sanitize_custom_node_type(spec.get("node_type") or spec.get("title") or "custom_step")
    title_val = str(spec.get("title") or node_type_val).strip()[:80]
    desc_val = str(spec.get("description") or "User/AI-defined reusable custom workflow node.").strip()[:280]
    cat_val = str(spec.get("category") or "custom").strip().lower()
    icon_val = str(spec.get("icon") or "puzzle").strip()
    code_val = str(spec.get("code") or DEFAULT_CUSTOM_NODE_CODE)
    scientific_default = bool(spec.get("scientific_mode", True))
    in_ports = _parse_ports(spec.get("inputs"), default_name="data", required_default=False)
    out_ports = _parse_ports(spec.get("outputs"), default_name="result", required_default=True)
    cfg_fields = _parse_config_schema(spec.get("config_schema"), default_code=code_val)

    class DynamicCustomNode(BaseNode):
        node_type = node_type_val
        title = title_val
        category = cat_val
        description = desc_val
        icon = icon_val
        is_custom = True
        capabilities = list(spec.get("capabilities") or ["custom", cat_val, node_type_val])
        inputs = in_ports
        outputs = out_ports
        config_schema = cfg_fields
        default_code = code_val
        default_scientific_mode = scientific_default

        def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
            from core.code_sandbox import execute_isolated_python, validate_user_code
            from core.secrets_vault import resolve_secrets

            resolved_cfg = resolve_secrets(dict(config or {}))
            code_to_run = str(resolved_cfg.get("code") or self.default_code or DEFAULT_CUSTOM_NODE_CODE)
            sci_mode = bool(resolved_cfg.get("scientific_mode", self.default_scientific_mode))
            allowed_imports = [
                s.strip() for s in str(resolved_cfg.get("allowed_imports") or "").split(",") if s.strip()
            ]
            validate_user_code(code_to_run, allowed_imports=allowed_imports or None, scientific_mode=sci_mode)
            exec_out = execute_isolated_python(
                code_to_run,
                inputs=inputs,
                config=resolved_cfg,
                timeout_seconds=float(resolved_cfg.get("timeout_seconds") or 45),
                work_dir=getattr(ctx, "work_dir", None),
                allowed_imports=allowed_imports or None,
                scientific_mode=sci_mode,
            )
            for log_item in exec_out.get("logs") or []:
                if isinstance(log_item, dict):
                    ctx.log(str(log_item.get("message") or ""), str(log_item.get("level") or "info"))
            if exec_out.get("status") != "success":
                return NodeResult(status="failed", error=str(exec_out.get("error") or f"Custom node '{self.title}' failed"))
            raw_res = exec_out.get("result")
            if isinstance(raw_res, dict) and "outputs" in raw_res and isinstance(raw_res["outputs"], dict):
                return NodeResult(
                    status=str(raw_res.get("status") or "success"),
                    outputs=raw_res["outputs"],
                    preview=raw_res.get("preview") if isinstance(raw_res.get("preview"), dict) else None,
                    metrics=raw_res.get("metrics") if isinstance(raw_res.get("metrics"), dict) else {},
                    summary=str(raw_res.get("summary") or f"Completed {self.title}"),
                    error=raw_res.get("error"),
                )
            primary_out = self.outputs[0].name if self.outputs else "result"
            return NodeResult(
                status="success",
                outputs={primary_out: raw_res},
                metrics=raw_res.get("metrics", {}) if isinstance(raw_res, dict) else {},
                summary=raw_res.get("summary", f"Completed {self.title}") if isinstance(raw_res, dict) else f"Completed {self.title}",
            )

    DynamicCustomNode.__name__ = f"CustomNode_{node_type_val}"
    return DynamicCustomNode


def _read_specs_unlocked() -> List[Dict[str, Any]]:
    path = _custom_nodes_path()
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _write_specs_unlocked(specs: List[Dict[str, Any]]) -> None:
    path = _custom_nodes_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".custom-nodes-", suffix=".tmp", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(specs, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_custom_nodes() -> List[Dict[str, Any]]:
    """Load persisted custom nodes from disk and register them in NodeRegistry."""
    with _CUSTOM_NODES_Lock:
        specs = _read_specs_unlocked()
    loaded: List[Dict[str, Any]] = []
    for spec in specs:
        try:
            cls = build_custom_node_class(spec)
            NodeRegistry.register(cls, override=True)
            loaded.append(cls.to_schema())
        except Exception:
            continue
    return loaded


def upsert_custom_node(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Validate, register, and persist a user- or AI-defined custom node."""
    from core.code_sandbox import validate_user_code

    code = str(spec.get("code") or DEFAULT_CUSTOM_NODE_CODE)
    sci_mode = bool(spec.get("scientific_mode", True))
    allowed_imports = [
        s.strip() for s in str(spec.get("allowed_imports") or "").split(",") if s.strip()
    ]
    validate_user_code(code, allowed_imports=allowed_imports or None, scientific_mode=sci_mode)

    cls = build_custom_node_class({**spec, "code": code, "scientific_mode": sci_mode})
    NodeRegistry.register(cls, override=True)

    stored_record = {
        "node_type": cls.node_type,
        "title": cls.title,
        "description": cls.description,
        "category": cls.category,
        "icon": cls.icon,
        "code": code,
        "scientific_mode": sci_mode,
        "inputs": [p.model_dump() for p in cls.inputs],
        "outputs": [p.model_dump() for p in cls.outputs],
        "config_schema": [f.model_dump() for f in cls.config_schema if f.name != "code"],
        "created_by": str(spec.get("created_by") or "user"),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    with _CUSTOM_NODES_Lock:
        specs = [s for s in _read_specs_unlocked() if s.get("node_type") != cls.node_type]
        specs.append(stored_record)
        _write_specs_unlocked(specs)
    return cls.to_schema()


def delete_custom_node(node_type: str) -> bool:
    slug = sanitize_custom_node_type(node_type)
    with _CUSTOM_NODES_Lock:
        specs = _read_specs_unlocked()
        kept = [s for s in specs if s.get("node_type") != slug]
        removed = len(kept) != len(specs)
        if removed:
            _write_specs_unlocked(kept)
    if slug in NodeRegistry._nodes and getattr(NodeRegistry._nodes[slug], "is_custom", False):
        NodeRegistry._nodes.pop(slug, None)
        removed = True
    return removed


def list_custom_nodes() -> List[Dict[str, Any]]:
    load_custom_nodes()
    return [
        cls.to_schema()
        for cls in NodeRegistry._nodes.values()
        if getattr(cls, "is_custom", False)
    ]
