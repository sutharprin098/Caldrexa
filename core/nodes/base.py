# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

from abc import ABC, abstractmethod
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Type
from pydantic import BaseModel, Field


class PortType(str, Enum):
    RASTER = "raster"
    VECTOR = "vector"
    IMAGE = "image"
    MODEL = "model"
    JSON = "json"
    TEXT = "text"
    ANY = "any"


class NodePort(BaseModel):
    name: str
    port_type: PortType = PortType.ANY
    required: bool = True
    description: str = ""


class NodeConfigField(BaseModel):
    name: str
    label: str
    field_type: str = "text"  # text, password, number, select, file, code, geojson, boolean, json
    default: Any = None
    options: List[str] = Field(default_factory=list)
    placeholder: str = ""
    description: str = ""
    show_when: Optional[Dict[str, List[str]]] = None


class NodeResult(BaseModel):
    status: str = "success"  # "success" | "failed" | "waiting" | "skipped"
    outputs: Dict[str, Any] = Field(default_factory=dict)
    preview: Optional[Dict[str, Any]] = None
    metrics: Dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    error: Optional[str] = None
    items: List[Dict[str, Any]] = Field(default_factory=list)
    items_by_output: Dict[str, List[Dict[str, Any]]] = Field(default_factory=dict)


class ExecutionContext:
    """Runtime context passed to every node's run() method."""

    def __init__(
        self,
        job_id: str,
        run_id: str,
        node_id: str,
        work_dir: str,
        log_fn: Optional[Callable[[str, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        self.job_id = job_id
        self.run_id = run_id
        self.node_id = node_id
        self.work_dir = work_dir
        self._log_fn = log_fn
        self._cancel_check = cancel_check
        self.metadata = metadata or {}
        self.logs: List[Dict[str, str]] = []

    def log(self, message: str, level: str = "info") -> None:
        entry = {"level": level, "message": str(message)}
        self.logs.append(entry)
        if self._log_fn:
            self._log_fn(level, str(message))

    def is_cancelled(self) -> bool:
        return bool(self._cancel_check and self._cancel_check())


def merge_input_values(existing: Any, incoming: Any) -> Any:
    """Compose fan-in values without silently dropping earlier node output."""
    if existing is None:
        return incoming

    def _merge_feature_collections(left: Dict[str, Any], right: Dict[str, Any]) -> Dict[str, Any]:
        merged = dict(left)
        merged["features"] = list(left.get("features") or []) + list(right.get("features") or [])
        return merged

    if isinstance(existing, dict) and isinstance(incoming, dict):
        if existing.get("type") == "FeatureCollection" and incoming.get("type") == "FeatureCollection":
            merged = _merge_feature_collections(existing, incoming)
            left_sets = existing.get("_caldrexa_datasets") if isinstance(existing.get("_caldrexa_datasets"), list) else [existing]
            right_sets = incoming.get("_caldrexa_datasets") if isinstance(incoming.get("_caldrexa_datasets"), list) else [incoming]
            merged["_caldrexa_datasets"] = left_sets + right_sets
            return merged
        left_geo = existing.get("geojson")
        right_geo = incoming.get("geojson")
        if isinstance(left_geo, dict) and isinstance(right_geo, dict) and left_geo.get("type") == "FeatureCollection" and right_geo.get("type") == "FeatureCollection":
            merged = dict(existing)
            merged["geojson"] = _merge_feature_collections(left_geo, right_geo)
            if isinstance(existing.get("metrics"), dict) and isinstance(incoming.get("metrics"), dict):
                merged["metrics"] = {**existing["metrics"], **incoming["metrics"]}
            left_sets = existing.get("_caldrexa_datasets") if isinstance(existing.get("_caldrexa_datasets"), list) else [left_geo]
            right_sets = incoming.get("_caldrexa_datasets") if isinstance(incoming.get("_caldrexa_datasets"), list) else [right_geo]
            merged["_caldrexa_datasets"] = left_sets + right_sets
            return merged
    if isinstance(existing, list):
        return existing + [incoming]
    return [existing, incoming]


class BaseNode(ABC):
    """Standard contract implemented by the six universal core nodes and custom nodes."""

    node_type: str = ""
    title: str = ""
    category: str = "process"
    description: str = ""
    icon: str = "box"
    worker_tag: str = "default"
    type_version: int = 2
    is_custom: bool = False
    capabilities: List[str] = []
    dependencies: List[str] = []
    execution_requirements: Dict[str, Any] = {}
    inputs: List[NodePort] = []
    outputs: List[NodePort] = []
    config_schema: List[NodeConfigField] = []

    @abstractmethod
    def run(
        self,
        inputs: Dict[str, Any],
        config: Dict[str, Any],
        ctx: ExecutionContext,
    ) -> NodeResult:
        """Execute node logic and return a standardized NodeResult."""
        raise NotImplementedError

    @classmethod
    def to_schema(cls) -> Dict[str, Any]:
        return {
            "node_type": cls.node_type,
            "title": cls.title,
            "category": cls.category,
            "description": cls.description,
            "icon": cls.icon,
            "worker_tag": cls.worker_tag,
            "typeVersion": cls.type_version,
            "is_custom": bool(cls.is_custom),
            "capabilities": list(cls.capabilities) or [cls.category, cls.node_type],
            "dependencies": list(cls.dependencies),
            "execution_requirements": dict(cls.execution_requirements) or {"worker_tag": cls.worker_tag, "retryable": True},
            "retryOnFail": True,
            "maxTries": 1,
            "continueOnFail": False,
            "inputs": [p.model_dump() for p in cls.inputs],
            "outputs": [p.model_dump() for p in cls.outputs],
            "config_schema": [f.model_dump(exclude_none=True) for f in cls.config_schema],
        }


class NodeRegistry:
    """Central registry of the 6 universal core nodes + dynamic user/AI custom nodes."""

    _nodes: Dict[str, Type[BaseNode]] = {}
    CORE_NODE_TYPES = {
        "trigger",
        "data",
        "storage",
        "processing",
        "logic",
        "output",
    }
    CORE_NODE_PRIORITY = {
        "trigger": 0,
        "data": 1,
        "storage": 2,
        "processing": 3,
        "logic": 4,
        "output": 5,
    }

    @classmethod
    def register(cls, node_cls: Type[BaseNode], override: bool = False) -> Type[BaseNode]:
        if not node_cls.node_type:
            raise ValueError(f"Node class {node_cls.__name__} must define a non-empty node_type")
        existing = cls._nodes.get(node_cls.node_type)
        if existing is not None and existing is not node_cls and not override:
            raise ValueError(
                f"Duplicate node_type registration '{node_cls.node_type}': "
                f"{existing.__name__} vs {node_cls.__name__}"
            )
        cls._nodes[node_cls.node_type] = node_cls
        return node_cls

    @classmethod
    def get(cls, node_type: str) -> Optional[Type[BaseNode]]:
        from core.workflow_model import LEGACY_NODE_TYPE_MAP
        canonical = LEGACY_NODE_TYPE_MAP.get(str(node_type or "").strip(), str(node_type or "").strip())
        return cls._nodes.get(canonical)

    @classmethod
    def create(cls, node_type: str) -> Optional[BaseNode]:
        node_cls = cls.get(node_type)
        return node_cls() if node_cls else None

    @classmethod
    def get_catalog(cls, include_extended: bool = True, include_custom: bool = True) -> List[Dict[str, Any]]:
        """Return the 6 universal core nodes (plus user/AI custom nodes when requested)."""
        cls.load_builtins()
        classes = []
        for node_cls in cls._nodes.values():
            if node_cls.node_type in cls.CORE_NODE_TYPES:
                classes.append(node_cls)
            elif include_custom and include_extended and getattr(node_cls, "is_custom", False):
                classes.append(node_cls)
        ordered = sorted(
            classes,
            key=lambda nc: (cls.CORE_NODE_PRIORITY.get(nc.node_type, 50), nc.title.lower()),
        )
        return [node_cls.to_schema() for node_cls in ordered]

    @classmethod
    def load_builtins(cls) -> None:
        """Import the 6 universal core nodes and any persisted custom nodes."""
        from core.nodes import pipeline_nodes as _pn
        cls._nodes.pop("alert", None)
        for core_cls in (
            _pn.TriggerNode,
            _pn.DataNode,
            _pn.StorageNode,
            _pn.ProcessingNode,
            _pn.LogicNode,
            _pn.OutputNode,
        ):
            if core_cls.node_type not in cls._nodes:
                cls.register(core_cls)
        from core.nodes.custom_registry import load_custom_nodes
        load_custom_nodes()
        import importlib
        import os
        modules = [m.strip() for m in os.environ.get("CALDREXA_NODE_MODULES", "").split(",") if m.strip()]
        for module in modules:
            importlib.import_module(module)


def register_node(node_cls: Type[BaseNode]) -> Type[BaseNode]:
    return NodeRegistry.register(node_cls)
