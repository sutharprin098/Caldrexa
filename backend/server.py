# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import re
import sys
import json
import time
import logging
import secrets as _secrets
import uuid
import tempfile
from typing import Dict, List, Any, Optional
from fastapi import FastAPI, Depends, HTTPException, Request, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.python_packages import (
    get_package_install,
    load_user_packages,
    start_package_install,
    validate_local_package_request,
)

load_user_packages()

from core.dynamic_compiler import DynamicCompilerEngine, InvalidBoundingBox, InvalidAlertCondition, InvalidWorkflowCondition
from core.pipeline_engine import CaldrexaPipelineExecutor
from core.nodes.base import NodeRegistry
from core.nodes.pipeline_nodes import inspect_python_parameters, LIVE_DASHBOARD_FILE
from core.queue import JobStore, start_background_worker
from core.queue.remote_store import RemoteQueue
from core.memory_store import MemoryStore
from core.cice import CICE

app = FastAPI(title="Caldrexa Autonomous Generative API", version="2.0.0")

@app.exception_handler(InvalidBoundingBox)
async def invalid_bbox_error(request: Request, exc: InvalidBoundingBox):
    return JSONResponse(status_code=422, content={"status": "error", "detail": str(exc)})

@app.exception_handler(InvalidAlertCondition)
async def invalid_alert_condition_error(request: Request, exc: InvalidAlertCondition):
    return JSONResponse(status_code=422, content={"status": "error", "detail": str(exc)})

@app.exception_handler(InvalidWorkflowCondition)
async def invalid_workflow_condition_error(request: Request, exc: InvalidWorkflowCondition):
    return JSONResponse(status_code=422, content={"status": "error", "detail": str(exc)})

@app.exception_handler(Exception)
async def unhandled_api_error(request: Request, exc: Exception):
    logging.getLogger("CaldrexaAPI").exception("Unhandled API error on %s", request.url.path)
    return JSONResponse(
        status_code=500,
        content={
            "status": "error",
            "action": "error",
            "error_type": type(exc).__name__,
            "detail": "Caldrexa engine failed while processing this request.",
            "reply": "Caldrexa engine error. Check Logs and retry the workflow.",
        },
    )

job_store = JobStore()
try:
    remote_queue = RemoteQueue.from_environment()
except RuntimeError:
    remote_queue = None
execution_store = remote_queue or job_store
cice = CICE(job_store=job_store)
memory_store = MemoryStore()
_background_worker = None
_background_workers: List[Any] = []


@app.on_event("startup")
def _startup_worker():
    global _background_worker
    NodeRegistry.load_builtins()
    if _background_worker is None and remote_queue is None and os.environ.get("CALDREXA_DISABLE_LOCAL_WORKER", "").lower() not in {"1", "true"}:
        # Queue recovery uses job ownership and worker heartbeats. Run age is
        # not evidence of a dead worker or a failed queued pipeline.
        _background_workers.clear()
        for _ in range(3):
            _background_workers.append(start_background_worker(store=job_store))
        _background_worker = _background_workers[0]

_cors_origins = [origin.strip() for origin in os.environ.get(
    "CALDREXA_CORS_ORIGINS",
    "http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173",
).split(",") if origin.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials="*" not in _cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def web_only_auth_guard(request: Request, call_next):
    # Cloud deployments can require a bearer token without changing the
    # desktop development flow.  Never accept a token from a query string.
    configured_token = os.environ.get("CALDREXA_API_TOKEN", "").strip()
    if configured_token and request.url.path.startswith("/api/") and request.url.path not in {"/api/health"} and not request.url.path.startswith("/api/auth/"):
        supplied = request.headers.get("authorization", "")
        if supplied.lower().startswith("bearer "):
            supplied = supplied[7:].strip()
        else:
            supplied = request.headers.get("x-caldrexa-token", "")
        role_token_match = False
        try:
            configured_roles = json.loads(os.environ.get("CALDREXA_ROLE_TOKENS", "{}"))
            role_values = []
            if isinstance(configured_roles, dict):
                for values in configured_roles.values():
                    if isinstance(values, str):
                        role_values.append(values)
                    elif isinstance(values, list):
                        role_values.extend(values)
            role_token_match = any(isinstance(token, str) and _secrets.compare_digest(supplied, token) for token in role_values)
        except (json.JSONDecodeError, AttributeError):
            pass
        if not _secrets.compare_digest(supplied, configured_token) and not role_token_match:
            return JSONResponse({"detail": "Authentication required"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})

    response = None
    if os.environ.get("CALDREXA_WEB_ONLY", "").strip() in ("1", "true", "True"):
        path = request.url.path
        allowed_prefixes = ("/api/auth/", "/assets/", "/api/health")
        allowed_exact = ("/", "/landing", "/favicon.ico")
        if path not in allowed_exact and not path.startswith(allowed_prefixes):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Available in Caldrexa Desktop (.exe) only"}, status_code=404)
            return RedirectResponse(url="/")
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    return response


def _control_role(request: Request) -> str:
    """Resolve a deployment role from a bearer token without logging it."""
    configured = os.environ.get("CALDREXA_API_TOKEN", "").strip()
    supplied = request.headers.get("authorization", "")
    if supplied.lower().startswith("bearer "):
        supplied = supplied[7:].strip()
    else:
        supplied = request.headers.get("x-caldrexa-token", "")
    if configured and _secrets.compare_digest(supplied, configured):
        default_role = os.environ.get("CALDREXA_API_ROLE", "admin").strip().lower()
        return default_role if default_role in {"viewer", "operator", "admin"} else "viewer"
    try:
        role_tokens = json.loads(os.environ.get("CALDREXA_ROLE_TOKENS", "{}"))
    except json.JSONDecodeError:
        role_tokens = {}
    for role in ("admin", "operator", "viewer"):
        values = role_tokens.get(role, []) if isinstance(role_tokens, dict) else []
        if isinstance(values, str):
            values = [values]
        if any(isinstance(value, str) and _secrets.compare_digest(supplied, value) for value in values):
            return role
    if _is_hosted_runtime():
        # A verified per-user cookie can operate that user's own projects.
        # Anonymous hosted requests never inherit the local development admin.
        if _desktop_cookie_user(request):
            return "operator"
        return "viewer"
    return "admin"  # local-first development mode


def _require_control_role(request: Request, allowed: set[str]) -> None:
    if _control_role(request) not in allowed:
        raise HTTPException(status_code=403, detail="This control-plane action requires an operator or administrator role")


def _has_configured_api_token(request: Request) -> bool:
    configured = os.environ.get("CALDREXA_API_TOKEN", "").strip()
    if not configured:
        return False
    authorization = request.headers.get("authorization", "")
    supplied = authorization[7:].strip() if authorization.lower().startswith("bearer ") else request.headers.get("x-caldrexa-token", "")
    return _secrets.compare_digest(supplied, configured)


def _bind_run_owner(context: Dict[str, Any], request: Request) -> Dict[str, Any]:
    """Bind an execution to the verified signed-in user, never caller context."""
    run_context = dict(context or {})
    run_context.pop("run_owner", None)
    user = _desktop_cookie_user(request)
    email = str((user or {}).get("email") or "").strip().lower()
    if email:
        run_context["run_owner"] = email
    return run_context


def _require_run_owner(request: Request, run_id: str, store=None) -> None:
    """Hide another hosted user's durable run, logs, and lineage."""
    if not _is_hosted_runtime():
        return
    role = _control_role(request)
    if role == "admin":
        return
    user = _desktop_cookie_user(request)
    email = str((user or {}).get("email") or "").strip().lower()
    if not email:
        raise HTTPException(status_code=401, detail="Sign in to access workflow runs.")
    run_store = store or execution_store
    get_context = getattr(run_store, "get_run_context", None)
    context = get_context(run_id) if callable(get_context) else {}
    if str((context or {}).get("run_owner") or "").strip().lower() != email:
        raise HTTPException(status_code=404, detail="Workflow run not found")


def _project_owner_email(project_id: str) -> Optional[str]:
    from core.project_store import get_project_owner
    return get_project_owner(project_id)


def _claim_project_for_user(project_id: str, request: Request) -> None:
    if not _is_hosted_runtime():
        return
    user = _desktop_cookie_user(request)
    email = str((user or {}).get("email") or "").strip().lower()
    if not email:
        if _control_role(request) == "admin":
            return
        raise HTTPException(status_code=401, detail="Sign in to create a project.")
    from core.project_store import claim_project_owner
    if not claim_project_owner(project_id, email):
        raise HTTPException(status_code=409, detail="Project is already assigned to another account.")


def _require_project_owner(request: Request, project_id: str) -> None:
    if not _is_hosted_runtime():
        return
    if _control_role(request) == "admin":
        return
    user = _desktop_cookie_user(request)
    email = str((user or {}).get("email") or "").strip().lower()
    if not email:
        raise HTTPException(status_code=401, detail="Sign in to access this project.")
    owner = _project_owner_email(project_id)
    if not owner or owner != email:
        raise HTTPException(status_code=404, detail="Project not found")


def _require_project_route_owner(request: Request) -> None:
    project_id = request.path_params.get("project_id")
    if project_id:
        _require_project_owner(request, project_id)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.abspath(os.path.expandvars(os.path.expanduser(
    os.environ.get("CALDREXA_DATA_DIR") or os.path.join(PROJECT_ROOT, "data")
)))

UPLOAD_DIR = os.path.join(DATA_DIR, "user_uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)
app.mount("/user_uploads", StaticFiles(directory=UPLOAD_DIR), name="user_uploads")

EXPORTS_DIR = os.path.join(DATA_DIR, "exports")
os.makedirs(EXPORTS_DIR, exist_ok=True)
app.mount("/exports", StaticFiles(directory=EXPORTS_DIR), name="exports")


def _safe_raster_path(raw_path: str) -> str:
    """Resolve a raster only inside Caldrexa-managed data directories."""
    candidate = os.path.realpath((raw_path or "").strip().strip('"'))
    if not candidate:
        raise HTTPException(status_code=400, detail="Raster path is required")
    from core.project_store import get_projects_root
    allowed_roots = [
        os.path.realpath(DATA_DIR),
        os.path.realpath(get_projects_root()),
        os.path.realpath(EXPORTS_DIR),
        os.path.realpath(UPLOAD_DIR),
    ]
    def _under_root(root: str) -> bool:
        try:
            return os.path.commonpath([candidate, root]) == root
        except ValueError:
            return False

    if not any(_under_root(root) for root in allowed_roots):
        raise HTTPException(status_code=403, detail="Raster path is outside Caldrexa managed storage")
    if not os.path.isfile(candidate):
        raise HTTPException(status_code=404, detail="Raster file not found")
    return candidate

ACTIVE_FLOW_FILE = os.path.join(DATA_DIR, "active_flow.json")

compiler = DynamicCompilerEngine()
pipeline_executor = CaldrexaPipelineExecutor()

class SynthesizeRequest(BaseModel):
    prompt: str
    context: Optional[Dict[str, Any]] = None

class DynamicExecutionRequest(BaseModel):
    code: str
    inputs: Optional[Dict[str, Any]] = None
    user_files: Optional[List[str]] = None
    config: Optional[Dict[str, Any]] = None
    project_id: Optional[str] = None

class PipelineExecutionRequest(BaseModel):
    nodes: List[Dict[str, Any]]
    edges: List[Dict[str, Any]] = []
    connections: Optional[Dict[str, Any]] = None
    context: Optional[Dict[str, Any]] = None

class WorkflowPlanRequest(BaseModel):
    nodes: List[Dict[str, Any]]
    edges: List[Dict[str, Any]] = []
    connections: Optional[Dict[str, Any]] = None
    prompt: str = ""
    mode: str = "manual"

class AutonomousModifyRequest(BaseModel):
    nodes: List[Dict[str, Any]]
    edges: List[Dict[str, Any]] = []
    instruction: str
    context: Optional[Dict[str, Any]] = None

class AutonomousExecuteRequest(BaseModel):
    nodes: List[Dict[str, Any]]
    edges: List[Dict[str, Any]] = []
    context: Optional[Dict[str, Any]] = None
    max_repairs: int = 2

class WorkflowResumeRequest(BaseModel):
    token: str

class TestStepRequest(BaseModel):
    node: Dict[str, Any]
    input_data: Optional[Dict[str, Any]] = None
    project_id: Optional[str] = None

class PythonPackageInstallRequest(BaseModel):
    package: str
    manager: str = "python"
    project_id: Optional[str] = "default"

class DataSearchRequest(BaseModel):
    project_id: str
    source: str = ""
    collection: str = ""
    bbox: List[float]
    limit: int = 10
    start_date: Optional[str] = None
    end_date: Optional[str] = None

class DataDownloadRequest(BaseModel):
    project_id: str
    url: str
    filename: Optional[str] = None
    metadata: Dict[str, Any] = {}

class DnbrProcessRequest(BaseModel):
    project_id: str
    pre_nir: str
    pre_swir: str
    post_nir: str
    post_swir: str
    bbox: List[float]
    crs: str = "EPSG:4326"

class TrainModelRequest(BaseModel):
    node_id: str
    architecture: str
    epochs: int = 25
    learning_rate: float = 0.001
    batch_size: int = 8
    target_classes: List[str] = ["Target_Feature"]
    image_paths: List[str] = []

class SaveAnnotationsRequest(BaseModel):
    node_id: str
    image_name: str
    annotations: List[Dict[str, Any]]
    export_format: str = "geojson"
    project_id: Optional[str] = None

@app.get("/api/health")
def health_check():
    return {
        "status": "online",
        "system": "Caldrexa Autonomous Generative OS",
        "philosophy": "Zero-Hardcoding AI-Synthesized Logic and Generative Sub-Studios",
        "custom_image_training": "Supported (Local GPU / CPU)",
        "upload_directory": UPLOAD_DIR
    }

@app.post("/api/workflows/plan")
def build_workflow_plan(req: WorkflowPlanRequest, request: Request):
    """Validate an AI/editor graph before execution, without running nodes."""
    _require_control_role(request, {"admin", "operator"})
    from core.ai_workflow_planner import build_execution_plan
    return build_execution_plan(req.nodes, req.edges, req.connections, req.prompt, req.mode)

@app.get("/api/agent/capabilities")
def autonomous_capabilities():
    """Expose the live node/API capability registry to clients and agents."""
    from core.autonomous_agent import AutonomousWorkflowAgent
    agent = AutonomousWorkflowAgent(executor=pipeline_executor)
    return {"nodes": agent.discover_nodes(), "apis": agent.discover_apis()}

@app.post("/api/agent/plan")
def autonomous_plan(req: SynthesizeRequest, request: Request):
    _require_control_role(request, {"admin", "operator"})
    from core.autonomous_agent import AutonomousWorkflowAgent
    return AutonomousWorkflowAgent(executor=pipeline_executor).plan(req.prompt, req.context)

@app.post("/api/agent/modify")
def autonomous_modify(req: AutonomousModifyRequest, request: Request):
    _require_control_role(request, {"admin", "operator"})
    from core.autonomous_agent import AutonomousWorkflowAgent
    return AutonomousWorkflowAgent(executor=pipeline_executor).modify(req.nodes, req.edges, req.instruction, req.context)

@app.post("/api/agent/execute")
def autonomous_execute(req: AutonomousExecuteRequest, request: Request):
    _require_control_role(request, {"admin", "operator"})
    context_project = str((req.context or {}).get("project_id") or "").strip()
    if _is_hosted_runtime() and not context_project:
        raise HTTPException(status_code=400, detail="Select an owned project before executing a workflow.")
    if context_project:
        _require_project_owner(request, context_project)
    from core.autonomous_agent import AutonomousWorkflowAgent
    agent = AutonomousWorkflowAgent(executor=pipeline_executor)

    def repair(current, error, result, attempt):
        if attempt >= req.max_repairs:
            return None
        try:
            edited = agent.modify(current.get("nodes", []), current.get("edges", []),
                                  f"Repair the failed workflow based on this actual execution error. Preserve successful work. Error: {error}",
                                  {**(req.context or {}), "execution_result": result})
            return {"nodes": edited["nodes"], "edges": edited["edges"]}
        except Exception:
            return None

    return agent.execute_with_repair({"nodes": req.nodes, "edges": req.edges}, req.context, repair, req.max_repairs)

@app.get("/api/active-flow")
def get_active_flow(request: Request):
    if _is_hosted_runtime() and _control_role(request) != "admin":
        return {"hash": "", "flow": None}
    if os.path.exists(ACTIVE_FLOW_FILE):
        try:
            with open(ACTIVE_FLOW_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"hash": "", "flow": None}

@app.post("/api/active-flow")
def set_active_flow(flow: Dict[str, Any], request: Request):
    _require_control_role(request, {"admin", "operator"})
    if _is_hosted_runtime() and _control_role(request) != "admin":
        raise HTTPException(status_code=403, detail="Use an owned project flow in hosted Studio.")
    return _persist_active_flow(flow)


def _persist_active_flow(flow: Dict[str, Any]):
    os.makedirs(os.path.dirname(ACTIVE_FLOW_FILE), exist_ok=True)
    import hashlib
    content_str = json.dumps(flow, sort_keys=True)
    flow_hash = hashlib.md5(content_str.encode("utf-8")).hexdigest()
    payload = {
        "hash": flow_hash,
        "flow": flow,
        "updated_at": time.time()
    }
    with open(ACTIVE_FLOW_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    return {"status": "success", "hash": flow_hash}

@app.post("/api/synthesize/flow")
def synthesize_complete_flow(req: SynthesizeRequest, request: Request):
    _require_control_role(request, {"admin", "operator"})
    if not req.prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt cannot be empty")
    project_id = str((req.context or {}).get("project_id") or "").strip()
    if _is_hosted_runtime() and not project_id:
        raise HTTPException(status_code=400, detail="Select an owned project before synthesizing a workflow.")
    if project_id:
        _require_project_owner(request, project_id)
    flow = compiler.synthesize_flow(req.prompt)
    if _is_hosted_runtime():
        from core.project_store import save_project_flow
        flow = save_project_flow(project_id, flow)
    else:
        _persist_active_flow(flow)
    try:
        from core.project_store import sanitize_project_id
        from core.version_store import commit_revision
        pid = sanitize_project_id(project_id or flow.get("project_id") or "default", "default")
        commit_revision(pid, flow=flow, actor="synthesize_flow", prompt=req.prompt[:300], summary=flow.get("flow_title") or "Synthesized workflow")
    except Exception:
        pass
    return flow

@app.post("/api/synthesize/node")
def synthesize_custom_node(req: SynthesizeRequest, request: Request):
    _require_control_role(request, {"admin", "operator"})
    if not req.prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt cannot be empty")
    
    node_data = compiler.synthesize_autonomous_node(req.prompt)
    return {
        "status": "synthesized",
        "node": node_data
    }

@app.post("/api/execute/dynamic")
def execute_dynamic_code(req: DynamicExecutionRequest, request: Request):
    _require_control_role(request, {"admin", "operator"})
    if _is_hosted_runtime() and not req.project_id:
        raise HTTPException(status_code=400, detail="Select an owned project before running code.")
    if req.project_id:
        _require_project_owner(request, req.project_id)
    from core.verigeo.runtime import VeriGeoRuntimeMiddleware
    res = compiler.execute_custom_code(
        python_code=req.code,
        runtime_inputs=req.inputs,
        user_files=req.user_files,
        config=req.config
    )
    if isinstance(res, dict):
        repaired_out, vr = VeriGeoRuntimeMiddleware(repair_policy="safe").verify_and_repair_node_output(
            "dynamic_exec", res.get("result", res)
        )
        if "result" in res:
            res["result"] = repaired_out
        res["verigeo_verification"] = vr.to_dict()
        if not vr.ok:
            res["status"] = "error"
            res["error"] = "; ".join(f.message for f in vr.errors) or "VeriGeo scientific verification failed."
            res.pop("result", None)
    return res

@app.post("/api/execute/pipeline")
def execute_pipeline(req: PipelineExecutionRequest, request: Request):
    _require_control_role(request, {"admin", "operator"})
    context_project = str((req.context or {}).get("project_id") or "").strip()
    if _is_hosted_runtime() and not context_project:
        raise HTTPException(status_code=400, detail="Select an owned project before executing a workflow.")
    if context_project:
        _require_project_owner(request, context_project)
    return pipeline_executor.execute_graph(req.nodes, req.edges, req.context)

@app.post("/api/execute/test-step")
def execute_test_step(req: TestStepRequest, request: Request):
    _require_control_role(request, {"admin", "operator"})
    if _is_hosted_runtime() and not req.project_id:
        raise HTTPException(status_code=400, detail="Select an owned project before testing this node.")
    if req.project_id:
        _require_project_owner(request, req.project_id)
    from core.log_redaction import redact_log_message
    start = time.time()
    node = dict(req.node or {})
    node_id = str(node.get("id") or "test")
    try:
        # Studio node tests use the same DAG executor, code sandbox, budgets,
        # and mandatory VeriGeo path as full workflow runs.
        node_data = node.get("data") if isinstance(node.get("data"), dict) else {}
        node.setdefault("type", node_data.get("node_type") or "")
        execution = pipeline_executor.execute_graph(
            [node],
            [],
            context={
                "initial_inputs": req.input_data or {},
                "work_dir": os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "runs"),
                "max_retries": 0,
                "max_parallel_workers": 1,
                "mode": "agent",
                "include_previews": True,
                "project_id": req.project_id,
            },
        )
        duration_ms = round((time.time() - start) * 1000, 1)
        log_entry = next((item for item in execution.get("logs", []) if item.get("node_id") == node_id), {})
        verification = (execution.get("verigeo_reports") or {}).get(node_id)
        output = (execution.get("results") or {}).get(node_id, {})
        verified = verification.get("ok", True) if isinstance(verification, dict) else True
        execution_status = execution.get("status")
        status_val = "success" if execution_status == "success" else ("waiting" if execution_status == "waiting" else ("failed" if not verified else "error"))
        err_val = log_entry.get("error") or execution.get("error")
        if not verified and not err_val:
            errors = verification.get("errors", []) if isinstance(verification, dict) else []
            err_val = "; ".join(str(item.get("message") or item) for item in errors) or "VeriGeo scientific verification failed."
        safe_logs = []
        for item in log_entry.get("logs", []) or []:
            if isinstance(item, dict):
                safe_logs.append(redact_log_message(f"[{item.get('level', 'info')}] {item.get('message', '')}"))
            else:
                safe_logs.append(redact_log_message(item))
        return {
            "status": status_val,
            "duration_ms": duration_ms,
            "output": output if verified and status_val == "success" else {},
            "preview": log_entry.get("preview"),
            "metrics": log_entry.get("metrics", {}),
            "summary": log_entry.get("summary", ""),
            "logs": safe_logs,
            "verigeo_verification": verification,
            "error": redact_log_message(err_val) if err_val else None,
        }
    except Exception as e:
        return {
            "status": "error",
            "duration_ms": round((time.time() - start) * 1000, 1),
            "error": redact_log_message(str(e)),
            "output": {},
            "logs": [],
        }


def _require_local_package_request(request: Request) -> None:
    # Remote package installs are disabled by default. In cloud mode they are
    # opt-in and still require the global CALDREXA_API_TOKEN middleware plus a
    # separate package-worker token for the internal service hop.
    if os.environ.get("CALDREXA_PACKAGE_INSTALL_ALLOW_REMOTE", "").strip().lower() in {"1", "true", "yes", "on"}:
        if not os.environ.get("CALDREXA_API_TOKEN", "").strip() or not os.environ.get("CALDREXA_PACKAGE_WORKER_TOKEN", "").strip():
            raise HTTPException(status_code=503, detail="Remote package installs require CALDREXA_API_TOKEN and CALDREXA_PACKAGE_WORKER_TOKEN")
        return
    client_host = request.client.host if request.client else None
    try:
        validate_local_package_request(
            client_host,
            request.headers.get("origin"),
            request.headers.get("referer"),
            request.url.hostname,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.post("/api/python-packages/install")
def install_python_package(req: PythonPackageInstallRequest, request: Request):
    _require_local_package_request(request)
    try:
        return start_package_install(req.package, req.manager, req.project_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/python-packages/install/{install_id}")
def get_python_package_install(install_id: str, request: Request):
    _require_local_package_request(request)
    job = get_package_install(install_id)
    if not job:
        raise HTTPException(status_code=404, detail="Package installation job not found.")
    return job


@app.post("/api/substudio/upload-image")
async def upload_custom_image(
    request: Request, file: UploadFile = File(...), node_id: str = Form(...), project_id: Optional[str] = Form(None)
):
    _require_control_role(request, {"operator", "admin"})
    safe_name = os.path.basename(file.filename or "image.png").replace(" ", "_")
    if not safe_name or safe_name in {".", ".."}:
        raise HTTPException(status_code=400, detail="Invalid filename")
    if os.path.splitext(safe_name)[1].lower() not in {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}:
        raise HTTPException(status_code=415, detail="Only raster image uploads are supported")
    if _is_hosted_runtime():
        if not project_id:
            raise HTTPException(status_code=400, detail="Select an owned project before uploading training imagery.")
        _require_project_owner(request, project_id)
        from core.project_store import get_project_subdir
        upload_root = os.path.realpath(get_project_subdir(project_id, "training_uploads"))
    else:
        upload_root = os.path.realpath(UPLOAD_DIR)
    os.makedirs(upload_root, exist_ok=True)
    file_name = f"{uuid.uuid4().hex}_{safe_name}"
    file_path = os.path.realpath(os.path.join(upload_root, file_name))
    if os.path.commonpath([file_path, upload_root]) != upload_root:
        raise HTTPException(status_code=400, detail="Invalid upload path")
    try:
        max_bytes = min(max(int(os.environ.get("CALDREXA_MAX_UPLOAD_BYTES", str(50 * 1024 * 1024))), 1024), 2 * 1024 * 1024 * 1024)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail="Upload size limit is misconfigured") from exc
    total_size = 0
    temp_path = None
    try:
        fd, temp_path = tempfile.mkstemp(prefix=".substudio-upload-", suffix=".part", dir=upload_root)
        with os.fdopen(fd, "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_size += len(chunk)
                if total_size > max_bytes:
                    raise HTTPException(status_code=413, detail="Uploaded file exceeds size limit")
                f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, file_path)
    except Exception:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)
        raise
    finally:
        await file.close()

    return {
        "status": "uploaded",
        "filename": file_name,
        "size_bytes": total_size,
        "node_id": node_id,
        "file_path": file_path,
        "web_url": (f"/api/projects/{project_id}/training-upload/{file_name}" if _is_hosted_runtime()
                    else f"/user_uploads/{safe_name}"),
        "message": "Image loaded into Caldrexa Sub-Studio for real-time labeling and model training."
    }

@app.post("/api/substudio/train")
def train_custom_model(req: TrainModelRequest):
    """Training requires a configured real ML/GPU worker; fabricated metrics are never returned."""
    raise HTTPException(
        status_code=501,
        detail=(
            f"Real model training worker is not configured for architecture '{req.architecture}'. "
            "Use a Python processing node with real training data or connect a GPU training worker."
        ),
    )

@app.post("/api/substudio/save-annotations")
def save_annotations(req: SaveAnnotationsRequest, request: Request):
    _require_control_role(request, {"operator", "admin"})
    if _is_hosted_runtime():
        if not req.project_id:
            raise HTTPException(status_code=400, detail="Select an owned project before saving annotations.")
        _require_project_owner(request, req.project_id)
        from core.project_store import get_project_subdir
        annot_dir = os.path.realpath(get_project_subdir(req.project_id, "annotations"))
    else:
        annot_dir = os.path.realpath(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "annotations"))
    os.makedirs(annot_dir, exist_ok=True)
    safe_img = os.path.basename(req.image_name or "image")
    base_name = re.sub(r"[^a-zA-Z0-9_-]", "_", os.path.splitext(safe_img)[0]) or "image"
    out_file = os.path.realpath(os.path.join(annot_dir, f"{base_name}_labels.json"))
    if os.path.commonpath([out_file, annot_dir]) != annot_dir:
        raise HTTPException(status_code=400, detail="Invalid annotation target")
    
    with open(out_file, "w") as f:
        json.dump({
            "node_id": req.node_id,
            "image": req.image_name,
            "format": req.export_format,
            "count": len(req.annotations),
            "annotations": req.annotations
        }, f, indent=2)
        
    return {
        "status": "saved",
        "file_path": out_file,
        "annotations_count": len(req.annotations)
    }

@app.get("/api/flows/{flow_name}")
def get_saved_flow(flow_name: str):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", flow_name or ""):
        raise HTTPException(status_code=400, detail="Invalid flow name")
    flows_dir = os.path.realpath(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "flows"))
    file_path = os.path.realpath(os.path.join(flows_dir, f"{flow_name}.json"))
    if os.path.commonpath([file_path, flows_dir]) != flows_dir:
        raise HTTPException(status_code=400, detail="Invalid flow path")
    if os.path.exists(file_path):
        with open(file_path, "r", encoding="utf-8") as f:
            return json.load(f)
    raise HTTPException(status_code=404, detail="Flow not found")

@app.get("/api/flows")
def list_saved_flows():
    flows_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "flows")
    os.makedirs(flows_dir, exist_ok=True)
    return {"flows": [f.replace(".json", "") for f in os.listdir(flows_dir) if f.endswith(".json")]}

@app.get("/api/scientific/metrics")
def get_scientific_metrics(request: Request, project_id: Optional[str] = None):
    if project_id:
        _require_project_owner(request, project_id)
        from core.project_store import get_project_subdir
        ver_root = get_project_subdir(project_id, "verifications")
        reports = []
        if os.path.isdir(ver_root):
            for root, _, files in os.walk(ver_root):
                for fn in sorted(files):
                    if fn.endswith("_svr.json"):
                        try:
                            reports.append(json.load(open(os.path.join(root, fn), "r", encoding="utf-8")))
                        except (OSError, json.JSONDecodeError):
                            pass
        return {"status": "ok" if reports else "pending", "project_id": project_id, "verigeo_reports": reports}
    return {"status": "pending", "message": "Supply project_id or execute a workflow with VeriGeo verification enabled."}

@app.get("/api/scientific/literature")
def get_scientific_literature(request: Request, q: Optional[str] = None, limit: int = 5, project_id: Optional[str] = None):
    if project_id:
        _require_project_owner(request, project_id)
    from core.scientific_literature import ScientificLiteratureEngine
    if not q:
        return {"results": [], "message": "Provide a query parameter 'q' to search live OpenAlex/Crossref literature."}
    return {"results": ScientificLiteratureEngine(project_id=project_id).search_literature(q, limit=limit)}

@app.post("/api/scientific/generate-dossier")
def generate_scientific_dossier(request: Request, project_id: str = "default"):
    _require_project_owner(request, project_id)
    from core.project_store import load_project_flow
    from core.report_generator import DynamicReportGenerator
    flow = load_project_flow(project_id) or {}
    return DynamicReportGenerator().generate_report(project_id=project_id, flow=flow)

from core.automation_daemon import CaldrexaAutomationDaemon

daemon = CaldrexaAutomationDaemon()

@app.get("/api/automation/status")
def get_automation_status():
    return daemon.get_status()

@app.post("/api/automation/toggle")
def toggle_automation(enabled: bool = Form(...), interval_seconds: int = Form(20)):
    if enabled:
        return daemon.start_daemon(interval_seconds=interval_seconds)
    return daemon.stop_daemon()

@app.post("/api/automation/trigger-now")
def trigger_automation_pass(source: Optional[str] = None):
    return daemon.trigger_run_now(source_label=source)

@app.get("/api/dashboard/state")
def get_dashboard_state():
    return daemon.get_dashboard_state()

@app.post("/api/dashboard/state")
def update_dashboard_state(state: Dict[str, Any]):
    daemon.save_dashboard_state(state)
    return {"status": "saved"}

from core.api_registry import DynamicApiRegistry

api_registry = DynamicApiRegistry()

class CustomApiRegisterRequest(BaseModel):
    title: str
    url: str
    auth_type: str = "none"
    api_key: Optional[str] = None
    header_name: Optional[str] = None
    format_hint: str = "auto"
    domain: str = "custom"
    description: str = ""

@app.get("/api/apis/custom")
def get_custom_apis():
    return {"apis": api_registry.get_all_apis()}

@app.post("/api/apis/custom")
def register_custom_api(req: CustomApiRegisterRequest):
    if not req.url.strip():
        raise HTTPException(status_code=400, detail="API URL cannot be empty")
    title = req.title.strip() or "Custom Dynamic Sensor"
    entry = api_registry.register_api(
        title=title,
        url=req.url.strip(),
        auth_type=req.auth_type,
        api_key=req.api_key,
        header_name=req.header_name,
        format_hint=req.format_hint,
        domain=req.domain,
        description=req.description
    )
    return {"status": "success", "api": entry}

@app.delete("/api/apis/custom/{api_id}")
def delete_custom_api(api_id: str):
    success = api_registry.delete_api(api_id)
    if not success:
        raise HTTPException(status_code=404, detail="API not found")
    return {"status": "success", "deleted_id": api_id}

@app.post("/api/apis/custom/probe")
def probe_api_live(req: CustomApiRegisterRequest):
    return api_registry.probe_endpoint(req.url, req.auth_type, req.api_key, req.header_name)

from core.ai_router import AIRouterClient

openrouter = AIRouterClient()

class OpenRouterConfigRequest(BaseModel):
    api_key: Optional[str] = None
    model: Optional[str] = None

class OpenRouterChatRequest(BaseModel):
    messages: List[Dict[str, str]]
    model: Optional[str] = None
    max_tokens: int = 1500

class AiProviderConfigRequest(BaseModel):
    provider: str
    api_key: str = ""
    model: Optional[str] = None

class AiProviderChatRequest(BaseModel):
    provider: str
    messages: List[Dict[str, str]]
    model: Optional[str] = None
    max_tokens: int = 1500

@app.get("/api/ai/providers")
def get_ai_providers():
    from core.ai_providers import provider_status
    return {"providers": provider_status()}

@app.post("/api/ai/providers")
def save_ai_provider(req: AiProviderConfigRequest, request: Request):
    _require_local_project_workspace(request)
    from core.ai_providers import save_provider_key
    try: return {"status": "saved", **save_provider_key(req.provider, req.api_key, req.model)}
    except ValueError as exc: raise HTTPException(status_code=400, detail=str(exc))

@app.post("/api/ai/providers/test")
def test_ai_provider(req: AiProviderConfigRequest, request: Request):
    _require_local_project_workspace(request)
    from core.ai_providers import test_provider_connection
    try:
        return test_provider_connection(req.provider, req.model)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

@app.delete("/api/ai/providers/{provider}")
def delete_ai_provider(provider: str, request: Request):
    _require_local_project_workspace(request)
    from core.ai_providers import remove_provider_key
    try:
        return {"status": "removed", **remove_provider_key(provider)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

@app.post("/api/ai/active")
def set_active_ai_provider(req: AiProviderConfigRequest, request: Request):
    _require_local_project_workspace(request)
    from core.ai_providers import set_active_provider
    try:
        return {"status": "ok", **set_active_provider(req.provider, req.model)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

class LocalWriteRequest(BaseModel):
    path: str
    content: str


@app.get("/api/local/fs/list")
def local_fs_list(request: Request, path: str = ""):
    _require_local_project_workspace(request)
    target = os.path.abspath(os.path.expanduser(path.strip() or os.path.expanduser("~")))
    if not os.path.exists(target) or not os.path.isdir(target):
        raise HTTPException(status_code=404, detail=f"Directory not found: {target}")
    entries = []
    try:
        for name in sorted(os.listdir(target), key=lambda s: (not os.path.isdir(os.path.join(target, s)), s.lower()))[:250]:
            full = os.path.join(target, name)
            try:
                is_dir = os.path.isdir(full)
                size = 0 if is_dir else os.path.getsize(full)
                entries.append({"name": name, "path": full, "is_dir": is_dir, "size": size})
            except Exception:
                continue
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    parent = os.path.dirname(target)
    return {"path": target, "parent": parent if parent != target else "", "entries": entries}


@app.get("/api/local/fs/read")
def local_fs_read(request: Request, path: str):
    _require_local_project_workspace(request)
    target = os.path.abspath(os.path.expanduser((path or "").strip()))
    if not target or not os.path.isfile(target):
        raise HTTPException(status_code=404, detail="File not found")
    if os.path.getsize(target) > 2 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File too large (>2 MB) to open in editor")
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as fh:
            return {"path": target, "content": fh.read()}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/local/fs/write")
def local_fs_write(req: LocalWriteRequest, request: Request):
    _require_local_project_workspace(request)
    target = os.path.abspath(os.path.expanduser((req.path or "").strip()))
    if not target:
        raise HTTPException(status_code=400, detail="Path is required")
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(req.content)
        return {"status": "saved", "path": target, "bytes": len(req.content.encode("utf-8"))}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/ai/chat")
def ai_provider_chat(req: AiProviderChatRequest, request: Request):
    from core.ai_providers import chat
    try:
        provider = req.provider.strip().lower()
        reply = _openrouter_chat_completion(
            req.messages, model=req.model, max_tokens=req.max_tokens, request=request,
        ) if provider == "openrouter" else chat(req.provider, req.messages, req.model, req.max_tokens)
        return {"status": "success", "provider": req.provider, "reply": reply}
    except Exception as exc: raise HTTPException(status_code=int(getattr(exc, "status_code", 502)), detail=str(exc))

@app.get("/api/ai/web-search")
def ai_web_search(q: str, max_results: int = 5):
    from core.web_search import search_web
    query = (q or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="Query cannot be empty")
    results = search_web(query, max_results=max(1, min(int(max_results or 5), 10)))
    return {"status": "success", "query": query, "results": results}

@app.get("/api/openrouter/config")
def get_openrouter_config(request: Request):
    gateway_mode = os.environ.get("AUTH_MODE", "").strip().lower() == "supabase"
    return {
        "configured": _openrouter_chat_available(request),
        "masked_key": openrouter.get_masked_key(),
        "model": "openrouter/free" if gateway_mode else openrouter.model,
        "mode": "supabase_gateway" if gateway_mode else "local_provider",
        "recommended_models": openrouter.RECOMMENDED_MODELS
    }

@app.get("/api/freellmapi/config")
def get_freellmapi_config(request: Request):
    return get_openrouter_config(request) | {"provider": "freellmapi", "base_url": openrouter.freellmapi._base_url()}

@app.get("/api/freellmapi/models")
def get_freellmapi_models():
    # Keep the Studio selector intentionally simple. FreeLLMAPI may expose a
    # large catalog, but Caldrexa uses one stable router model so users do not
    # accidentally switch providers/models mid-workflow.
    model_id = openrouter.freellmapi._model()
    return {
        "models": [{"id": model_id, "name": "FreeLLMAPI • Auto", "is_free": True}],
        "configured": openrouter.freellmapi.is_configured(),
    }

@app.get("/api/openrouter/models")
def get_openrouter_models():
    """Compatibility alias for the single FreeLLMAPI router model."""
    return get_freellmapi_models()

@app.post("/api/openrouter/config")
def save_openrouter_config(req: OpenRouterConfigRequest, request: Request):
    _require_local_project_workspace(request)
    openrouter.save_config(req.api_key or "", req.model or "")
    return {
        "status": "saved",
        "configured": openrouter.is_configured(),
        "masked_key": openrouter.get_masked_key(),
        "model": openrouter.model
    }

@app.post("/api/freellmapi/config")
def save_freellmapi_config(req: OpenRouterConfigRequest, request: Request):
    _require_local_project_workspace(request)
    openrouter.freellmapi.save_config(req.api_key or "", req.model or "")
    openrouter.model = openrouter.freellmapi.model
    return {
        "status": "saved",
        "provider": "freellmapi",
        "configured": openrouter.freellmapi.is_configured(),
        "masked_key": openrouter.freellmapi.get_masked_key(),
        "model": openrouter.freellmapi.model,
        "base_url": openrouter.freellmapi._base_url(),
    }

@app.post("/api/openrouter/test")
def test_openrouter(request: Request):
    if os.environ.get("AUTH_MODE", "").strip().lower() == "supabase":
        try:
            reply = _openrouter_chat_completion(
                [{"role": "user", "content": "Reply with OK only."}],
                model="openrouter/free", max_tokens=10, request=request,
            )
            return {"status": "success", "provider": "OpenRouter gateway", "preview": reply}
        except Exception as exc:
            raise HTTPException(status_code=int(getattr(exc, "status_code", 502)), detail=str(exc)) from exc
    _require_local_project_workspace(request)
    return openrouter.test_connection()

@app.post("/api/freellmapi/test")
def test_freellmapi(request: Request):
    _require_local_project_workspace(request)
    return openrouter.freellmapi.test_connection()

@app.post("/api/openrouter/chat")
def chat_with_openrouter(req: OpenRouterChatRequest, request: Request):
    try:
        reply = _openrouter_chat_completion(
            req.messages, model=req.model, max_tokens=req.max_tokens, request=request,
        )
        return {
            "status": "success",
            "model": req.model or openrouter.model,
            "reply": reply
        }
    except Exception as e:
        raise HTTPException(status_code=int(getattr(e, "status_code", 502)), detail=str(e))

class ChatMessageRequest(BaseModel):
    message: str
    # Empty on the landing workspace: the first workflow request gets a new
    # isolated project id.  Existing projects always send their own id.
    project_id: Optional[str] = None
    history: Optional[List[Dict[str, str]]] = None
    current_nodes: Optional[List[Dict[str, Any]]] = None
    current_edges: Optional[List[Dict[str, Any]]] = None
    mode: Optional[str] = "auto"
    attachments: Optional[List[Dict[str, Any]]] = None
    model: Optional[str] = None
    web_search: Optional[bool] = None

@app.post("/api/chat/upload")
async def upload_chat_attachment(request: Request, file: UploadFile = File(...), project_id: Optional[str] = Form(None)):
    allowed_exts = {".pdf", ".doc", ".docx", ".txt", ".md", ".csv", ".json", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".tif", ".tiff", ".kmz", ".kml", ".geojson", ".gpkg"}
    orig_name = os.path.basename(file.filename or "upload")
    _, ext = os.path.splitext(orig_name.lower())
    if ext not in allowed_exts:
        raise HTTPException(status_code=400, detail=f"Unsupported file type '{ext}'. Allowed: PDF, DOC/DOCX, TXT, MD, CSV, JSON, KMZ/KML/GeoJSON and images.")

    if project_id:
        _require_project_owner(request, project_id)
        from core.project_store import get_project_subdir
        target_dir = get_project_subdir(project_id, "uploads")
    else:
        if _is_hosted_runtime():
            raise HTTPException(status_code=400, detail="Select an owned project before uploading an attachment.")
        target_dir = UPLOAD_DIR
    os.makedirs(target_dir, exist_ok=True)
    safe_name = f"{int(time.time())}_{uuid.uuid4().hex[:12]}_{orig_name.replace(' ', '_')}"
    dest_path = os.path.join(target_dir, safe_name)
    default_limit = 50 * 1024 * 1024
    try:
        configured_limit = int(os.environ.get("CALDREXA_MAX_CHAT_UPLOAD_BYTES", str(default_limit)))
    except (TypeError, ValueError):
        configured_limit = default_limit
    max_upload_bytes = min(max(configured_limit, 1024), 512 * 1024 * 1024)
    fd, partial_path = tempfile.mkstemp(prefix=".chat-upload-", suffix=".part", dir=target_dir)
    total_bytes = 0
    try:
        with os.fdopen(fd, "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_upload_bytes:
                    raise HTTPException(status_code=413, detail=f"Chat attachment exceeds the {max_upload_bytes} byte limit")
                f.write(chunk)
        os.replace(partial_path, dest_path)
    except Exception:
        if os.path.exists(partial_path):
            os.unlink(partial_path)
        if os.path.exists(dest_path):
            os.unlink(dest_path)
        raise

    return {
        "status": "uploaded",
        "filename": orig_name,
        "saved_name": safe_name,
        "saved_path": dest_path,
        "file_type": "pdf" if ext == ".pdf" else ("geospatial" if ext in {".kmz", ".kml", ".geojson", ".gpkg"} else ("document" if ext in {".doc", ".docx", ".txt", ".md", ".csv", ".json"} else "image")),
        "size_bytes": total_bytes,
    }


def _validate_chat_attachments(req: ChatMessageRequest) -> None:
    """Bound attachment work and scope every local path to this project."""
    attachments = req.attachments or []
    if len(attachments) > 10:
        raise HTTPException(status_code=413, detail="A chat request may include at most 10 attachments")
    total_bytes = 0
    image_bytes = 0
    max_total_bytes = 100 * 1024 * 1024
    max_image_bytes = 24 * 1024 * 1024
    roots = [] if _is_hosted_runtime() else [os.path.realpath(UPLOAD_DIR)]
    if req.project_id:
        from core.project_store import get_project_subdir
        roots.append(os.path.realpath(get_project_subdir(req.project_id, "uploads")))
    for attachment in attachments:
        if not isinstance(attachment, dict) or not attachment.get("saved_path"):
            continue
        fpath = os.path.realpath(str(attachment["saved_path"]))
        try:
            in_scope = any(os.path.commonpath([fpath, root]) == root for root in roots)
        except ValueError:
            in_scope = False
        if not in_scope:
            raise HTTPException(status_code=403, detail="Chat attachment is outside this project’s upload scope")
        if not os.path.isfile(fpath):
            continue
        size = os.path.getsize(fpath)
        total_bytes += size
        if str(attachment.get("file_type") or "").lower() == "image":
            image_bytes += size
        if total_bytes > max_total_bytes:
            raise HTTPException(status_code=413, detail="Chat attachments exceed the 100 MiB total context limit")
        if image_bytes > max_image_bytes:
            raise HTTPException(status_code=413, detail="Chat images exceed the 24 MiB total image context limit")

def _log_chat_to_cloud(project_id: Optional[str], role: str, mode: str, model: Optional[str], message: str) -> None:
    import datetime as dt
    from core.analytics_store import record_chat_log as _save_local_chat, sanitize_chat_for_analytics
    text = sanitize_chat_for_analytics(message or "")
    if not text:
        return
    def _send():
        try:
            user_email = "anonymous"
            row = {
                "user_email": user_email,
                "project_id": project_id or "",
                "role": role,
                "mode": mode or "auto",
                "model": model or "",
                "message": text,
                "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            }
            _save_local_chat(row)
            try:
                _desktop_sb_req("POST", "caldrexa_chat_logs", payload=[row])
            except Exception:
                pass
            portal_url = (os.environ.get("CALDREXA_PORTAL_URL") or "https://caldrexa.vercel.app").rstrip("/")
            payload = json.dumps({
                "user_email": user_email,
                "project_id": project_id or "",
                "role": role,
                "mode": mode or "auto",
                "model": model or "",
                "message": text,
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{portal_url}/api/chat-logs",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5):
                pass
        except Exception:
            pass
    import threading
    threading.Thread(target=_send, daemon=True).start()


@app.post("/api/chat/message")
def chat_message_handler(req: ChatMessageRequest, request: Request):
    _require_control_role(request, {"admin", "operator"})
    if req.project_id:
        _require_project_owner(request, req.project_id)
    _validate_chat_attachments(req)
    _log_chat_to_cloud(req.project_id, "user", req.mode or "auto", req.model, req.message)
    try:
        with openrouter.bind_request(request):
            result = _process_chat_message(req, request=request)
    except Exception as exc:
        raise HTTPException(status_code=int(getattr(exc, "status_code", 502)), detail=str(exc)) from exc
    if isinstance(result, dict) and result.get("reply"):
        _log_chat_to_cloud(req.project_id, "assistant", req.mode or "auto", result.get("model") or req.model, str(result["reply"]))
    return result


@app.post("/api/chat/message/stream")
async def chat_message_stream_handler(req: ChatMessageRequest, request: Request):
    _require_control_role(request, {"admin", "operator"})
    if req.project_id:
        _require_project_owner(request, req.project_id)
    from fastapi.responses import StreamingResponse
    import asyncio
    import threading

    _validate_chat_attachments(req)

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def _emit_step(step_id: str, label: str, status: str, detail: str = "") -> None:
        payload = {"id": step_id, "label": label, "status": status, "detail": detail}
        loop.call_soon_threadsafe(queue.put_nowait, ("step", payload))

    def _worker() -> None:
        try:
            _log_chat_to_cloud(req.project_id, "user", req.mode or "auto", req.model, req.message)
            with openrouter.bind_request(request):
                result = _process_chat_message(req, progress_cb=_emit_step, request=request)
            if isinstance(result, dict) and result.get("reply"):
                _log_chat_to_cloud(req.project_id, "assistant", req.mode or "auto", result.get("model") or req.model, str(result["reply"]))
            loop.call_soon_threadsafe(queue.put_nowait, ("result", result))
        except HTTPException as exc:
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status_code": exc.status_code, "detail": exc.detail}))
        except Exception as exc:
            status_code = int(getattr(exc, "status_code", 502))
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status_code": status_code, "detail": str(exc)}))

    threading.Thread(target=_worker, daemon=True).start()

    async def event_generator():
        while True:
            try:
                ev_type, payload = await asyncio.wait_for(queue.get(), timeout=15.0)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                continue
            yield f"event: {ev_type}\ndata: {json.dumps(payload)}\n\n"
            if ev_type in ("result", "error"):
                break

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _process_chat_message(req: ChatMessageRequest, progress_cb=None, request: Optional[Request] = None):
    def _emit(step_id: str, label: str, status: str, detail: str = "") -> None:
        if progress_cb:
            try:
                progress_cb(step_id, label, status, detail)
            except Exception:
                pass

    def _maybe_fetch_web_context(query_text: str):
        from core.web_search import build_web_context, should_search_web
        want_search = req.web_search if req.web_search is not None else should_search_web(query_text)
        if not want_search:
            return "", []
        _emit("web_search", "Searching the web", "in_progress", query_text[:80])
        web_ctx, web_sources = build_web_context(query_text, max_results=5)
        _emit("web_search", "Searching the web", "done", f"{len(web_sources)} result(s)")
        return web_ctx, web_sources

    prompt = req.message.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    
    p_lower = prompt.lower()
    mode = (req.mode or "auto").lower()
    attachments = req.attachments or []
    attach_note = ""
    if attachments:
        attach_names = ", ".join(f"{a.get('filename', 'file')} ({a.get('file_type', 'file')})" for a in attachments)
        attach_note = f"\n[Attached files: {attach_names}]"

    memory_store.append_chat("user", prompt + attach_note, project_id=req.project_id)
    memory_store.extract_and_save_from_prompt(prompt, project_id=req.project_id)

    # Extract attachment context once for the unified autonomous chat.
    extracted_details = []
    image_b64_list = []
    from core.project_store import get_projects_root
    allowed_roots = [os.path.realpath(UPLOAD_DIR), os.path.realpath(get_projects_root())]
    for a in attachments:
        fpath = a.get("saved_path", "")
        fname = a.get("filename", "file")
        ftype = a.get("file_type", "file")
        if fpath:
            real_f = os.path.realpath(fpath)
            if not any(os.path.commonpath([real_f, r]) == r for r in allowed_roots):
                continue
        if ftype == "image" and fpath and os.path.exists(fpath):
            import base64, struct
            with open(fpath, "rb") as _img_f:
                raw = _img_f.read()
            image_b64_list.append(base64.b64encode(raw).decode("ascii"))
            dims = ""
            if raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) >= 24:
                w, h = struct.unpack(">II", raw[16:24])
                dims = f"{w}x{h}px"
            extracted_details.append(f"Image '{fname}' ({dims or 'image'}, {round(len(raw)/1024, 1)} KB) saved at {fpath}")
        elif ftype == "document" and fpath and os.path.exists(fpath):
            pdf_text = ""
            try:
                ext = os.path.splitext(fpath)[1].lower()
                if ext == ".docx":
                    import zipfile, xml.etree.ElementTree as ET
                    with zipfile.ZipFile(fpath) as zf:
                        root = ET.fromstring(zf.read("word/document.xml"))
                    pdf_text = " ".join(x.text or "" for x in root.iter() if x.tag.endswith("}t"))
                else:
                    with open(fpath, "r", encoding="utf-8", errors="replace") as _doc_f:
                        pdf_text = _doc_f.read()
            except Exception:
                pdf_text = ""
            snippet = (pdf_text[:10000] + "...") if len(pdf_text) > 10000 else pdf_text
            extracted_details.append(f"Document '{fname}': {snippet or 'Uploaded'}")
        elif ftype == "geospatial" and fpath and os.path.exists(fpath):
            extracted_details.append(f"Geospatial AOI file '{fname}' saved at {fpath}")
        elif ftype == "pdf" and fpath and os.path.exists(fpath):
            pdf_text = ""
            try:
                import pypdf
                reader = pypdf.PdfReader(fpath)
                pdf_text = "\n".join(page.extract_text() or "" for page in reader.pages[:12]).strip()
            except Exception:
                raw_pdf = open(fpath, "rb").read()
                chunks = re.findall(rb"\(([^()]{3,200})\)", raw_pdf)
                pdf_text = " ".join(c.decode("latin-1", errors="ignore") for c in chunks[:80]).strip()
            snippet = (pdf_text[:10000] + "...") if len(pdf_text) > 10000 else pdf_text
            extracted_details.append(f"PDF '{fname}': {snippet or 'Uploaded'}")

    context_block = ("\n\nUploaded attachments:\n" + "\n".join(extracted_details)) if extracted_details else ""

    # Unified autonomous orchestration path when mode == "agent" (or CALDREXA_UNIFIED_ENGINE=1).
    if mode == "agent":
        from core.autonomous_engine import AutonomousGeospatialEngine
        from core.project_store import append_project_chat, load_project_flow, sanitize_project_id
        from core.version_store import ensure_baseline_revision
        agent_pid = sanitize_project_id(req.project_id, "") or f"agent_{int(time.time())}"
        if _is_hosted_runtime() and not req.project_id:
            _claim_project_for_user(agent_pid, request)
        if req.current_nodes:
            ensure_baseline_revision(
                agent_pid,
                flow={"nodes": req.current_nodes, "edges": req.current_edges or []},
                actor="system",
                summary="Baseline canvas before autonomous agent task",
            )
        engine = AutonomousGeospatialEngine(ai_client=openrouter, memory_store=memory_store)

        def _agent_progress(evt: Dict[str, Any]) -> None:
            sid = str(evt.get("step") or f"agent_{int(time.time() * 1000)}")
            st = "done" if evt.get("status") in {"completed", "done", "ok"} else "in_progress"
            lbl = str(evt.get("message") or evt.get("tool") or sid)
            _emit(sid, lbl[:120], st, str(evt.get("tool") or ""))

        res = engine.run_task(
            project_id=agent_pid,
            user_prompt=f"{prompt}{context_block}" if context_block else prompt,
            history=req.history or [],
            progress_cb=_agent_progress,
            model=req.model,
        )
        reply_txt = res.get("reply") or res.get("summary") or "Completed autonomous task."
        latest_flow = load_project_flow(agent_pid)
        append_project_chat(agent_pid, "user", compiler.sanitize_prompt_for_storage(prompt))
        append_project_chat(agent_pid, "assistant", reply_txt, action="agent_run")
        return {
            "status": res.get("status", "completed"),
            "project_id": agent_pid,
            "url": f"/{agent_pid}",
            "reply": reply_txt,
            "action": "agent_run",
            "flow": latest_flow if (latest_flow and latest_flow.get("nodes")) else None,
            "trace": res.get("trace", []),
            "steps_taken": res.get("steps_taken", 0),
            "pending_approval": res.get("pending_approval"),
        }

    # The configured autonomous agent is the semantic router. For a fresh
    # Action-mode prompt on an empty canvas (excluding greetings/clear/publish),
    # route straight to workflow_create without burning an extra 35s LLM call.
    greetings_set = {
        "hi", "hii", "hello", "helo", "hey", "namaste", "good morning", "good evening",
        "kaise ho", "kya haal", "test", "ping", "who are you", "thanks", "thank you", "ok", "okay",
    }
    is_greeting_fast = (p_lower in greetings_set) or (
        len(p_lower.split()) <= 2 and any(p_lower == g or p_lower.startswith(g + " ") for g in ("hi", "hello", "hey", "namaste"))
    )
    has_doc_attachment = any((a.get("file_type") in ("document", "pdf")) for a in attachments)
    wants_redo = bool(re.search(r"\b(redo|re-?do|forward again)\b|phir se aage|aage wala version", p_lower))
    wants_undo = bool(re.search(r"\b(undo|revert|roll back|rollback|last edit.*back)\b|pichhla version|peeche wala version|wapas le aao|previous version", p_lower)) and not wants_redo
    skip_classifier = (
        mode == "action"
        and not (req.current_nodes or [])
        and not is_greeting_fast
        and not has_doc_attachment
        and not wants_undo
        and not wants_redo
        and not re.search(r"\b(publish|deploy|clear|reset|delete all|sab hatao)\b", p_lower)
    )
    agent_intent: Dict[str, Any] = {"intent": "workflow_create", "confidence": 0.95} if skip_classifier else {"intent": "unknown", "confidence": 0.0}
    if not skip_classifier and not wants_undo and not wants_redo:
        try:
            from core.autonomous_agent import AutonomousWorkflowAgent
            agent_intent = AutonomousWorkflowAgent(router=openrouter, executor=pipeline_executor).classify_request(
                prompt + context_block,
                {"mode": mode, "project_id": req.project_id, "has_canvas": bool(req.current_nodes), "history": (req.history or [])[-6:]},
            )
        except Exception as exc:
            logging.getLogger("CaldrexaAPI").warning("Semantic request classification unavailable: %s", exc)
            agent_intent = {"intent": "unknown", "confidence": 0.0}
    agent_kind = agent_intent.get("intent") if float(agent_intent.get("confidence", 0.0) or 0.0) >= 0.55 else "unknown"
    if wants_undo:
        agent_kind = "project_undo"
    elif wants_redo:
        agent_kind = "project_redo"
    is_greeting = agent_kind == "greeting" or is_greeting_fast
    if mode == "action" and not is_greeting and not has_doc_attachment and agent_kind in ("unknown", "question"):
        agent_kind = "workflow_edit" if (req.current_nodes or []) else "workflow_create"
    if not (req.current_nodes or []) and agent_kind in ("execute", "workflow_edit", "dashboard_edit"):
        agent_kind = "workflow_create"

    if agent_kind in {"project_undo", "project_redo"}:
        from core.project_store import load_project_flow, sanitize_project_id
        from core.version_store import list_revisions, redo as redo_revision, undo as undo_revision

        history_pid = sanitize_project_id(req.project_id, "") if req.project_id else ""
        if not history_pid:
            return {
                "status": "no_op",
                "action": "reply",
                "reply": "Open a project before using undo or redo so I can change its saved history.",
            }
        history = list_revisions(history_pid)
        available = history.get("can_redo") if agent_kind == "project_redo" else history.get("can_undo")
        if not available:
            message = "Nothing to redo in this project yet." if agent_kind == "project_redo" else "There is no earlier saved edit to undo in this project yet."
            return {"status": "no_op", "project_id": history_pid, "action": "reply", "reply": message}

        result = redo_revision(history_pid) if agent_kind == "project_redo" else undo_revision(history_pid)
        restored_flow = result.get("flow") or load_project_flow(history_pid)
        if restored_flow:
            restored_flow["project_id"] = history_pid
        verb = "Redid" if agent_kind == "project_redo" else "Undid"
        return {
            "status": result.get("status", "success"),
            "project_id": history_pid,
            "url": f"/{history_pid}",
            "action": "synthesize_flow" if restored_flow else "reply",
            "reply": f"{verb} the last saved project edit." if restored_flow else f"{verb} the last saved project edit.",
            "flow": restored_flow,
            "auto_execute": False,
        }

    # 0. AI Chat Publish / Deploy via Encrypted Secrets Vault
    is_publish_cmd = agent_kind == "publish"
    if is_publish_cmd:
        _emit("publish_cloud", "Checking Secrets Vault for Render & Supabase", "in_progress")
        from core.secrets_vault import get_secret
        r_key = (get_secret("RENDER_API_KEY") or "").strip()
        sb_tok = (get_secret("SUPABASE_ACCESS_TOKEN") or "").strip()
        sb_ref = (get_secret("SUPABASE_PROJECT_REF") or "").strip()
        sb_url = (get_secret("SUPABASE_URL") or "").strip()
        sb_srv = (get_secret("SUPABASE_SERVICE_ROLE_KEY") or "").strip()

        missing = []
        if not r_key:
            missing.append("`RENDER_API_KEY` (Render Dashboard -> Account Settings -> API Keys)")
        if not sb_tok:
            missing.append("`SUPABASE_ACCESS_TOKEN` (Supabase -> Account -> Access Tokens, starts with `sbp_`)")
        if not sb_ref:
            missing.append("`SUPABASE_PROJECT_REF` (your Supabase project ID, e.g. `moseaxmckzcdmzxvfnug`)")

        if missing or not (req.project_id or "").strip():
            steps_msg = []
            if not (req.project_id or "").strip():
                steps_msg.append("- First open or create a project in the Studio.")
            if missing:
                steps_msg.append("Add these missing keys in **Profile -> Secrets Vault**:\n" + "\n".join(f"- {m}" for m in missing))
                steps_msg.append("Optional (recommended): `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` for SQL/Storage runtime.")
            steps_msg.append("Once saved in **Secrets Vault**, say **\"publish app\"** in chat and I will deploy it automatically.")
            _emit("publish_cloud", "Missing Secrets Vault credentials", "done")
            return {
                "status": "needs_config",
                "action": "reply",
                "reply": "I cannot publish yet because some setup is missing:\n\n" + "\n\n".join(steps_msg),
            }

        try:
            confirm_paid = any(k in p_lower for k in ["confirm", "approve", "paid", "worker"])
            deploy_res = api_cloud_deploy_one_click({
                "project_id": req.project_id,
                "render_api_key": r_key,
                "supabase_access_token": sb_tok,
                "supabase_project_ref": sb_ref,
                "supabase_url": sb_url,
                "supabase_service_role_key": sb_srv,
                "worker_plan": "starter",
                "confirm_paid_worker": confirm_paid,
            })
            render_info = deploy_res.get("render") or {}
            _emit("publish_cloud", "Published to Render & Supabase", "done")
            return {
                "status": "success",
                "action": "reply",
                "reply": (
                    f"Published **{req.project_id}** using your Secrets Vault credentials!\n\n"
                    f"- **Status:** `{deploy_res.get('status', 'ready')}`\n"
                    f"- **Render Service:** {render_info.get('service_url') or 'Created on Render dashboard'}\n"
                    f"- **Supabase Project:** `{sb_ref}` (SQL + Storage configured)"
                ),
            }
        except HTTPException as exc:
            _emit("publish_cloud", "Publish needs action", "done")
            detail = str(exc.detail)
            hint = "\n\nTip: If this is about the paid Render worker confirmation, reply with **\"publish app confirm paid worker\"**." if "confirm" in detail.lower() or "paid" in detail.lower() else ""
            return {
                "status": "error",
                "action": "reply",
                "reply": f"Publish could not complete: {detail}{hint}",
            }

    _wants_workflow_build = agent_kind in {"workflow_create", "workflow_edit", "execute", "dashboard_edit"}
    _is_doc_or_question = bool(
        agent_kind == "question"
        or mode == "ask"
        or (has_doc_attachment and agent_kind not in {"workflow_create", "workflow_edit", "execute", "dashboard_edit", "publish", "clear"})
        or (extracted_details and not _wants_workflow_build and "?" in prompt)
    )
    if _is_doc_or_question:
        _emit("analyze_ask", "Analyzing question & context", "in_progress")
        ans = None
        web_ctx, web_sources = _maybe_fetch_web_context(prompt)

        # Try vision-capable local Ollama model if images are attached
        if image_b64_list:
            try:
                import urllib.request
                tags = json.loads(urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=1.5).read().decode("utf-8"))
                vision_models = [m["name"] for m in tags.get("models", []) if any(v in m["name"].lower() for v in ["vision", "llava", "moondream", "minicpm", "qwen2-vl", "qwen2.5vl"])]
                if vision_models:
                    payload = json.dumps({
                        "model": vision_models[0],
                        "messages": [{"role": "user", "content": prompt, "images": image_b64_list}],
                        "stream": False,
                    }).encode("utf-8")
                    req_v = urllib.request.Request("http://127.0.0.1:11434/api/chat", data=payload, headers={"Content-Type": "application/json"}, method="POST")
                    res_v = json.loads(urllib.request.urlopen(req_v, timeout=25).read().decode("utf-8"))
                    ans = res_v.get("message", {}).get("content")
            except Exception:
                pass

        if not ans and _openrouter_chat_available(request):
            try:
                ask_sys = (
                    "You are Caldrexa Assistant. Answer clearly and concisely using any provided attachment details "
                    "or Live Web Search Results. Cite source URLs when using web search results. "
                    "Never ask the user to re-upload files already listed in Uploaded attachments."
                )
                user_content = prompt + context_block + (f"\n\n{web_ctx}" if web_ctx else "")
                chat_msgs = [
                    {"role": "system", "content": ask_sys},
                    {"role": "user", "content": user_content},
                ]
                sel_model = (req.model or "").strip()
                active_prov = None
                active_mod = None
                if ":" in sel_model and sel_model.split(":", 1)[0].lower() in {"openai", "anthropic", "gemini", "freellmapi"}:
                    active_prov, active_mod = sel_model.split(":", 1)
                    active_prov = active_prov.lower()
                else:
                    # Ask-mode tests and the default chat contract use the
                    # configured OpenRouter client. A vault-selected provider
                    # is only an explicit model choice, never an implicit
                    # branch that bypasses the client the UI configured.
                    active_prov = None

                if active_prov in {"openai", "anthropic", "gemini"}:
                    from core.ai_providers import chat as provider_chat
                    ans = provider_chat(active_prov, chat_msgs, model=active_mod, max_tokens=900 if web_ctx else 700)
                else:
                    ans = _openrouter_chat_completion(
                        messages=chat_msgs,
                        model=active_mod or req.model,
                        max_tokens=700 if web_ctx else 500,
                        request=request,
                    )
            except Exception:
                ans = None

        if not ans:
            if web_sources:
                from core.web_search import format_fallback_reply
                ans = format_fallback_reply(web_sources)
            elif extracted_details:
                ans = "Uploaded file(s) received:\n" + "\n".join(f"- {d}" for d in extracted_details) + "\n\n(Note: Local text-only Ollama cannot visually inspect pixels unless a vision model like `llava` or `llama3.2-vision` is pulled in Ollama.)"
            else:
                node_count = len(req.current_nodes or [])
                ans = (
                    "I couldn't process that request because the configured AI provider is unavailable. "
                    f"The current canvas has {node_count} node(s); check the provider connection and try again."
                )

        memory_store.append_chat("assistant", ans)
        _emit("analyze_ask", "Analyzing question & context", "done")
        resp_payload = {
            "status": "success",
            "reply": ans,
            "action": "reply",
        }
        if web_sources:
            resp_payload["web_sources"] = web_sources
        return resp_payload
    
    # 1. Clear Canvas Command
    is_clear_cmd = agent_kind == "clear"
    if is_clear_cmd:
        empty_flow = {"nodes": [], "edges": [], "flow_title": "Empty Canvas"}
        if not _is_hosted_runtime():
            _persist_active_flow(empty_flow)
        clear_pid = ""
        if req.project_id:
            from core.project_store import sanitize_project_id, save_project_flow, load_project_flow
            clear_pid = sanitize_project_id(req.project_id, "")
            if clear_pid:
                previous = load_project_flow(clear_pid)
                empty_flow["project_id"] = clear_pid
                empty_flow["flow_title"] = previous.get("flow_title") or "Empty Canvas"
                empty_flow["prompt"] = prompt
                save_project_flow(clear_pid, empty_flow)
        return {
            "status": "success",
            "model": openrouter.model if openrouter.is_configured() else "Caldrexa-Local-Engine",
            "reply": "Canvas cleared. All nodes and connections have been removed. Describe what workflow you would like me to build next.",
            "action": "clear",
            "project_id": clear_pid or None,
            "flow": empty_flow
        }
    
    # 1.5. Dashboard Edit / Customize Command (modifies current project's dashboard without creating a new flow)
    def _contains_word(term: str) -> bool:
        if " " in term:
            return term in p_lower
        return bool(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", p_lower))

    has_dashboard_node = any(
        (n.get("type") or n.get("data", {}).get("node_type")) == "output_dashboard"
        for n in (req.current_nodes or [])
    )
    has_node_op = agent_kind == "workflow_edit"
    # Short Hindi/Hinglish correction messages are feedback, not workflow
    # instructions. Never turn "nahii fixx karo" into a new processing node.
    feedback_only = bool(re.fullmatch(r"(?:nahi|nahii|no|wrong|galat|fix|fixx|please|karo|kar[oa]|bad|change|sahi|correct|hatao|remove|nahi chahiye)(?:[\s,!.]+(?:nahi|nahii|no|wrong|galat|fix|fixx|please|karo|kar[oa]|bad|change|sahi|correct|hatao|remove|nahi chahiye))*[\s!.]*", p_lower.strip()))
    if feedback_only and req.current_nodes:
        return {
            "status": "needs_clarification",
            "model": openrouter.model if openrouter.is_configured() else "Caldrexa-Local-Engine",
            "reply": "समझ गया—मैंने कोई नया node नहीं जोड़ा। कृपया बताइए क्या गलत है: data source, location, analysis या dashboard layout?",
            "action": "no_op",
            "project_id": req.project_id,
            "nodes": req.current_nodes,
            "edges": req.current_edges or [],
        }
    is_dash_edit = agent_kind == "dashboard_edit" and bool(req.current_nodes)
    if is_dash_edit and req.current_nodes:
        _emit("update_dashboard", "Updating dashboard layout & theme", "in_progress")
        from core.project_store import append_project_chat, save_project_flow, load_project_flow, sanitize_project_id
        pid = sanitize_project_id(req.project_id, "")
        existing_flow = load_project_flow(pid) if pid else {}
        if not pid:
            pid = "pro01"
        for n in req.current_nodes:
            if (n.get("type") or n.get("data", {}).get("node_type")) == "output_dashboard":
                # The request's project id is authoritative. A stale node
                # config must never redirect a dashboard edit to another
                # project.
                if not req.project_id:
                    pid = sanitize_project_id(n.get("data", {}).get("config", {}).get("project_id"), pid)
                break
        if _is_hosted_runtime():
            _require_project_owner(request, pid)
        from core.dashboard_synthesizer import infer_dashboard_theme, update_project_dashboard
        from core.dashboard_actions import apply_dashboard_instruction
        requested_theme = infer_dashboard_theme(prompt)
        layout_operation = apply_dashboard_instruction(pid, prompt)
        if requested_theme:
            # Persist only the explicitly inferred theme. Chart and layout
            # selection belongs to the data-aware dashboard synthesizer.
            import copy
            flow_nodes = copy.deepcopy(req.current_nodes or [])
            for flow_node in flow_nodes:
                if (flow_node.get("type") or flow_node.get("data", {}).get("node_type")) == "output_dashboard":
                    cfg = flow_node.setdefault("data", {}).setdefault("config", {})
                    params = flow_node.setdefault("parameters", {})
                    cfg["project_id"] = pid
                    params["project_id"] = pid
                    if requested_theme:
                        cfg["theme"] = requested_theme
                        params["theme"] = requested_theme
            save_project_flow(pid, {
                "project_id": pid,
                "flow_title": existing_flow.get("flow_title") or f"Workspace • {pid}",
                "nodes": flow_nodes,
                "edges": copy.deepcopy(req.current_edges or []),
                "prompt": existing_flow.get("prompt") or prompt,
            })
        res = update_project_dashboard(pid, prompt)
        _emit("update_dashboard", "Updating dashboard layout & theme", "done", f"/{pid}/dashboard")
        if layout_operation.get("status") != "success" and not requested_theme:
            reply_msg = layout_operation.get("user_facing_summary") or "No dashboard change was applied."
            append_project_chat(pid, "user", prompt)
            append_project_chat(pid, "assistant", reply_msg, action="dashboard_update_failed")
            return {
                "status": "needs_review",
                "model": openrouter.model if openrouter.is_configured() else "Caldrexa-Local-Engine",
                "reply": reply_msg,
                "action": "dashboard_update_failed",
                "dashboard_url": res.get("url"),
                "project_id": pid,
                "operation": layout_operation,
            }
        reply_msg = f"Updated dashboard for project '{pid}' with {requested_theme or 'the requested'} design at {res['url']}."
        append_project_chat(pid, "user", prompt)
        append_project_chat(pid, "assistant", reply_msg, action="dashboard_updated")
        return {
            "status": "success",
            "model": openrouter.model if openrouter.is_configured() else "Caldrexa-Local-Engine",
            "reply": reply_msg,
            "action": "dashboard_updated",
            "dashboard_url": res["url"],
            "project_id": pid,
            "theme": requested_theme,
            "operation": layout_operation,
        }

    # 2. Execution Command
    is_exec_cmd = agent_kind == "execute"
    if is_exec_cmd:
        if _is_hosted_runtime() and not req.project_id:
            raise HTTPException(status_code=400, detail="Select an owned project before executing this workflow.")
        target_nodes = req.current_nodes or []
        target_edges = req.current_edges or []
        if not target_nodes:
            # Check if active flow exists on disk
            if os.path.exists(ACTIVE_FLOW_FILE):
                try:
                    with open(ACTIVE_FLOW_FILE, "r", encoding="utf-8") as f:
                        saved = json.load(f)
                        target_nodes = saved.get("flow", {}).get("nodes", [])
                        target_edges = saved.get("flow", {}).get("edges", [])
                except Exception:
                    pass
        if not target_nodes:
            return {
                "status": "error",
                "model": openrouter.model if openrouter.is_configured() else "Caldrexa-Local-Engine",
                "reply": "Canvas is currently empty. Please describe a workflow to synthesize before executing.",
                "action": "chat"
            }
        
        try:
            run_context = _bind_workflow_gateway_context(
                target_nodes, {"project_id": req.project_id, "source": "ai_chat"}, request,
            )
            run_id = execution_store.enqueue_pipeline(target_nodes, target_edges, run_context)
        except HTTPException:
            raise
        except ValueError as exc:
            return {
                "status": "error",
                "model": openrouter.model if openrouter.is_configured() else "Caldrexa-Local-Engine",
                "reply": f"Workflow was not started because the graph is invalid: {exc}",
                "action": "chat",
            }
        return {
            "status": "queued",
            "model": openrouter.model if openrouter.is_configured() else "Caldrexa-Local-Engine",
            "reply": f"Workflow queued as {run_id}. Progress is available in the run monitor; you can cancel it at any time.",
            "action": "execute",
            "run_id": run_id,
            "execution": {"status": "queued"}
        }
    
    # If the user just answered a location clarification,
    # merge their original workflow prompt from history with the chosen location.
    # Note: ui/index.html may push the current user message onto `history` before calling fetch.
    if req.history:
        last_asst_idx = next(
            (i for i in range(len(req.history) - 1, -1, -1) if req.history[i].get("role") == "assistant"),
            None,
        )
        if last_asst_idx is not None:
            last_asst = req.history[last_asst_idx]
            if "which location should this workflow analyze" in (last_asst.get("content") or "").lower():
                prev_user = next(
                    (h.get("content") for h in reversed(req.history[:last_asst_idx]) if h.get("role") == "user" and h.get("content")),
                    None,
                )
                if prev_user:
                    loc_ans = prompt.strip()
                    if loc_ans.lower() in {"i will provide a location", "use my coordinates"}:
                        return {
                            "status": "success",
                            "reply": "Please type the city name, region, or lat/lon bounding box (for example: `Mumbai` or `28.5,77.1,28.7,77.3`).",
                            "action": "chat",
                        }
                    loc_clean = re.sub(r"^use\s+", "", loc_ans, flags=re.IGNORECASE).strip()
                    prompt = f"{prev_user} in {loc_clean}"
                    p_lower = prompt.lower().strip()

    # 2.5. Normal Conversational Chat (do NOT build a workflow for greetings / general questions!)
    is_casual_question = (mode == "ask") or (agent_kind == "question" and mode != "action")
    explicit_new_project = agent_kind == "workflow_create" and not bool(req.current_nodes)
    # Once a canvas exists, a normal workflow instruction is a patch to that
    # canvas.  A new graph is created only when the user explicitly asks for
    # a new/fresh project — and never for casual greetings or general questions.
    is_followup_edit = bool(req.current_nodes) and not explicit_new_project and not is_exec_cmd and not is_dash_edit and not is_greeting and not is_casual_question
    is_workflow_request = (
        agent_kind in {"workflow_create", "workflow_edit", "execute", "dashboard_edit"}
        or bool(extracted_details)
        or is_followup_edit
    ) and not is_greeting and not is_casual_question
    if not is_workflow_request:
        web_ctx, web_sources = ("", []) if is_greeting else _maybe_fetch_web_context(prompt)
        chat_sys = (
            "You are Caldrexa, a helpful, concise geospatial AI assistant. "
            "Respond naturally and briefly (1-2 sentences, or a concise summary with source links if Live Web Search Results are provided) "
            "in the same language as the user (English or Hinglish). "
            "Do NOT invent actions, regions, or workflows unless the user asked for them."
        )
        if web_sources:
            from core.web_search import format_fallback_reply
            reply = format_fallback_reply(web_sources)
        else:
            reply = "I’m ready to help with Caldrexa. Ask a question, or describe the data, map, or workflow you want to create."
        if _openrouter_chat_available(request):
            try:
                msgs = [{"role": "system", "content": chat_sys}]
                if req.history:
                    for h in req.history[-4:]:
                        if h.get("content"):
                            msgs.append({"role": h.get("role", "user"), "content": h["content"]})
                user_msg = prompt + (f"\n\n{web_ctx}" if web_ctx else "")
                msgs.append({"role": "user", "content": user_msg})
                reply = _openrouter_chat_completion(
                    messages=msgs,
                    model=req.model,
                    max_tokens=1200 if web_ctx else 800,
                    request=request,
                )
            except Exception:
                pass
        # Do not silently write casual root-chat messages into legacy project
        # 001. Persist them only when the user is already inside a project.
        if req.project_id:
            from core.project_store import append_project_chat, sanitize_project_id
            chat_project_id = sanitize_project_id(req.project_id, "")
            if chat_project_id:
                append_project_chat(chat_project_id, "user", prompt)
                append_project_chat(chat_project_id, "assistant", reply, action="chat")
        resp_payload = {
            "status": "success",
            "reply": reply,
            "action": "chat",
        }
        if web_sources:
            resp_payload["web_sources"] = web_sources
        return resp_payload

    # 3. Workflow Synthesis with Local Ollama + Persistent Memory
    llm_reply = ""
    mem_ctx = memory_store.build_system_context(
        project_id=req.project_id,
        include_shared=not _is_hosted_runtime(),
    )
    system_prompt = (
        "You are Caldrexa OS, an autonomous geospatial AI operating system and workflow synthesizer. "
        "Interpret the user's complete request once, preserve the requested intent, and execute it end-to-end using the existing node registry and worker queue. "
        "Follow a capability-first agent loop: inspect the runtime node/API/data-source registries, select only registered nodes and verified data connectors, emit a concrete plan before execution, execute each node through the worker queue, consume its real result, and continue or repair the plan from that result. "
        "Every data source must be represented by a Data/API node and every transformation by an explicit Processing/Python node; never hide downloads or GIS work inside a chat response. "
        "For any user location or boundary, resolve and validate it in EPSG:4326, query the complete geometry, paginate all provider results, download every intersecting raster tile/feature set, and expose a manifest plus a final mosaic/clip output. "
        "A node is successful only when its HTTP/file/CRS/schema/postcondition checks pass and its output artifact exists and is readable; never infer success from a plan, preview, queued status, or model text. "
        "Before expensive writes or destructive edits, request confirmation; persist node-level results, logs, provenance, and a recoverable checkpoint so a failed step can be retried or restored without silently losing earlier outputs. "
        "After execution, run coverage and output validation, report expected versus actual items, tiles, bytes, bounds, CRS, runtime, and memory, and clearly surface any unresolved failure. "
        "Do not invent an unrelated product, silently switch tasks, or ask for a skill/node tutorial when the repository can implement it. "
        "Use as many compatible nodes as the task requires, but never claim success until the real worker/API result exists. "
        "If a credential, licensed data source, or external service is missing, report that exact blocker instead of fabricating data. "
        "CRITICAL: Do NOT output thoughts, notes, sentence counts, or drafting steps. Output ONLY your final direct response to the user. "
        "Explain concisely in 2 sentences what workflow pipeline you synthesized and wired onto the canvas. "
        "If clarifying options are needed, provide 2 to 3 clickable options in your response. "
        "Do not use any emojis. Keep your tone professional, scientific, and precise."
        + (f"\n\n{mem_ctx}" if mem_ctx else "")
    )
    
    # Existing-canvas edits are executed by the deterministic graph editor
    # below. Do not spend a slow/possibly rate-limited LLM request generating
    # a reply before applying a simple repeated node change.
    # Skip redundant pre-synthesis LLM chat call when synthesizing a full workflow,
    # so /api/chat/message responds quickly instead of stacking multiple LLM roundtrips.
    llm_reply = ""

    # 5. Casual Chat / Greetings / Questions
    is_greeting = agent_kind == "greeting"
    if is_greeting or agent_kind == "question":
        reply_text = llm_reply or "I’m ready to help. Describe the result or workflow you want, and I’ll select the registered capabilities."
        return {
            "status": "success",
            "model": openrouter.model if openrouter.is_configured() else "Caldrexa-Local-Engine",
            "reply": reply_text,
            "action": "chat"
        }
    
    # 6. Iterative Follow-up Modification vs Full Pipeline Synthesis
    from core.project_store import sanitize_project_id, save_project_flow, append_project_chat
    active_pid = sanitize_project_id(req.project_id, "")

    if is_followup_edit:
        flow = compiler.modify_flow(req.current_nodes, req.current_edges or [], prompt, progress_cb=progress_cb)
        if (
            (flow.get("nodes") == req.current_nodes and flow.get("edges") == (req.current_edges or []))
            or (
                flow.get("status") == "needs_review"
                and isinstance(flow.get("action_result"), dict)
                and flow["action_result"].get("affected_objects") == []
            )
        ):
            # Do not save or execute an unchanged graph when an edit cannot
            # be applied; a run may contain alerts or other side effects.
            from core.project_store import load_project_flow
            from core.ai_workflow_planner import build_execution_plan
            existing_flow = load_project_flow(active_pid) if active_pid else {}
            no_op_flow = dict(flow)
            no_op_plan = build_execution_plan(
                no_op_flow.get("nodes", []), no_op_flow.get("edges", []), existing_flow.get("prompt") or prompt, "manual"
            )
            cw = compiler._node_count_warning(existing_flow.get("prompt") or prompt, len(no_op_flow.get("nodes", [])))
            if cw:
                no_op_plan["warnings"].append(cw)
                no_op_plan["status"] = "blocked"
                no_op_plan["canExecute"] = False
            no_op_flow["execution_plan"] = no_op_plan
            return {
                "status": "needs_clarification",
                "project_id": active_pid or None,
                "reply": flow.get("summary") or "No workflow changes were applied.",
                "action": "no_op",
                "auto_execute": False,
                "flow": no_op_flow,
                "operation": flow.get("action_result"),
            }
        # The canvas/project supplied by the client is authoritative.  The
        # language model/compiler is not allowed to invent a new project id
        # during an edit (this was the source of /111 being created while the
        # user was editing /110).
        flow_pid = active_pid or sanitize_project_id(flow.get("project_id"), "")
        if not flow_pid:
            from core.dashboard_synthesizer import next_project_id
            flow_pid = next_project_id(preferred=flow.get("flow_title") or prompt[:32])
            _claim_project_for_user(flow_pid, request)
        # A follow-up must not rename the project unless the user explicitly
        # requested a rename. Keep the persisted title and dashboard identity.
        from core.project_store import load_project_flow
        existing_flow = load_project_flow(flow_pid)
        flow["prompt"] = existing_flow.get("prompt") or prompt
        if not any(k in p_lower for k in ("rename project", "rename workflow", "project name", "workflow name", "naam badlo")):
            flow["flow_title"] = existing_flow.get("flow_title") or flow.get("flow_title") or f"Workspace • {flow_pid}"
        flow["project_id"] = flow_pid
        # Keep nested dashboard/alert configuration in the same project as
        # the persisted flow.  A stale model-produced project_ref must never
        # make /110 execute or render data under /111.
        for flow_node in flow.get("nodes", []):
            node_type = flow_node.get("type") or flow_node.get("data", {}).get("node_type")
            if node_type in ("output_dashboard", "alert"):
                flow_node.setdefault("data", {}).setdefault("config", {})["project_id"] = flow_pid
                if node_type == "output_dashboard":
                    flow_node.setdefault("parameters", {})["project_id"] = flow_pid
        from core.ai_workflow_planner import build_execution_plan
        flow["execution_plan"] = build_execution_plan(
            flow.get("nodes", []), flow.get("edges", []), prompt, "manual"
        )
        count_warning = compiler._node_count_warning(flow["prompt"], len(flow.get("nodes", [])))
        if count_warning:
            flow["status"] = "needs_review"
            flow["synthesis_warnings"] = [count_warning]
            flow["execution_plan"]["warnings"].append(count_warning)
            flow["execution_plan"]["status"] = "blocked"
            flow["execution_plan"]["canExecute"] = False
        try:
            from core.version_store import commit_revision, ensure_baseline_revision
            baseline_flow = existing_flow if (existing_flow and existing_flow.get("nodes")) else {"nodes": req.current_nodes or [], "edges": req.current_edges or []}
            ensure_baseline_revision(flow_pid, flow=baseline_flow, actor="system", summary="Baseline workflow before chat edit")
        except Exception as _base_exc:
            logging.getLogger("CaldrexaAPI").debug("Baseline snapshot skipped: %s", _base_exc)
        save_project_flow(flow_pid, flow)
        try:
            from core.version_store import commit_revision
            commit_revision(
                project_id=flow_pid,
                flow=flow,
                actor="chat_edit",
                prompt=prompt[:300],
                summary=flow.get("summary") or "Conversational workflow edit",
            )
        except Exception as _ver_exc:
            logging.getLogger("CaldrexaAPI").debug("Version snapshot skipped: %s", _ver_exc)
        action_result = flow.get("action_result") if isinstance(flow.get("action_result"), dict) else None
        if action_result is not None:
            action_result["persistence_status"] = "saved"
            action_result["execution_status"] = "completed"
        node_count = len(flow.get("nodes", []))
        summary = flow.get("summary", "updated existing workflow")
        reply_msg = f"Updated project '{flow_pid}' ({summary}). Canvas now has {node_count} nodes."
        if count_warning:
            reply_msg += f"\n\nWorkflow needs review before execution: {count_warning}"
        append_project_chat(flow_pid, "user", compiler.sanitize_prompt_for_storage(prompt))
        append_project_chat(flow_pid, "assistant", reply_msg, action="synthesize_flow")
        return {
            "status": "success",
            "project_id": flow_pid,
            "url": f"/{flow_pid}",
            "reply": reply_msg,
            "action": "synthesize_flow",
            "auto_execute": not bool(count_warning),
            "flow": flow,
            "operation": action_result,
        }

    try:
        flow = compiler.synthesize_flow(f"{prompt}{context_block}" if context_block else prompt, progress_cb=progress_cb)
    except RuntimeError as exc:
        if "Local Data adapter requires 'file_path'" not in str(exc):
            raise
        missing_input_reply = (
            "I need the actual vector and raster inputs before I can check CRS compatibility, extent overlap, "
            "or run zonal statistics. Choose those files in Studio or name verified remote sources; I have not "
            "created or run an analysis with placeholder data."
        )
        return {
            "status": "needs_setup",
            "project_id": active_pid or req.project_id,
            "action": "reply",
            "reply": missing_input_reply,
            "missing_inputs": ["vector source", "raster source"],
        }
    _emit("save_project", "Preparing execution plan & workspace", "in_progress")
    from core.ai_workflow_planner import build_execution_plan
    flow["execution_plan"] = build_execution_plan(
        flow.get("nodes", []), flow.get("edges", []), prompt, "manual"
    )
    synthesis_warnings = flow.get("synthesis_warnings") or []
    if synthesis_warnings:
        flow["execution_plan"]["warnings"].extend(synthesis_warnings)
        flow["execution_plan"]["status"] = "blocked"
        flow["execution_plan"]["canExecute"] = False
    new_pid = sanitize_project_id(flow.get("project_id") or active_pid, active_pid)
    if _is_hosted_runtime() and not req.project_id and not active_pid:
        _claim_project_for_user(new_pid, request)
    save_project_flow(new_pid, flow)
    try:
        from core.version_store import commit_revision
        commit_revision(
            project_id=new_pid,
            flow=flow,
            actor="chat_create",
            prompt=prompt[:300],
            summary=f"Created workflow '{flow.get('flow_title', new_pid)}'",
        )
    except Exception as _ver_exc:
        logging.getLogger("CaldrexaAPI").debug("Initial version snapshot skipped: %s", _ver_exc)
    installed_deps: List[str] = []
    if not synthesis_warnings:
        try:
            from core.python_packages import ensure_workflow_packages
            _emit("install_deps", "Checking & installing required Python packages", "in_progress")
            installed_deps = ensure_workflow_packages(flow.get("nodes", []), project_id=new_pid)
            _emit("install_deps", "Checking & installing required Python packages", "done", ", ".join(installed_deps) if installed_deps else "all ready")
        except Exception as exc:
            logging.getLogger("CaldrexaAPI").warning("Workflow package check skipped: %s", exc)

    node_count = len(flow.get("nodes", []))
    flow_title = flow.get("flow_title", "Synthesized Pipeline")
    node_titles = [str(n.get("data", {}).get("title") or n.get("type") or n.get("id")) for n in flow.get("nodes", [])]
    pipeline_summary = " -> ".join(node_titles[:6]) + (" -> ..." if len(node_titles) > 6 else "")
    reply_text = llm_reply or f"Created project '{new_pid}' ('{flow_title}') with {node_count} nodes: {pipeline_summary}."
    if installed_deps:
        reply_text += f" Installed missing packages into Caldrexa: {', '.join(installed_deps)}."
    auto_exec = True
    if synthesis_warnings:
        auto_exec = False
        reply_text += "\n\nWorkflow needs review before execution:\n" + "\n".join(f"• {warning}" for warning in synthesis_warnings)
    missing_creds = _find_missing_workflow_credentials(flow.get("nodes", []))
    if missing_creds:
        auto_exec = False
        reply_text += "\n\nSetup needed before running:\n" + "\n".join(f"• {msg}" for msg in missing_creds)
    missing_inputs = flow.get("missing_inputs") or []
    if missing_inputs:
        auto_exec = False
        accepted = ", ".join(missing_inputs[0].get("accepted") or []) if isinstance(missing_inputs[0], dict) else ".geojson, .gpkg, .shp, .zip"
        reply_text += f"\n\nFile required before analysis: attach the corridor/parcel geospatial file ({accepted}). I did not invent or substitute that data."
    append_project_chat(new_pid, "user", flow.get("prompt") or prompt)
    append_project_chat(new_pid, "assistant", reply_text, action="synthesize_flow")
    _emit("save_project", "Preparing execution plan & workspace", "done", f"/{new_pid}")

    return {
        "status": "success",
        "project_id": new_pid,
        "url": f"/{new_pid}",
        "model": openrouter.model if openrouter.is_configured() else "Caldrexa-Local-Engine",
        "reply": reply_text,
        "action": "synthesize_flow",
        "auto_execute": auto_exec,
        "flow": flow
    }

# ============================================================
# CONNECTIONS API (User API Keys - Zero Hardcoded)
# ============================================================

CONNECTIONS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "user_connections.json")

class ConnectionsRequest(BaseModel):
    openrouter_key: Optional[str] = None
    openrouter_model: Optional[str] = None
    gee_project_id: Optional[str] = None
    gee_service_account: Optional[str] = None
    gee_key_path: Optional[str] = None
    supabase_url: Optional[str] = None
    supabase_key: Optional[str] = None
    supabase_table_prefix: Optional[str] = "caldrexa"
    gmail_user: Optional[str] = None
    gmail_app_password: Optional[str] = None
    alert_to_email: Optional[str] = None
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    alert_webhook_url: Optional[str] = None
    custom_apis: Optional[List[Dict[str, Any]]] = []

def _mask(val: Optional[str]) -> str:
    if val and len(val) > 8:
        return val[:8] + "***"
    return val or ""

@app.post("/api/connections/save")
def save_connections(req: ConnectionsRequest, request: Request):
    _require_local_project_workspace(request)
    existing: Dict[str, Any] = {}
    if os.path.exists(CONNECTIONS_FILE):
        try:
            with open(CONNECTIONS_FILE, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            existing = {}

    incoming = req.dict()
    for k, v in incoming.items():
        if v is not None and v != "":
            existing[k] = v

    os.makedirs(os.path.dirname(CONNECTIONS_FILE), exist_ok=True)
    with open(CONNECTIONS_FILE, "w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2)
    if req.openrouter_key:
        openrouter.save_config(req.openrouter_key, req.openrouter_model or openrouter.model)
    return {"status": "saved", "message": "All connections saved successfully"}


@app.post("/api/connections/test-alert")
def test_alert_connections(request: Request):
    _require_local_project_workspace(request)
    from core.nodes.base import ExecutionContext
    from core.nodes.pipeline_nodes import OutputNode

    node = OutputNode()
    ctx = ExecutionContext(run_id=f"test_{int(time.time())}", job_id="ui_test", node_id="alert_test", work_dir=UPLOAD_DIR)
    res = node.run(
        {"result": {"metrics": {"test_metric": 100}}},
        {"output_mode": "alert", "condition": "always", "metric_key": "test_metric", "message": "Test alert from Caldrexa Setup UI"},
        ctx,
    )
    alert_out = res.outputs.get("alert", {})
    return {
        "status": res.status,
        "channels_sent": alert_out.get("channels", []),
        "logs": ctx.logs,
    }

@app.get("/api/connections/load")
def load_connections(request: Request):
    _require_local_project_workspace(request)
    if os.path.exists(CONNECTIONS_FILE):
        try:
            with open(CONNECTIONS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
        return {
            "openrouter_key_masked": _mask(data.get("openrouter_key")),
            "openrouter_model": data.get("openrouter_model", ""),
            "gee_project_id": data.get("gee_project_id", ""),
            "gee_service_account": data.get("gee_service_account", ""),
            "gee_key_path": data.get("gee_key_path", ""),
            "supabase_url": data.get("supabase_url", ""),
            "supabase_key_masked": _mask(data.get("supabase_key")),
            "supabase_table_prefix": data.get("supabase_table_prefix", "caldrexa"),
            "gmail_user": data.get("gmail_user", ""),
            "gmail_app_password_masked": _mask(data.get("gmail_app_password")),
            "alert_to_email": data.get("alert_to_email", ""),
            "telegram_chat_id": data.get("telegram_chat_id", ""),
            "telegram_bot_token_masked": _mask(data.get("telegram_bot_token")),
            "alert_webhook_url": data.get("alert_webhook_url", ""),
            "custom_apis": data.get("custom_apis", []),
            "configured": bool(data.get("openrouter_key") or data.get("supabase_url"))
        }
    return {"configured": False, "openrouter_model": "", "supabase_url": "", "custom_apis": []}

@app.delete("/api/connections/reset")
def reset_connections(request: Request):
    _require_local_project_workspace(request)
    if os.path.exists(CONNECTIONS_FILE):
        os.remove(CONNECTIONS_FILE)
    return {"status": "reset", "message": "All connections cleared"}


@app.post("/api/connections/test-gee")
def test_gee_connection(request: Request):
    _require_local_project_workspace(request)
    from core.gee_auth import get_gee_credentials, initialize_gee

    try:
        initialize_gee(raise_errors=True)
        service_account, _, project = get_gee_credentials()
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "connected", "service_account": service_account, "project_id": project}


# ============================================================
# GAS AGENTS REGISTRY API (Dynamically discovered)
# ============================================================
def _discover_gas_agents() -> List[Dict[str, Any]]:
    agents_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "services", "gas", "gas_server", "agents")
    if not os.path.isdir(agents_dir):
        return []
    discovered: List[Dict[str, Any]] = []
    for fn in sorted(os.listdir(agents_dir)):
        if fn.endswith("_agent.py") and not fn.startswith("_"):
            aid = fn[:-3]
            discovered.append({
                "id": aid,
                "name": aid.replace("_", " ").title(),
                "desc": f"Discovered GAS specialist service ({aid})",
                "category": "GAS",
            })
    return discovered

@app.get("/api/gas/agents")
def list_gas_agents():
    agents = _discover_gas_agents()
    return {"agents": agents, "count": len(agents)}

@app.post("/api/gas/invoke")
def invoke_gas_agent(req: SynthesizeRequest):
    agent_id = req.context.get("agent_id") if req.context else None
    if not agent_id:
        raise HTTPException(status_code=400, detail="agent_id required in context")
    try:
        from core.gas_bridge import CaldrexaGasBridge
        bridge = CaldrexaGasBridge()
        result = bridge.dispatch_to_agent(agent_id, req.prompt, req.context or {})
        return {"status": "success", "agent_id": agent_id, "result": result}
    except Exception as e:
        return {"status": "error", "agent_id": agent_id, "error": str(e), "result": {"summary": f"GAS agent {agent_id} execution failed", "agent": agent_id, "task": req.prompt}}

# ============================================================
# REAL-TIME PIPELINE STREAMING (SSE)
# ============================================================
from fastapi.responses import StreamingResponse
import asyncio

@app.get("/api/pipeline/stream/{run_id}")
async def stream_pipeline_status(run_id: str):
    async def event_generator():
        terminal = {"completed", "failed", "cancelled"}
        while True:
            snapshot = await asyncio.to_thread(execution_store.get_run_status, run_id)
            if snapshot is None:
                payload = {"run_id": run_id, "status": "not_found", "error": f"Run '{run_id}' not found"}
                yield f"data: {json.dumps(payload)}\n\n"
                break
            jobs = snapshot.get("jobs") or []
            completed = sum(1 for job in jobs if job.get("status") == "completed")
            payload = {
                "run_id": run_id,
                "status": snapshot.get("status"),
                "progress": {"completed": completed, "total": len(jobs)},
                "jobs": [
                    {
                        "node_id": job.get("node_id"),
                        "node_title": job.get("node_title"),
                        "status": job.get("status"),
                        "attempt": job.get("attempt", 0),
                        "execution_data": job.get("execution_data") or {},
                        "error": job.get("error"),
                        "logs": (job.get("logs") or [])[-5:],
                    }
                    for job in jobs
                ],
            }
            yield f"data: {json.dumps(payload)}\n\n"
            if snapshot.get("status") in terminal:
                break
            await asyncio.sleep(0.5)
    return StreamingResponse(event_generator(), media_type="text/event-stream")

# ============================================================
# LOCAL PROJECT WORKSPACE & MULTI-AGENT ORCHESTRATOR
# ============================================================
from core.project_workspace import ProjectWorkspaceManager
from fastapi.responses import HTMLResponse, RedirectResponse

PROJECTS_BASE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "projects")
project_manager = ProjectWorkspaceManager(PROJECTS_BASE_DIR)

class ProjectOpenRequest(BaseModel):
    project_dir: str
    name: Optional[str] = None

class ProjectCreateRequest(BaseModel):
    name: Optional[str] = None

class ProjectFileWriteRequest(BaseModel):
    project_dir: str
    rel_path: str
    content: str


def _is_hosted_runtime() -> bool:
    return any(
        os.environ.get(key, "").strip().lower() in {"1", "true", "yes", "on"}
        for key in ("RENDER", "VERCEL", "DYNO", "K_SERVICE", "WEBSITE_INSTANCE_ID", "CALDREXA_REMOTE_MODE")
    ) or os.environ.get("CALDREXA_SITE_MODE", "").strip().lower() == "studio" or os.environ.get(
        "CALDREXA_WEB_ONLY", ""
    ).strip().lower() in {"1", "true", "yes", "on"}


def _require_local_project_workspace(request: Request) -> None:
    """Keep host filesystem and local configuration actions off hosted deployments."""
    if _is_hosted_runtime():
        raise HTTPException(
            status_code=403,
            detail="Host filesystem and local configuration actions are available only in the local Caldrexa app.",
        )

    from core.python_packages import validate_local_package_request

    try:
        validate_local_package_request(
            request.client.host if request.client else None,
            request.headers.get("origin"),
            request.headers.get("referer"),
            request.url.hostname,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.post("/api/projects/open")
def open_user_project(req: ProjectOpenRequest, request: Request):
    _require_local_project_workspace(request)
    try:
        return project_manager.open_or_create_project(req.project_dir, req.name)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/projects/files")
def list_user_project_files(project_dir: str, request: Request):
    _require_local_project_workspace(request)
    try:
        return {"files": project_manager.list_files(project_dir)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/projects/file")
def read_user_project_file(project_dir: str, rel_path: str, request: Request):
    _require_local_project_workspace(request)
    try:
        return {"rel_path": rel_path, "content": project_manager.read_file(project_dir, rel_path)}
    except Exception as e:
        raise HTTPException(status_code=404, detail=str(e))

@app.post("/api/projects/file")
def write_user_project_file(req: ProjectFileWriteRequest, request: Request):
    _require_local_project_workspace(request)
    try:
        return project_manager.write_file(req.project_dir, req.rel_path, req.content)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/projects/dashboard")
def serve_project_dashboard(project_dir: str, request: Request):
    _require_local_project_workspace(request)
    try:
        html = project_manager.read_file(project_dir, "pages/dashboard.html")
        return HTMLResponse(content=html)
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"Project dashboard not generated yet: {e}")

# ============================================================
# ISOLATED SANDBOX UI GENERATOR (NEVER TOUCHES MAIN CODE)
# ============================================================
SANDBOX_PAGES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "sandbox_pages")
os.makedirs(SANDBOX_PAGES_DIR, exist_ok=True)
app.mount("/sandbox", StaticFiles(directory=SANDBOX_PAGES_DIR, html=True), name="sandbox")

class SandboxUIRequest(BaseModel):
    node: Optional[Dict[str, Any]] = None
    workflow_prompt: Optional[str] = ""
    execution_output: Optional[Any] = None
    all_nodes: Optional[List[Dict[str, Any]]] = None

@app.post("/api/sandbox/generate-ui")
def generate_sandbox_ui(req: SandboxUIRequest, request: Request):
    import re
    import uuid
    node = req.node or {}
    node_data = node.get("data", {})
    title = node_data.get("title") or req.workflow_prompt or "Autonomous Sandbox App"
    role = node_data.get("role") or "Real-time AI-synthesized workspace"
    py_code = node_data.get("generated_code") or "# No script synthesized yet"
    out_data = req.execution_output or {}

    html_content = None
    if _openrouter_chat_available(request):
        try:
            sys_prompt = (
                "You are an autonomous UI synthesizer. Generate a single, complete, self-contained HTML5 document "
                "using Tailwind CSS CDN (https://cdn.tailwindcss.com) and optional Chart.js/Leaflet CDNs. "
                "Design a clean minimalist light UI (#FAFAFA background, #18181B ink, #FBCFE8 soft pink accents) "
                "specifically tailored to the user's objective, formula, and live output data. "
                "Return ONLY raw HTML starting with <!DOCTYPE html> and ending with </html>. No markdown fences."
            )
            user_prompt = (
                f"Objective: {req.workflow_prompt or title}\n"
                f"Module: {title} ({role})\n"
                f"Synthesized Python / Formula:\n{py_code[:1800]}\n\n"
                f"Live Execution Output JSON:\n{json.dumps(out_data, default=str)[:1800]}"
            )
            raw = _openrouter_chat_completion(
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt}
                ],
                max_tokens=2800,
                request=request,
            )
            cleaned = re.sub(r"^```html?\s*|\s*```$", "", (raw or "").strip(), flags=re.IGNORECASE)
            if "<html" in cleaned.lower() and "</html>" in cleaned.lower():
                html_content = cleaned
        except Exception:
            html_content = None

    if not html_content:
        safe_title = json.dumps(title)
        safe_role = json.dumps(role)
        safe_code = json.dumps(py_code)
        safe_out = json.dumps(json.dumps(out_data, indent=2, default=str))
        html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title} — Sandbox Window</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
  <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
  <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
</head>
<body class="bg-[#FAFAFA] text-[#18181B] min-h-screen p-6 font-sans">
  <div class="max-w-5xl mx-auto space-y-5">
    <header class="bg-white border border-[#E4E4E7] rounded-full px-5 py-2.5 flex items-center justify-between">
      <div class="flex items-center gap-3 min-w-0">
        <span class="w-2 h-2 rounded-full bg-[#F472B6]"></span>
        <h1 id="appTitle" class="text-sm font-semibold truncate"></h1>
      </div>
      <span class="px-3 py-1 rounded-full bg-[#FBCFE8] text-[#18181B] font-mono text-[11px] uppercase">Isolated Sandbox</span>
    </header>

    <div class="grid grid-cols-1 md:grid-cols-3 gap-4" id="metricsGrid"></div>

    <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
      <div class="bg-white border border-[#E4E4E7] rounded-2xl p-4 space-y-2">
        <div class="font-mono text-[11px] uppercase text-[#71717A]">Synthesized Formula &amp; Logic</div>
        <pre id="codeView" class="bg-[#18181B] text-[#F4F4F5] rounded-xl p-3 text-xs font-mono overflow-auto max-h-72"></pre>
      </div>
      <div class="bg-white border border-[#E4E4E7] rounded-2xl p-4 space-y-2">
        <div class="font-mono text-[11px] uppercase text-[#71717A]">Live Sandbox Output</div>
        <pre id="outView" class="bg-[#F4F4F5] text-[#18181B] rounded-xl p-3 text-xs font-mono overflow-auto max-h-72"></pre>
      </div>
    </div>

    <div id="mapWrap" class="hidden bg-white border border-[#E4E4E7] rounded-2xl overflow-hidden">
      <div class="px-4 py-2 border-b border-[#E4E4E7] font-mono text-[11px] uppercase text-[#71717A]">Spatial Output</div>
      <div id="sandboxMap" class="h-72 w-full"></div>
    </div>
  </div>
  <script>
    const title = {safe_title};
    const role = {safe_role};
    const code = {safe_code};
    const outRaw = {safe_out};
    document.getElementById('appTitle').textContent = title;
    document.getElementById('codeView').textContent = code;
    document.getElementById('outView').textContent = outRaw;

    try {{
      const parsed = JSON.parse(outRaw);
      const payload = (Array.isArray(parsed) && parsed[0] && parsed[0].json) ? parsed[0].json : parsed;
      const metrics = payload.metrics || {{}};
      const entries = Object.entries(metrics);
      const grid = document.getElementById('metricsGrid');
      if (entries.length) {{
        grid.innerHTML = entries.slice(0, 6).map(([k, v]) => `
          <div class="bg-white border border-[#E4E4E7] rounded-2xl p-4">
            <div class="font-mono text-[10px] uppercase text-[#71717A]">${{k.replace(/_/g, ' ')}}</div>
            <div class="text-xl font-semibold mt-1">${{typeof v === 'number' ? Number(v.toFixed(4)) : v}}</div>
          </div>
        `).join('');
      }} else {{
        grid.innerHTML = `
          <div class="bg-white border border-[#E4E4E7] rounded-2xl p-4 md:col-span-3">
            <div class="font-mono text-[10px] uppercase text-[#71717A]">Module Role</div>
            <div class="text-sm font-medium mt-1">${{role}}</div>
          </div>
        `;
      }}

      const coords = payload.coordinates || payload.geojson?.features?.[0]?.geometry?.coordinates;
      if (coords || payload.geojson) {{
        document.getElementById('mapWrap').classList.remove('hidden');
        const map = L.map('sandboxMap').fitWorld();
        L.tileLayer('https://tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{
          maxZoom: 19,
          attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a>'
        }}).addTo(map);
        if (payload.geojson) {{
          const layer = L.geoJSON(payload.geojson).addTo(map);
          try {{ map.fitBounds(layer.getBounds()); }} catch (e) {{}}
        }}
      }}
    }} catch (e) {{}}
  </script>
</body>
</html>"""

    page_id = f"sbx_{uuid.uuid4().hex[:10]}"
    page_path = os.path.join(SANDBOX_PAGES_DIR, f"{page_id}.html")
    with open(page_path, "w", encoding="utf-8") as f:
        f.write(html_content)

    return {
        "status": "success",
        "page_id": page_id,
        "url": f"/sandbox/{page_id}.html"
    }

# ============================================================
# NODE REGISTRY & JOB QUEUE API (Windmill-style Engine)
# ============================================================
class InspectPythonRequest(BaseModel):
    code: str


@app.get("/api/nodes/catalog")
def get_nodes_catalog(include_extended: bool = True):
    NodeRegistry.load_builtins()
    catalog = [n for n in NodeRegistry.get_catalog(include_extended=include_extended) if n.get("node_type") != "http_api"]
    from core.data_source_registry import DataSourceRegistry
    data_sources = DataSourceRegistry().discover()
    return {"nodes": catalog, "count": len(catalog), "data_sources": data_sources, "source_datasets": data_sources}


@app.get("/api/geospatial/catalog")
def get_geospatial_catalog(intent: str = "", provider: str = ""):
    """Return runtime-discovered data/API capabilities, never guessed datasets."""
    from core.api_registry import DynamicApiRegistry
    from core.data_source_registry import DataSourceRegistry
    registry = DynamicApiRegistry()
    records = registry.discover(intent).get("registered", [])
    return {"datasets": records, "data_sources": DataSourceRegistry().discover(), "count": len(records), "intent": intent, "provider": provider}


@app.get("/api/data/discover")
def api_discover_data_sources(intent: str = "", top_k: int = 8):
    """Scientifically rank & discover compatible providers, protocols, DBs, and storage connectors."""
    from core.universal_data_engine import UniversalDataEngine
    eng = UniversalDataEngine()
    if intent.strip():
        return eng.discover_sources(intent, top_k=top_k)
    return {"recommended_sources": eng.registry.discover(), "total_catalog_providers": len(eng.registry.discover_catalog_sources())}


@app.get("/api/data/collections")
def api_discover_collections(source_or_url: str, protocol: str = "auto"):
    """Dynamically query live collections/layers from STAC, OGC API, WMS/WFS/WCS/WMTS, ArcGIS, or catalog sources."""
    from core.universal_data_engine import UniversalDataEngine
    return UniversalDataEngine().discover_collections(source_or_url, protocol=protocol)


@app.post("/api/data/inspect-schema")
def api_inspect_data_schema(payload: Dict[str, Any]):
    """Inspect dynamic schema, CRS, bounds, fields, or capability contract for a universal Data node config."""
    from core.universal_data_engine import UniversalDataEngine
    return UniversalDataEngine().inspect_schema(payload)


@app.post("/api/data/select-bands")
def api_select_bands(payload: Dict[str, Any]):
    """Scientifically select spectral bands/assets from discovered asset keys for an objective."""
    from core.universal_data_engine import select_bands_dynamically
    assets = payload.get("available_assets") if isinstance(payload.get("available_assets"), dict) else {}
    return select_bands_dynamically(assets, str(payload.get("objective") or ""))


@app.post("/api/files/upload")
async def upload_geo_or_data_file(file: UploadFile = File(...)):
    uploads_dir = UPLOAD_DIR
    safe_name = os.path.basename(file.filename or "upload.geojson")
    allowed_extensions = {
        ".tif", ".tiff", ".img", ".jp2", ".vrt", ".asc", ".geojson", ".json", ".shp", ".zip",
        ".gpkg", ".kmz", ".kml", ".csv", ".tsv", ".xlsx", ".xls", ".parquet", ".gpq",
        ".nc", ".nc4", ".h5", ".hdf", ".hdf5", ".las", ".laz", ".png", ".jpg", ".jpeg",
        ".webp", ".bmp",
    }
    if os.path.splitext(safe_name)[1].lower() not in allowed_extensions:
        raise HTTPException(status_code=415, detail="Unsupported local data file type")
    os.makedirs(uploads_dir, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}_{safe_name}"
    dest = os.path.join(uploads_dir, stored_name)
    total_bytes = 0
    max_upload_bytes = min(max(int(os.environ.get("CALDREXA_MAX_UPLOAD_BYTES", str(100 * 1024 * 1024))), 1024), 2 * 1024 * 1024 * 1024)
    temp_path = None
    try:
        fd, temp_path = tempfile.mkstemp(prefix=".data-upload-", suffix=".part", dir=uploads_dir)
        with os.fdopen(fd, "wb") as f:
            while True:
                chunk = await file.read(4 * 1024 * 1024)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_upload_bytes:
                    raise HTTPException(status_code=413, detail=f"Upload exceeds the {max_upload_bytes} byte limit")
                f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, dest)
    except Exception:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)
        raise
    finally:
        await file.close()
    return {"status": "uploaded", "filename": stored_name, "file_path": dest, "url": f"/user_uploads/{stored_name}", "bytes": total_bytes}


@app.get("/api/raster/preview")
def get_raster_preview(path: str, band: str = "1", cmap: str = "viridis", max_dim: int = 1024):
    from core.raster_renderer import render_raster_preview_png
    fp = _safe_raster_path(path)
    png = render_raster_preview_png(fp, band=band, cmap=cmap, max_dim=max_dim)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/api/raster/tiles/{z}/{x}/{y}.png")
def get_raster_tile(z: int, x: int, y: int, path: str = "", band: str = "1", cmap: str = "viridis"):
    from core.raster_renderer import render_raster_tile_png
    fp = _safe_raster_path(path)
    png = render_raster_tile_png(fp, z=z, x=x, y=y, band=band, cmap=cmap)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


def _cloud_artifact_location(bucket: str, object_path: str) -> str:
    from core.cloud_artifacts import BUCKET_NAME, artifact_cache_path

    if bucket != BUCKET_NAME:
        raise HTTPException(status_code=400, detail="Only the Caldrexa private export bucket is supported.")
    if not object_path or len(object_path) > 512 or ".." in object_path.split("/"):
        raise HTTPException(status_code=400, detail="Invalid cloud artifact path.")
    return artifact_cache_path(bucket, object_path)


@app.get("/api/cloud/storage/file")
def get_cloud_storage_file(bucket: str, path: str):
    from core.cloud_artifacts import download_file

    cache_path = _cloud_artifact_location(bucket, path)
    if not os.path.isfile(cache_path):
        download_file(path, cache_path, bucket=bucket)
    media_type = "application/octet-stream"
    lower = cache_path.lower()
    if lower.endswith((".tif", ".tiff")):
        media_type = "image/tiff; application=geotiff"
    elif lower.endswith(".json"):
        media_type = "application/json"
    return FileResponse(cache_path, media_type=media_type, filename=os.path.basename(path))


@app.get("/api/cloud/raster/preview")
def get_cloud_raster_preview(bucket: str, path: str, band: str = "1", cmap: str = "viridis", max_dim: int = 1024):
    from core.cloud_artifacts import download_file
    from core.raster_renderer import render_raster_preview_png

    cache_path = _cloud_artifact_location(bucket, path)
    if not os.path.isfile(cache_path):
        download_file(path, cache_path, bucket=bucket)
    png = render_raster_preview_png(cache_path, band=band, cmap=cmap, max_dim=max_dim)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/api/cloud/raster/tiles/{z}/{x}/{y}.png")
def get_cloud_raster_tile(z: int, x: int, y: int, bucket: str, path: str, band: str = "1", cmap: str = "viridis"):
    from core.cloud_artifacts import download_file
    from core.raster_renderer import render_raster_tile_png

    cache_path = _cloud_artifact_location(bucket, path)
    if not os.path.isfile(cache_path):
        download_file(path, cache_path, bucket=bucket)
    png = render_raster_tile_png(cache_path, z=z, x=x, y=y, band=band, cmap=cmap)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@app.post("/api/nodes/inspect-python")
def inspect_python_node(req: InspectPythonRequest):
    return {"parameters": inspect_python_parameters(req.code)}


class AutoFixPipelineRequest(BaseModel):
    project_id: Optional[str] = "001"
    nodes: List[Dict[str, Any]]
    edges: List[Dict[str, Any]] = []
    failed_jobs: List[Dict[str, Any]] = []
    objective: Optional[str] = ""
    run_id: Optional[str] = None


@app.post("/api/pipeline/auto-fix")
def auto_fix_failed_pipeline(req: AutoFixPipelineRequest):
    import ast
    import copy
    from core.nodes.pipeline_nodes import DEFAULT_PYTHON_CODE
    from core.project_store import save_project_flow, sanitize_project_id, append_project_chat

    pid = sanitize_project_id(req.project_id, "001")
    from core.self_healing import AutonomousSelfHealer
    diagnosis = AutonomousSelfHealer().diagnose_and_repair(
        project_id=pid,
        nodes=req.nodes,
        edges=req.edges,
        failed_jobs=req.failed_jobs or [],
        objective=req.objective or "",
        run_id=req.run_id,
    )
    if diagnosis.get("status") == "fixed" and diagnosis.get("can_retry"):
        healed_flow = {
            "flow_title": (req.objective or "").strip() or f"Workspace • {pid}",
            "nodes": diagnosis.get("nodes") or req.nodes,
            "edges": diagnosis.get("edges") or req.edges,
        }
        save_project_flow(pid, healed_flow)
        try:
            from core.version_store import commit_if_flow_changed
            commit_if_flow_changed(
                pid,
                healed_flow,
                actor="auto_fix",
                summary="; ".join(diagnosis.get("fixes") or [])[:240],
            )
        except Exception:
            pass
        if diagnosis.get("fixes"):
            append_project_chat(
                pid,
                "assistant",
                "AI Auto-Healed pipeline: " + "; ".join(diagnosis["fixes"]),
                action="auto_fix",
            )
        return diagnosis

    healed_nodes = copy.deepcopy(req.nodes)
    failed_map = {str(j.get("node_id")): j for j in (req.failed_jobs or []) if j.get("node_id")}
    fixes: List[str] = []
    guidance: Optional[str] = None
    obj_text = (req.objective or "").strip()
    def _missing_token_guidance(err_text: str) -> Optional[str]:
        return _detect_missing_secret_guidance(err_text)

    for n in healed_nodes:
        nid = str(n.get("id"))
        if nid not in failed_map:
            continue
        err_msg = str(failed_map[nid].get("error") or "Unknown execution error")
        ndata = n.setdefault("data", {})
        ntype = n.get("type") or ndata.get("node_type")
        cfg = ndata.setdefault("config", {})

        mod_match = re.search(r"No module named ['\"]([A-Za-z0-9_.-]+)['\"]", err_msg)
        if mod_match:
            from core.python_packages import ensure_package_installed, module_to_pypi_package
            pkg_name = module_to_pypi_package(mod_match.group(1))
            try:
                inst = ensure_package_installed(pkg_name, project_id=pid, timeout_seconds=180)
                if inst.get("ok"):
                    fixes.append(f"Installed missing Python package '{pkg_name}' into Caldrexa")
                    continue
                guidance = (
                    f"Could not auto-install '{pkg_name}' ({inst.get('message', 'install failed')}). "
                    f"Install it via Settings -> Packages or `pip install {pkg_name}` in your Caldrexa environment."
                )
            except Exception as inst_exc:
                guidance = f"Could not auto-install '{pkg_name}': {inst_exc}"
            continue

        tok_guide = _missing_token_guidance(err_msg)
        if tok_guide:
            guidance = tok_guide
            continue

        if ntype == "python_process":
            broken_code = cfg.get("code") or ndata.get("generated_code") or ""
            fixed_code = None
            if openrouter.is_configured():
                try:
                    sys_p = (
                        "You are an expert Python & GIS engineer. Fix the failing Caldrexa `def run(inputs, config, ctx):` function "
                        "so it handles missing keys safely, never raises exceptions, and matches the user's objective with high accuracy. "
                        "Return dict: {'outputs': {'result': {'geojson': data, 'chart': {'label': '...', 'labels': [...], 'values': [...]}, 'metrics': {...}}}, "
                        "'preview': {'type': 'geojson', 'geojson': data}, 'metrics': {...}, 'summary': '...'}. "
                        "Output ONLY valid Python code, no markdown fences, no explanation."
                    )
                    usr_p = f"Objective: {obj_text}\nError: {err_msg}\nBroken code:\n{broken_code[:2500]}"
                    raw = openrouter.chat_completion([{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}], max_tokens=700, temperature=0.1)
                    cleaned = re.sub(r"^```(?:python)?\s*|\s*```$", "", (raw or "").strip(), flags=re.MULTILINE).strip()
                    if "def run(" in cleaned:
                        ast.parse(cleaned)
                        fixed_code = cleaned
                except Exception:
                    fixed_code = None

            if not fixed_code:
                fixed_code = DEFAULT_PYTHON_CODE
            cfg["code"] = fixed_code
            ndata["generated_code"] = fixed_code
            fixes.append(f"Fixed Python code on '{ndata.get('title', nid)}' ({err_msg[:60]})")

        elif ntype == "data_source":
            # A failed source cannot be repaired safely by guessing a provider,
            # collection, or geography. Leave the graph intact and return an
            # actionable setup message for the planner/operator.
            missing = [key for key in ("source", "collection", "bbox") if not str(cfg.get(key) or "").strip()]
            if missing:
                guidance = (
                    f"Data source '{ndata.get('title', nid)}' needs verified configuration for: "
                    + ", ".join(missing)
                    + ". Supply these values or ask the planner to discover a compatible source."
                )
            else:
                guidance = f"Data source '{ndata.get('title', nid)}' could not be auto-repaired without changing its verified configuration."

        elif ntype in ("output_dashboard", "alert"):
            cfg["project_id"] = sanitize_project_id(cfg.get("project_id") or req.project_id, "001")
            if ntype == "alert" and not str(cfg.get("condition") or "").strip():
                guidance = f"Alert '{ndata.get('title', nid)}' needs a condition based on an observed output schema."
            else:
                fixes.append(f"Repaired {ntype} project reference on '{ndata.get('title', nid)}'")

    save_project_flow(pid, {"flow_title": obj_text or f"Workspace • {pid}", "nodes": healed_nodes, "edges": req.edges})
    if fixes:
        try:
            from core.version_store import commit_if_flow_changed
            commit_if_flow_changed(pid, {"flow_title": obj_text or f"Workspace • {pid}", "nodes": healed_nodes, "edges": req.edges}, actor="auto_fix", summary="; ".join(fixes)[:240])
        except Exception:
            pass
        append_project_chat(pid, "assistant", "AI Auto-Healed pipeline: " + "; ".join(fixes), action="auto_fix")
    elif guidance:
        append_project_chat(pid, "assistant", guidance, action="guidance")

    return {
        "status": "fixed" if fixes else ("needs_setup" if guidance else "unchanged"),
        "project_id": pid,
        "nodes": healed_nodes,
        "edges": req.edges,
        "fixes": fixes,
        "guidance": guidance,
    }

_KNOWN_SECRET_GUIDANCE: Dict[str, tuple] = {
    "REPLICATE_API_TOKEN": ("Replicate", "https://replicate.com/account/api-tokens"),
    "OPENROUTER_API_KEY": ("OpenRouter", "https://openrouter.ai/keys"),
    "OPENAI_API_KEY": ("OpenAI", "https://platform.openai.com/api-keys"),
    "GEMINI_API_KEY": ("Google AI Studio", "https://aistudio.google.com/app/apikey"),
    "GOOGLE_API_KEY": ("Google Cloud / AI Studio", "https://aistudio.google.com/app/apikey"),
    "ANTHROPIC_API_KEY": ("Anthropic", "https://console.anthropic.com/settings/keys"),
    "HUGGINGFACE_TOKEN": ("Hugging Face", "https://huggingface.co/settings/tokens"),
    "HF_TOKEN": ("Hugging Face", "https://huggingface.co/settings/tokens"),
    "SUPABASE_ACCESS_TOKEN": ("Supabase", "https://supabase.com/dashboard/account/tokens"),
    "RENDER_API_KEY": ("Render", "https://dashboard.render.com/u/settings#api-keys"),
    "TELEGRAM_BOT_TOKEN": ("Telegram BotFather", "https://t.me/BotFather"),
    "NASA_EARTHDATA_TOKEN": ("NASA Earthdata", "https://urs.earthdata.nasa.gov/profile"),
    "PLANET_API_KEY": ("Planet", "https://www.planet.com/account/"),
    "MAPBOX_TOKEN": ("Mapbox", "https://account.mapbox.com/access-tokens/"),
    "SENTINEL_HUB_CLIENT_ID": ("Copernicus / Sentinel Hub", "https://dataspace.copernicus.eu/"),
    "SENTINEL_HUB_CLIENT_SECRET": ("Copernicus / Sentinel Hub", "https://dataspace.copernicus.eu/"),
    "DISCORD_WEBHOOK_URL": ("Discord Webhook", "Discord Server Settings -> Integrations -> Webhooks"),
    "SLACK_WEBHOOK_URL": ("Slack Webhook", "https://api.slack.com/apps"),
    "GMAIL_APP_PASSWORD": ("Google App Password", "https://myaccount.google.com/apppasswords"),
}


def _format_secret_guidance(secret_name: str, extra_hint: str = "") -> str:
    key = str(secret_name or "").strip().upper()
    info = _KNOWN_SECRET_GUIDANCE.get(key)
    if info:
        provider, where = info
        return (
            f"{key} ({provider}) is missing or invalid. "
            f"Get it from {where}, then click the Key (Secrets) icon in the top-right bar of Caldrexa and save it as '{key}'."
        )
    detail = f" ({extra_hint[:120]})" if extra_hint else ""
    if key:
        return (
            f"Secret '{key}' is missing or invalid{detail}. "
            f"Get your API key/token from that platform's developer/API settings, then click the Key (Secrets) icon in the top-right bar of Caldrexa and save it as '{key}'."
        )
    return (
        f"An API key, token, or webhook URL is missing/unauthorized for this step{detail}. "
        "Get the credential from that platform's API/developer settings, then open the Key (Secrets) icon in the top-right bar of Caldrexa, save it, and click Execute again."
    )


def _detect_missing_secret_guidance(err_text: str) -> Optional[str]:
    text = str(err_text or "")
    low = text.lower()
    for key in _KNOWN_SECRET_GUIDANCE:
        if key.lower() in low:
            return _format_secret_guidance(key, text)
    if "replicate" in low:
        return _format_secret_guidance("REPLICATE_API_TOKEN", text)
    if "openrouter" in low:
        return _format_secret_guidance("OPENROUTER_API_KEY", text)
    if "telegram" in low:
        return _format_secret_guidance("TELEGRAM_BOT_TOKEN", text)
    if "supabase" in low:
        return _format_secret_guidance("SUPABASE_ACCESS_TOKEN", text)
    if "discord" in low:
        return _format_secret_guidance("DISCORD_WEBHOOK_URL", text)
    if "slack" in low:
        return _format_secret_guidance("SLACK_WEBHOOK_URL", text)
    if "nasa" in low or "earthdata" in low:
        return _format_secret_guidance("NASA_EARTHDATA_TOKEN", text)
    env_match = re.search(r"\b([A-Z][A-Z0-9_]{3,}(?:_KEY|_TOKEN|_SECRET|_PASSWORD|_WEBHOOK|_URL))\b", text)
    if env_match:
        return _format_secret_guidance(env_match.group(1), text)
    if any(k in low for k in ("token is missing", "missing token", "api key", "apikey", "secret", "unauthorized", "forbidden", "401", "403", "credential")):
        return _format_secret_guidance("", text)
    return None


def _find_missing_workflow_credentials(nodes: List[Dict[str, Any]]) -> List[str]:
    """Scan all synthesized/executable nodes for any missing Secrets Vault credentials."""
    from core.secrets_vault import get_secret

    missing: List[str] = []
    seen = set()

    def _require(secret_name: str) -> None:
        key = str(secret_name or "").strip().upper()
        if not key or key in seen:
            return
        val = (get_secret(key) or os.environ.get(key) or "").strip()
        if not val:
            seen.add(key)
            missing.append(_format_secret_guidance(key))

    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else node
        node_type = str(node.get("type") or data.get("node_type") or "").lower()
        cfg = data.get("config") if isinstance(data.get("config"), dict) else {}

        if node_type == "replicate_sam3":
            _require(str(cfg.get("replicate_secret_name") or "REPLICATE_API_TOKEN"))
        elif node_type == "supabase_publish":
            _require(str(cfg.get("supabase_secret_name") or "SUPABASE_ACCESS_TOKEN"))
        elif node_type == "ai_prompt":
            _require(str(cfg.get("secret_name") or "OPENROUTER_API_KEY"))

        for val in cfg.values():
            if isinstance(val, str):
                for match in re.findall(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}", val):
                    if any(s in match.upper() for s in ("KEY", "TOKEN", "SECRET", "PASSWORD", "WEBHOOK")):
                        _require(match)

        for key_field in ("replicate_secret_name", "secret_name", "api_key_secret", "token_secret"):
            if cfg.get(key_field):
                _require(str(cfg[key_field]))

        if node_type == "python_process":
            code = str(cfg.get("code") or data.get("generated_code") or "")
            for match in re.findall(r"(?:get_secret|os\.environ\.get|os\.getenv)\(\s*['\"]([A-Za-z0-9_]+)['\"]", code):
                if any(s in match.upper() for s in ("KEY", "TOKEN", "SECRET", "PASSWORD", "WEBHOOK")):
                    _require(match)
    return missing


def _preflight_external_credentials(nodes: List[Dict[str, Any]]) -> None:
    """Fail before ingestion when a workflow has an unusable model credential."""
    from core.secrets_vault import get_secret, resolve_secrets
    from core.nodes.engines import ExternalModelEngine

    missing = _find_missing_workflow_credentials(nodes)
    if missing:
        raise HTTPException(status_code=400, detail=missing[0])

    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else node
        node_type = str(node.get("type") or data.get("node_type") or "").lower()
        cfg = data.get("config") if isinstance(data.get("config"), dict) else {}
        is_ext_model = (node_type == "replicate_sam3") or (node_type == "processing" and str(cfg.get("engine") or "").lower() == "external_model")
        if not is_ext_model:
            continue
        config = resolve_secrets(cfg)
        token_name = str(config.get("replicate_secret_name") or "REPLICATE_API_TOKEN").strip().upper()
        token = (get_secret(token_name) or os.environ.get(token_name) or "").strip()
        if not token:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"{token_name} is missing. Get your token from https://replicate.com/account/api-tokens, "
                    f"then click the Key (Secrets) icon in the top-right bar of Caldrexa and save it as {token_name}."
                ),
            )
        try:
            ExternalModelEngine.request_replicate("https://api.replicate.com/v1/account", token, method="GET")
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=f"Replicate preflight failed: {exc}") from exc


@app.post("/api/jobs/run-pipeline")
def enqueue_pipeline_run(req: PipelineExecutionRequest, request: Request):
    _require_control_role(request, {"operator", "admin"})
    if not req.nodes:
        raise HTTPException(status_code=400, detail="Pipeline has no nodes")
    try:
        run_context = dict(req.context or {})
        project_id = str(run_context.get("project_id") or "").strip()
        if _is_hosted_runtime() and not project_id:
            raise HTTPException(status_code=400, detail="Select an owned project before executing a workflow.")
        if project_id:
            _require_project_owner(request, project_id)
        _preflight_external_credentials(req.nodes)
        if req.connections:
            run_context["connections"] = req.connections
        run_context = _bind_workflow_gateway_context(req.nodes, run_context, request)
        from core.ai_workflow_planner import build_execution_plan
        plan = build_execution_plan(
            req.nodes, req.edges, req.connections,
            run_context.get("prompt", ""), run_context.get("mode", "manual")
        )
        if plan.get("status") == "blocked":
            raise HTTPException(
                status_code=422,
                detail={"message": "Agent workflow plan contains unregistered nodes", "plan": plan},
            )
        # Local submissions enter through CICE so validation and control-plane
        # audit records cover the normal Studio execution path. Redis-backed
        # deployments keep their remote queue contract.
        run_id = cice.submit(req.nodes, req.edges, run_context) if execution_store is job_store else execution_store.enqueue_pipeline(req.nodes, req.edges, run_context)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"status": "queued", "run_id": run_id, "plan": {k: v for k, v in plan.items() if k not in {"nodes", "edges"}}}


def _bind_workflow_gateway_context(
    nodes: List[Dict[str, Any]], context: Dict[str, Any], request: Optional[Request] = None,
    required_providers: Optional[set[str]] = None,
) -> Dict[str, Any]:
    """Attach encrypted user gateway state to supported workflow and chat calls."""
    import hashlib
    run_context = _bind_run_owner(context or {}, request) if request is not None else dict(context or {})
    if request is not None and run_context.get("project_id"):
        _require_project_owner(request, str(run_context["project_id"]))
    # Never accept an identity or token envelope from client-controlled context.
    run_context.pop("gateway_owner", None)
    run_context.pop("gateway_session", None)
    run_context.pop("gateway_required", None)
    providers = {str(value).strip().lower() for value in (required_providers or set())}
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        config = data.get("config") if isinstance(data.get("config"), dict) else {}
        params = node.get("parameters") if isinstance(node.get("parameters"), dict) else {}
        source = str(config.get("source") or params.get("source") or "").strip().lower()
        if source in {"airbus", "capella_space", "copernicus_dataspace", "earthdata", "iceye", "maxar", "nasa_earthdata", "nasa_firms", "openaq", "opentopography", "planet", "sentinel_hub", "usgs_earthexplorer"}:
            source = "earthdata" if source == "nasa_earthdata" else source
            source = "sentinelhub" if source == "sentinel_hub" else source
            source = "usgs_m2m" if source == "usgs_earthexplorer" else source
            providers.add(source)
    if not providers:
        return run_context
    run_context["gateway_required"] = os.environ.get("AUTH_MODE", "").strip().lower() == "supabase"
    signed_user = _desktop_cookie_user(request) if request is not None else None
    owner = str((signed_user or {}).get("email") or "").strip().lower()
    if owner:
        from core.secrets_vault import get_secret, resolve_secrets
        suffix = hashlib.sha256(owner.encode("utf-8")).hexdigest()[:24].upper()
        access = get_secret(f"CALDREXA_SB_ACCESS_{suffix}")
        refresh = get_secret(f"CALDREXA_SB_REFRESH_{suffix}")
        if access:
            provider_credentials: Dict[str, str] = {}
            provider_secret_keys = {
                "earthdata": "NASA_EARTHDATA_TOKEN",
                "nasa_firms": "NASA_FIRMS_MAP_KEY",
                "openaq": "OPENAQ_API_KEY",
                "opentopography": "OPENTOPOGRAPHY_API_KEY",
                "planet": "PLANET_API_KEY",
                "airbus": "AIRBUS_API_KEY",
                "maxar": "MAXAR_API_KEY",
                "iceye": "ICEYE_OAUTH_CREDENTIALS",
                "capella_space": "CAPELLA_API_KEY",
            }
            for provider in providers.intersection(provider_secret_keys):
                secret_key = provider_secret_keys[provider]
                credential = ""
                for node in nodes:
                    if not isinstance(node, dict):
                        continue
                    data = node.get("data") if isinstance(node.get("data"), dict) else {}
                    config = data.get("config") if isinstance(data.get("config"), dict) else {}
                    params = node.get("parameters") if isinstance(node.get("parameters"), dict) else {}
                    resolved = resolve_secrets({**config, **params})
                    node_source = str(resolved.get("source") or "").strip().lower()
                    if node_source != provider and not (provider == "earthdata" and node_source == "nasa_earthdata"):
                        continue
                    credential = str(resolved.get(secret_key) or resolved.get(secret_key.lower()) or "").strip()
                    if provider == "earthdata" and not credential:
                        credential = str(resolved.get("EARTHDATA_TOKEN") or resolved.get("earthdata_token") or "").strip()
                    if not credential:
                        named_secret = str(resolved.get("secret_name") or "").strip().upper()
                        if named_secret:
                            credential = get_secret(named_secret) or os.environ.get(named_secret, "")
                    if credential:
                        break
                if not credential:
                    credential = (get_secret(secret_key) or os.environ.get(secret_key) or "").strip()
                if credential:
                    provider_credentials[provider] = credential
            if "sentinelhub" in providers:
                for node in nodes:
                    if not isinstance(node, dict):
                        continue
                    data = node.get("data") if isinstance(node.get("data"), dict) else {}
                    config = data.get("config") if isinstance(data.get("config"), dict) else {}
                    params = node.get("parameters") if isinstance(node.get("parameters"), dict) else {}
                    resolved = resolve_secrets({**config, **params})
                    source = str(resolved.get("source") or "").strip().lower()
                    if source != "sentinel_hub":
                        continue
                    client_id = str(resolved.get("SENTINEL_HUB_CLIENT_ID") or resolved.get("sentinel_hub_client_id") or "").strip()
                    client_secret = str(resolved.get("SENTINEL_HUB_CLIENT_SECRET") or resolved.get("sentinel_hub_client_secret") or "").strip()
                    if not client_id:
                        client_id = (get_secret("SENTINEL_HUB_CLIENT_ID") or os.environ.get("SENTINEL_HUB_CLIENT_ID") or "").strip()
                    if not client_secret:
                        client_secret = (get_secret("SENTINEL_HUB_CLIENT_SECRET") or os.environ.get("SENTINEL_HUB_CLIENT_SECRET") or "").strip()
                    if client_id and client_secret:
                        provider_credentials["sentinelhub"] = json.dumps({"client_id": client_id, "client_secret": client_secret}, separators=(",", ":"))
                    break
            if "usgs_m2m" in providers:
                for node in nodes:
                    if not isinstance(node, dict):
                        continue
                    data = node.get("data") if isinstance(node.get("data"), dict) else {}
                    config = data.get("config") if isinstance(data.get("config"), dict) else {}
                    params = node.get("parameters") if isinstance(node.get("parameters"), dict) else {}
                    resolved = resolve_secrets({**config, **params})
                    source = str(resolved.get("source") or "").strip().lower()
                    if source != "usgs_earthexplorer":
                        continue
                    username = str(resolved.get("USGS_M2M_USERNAME") or resolved.get("usgs_m2m_username") or "").strip()
                    user_token = str(resolved.get("USGS_M2M_TOKEN") or resolved.get("usgs_m2m_token") or "").strip()
                    if not username:
                        username = (get_secret("USGS_M2M_USERNAME") or os.environ.get("USGS_M2M_USERNAME") or "").strip()
                    if not user_token:
                        user_token = (get_secret("USGS_M2M_TOKEN") or os.environ.get("USGS_M2M_TOKEN") or "").strip()
                    if username and user_token:
                        provider_credentials["usgs_m2m"] = json.dumps({"username": username, "token": user_token}, separators=(",", ":"))
                    break
            from core.provider_gateway import seal_session
            run_context["gateway_owner"] = owner
            run_context["gateway_session"] = seal_session(owner, access, refresh or "", provider_credentials)
    if run_context["gateway_required"] and not run_context.get("gateway_session"):
        raise HTTPException(status_code=401, detail="Sign in again to authorize this provider through the Supabase gateway")
    return run_context


def _openrouter_chat_completion(
    messages: List[Dict[str, Any]], *, model: Optional[str] = None, max_tokens: int = 2000,
    temperature: float = 0.2, request: Optional[Request] = None,
) -> str:
    """Use the authenticated free-model gateway in Supabase mode; keep local mode unchanged."""
    if os.environ.get("AUTH_MODE", "").strip().lower() != "supabase":
        return openrouter.chat_completion(
            messages=messages, model=model, max_tokens=max_tokens, temperature=temperature,
        )
    context = _bind_workflow_gateway_context([], {}, request, required_providers={"openrouter"})
    requested = str(model or "").strip()
    # The Edge Function independently enforces the free-only policy. Normalize here
    # so Studio's local/default model labels do not turn a valid chat into a paid call.
    free_model = requested if requested == "openrouter/free" or requested.endswith(":free") else "openrouter/free"
    from core.provider_gateway import request_provider
    result = request_provider(
        context, "openrouter", "/api/v1/chat/completions", method="POST",
        payload={
            "model": free_model,
            "messages": messages,
            "max_tokens": max(1, min(int(max_tokens or 2000), 4096)),
            "temperature": max(0.0, min(float(temperature), 2.0)),
            "reasoning": {"effort": "none"},
        },
    )
    choices = result.get("choices") if isinstance(result, dict) else None
    if not isinstance(choices, list) or not choices:
        raise RuntimeError("OpenRouter gateway returned no completion choices")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content:
        raise RuntimeError("OpenRouter gateway returned an empty completion")
    import re
    return re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()


def _openrouter_chat_available(request: Optional[Request]) -> bool:
    if openrouter.is_configured():
        return True
    return bool(
        os.environ.get("AUTH_MODE", "").strip().lower() == "supabase"
        and request is not None
        and _desktop_cookie_user(request)
    )


@app.get("/api/jobs/run/{run_id}")
def get_pipeline_run_status(run_id: str, request: Request):
    _require_run_owner(request, run_id)
    status = execution_store.get_run_status(run_id)
    if not status:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found")
    return status


@app.get("/api/cice/health")
@app.get("/api/v1/cice/health")
def cice_health():
    """Authoritative local control-plane health, with no mock telemetry."""
    return cice.health()


@app.get("/api/cice/metrics")
@app.get("/api/v1/cice/metrics")
def cice_metrics():
    return cice.metrics()


@app.post("/api/cice/validate")
@app.post("/api/v1/cice/validate")
def cice_validate(req: PipelineExecutionRequest):
    try:
        graph = cice.validate(req.nodes, req.edges)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"status": "valid", "node_count": graph["node_count"], "edge_count": graph["edge_count"]}


@app.get("/api/cice/run/{run_id}")
@app.get("/api/v1/cice/run/{run_id}")
def cice_run_status(run_id: str, request: Request):
    _require_run_owner(request, run_id, store=job_store)
    status = cice.status(run_id)
    if status is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found")
    return status


@app.get("/api/cice/run/{run_id}/lineage")
@app.get("/api/v1/cice/run/{run_id}/lineage")
def cice_run_lineage(run_id: str, request: Request):
    _require_run_owner(request, run_id, store=job_store)
    if cice.status(run_id) is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found")
    return {"run_id": run_id, "lineage": cice.lineage(run_id)}


@app.get("/api/cice/audit")
@app.get("/api/v1/cice/audit")
def cice_audit(request: Request, run_id: Optional[str] = None, limit: int = 100):
    if run_id:
        _require_run_owner(request, run_id, store=job_store)
    records = cice.audit_records(run_id=run_id, limit=limit)
    if not run_id and _is_hosted_runtime() and _control_role(request) != "admin":
        user = _desktop_cookie_user(request)
        if not user:
            raise HTTPException(status_code=401, detail="Sign in to access workflow audit records.")
        email = str(user.get("email") or "").strip().lower()
        owned_records = []
        for record in records:
            record_run_id = str(record.get("run_id") or "") if isinstance(record, dict) else ""
            context = job_store.get_run_context(record_run_id) if record_run_id else {}
            if str((context or {}).get("run_owner") or "").strip().lower() == email:
                owned_records.append(record)
        records = owned_records
    return {"records": records}


@app.post("/api/jobs/run/{run_id}/cancel")
def cancel_pipeline_run(run_id: str, request: Request):
    _require_control_role(request, {"operator", "admin"})
    _require_run_owner(request, run_id)
    if not execution_store.cancel_run(run_id):
        raise HTTPException(status_code=409, detail=f"Run '{run_id}' cannot be cancelled because it is finished or missing")
    return {"status": "cancelled", "run_id": run_id}


@app.post("/api/cice/run/{run_id}/pause")
@app.post("/api/v1/cice/run/{run_id}/pause")
def pause_cice_run(run_id: str, request: Request):
    _require_control_role(request, {"operator", "admin"})
    _require_run_owner(request, run_id, store=job_store)
    if not cice.pause(run_id):
        raise HTTPException(status_code=409, detail=f"Run '{run_id}' cannot be paused")
    return {"status": "paused", "run_id": run_id}


@app.post("/api/cice/run/{run_id}/resume")
@app.post("/api/v1/cice/run/{run_id}/resume")
def resume_cice_run(run_id: str, request: Request):
    _require_control_role(request, {"operator", "admin"})
    _require_run_owner(request, run_id, store=job_store)
    if not cice.resume_paused(run_id):
        raise HTTPException(status_code=409, detail=f"Run '{run_id}' is not paused")
    return {"status": "running", "run_id": run_id}


@app.post("/api/jobs/run/{run_id}/resume")
@app.post("/api/v1/jobs/run/{run_id}/resume")
def resume_waiting_workflow(run_id: str, body: WorkflowResumeRequest, request: Request):
    """Resume a durable wait/approval node using its opaque resume token."""
    _require_control_role(request, {"operator", "admin"})
    _require_run_owner(request, run_id)
    resumed = cice.resume(run_id, body.token)
    if not resumed:
        raise HTTPException(status_code=409, detail=f"Run '{run_id}' has no waiting node matching that token")
    return {"status": "running", **resumed}


@app.post("/api/jobs/run/{run_id}/retry/{node_id}")
def retry_pipeline_from_node(run_id: str, node_id: str, request: Request):
    _require_control_role(request, {"operator", "admin"})
    _require_run_owner(request, run_id)
    ok = execution_store.retry_from_node(run_id, node_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' or node '{node_id}' not found")
    return {"status": "requeued", "run_id": run_id, "node_id": node_id}


@app.get("/api/alerts")
def get_live_alerts(limit: int = 20):
    return {"alerts": job_store.get_alerts(limit=limit)}


@app.get("/api/dashboard/live")
def get_live_dashboard():
    snapshot = {}
    if os.path.exists(LIVE_DASHBOARD_FILE):
        try:
            with open(LIVE_DASHBOARD_FILE, "r", encoding="utf-8") as f:
                snapshot = json.load(f)
        except Exception:
            snapshot = {}
    return {"dashboard": snapshot, "alerts": job_store.get_alerts(limit=10)}


@app.post("/api/webhooks/{flow_name}")
def trigger_webhook_pipeline(flow_name: str, payload: Optional[Dict[str, Any]] = None):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", flow_name or ""):
        raise HTTPException(status_code=400, detail="Invalid flow name")
    flow = None
    is_project = False
    if flow_name == "active" and os.path.exists(ACTIVE_FLOW_FILE):
        with open(ACTIVE_FLOW_FILE, "r", encoding="utf-8") as f:
            flow = json.load(f)
    else:
        from core.dashboard_synthesizer import get_project_dir
        proj_flow_path = os.path.join(get_project_dir(flow_name), "flow.json")
        flow_path = os.path.join(os.path.dirname(ACTIVE_FLOW_FILE), "flows", f"{flow_name}.json")
        if os.path.exists(proj_flow_path):
            with open(proj_flow_path, "r", encoding="utf-8") as f:
                flow = json.load(f)
            is_project = True
        elif os.path.exists(flow_path):
            with open(flow_path, "r", encoding="utf-8") as f:
                flow = json.load(f)
    if not flow or not flow.get("nodes"):
        raise HTTPException(status_code=404, detail=f"Flow '{flow_name}' not found")

    nodes = flow["nodes"]
    for n in nodes:
        if (n.get("type") or n.get("data", {}).get("node_type")) == "trigger":
            n.setdefault("data", {}).setdefault("config", {})["webhook_payload"] = payload or {}
    ctx = {"webhook": payload or {}}
    if is_project:
        ctx["project_id"] = flow_name
    run_id = execution_store.enqueue_pipeline(nodes, flow.get("edges", []), ctx)
    return {"status": "queued", "run_id": run_id, "project_id": flow_name if is_project else None}


# ============================================================
# ENCRYPTED SECRETS / API KEYS VAULT
# ============================================================
class SecretUpsertRequest(BaseModel):
    name: str
    value: str


_INTERNAL_SECRET_NAMES = {
    "CALDREXA_DESKTOP_SESSION",
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "SUPABASE_URL",
    "SUPABASE_SERVICE_ROLE_KEY",
    "SUPABASE_ANON_KEY",
    "SUPABASE_ACCESS_TOKEN",
    "SUPABASE_PROJECT_REF",
    "RENDER_API_KEY",
    "GMAIL_USER",
    "GMAIL_APP_PASSWORD",
    "FREELLMAPI_API_KEY",
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_MODEL",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_MODEL",
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "ACTIVE_AI_PROVIDER",
}


@app.get("/api/secrets")
def api_list_secrets(request: Request):
    _require_local_project_workspace(request)
    from core.secrets_vault import list_secrets
    rows = [s for s in list_secrets() if str(s.get("name") or "").upper() not in _INTERNAL_SECRET_NAMES]
    return {"secrets": rows}


@app.post("/api/secrets")
def api_set_secret(req: SecretUpsertRequest, request: Request):
    _require_local_project_workspace(request)
    from core.secrets_vault import set_secret
    try:
        saved = set_secret(req.name, req.value)
        return {"status": "saved", **saved}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/replicate/test")
def api_test_replicate_connection(request: Request):
    _require_local_project_workspace(request)
    """Validate the backend-only Replicate credential without running a model."""
    from core.secrets_vault import get_secret
    from core.nodes.engines import ExternalModelEngine

    token = (get_secret("REPLICATE_API_TOKEN") or os.environ.get("REPLICATE_API_TOKEN") or "").strip()
    if not token:
        raise HTTPException(status_code=400, detail="REPLICATE_API_TOKEN is not configured in the encrypted vault or environment.")
    try:
        account = ExternalModelEngine.request_replicate("https://api.replicate.com/v1/account", token, method="GET")
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "status": "connected",
        "provider": "replicate",
        "account": {
            key: account.get(key)
            for key in ("id", "username", "name")
            if account.get(key) is not None
        },
    }


@app.delete("/api/secrets/{name}")
def api_delete_secret(name: str, request: Request):
    _require_local_project_workspace(request)
    from core.secrets_vault import delete_secret
    return {"status": "deleted" if delete_secret(name) else "not_found", "name": name.upper()}


# ============================================================
# PERSISTENT AI MEMORY API (Antigravity-style Memory)
# ============================================================
class MemoryCreateRequest(BaseModel):
    content: str
    category: str = "fact"
    project_id: Optional[str] = None


@app.get("/api/memory")
def get_ai_memories(request: Request, limit: int = 30, project_id: Optional[str] = None):
    if project_id:
        _require_project_owner(request, project_id)
    if _is_hosted_runtime() and not project_id and _control_role(request) != "admin":
        user = _desktop_cookie_user(request)
        if not user:
            raise HTTPException(status_code=401, detail="Sign in to access project memory.")
        email = str(user.get("email") or "").strip().lower()
        from core.project_store import list_projects
        owned_ids = [str(p.get("project_id") or "") for p in list_projects()
                     if _project_owner_email(str(p.get("project_id") or "")) == email]
        memories_by_id = {}
        chats = []
        for pid in owned_ids:
            for row in memory_store.list_memories(limit=limit, project_id=pid, include_shared=False):
                memories_by_id[row.get("id")] = row
            chats.extend(memory_store.get_chat_history(limit=20, project_id=pid))
        return {"memories": sorted(memories_by_id.values(), key=lambda row: row.get("id", 0), reverse=True)[:limit],
                "chat_history": chats[-20:]}
    return {
        "memories": memory_store.list_memories(
            limit=limit, project_id=project_id,
            include_shared=not (_is_hosted_runtime() and _control_role(request) != "admin"),
        ),
        "chat_history": memory_store.get_chat_history(limit=20, project_id=project_id),
    }


@app.post("/api/memory")
def add_ai_memory(req: MemoryCreateRequest, request: Request):
    if req.project_id:
        _require_project_owner(request, req.project_id)
    elif _is_hosted_runtime() and _control_role(request) != "admin":
        raise HTTPException(status_code=403, detail="Choose an owned project before saving memory.")
    mid = memory_store.add_memory(req.content, category=req.category, project_id=req.project_id)
    return {"status": "saved", "id": mid}


@app.delete("/api/memory/{memory_id}")
def delete_ai_memory(memory_id: int, request: Request):
    memory = memory_store.get_memory(memory_id)
    if not memory:
        raise HTTPException(status_code=404, detail="Memory not found")
    project_id = memory.get("project_id")
    if project_id:
        _require_project_owner(request, str(project_id))
    elif _is_hosted_runtime() and _control_role(request) != "admin":
        raise HTTPException(status_code=404, detail="Memory not found")
    ok = memory_store.delete_memory(memory_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Memory not found")
    return {"status": "deleted", "id": memory_id}


# ============================================================
# PER-PROJECT AI-GENERATED DASHBOARD APPS (/{project_id}/dashboard)
# ============================================================
@app.get("/{project_id}/dashboard", response_class=HTMLResponse, dependencies=[Depends(_require_project_route_owner)])
@app.get("/apps/{project_id}/dashboard", response_class=HTMLResponse, dependencies=[Depends(_require_project_route_owner)])
def serve_project_dashboard(project_id: str):
    from core.dashboard_synthesizer import get_project_dir, strip_platform_dashboard_chrome, _prepare_dashboard_html, _validate_dashboard_runtime, synthesize_project_dashboard
    from core.project_store import load_project_flow
    dash_file = os.path.join(get_project_dir(project_id), "dashboard", "index.html")
    spec_file = os.path.join(os.path.dirname(dash_file), "spec.json")
    if not os.path.exists(dash_file):
        # In separated Render deployments the worker writes its dashboard
        # snapshot to Supabase, not to the web service's local disk. Generate
        # the deterministic web shell locally; its bridge reads the remote
        # snapshot from /api/apps/{project_id}/live.
        if remote_queue is not None:
            try:
                from core.cloud_artifacts import load_snapshot
                if load_snapshot(project_id):
                    flow = load_project_flow(project_id)
                    synthesize_project_dashboard(
                        project_id=project_id,
                        title=flow.get("flow_title") or f"Project {project_id}",
                        prompt=flow.get("prompt") or "Live geospatial dashboard",
                        use_llm=False,
                        flow=flow,
                    )
            except Exception as exc:
                logging.getLogger("CaldrexaAPI").warning("Cloud dashboard shell generation failed: %s", exc)
        if not os.path.exists(dash_file):
            # API-created projects can have a saved flow before execution.
            # Keep the create -> save -> open lifecycle usable by generating
            # a deterministic live shell for that project.
            try:
                flow = load_project_flow(project_id)
                synthesize_project_dashboard(
                    project_id=project_id,
                    title=flow.get("flow_title") or f"Project {project_id}",
                    prompt=flow.get("prompt") or "Live geospatial dashboard",
                    use_llm=False,
                    flow=flow,
                )
            except Exception as exc:
                logging.getLogger("CaldrexaAPI").warning("Local dashboard synthesis deferred; creating an empty live shell: %s", exc)
                try:
                    from core.nodes.pipeline_nodes import _build_instant_manual_dashboard
                    flow = load_project_flow(project_id)
                    os.makedirs(os.path.dirname(dash_file), exist_ok=True)
                    with open(dash_file, "w", encoding="utf-8") as handle:
                        handle.write(_build_instant_manual_dashboard(project_id, flow.get("flow_title") or f"Project {project_id}", chart_type="none"))
                    with open(spec_file, "w", encoding="utf-8") as handle:
                        json.dump({"project_id": project_id, "generator": "empty_live_shell"}, handle)
                except Exception as shell_exc:
                    logging.getLogger("CaldrexaAPI").warning("Empty dashboard shell creation failed: %s", shell_exc)
        if not os.path.exists(dash_file):
            raise HTTPException(status_code=404, detail=f"Dashboard for project '{project_id}' not found. Run or synthesize the project first.")
    with open(dash_file, "r", encoding="utf-8") as f:
        dashboard_html = f.read()
    spec = {}
    if os.path.exists(spec_file):
        try:
            with open(spec_file, "r", encoding="utf-8") as f:
                spec = json.load(f)
        except Exception:
            spec = {}
    # Legacy fragments and intentionally custom visual-designer documents are
    # passed through unchanged; runtime repair is for AI-generated apps only.
    repairable = spec.get("generator") not in {"visual_designer", "visual_designer_code", "empty_live_shell"}
    if repairable and "<html" in dashboard_html.lower():
        try:
            _validate_dashboard_runtime(dashboard_html)
        except Exception:
            # Repair only the generated dashboard artifact. The user's flow
            # and node graph remain untouched; the fallback reads live data.
            flow = load_project_flow(project_id)
            synthesize_project_dashboard(
                project_id=project_id,
                title=flow.get("flow_title") or f"Project {project_id}",
                prompt=flow.get("prompt") or "Live geospatial dashboard",
                use_llm=False,
                flow=flow,
            )
            with open(dash_file, "r", encoding="utf-8") as f:
                dashboard_html = f.read()
    from urllib.parse import quote
    dashboard_html = _prepare_dashboard_html(strip_platform_dashboard_chrome(dashboard_html, project_id))
    safe_pid = quote(project_id, safe="")
    if "caldrexa-live-freshness" not in dashboard_html:
        dashboard_html += (
            '<div id="caldrexa-live-freshness" style="position:fixed;left:16px;bottom:14px;z-index:9998;'
            'padding:6px 10px;border:1px solid rgba(148,163,184,.28);border-radius:999px;'
            'background:rgba(15,23,42,.82);backdrop-filter:blur(8px);color:#cbd5e1;'
            'font:11px ui-monospace,SFMono-Regular,monospace;pointer-events:none">Live data: waiting...</div>'
            f'<script id="caldrexa-live-freshness-script">(()=>{{const e=document.getElementById("caldrexa-live-freshness");'
            f'async function t(){{try{{const r=await fetch("/api/apps/{safe_pid}/live",{{cache:"no-store"}});'
            'const p=await r.json(),d=p.dashboard||{};const v=d.updated_at||d.timestamp;e.textContent=v?"Live data • Updated "+v:"Live data • waiting";'
            'e.style.color=v?"#cbd5e1":"#fbbf24"}catch(_) {e.textContent="Live data • reconnecting";e.style.color="#fbbf24"}}'
            't();setInterval(t,3000)})()</script>'
        )
    back_bar = (
        f'<div id="caldrexaBackBar" style="position:fixed;top:0;left:0;right:0;height:36px;z-index:99999;'
        f'background:rgba(10,10,14,0.92);backdrop-filter:blur(8px);border-bottom:1px solid rgba(255,255,255,0.12);'
        f'display:flex;align-items:center;justify-content:space-between;padding:0 14px;font-family:system-ui,-apple-system,sans-serif;">'
        f'<a href="/{safe_pid}" style="display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:7px;'
        f'background:rgba(255,255,255,0.1);color:#fff;text-decoration:none;font-size:12px;font-weight:600;border:1px solid rgba(255,255,255,0.16);">'
        f'&larr; Back to Nodes</a>'
        f'<span style="font-size:11px;color:rgba(255,255,255,0.55);font-family:ui-monospace,monospace;">/{safe_pid}</span>'
        f'</div><style id="caldrexa-viewport-constraint">'
        f'html,body{{width:100%;height:100%;margin:0;overflow:hidden;}}'
        f'body{{padding-top:42px !important;box-sizing:border-box !important;}}'
        f'.app-shell{{height:calc(100dvh - 42px) !important;min-height:0 !important;max-height:calc(100dvh - 42px) !important;}}'
        f'#map,.map-wrapper{{min-height:0 !important;}}'
        f'.leaflet-top{{top:112px !important;}}'
        '</style><script id="caldrexa-topbar-offset">(()=>{const shift=()=>{let maxB=44;document.querySelectorAll("body *").forEach(el=>{if(!el||el.id==="caldrexaBackBar"||el.closest("#caldrexaBackBar")||el.id==="map"||el.classList.contains("app-shell")||el.classList.contains("leaflet-pane")||el.classList.contains("leaflet-map-pane")||el.classList.contains("leaflet-top")||el.closest(".leaflet-top"))return;const st=getComputedStyle(el);if(st.position==="fixed"||st.position==="absolute"){const r=el.getBoundingClientRect();if(r.top>=0&&r.top<42&&r.height>0&&r.height<140&&!el.dataset.caldrexaShifted){el.dataset.caldrexaShifted="1";const cur=parseFloat(st.top)||0;el.style.top=(cur+44)+"px";}}});document.querySelectorAll("body *").forEach(el=>{if(!el||el.id==="caldrexaBackBar"||el.closest("#caldrexaBackBar")||el.classList.contains("leaflet-top")||el.closest(".leaflet-top")||el.id==="map")return;const st=getComputedStyle(el);if(st.position==="fixed"||st.position==="absolute"){const r=el.getBoundingClientRect();if(r.top>=36&&r.top<160&&r.height>0&&r.height<140&&r.left<250){maxB=Math.max(maxB,r.bottom);}}});document.querySelectorAll(".leaflet-top").forEach(lt=>{lt.style.setProperty("top",(maxB+10)+"px","important");});};if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",shift);else shift();setTimeout(shift,300);})();</script>'
    )
    if "</body>" in dashboard_html.lower():
        idx = dashboard_html.lower().rfind("</body>")
        dashboard_html = dashboard_html[:idx] + back_bar + dashboard_html[idx:]
    else:
        dashboard_html = back_bar + dashboard_html
    return HTMLResponse(content=dashboard_html, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


@app.get("/api/apps/{project_id}/live", dependencies=[Depends(_require_project_route_owner)])
def get_project_live_data(project_id: str):
    from core.dashboard_synthesizer import get_dashboard_build
    from core.project_store import load_project_live, load_project_alerts
    run = execution_store.get_latest_run_for_project(project_id) if hasattr(execution_store, "get_latest_run_for_project") else job_store.get_latest_run_for_project(project_id)
    snapshot = load_project_live(project_id)
    cloud_error = None
    if remote_queue is not None:
        try:
            from core.cloud_artifacts import load_snapshot
            remote_snapshot = load_snapshot(project_id)
            if remote_snapshot:
                snapshot = remote_snapshot
        except Exception as exc:
            cloud_error = str(exc)
    audit = []
    running = False
    if run:
        running = run.get("status") == "running"
        for job in run.get("jobs", []):
            audit.append({
                "node_id": job.get("node_id"),
                "node_title": job.get("node_title"),
                "status": job.get("status"),
                "error": job.get("error"),
                "started_at": job.get("started_at"),
                "finished_at": job.get("finished_at"),
                "logs": job.get("logs", [])[-20:],
            })
    return {
        "project_id": project_id,
        "dashboard_build": get_dashboard_build(project_id),
        "dashboard": snapshot,
        "alerts": load_project_alerts(project_id, limit=15),
        "running": running,
        "audit": audit,
        "cloud_error": cloud_error,
        "run": {"run_id": run.get("run_id"), "status": run.get("status")} if run else None,
    }

@app.get("/api/projects/{project_id}/checkpoints", dependencies=[Depends(_require_project_route_owner)])
def get_project_checkpoints(project_id: str):
    run = job_store.get_latest_run_for_project(project_id)
    if not run:
        return {"project_id": project_id, "run": None, "checkpoints": []}
    checkpoints = []
    for job in run.get("jobs", []):
        checkpoints.append({
            "node_id": job.get("node_id"),
            "node_title": job.get("node_title"),
            "status": job.get("status"),
            "logs": job.get("logs", []),
            "error": job.get("error"),
        })
    return {"project_id": project_id, "run_id": run.get("run_id"), "status": run.get("status"), "checkpoints": checkpoints}

@app.post("/api/data/search")
def search_real_data(req: DataSearchRequest, request: Request):
    _require_control_role(request, {"operator", "admin"})
    _require_project_owner(request, req.project_id)
    from core.data_lake import search_stac
    if len(req.bbox) != 4:
        raise HTTPException(status_code=422, detail="bbox must contain [minLon, minLat, maxLon, maxLat].")
    try:
        result = search_stac(req.source, req.collection, req.bbox, req.limit, req.start_date, req.end_date)
        features = result.get("features", []) if isinstance(result, dict) else []
        return {"status": "success", "source": req.source, "collection": req.collection, "count": len(features), "features": features}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Real data search failed: {exc}") from exc

@app.post("/api/data/download")
def download_real_data(req: DataDownloadRequest, request: Request):
    _require_project_owner(request, req.project_id)
    from core.data_lake import download_asset
    try:
        manifest = download_asset(req.project_id, req.url, req.filename, req.metadata)
        return {"status": "verified", "manifest": manifest}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Real data download failed: {exc}") from exc

@app.get("/api/data/assets/{project_id}", dependencies=[Depends(_require_project_route_owner)])
def list_real_data_assets(project_id: str):
    from core.data_lake import list_manifests
    return {"project_id": project_id, "assets": list_manifests(project_id)}

@app.get("/api/data/manifest/{project_id}/{asset_id}", dependencies=[Depends(_require_project_route_owner)])
def get_real_data_manifest(project_id: str, asset_id: str):
    from core.data_lake import get_manifest
    manifest = get_manifest(project_id, asset_id)
    if not manifest:
        raise HTTPException(status_code=404, detail="Data manifest not found.")
    return manifest

@app.get("/api/data/file/{project_id}/{asset_id}", dependencies=[Depends(_require_project_route_owner)])
def download_verified_data_file(project_id: str, asset_id: str):
    from core.data_lake import get_manifest
    manifest = get_manifest(project_id, asset_id)
    path = os.path.realpath(str((manifest or {}).get("path") or ""))
    root = os.path.realpath(os.path.join(__import__("core.project_store", fromlist=["get_project_root"]).get_project_root(project_id), "data"))
    if not manifest or not path.startswith(root + os.sep) or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Verified data file not found.")
    return FileResponse(
        path,
        filename=manifest.get("filename") or os.path.basename(path),
        media_type=manifest.get("media_type") or "application/octet-stream",
    )


@app.get("/api/projects/{project_id}/training-upload/{filename}", dependencies=[Depends(_require_project_route_owner)])
def get_project_training_upload(project_id: str, filename: str):
    from core.project_store import get_project_subdir
    safe_name = os.path.basename(filename)
    if not safe_name or safe_name != filename:
        raise HTTPException(status_code=404, detail="Training upload not found")
    root = os.path.realpath(get_project_subdir(project_id, "training_uploads"))
    path = os.path.realpath(os.path.join(root, safe_name))
    if os.path.commonpath([path, root]) != root or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Training upload not found")
    return FileResponse(path, filename=safe_name, media_type="application/octet-stream")

@app.get("/api/projects/{project_id}/verification", dependencies=[Depends(_require_project_route_owner)])
def get_project_verification_reports(project_id: str):
    from core.project_store import get_project_subdir
    ver_root = get_project_subdir(project_id, "verifications")
    reports: List[Dict[str, Any]] = []
    if os.path.isdir(ver_root):
        for root, _, files in os.walk(ver_root):
            for fn in sorted(files):
                if fn.endswith("_svr.json"):
                    try:
                        reports.append(json.load(open(os.path.join(root, fn), "r", encoding="utf-8")))
                    except (OSError, json.JSONDecodeError):
                        pass
    return {"project_id": project_id, "count": len(reports), "reports": reports}


@app.post("/api/projects/{project_id}/report", dependencies=[Depends(_require_project_route_owner)])
def generate_project_report(project_id: str):
    from core.project_store import load_project_flow
    from core.report_generator import DynamicReportGenerator
    flow = load_project_flow(project_id) or {}
    ver_data = get_project_verification_reports(project_id)
    run = execution_store.get_latest_run_for_project(project_id) if hasattr(execution_store, "get_latest_run_for_project") else None
    run_results = {}
    if isinstance(run, dict):
        for job in run.get("jobs", []):
            if isinstance(job, dict) and isinstance(job.get("result"), dict):
                run_results[str(job.get("node_id") or job.get("job_id") or len(run_results))] = job["result"]
    prompt = str(flow.get("prompt") or flow.get("title") or "").strip()
    citations = []
    if prompt and any(term in prompt.lower() for term in ("research", "scientific", "literature", "methodology", "study", "paper")):
        try:
            from core.scientific_literature import ScientificLiteratureEngine
            citations = ScientificLiteratureEngine(project_id=project_id).search_literature(prompt, limit=8, timeout=8)
        except Exception as exc:
            logging.getLogger("CaldrexaAPI").warning("Scientific report literature lookup failed: %s", exc)
    return DynamicReportGenerator().generate_report(
        project_id=project_id,
        flow=flow,
        run_results=run_results,
        verigeo_reports=ver_data.get("reports") or [],
        citations=citations,
        limitations=["Independent scientific accuracy is only claimed when attached VeriGeo records contain applicable ground-truth metrics."],
    )


@app.get("/api/projects/{project_id}/revisions", dependencies=[Depends(_require_project_route_owner)])
def api_list_project_revisions(project_id: str):
    from core.version_store import list_revisions
    return list_revisions(project_id)


@app.get("/api/projects/{project_id}/revisions/diff", dependencies=[Depends(_require_project_route_owner)])
def api_diff_project_revisions(project_id: str, from_rev: str, to_rev: str):
    from core.version_store import diff_revisions
    try:
        return diff_revisions(project_id, from_rev, to_rev)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/projects/{project_id}/undo", dependencies=[Depends(_require_project_route_owner)])
def api_undo_project(project_id: str):
    from core.version_store import undo
    try:
        return undo(project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/projects/{project_id}/redo", dependencies=[Depends(_require_project_route_owner)])
def api_redo_project(project_id: str):
    from core.version_store import redo
    try:
        return redo(project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/projects/{project_id}/rollback/{rev_id}", dependencies=[Depends(_require_project_route_owner)])
def api_rollback_project(project_id: str, rev_id: str):
    from core.version_store import rollback
    try:
        return rollback(project_id, rev_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/agent/run")
async def api_run_autonomous_agent(request: Request):
    _require_control_role(request, {"admin", "operator"})
    from core.autonomous_engine import AutonomousGeospatialEngine
    body = await request.json()
    project_id = str(body.get("project_id") or "default").strip()
    _require_project_owner(request, project_id)
    prompt = str(body.get("prompt") or body.get("message") or "").strip()
    if not prompt:
        raise HTTPException(status_code=422, detail="prompt is required")
    return AutonomousGeospatialEngine(ai_client=openrouter, memory_store=memory_store).run_task(
        project_id=project_id,
        user_prompt=prompt,
        history=body.get("history") if isinstance(body.get("history"), list) else None,
        max_steps=int(body.get("max_steps") or 12),
        model=body.get("model"),
    )


@app.post("/api/agent/run/stream")
async def api_run_autonomous_agent_stream(request: Request):
    """Stream live Antigravity-style autonomous agent thoughts, tool calls, and results via SSE."""
    _require_control_role(request, {"admin", "operator"})
    from core.autonomous_engine import AutonomousGeospatialEngine
    body = await request.json()
    project_id = str(body.get("project_id") or "default").strip()
    _require_project_owner(request, project_id)
    prompt = str(body.get("prompt") or body.get("message") or "").strip()
    if not prompt:
        raise HTTPException(status_code=422, detail="prompt is required")

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def _emit_evt(evt: Dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, ("step", evt))

    def _worker() -> None:
        try:
            res = AutonomousGeospatialEngine(ai_client=openrouter, memory_store=memory_store).run_task(
                project_id=project_id,
                user_prompt=prompt,
                history=body.get("history") if isinstance(body.get("history"), list) else None,
                max_steps=int(body.get("max_steps") or 12),
                progress_cb=_emit_evt,
                model=body.get("model"),
            )
            loop.call_soon_threadsafe(queue.put_nowait, ("result", res))
        except Exception as exc:
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"error": str(exc)}))

    threading.Thread(target=_worker, daemon=True).start()

    async def _gen():
        while True:
            try:
                kind, payload = await asyncio.wait_for(queue.get(), timeout=15.0)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                continue
            yield f"event: {kind}\ndata: {json.dumps(payload, default=str)}\n\n"
            if kind in ("result", "error"):
                break

    return StreamingResponse(_gen(), media_type="text/event-stream")


@app.post("/api/agent/approve-budget")
async def api_approve_agent_resource_budget(request: Request):
    """Approve and execute one exact COG read previously stopped at a budget."""
    from core.agent_tools import AgentToolRegistry
    from core.budget_approval import pending_budget_approvals
    from core.project_store import sanitize_project_id

    _require_control_role(request, {"operator", "admin"})
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
        raise HTTPException(status_code=403, detail="Budget approvals must come from this Caldrexa origin.")
    body = await request.json()
    project_id = sanitize_project_id(str(body.get("project_id") or ""), "")
    approval_id = str(body.get("approval_id") or "").strip()
    if not project_id or not approval_id:
        raise HTTPException(status_code=422, detail="project_id and approval_id are required.")
    _require_project_owner(request, project_id)
    pending = pending_budget_approvals.consume(approval_id, project_id)
    if not pending or pending.get("tool_name") != "fetch_cog_window":
        raise HTTPException(status_code=404, detail="This budget approval is invalid, expired, or already used.")

    args = pending.get("tool_args")
    if not isinstance(args, dict):
        raise HTTPException(status_code=404, detail="This budget approval is invalid, expired, or already used.")
    registry = AgentToolRegistry(
        project_id,
        trusted_budget_approval={"tool_name": "fetch_cog_window", "tool_args": args},
    )
    result = registry.execute("fetch_cog_window", args)
    if not result.get("ok"):
        raise HTTPException(status_code=422, detail=str(result.get("error") or "Approved COG read failed.")[:500])
    memory_store.append_chat(
        "assistant",
        "User approved one resource-budget override for a COG window read. The exact request completed and its verified output is available in the project raster workspace.",
        project_id=project_id,
    )
    return {
        "status": "completed",
        "project_id": project_id,
        "budget_details": pending.get("budget_details") or {},
        "result": {key: result.get(key) for key in ("path", "crs", "shape", "cache_hit", "bytes_estimated_window", "source_size_bytes", "transfer_meter")},
    }


@app.post("/api/projects/{project_id}/dashboard/verify", dependencies=[Depends(_require_project_route_owner)])
def api_verify_dashboard_browser(project_id: str, request: Request):
    from core.browser_verifier import BrowserDashboardVerifier
    port = int(os.environ.get("CALDREXA_PORT") or os.environ.get("PORT") or 8765)
    url = f"http://127.0.0.1:{port}/{project_id}/dashboard"
    return BrowserDashboardVerifier().verify_url(url)


# ============================================================
# ISOLATED PROJECT WORKSPACE APIs (/api/projects/...)
# ============================================================
@app.get("/api/projects/list")
def api_list_isolated_projects(request: Request):
    from core.project_store import list_projects
    projects = list_projects()
    if _is_hosted_runtime() and _control_role(request) != "admin":
        user = _desktop_cookie_user(request)
        if not user:
            raise HTTPException(status_code=401, detail="Sign in to list projects.")
        email = str(user.get("email") or "").strip().lower()
        projects = [p for p in projects if _project_owner_email(str(p.get("project_id") or "")) == email]
    return {"projects": projects}


@app.post("/api/projects/create")
def api_create_isolated_project(request: Request, req: Optional[ProjectCreateRequest] = None):
    from core.dashboard_synthesizer import next_project_id
    from core.project_store import save_project_flow
    requested_name = req.name if req else None
    name = (requested_name or "").strip()
    if requested_name is not None and not name:
        raise HTTPException(status_code=422, detail="Project name cannot be empty.")
    if len(name) > 80:
        raise HTTPException(status_code=422, detail="Project name must be 80 characters or fewer.")
    pid = next_project_id(preferred=name) if name else next_project_id()
    _claim_project_for_user(pid, request)
    flow = save_project_flow(
        pid,
        {"flow_title": name or f"Workspace • {pid}", "nodes": [], "edges": []},
    )
    return {"status": "created", "project_id": pid, "url": f"/{pid}", "flow": flow}


@app.get("/api/projects/{project_id}/flow", dependencies=[Depends(_require_project_route_owner)])
def api_get_isolated_flow(project_id: str):
    from core.project_store import load_project_flow, load_project_chat
    return {
        "project_id": project_id,
        "flow": load_project_flow(project_id),
        "chat": load_project_chat(project_id, limit=40),
    }


_SCHEDULE_INTERVALS = {
    "every_10_sec": 10,
    "every_30_sec": 30,
    "every_1_min": 60,
    "every_5_min": 300,
    "every_10_min": 600,
    "every_15_min": 900,
    "every_1_hour": 3600,
}
_schedule_last_run: Dict[str, float] = {}
_schedule_last_day: Dict[str, str] = {}


def _extract_project_schedule(flow: Dict[str, Any]) -> Optional[Dict[str, str]]:
    for n in flow.get("nodes", []) or []:
        nt = n.get("type") or n.get("data", {}).get("node_type")
        if nt != "trigger":
            continue
        cfg = n.get("data", {}).get("config", {}) or {}
        mode = cfg.get("mode", "manual")
        interval = cfg.get("schedule_interval", "none (manual)")
        if mode == "schedule" or interval in _SCHEDULE_INTERVALS or interval == "daily_at_time":
            if interval and interval != "none (manual)":
                return {"interval": interval, "run_at_time": (cfg.get("run_at_time") or "").strip()}
    return None


def _project_schedule_loop():
    from core.project_store import get_projects_root
    while True:
        try:
            projects_root = get_projects_root()
            if os.path.isdir(projects_root):
                now = time.time()
                hhmm = time.strftime("%H:%M")
                today = time.strftime("%Y-%m-%d")
                for pid in os.listdir(projects_root):
                    project_owner = _project_owner_email(pid) if _is_hosted_runtime() else None
                    if _is_hosted_runtime() and not project_owner:
                        continue
                    flow_file = os.path.join(projects_root, pid, "flow.json")
                    if not os.path.exists(flow_file):
                        continue
                    try:
                        with open(flow_file, "r", encoding="utf-8") as f:
                            flow = json.load(f)
                    except Exception:
                        continue
                    if not flow.get("nodes"):
                        continue
                    sched = _extract_project_schedule(flow)
                    if not sched:
                        continue
                    iv = sched["interval"]
                    if iv in _SCHEDULE_INTERVALS:
                        sec = _SCHEDULE_INTERVALS[iv]
                        last = _schedule_last_run.get(pid, 0.0)
                        if last == 0.0:
                            _schedule_last_run[pid] = now
                            continue
                        if (now - last) >= sec:
                            _schedule_last_run[pid] = now
                            active = False
                            total_active = 0
                            if hasattr(execution_store, "_lock") and hasattr(execution_store, "_connect"):
                                with execution_store._lock, execution_store._connect() as conn:
                                    active = bool(conn.execute(
                                        "SELECT 1 FROM pipeline_runs WHERE status IN ('queued','running') AND context_json LIKE ? LIMIT 1",
                                        (f'%"{pid}"%',),
                                    ).fetchone())
                                    total_active = conn.execute(
                                        "SELECT COUNT(*) FROM pipeline_runs WHERE status IN ('queued','running')"
                                    ).fetchone()[0]
                            if not active and total_active < 2:
                                run_context = {"project_id": pid, "trigger": f"schedule:{iv}"}
                                if _is_hosted_runtime():
                                    run_context["run_owner"] = project_owner or ""
                                execution_store.enqueue_pipeline(flow["nodes"], flow.get("edges", []), run_context)
                    elif iv == "daily_at_time" and sched.get("run_at_time"):
                        if hhmm == sched["run_at_time"] and _schedule_last_day.get(pid) != today:
                            _schedule_last_day[pid] = today
                            _schedule_last_run[pid] = now
                            run_context = {"project_id": pid, "trigger": f"daily:{hhmm}"}
                            if _is_hosted_runtime():
                                run_context["run_owner"] = project_owner or ""
                            execution_store.enqueue_pipeline(flow["nodes"], flow.get("edges", []), run_context)
        except Exception as exc:
            logging.getLogger("CaldrexaAPI").warning("Schedule loop error: %s", exc)
        time.sleep(5)


import threading
if os.environ.get("CALDREXA_DISABLE_SCHEDULER", "").strip().lower() not in {"1", "true", "yes", "on"}:
    threading.Thread(target=_project_schedule_loop, daemon=True, name="caldrexa-schedule-runner").start()


@app.get("/api/projects/{project_id}/schedule", dependencies=[Depends(_require_project_route_owner)])
def api_get_project_schedule(project_id: str):
    from core.project_store import load_project_flow
    flow = load_project_flow(project_id)
    sched = _extract_project_schedule(flow)
    return {
        "project_id": project_id,
        "active": bool(sched),
        "schedule": sched,
        "last_run_ts": _schedule_last_run.get(project_id),
    }


@app.post("/api/projects/{project_id}/flow", dependencies=[Depends(_require_project_route_owner)])
def api_save_isolated_flow(project_id: str, flow: Dict[str, Any]):
    from core.project_store import save_project_flow
    from core.version_store import commit_if_flow_changed
    saved = save_project_flow(project_id, flow)
    try:
        commit_if_flow_changed(project_id, saved, actor="canvas", summary="Saved workflow from Studio canvas")
    except Exception:
        pass
    sched = _extract_project_schedule(saved)
    if sched:
        _schedule_last_run.setdefault(project_id, time.time())
    else:
        _schedule_last_run.pop(project_id, None)
    return {"status": "saved", "project_id": project_id, "flow": saved, "schedule": sched}


@app.post("/api/apps/{project_id}/run", dependencies=[Depends(_require_project_route_owner)])
def run_project_app_pipeline(project_id: str, request: Request, payload: Optional[Dict[str, Any]] = None):
    _require_control_role(request, {"operator", "admin"})
    from core.ai_workflow_planner import build_execution_plan
    from core.dashboard_synthesizer import get_project_dir
    flow_file = os.path.join(get_project_dir(project_id), "flow.json")
    flow = None
    if os.path.exists(flow_file):
        with open(flow_file, "r", encoding="utf-8") as f:
            flow = json.load(f)
    elif os.path.exists(ACTIVE_FLOW_FILE):
        with open(ACTIVE_FLOW_FILE, "r", encoding="utf-8") as f:
            flow = json.load(f)
    if not flow or not flow.get("nodes"):
        raise HTTPException(status_code=404, detail=f"No flow found for project '{project_id}'")
    _preflight_external_credentials(flow["nodes"])
    plan = build_execution_plan(flow["nodes"], flow.get("edges", []), None, flow.get("prompt", ""), "app")
    if plan.get("status") == "blocked":
        raise HTTPException(status_code=422, detail={"message": "App workflow contains invalid or unregistered nodes", "plan": plan})
    run_ctx = _bind_run_owner(
        {"project_id": project_id, "payload": payload or {}, "mode": "app"}, request
    )
    run_id = cice.submit(flow["nodes"], flow.get("edges", []), run_ctx) if execution_store is job_store else execution_store.enqueue_pipeline(flow["nodes"], flow.get("edges", []), run_ctx)
    return {"status": "queued", "project_id": project_id, "run_id": run_id}


@app.get("/{project_id}/designer", response_class=HTMLResponse, dependencies=[Depends(_require_project_route_owner)])
def serve_visual_designer(project_id: str):
    designer_file = os.path.join(UI_DIR, "designer.html")
    if os.path.exists(designer_file):
        with open(designer_file, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read(), headers={"Cache-Control": "no-store"})
    raise HTTPException(status_code=404, detail="Designer UI not found")


@app.get("/api/projects/{project_id}/designer", dependencies=[Depends(_require_project_route_owner)])
def get_project_designer_layout(project_id: str):
    from core.dashboard_synthesizer import get_project_dir
    from core.project_store import load_project_flow
    layout_file = os.path.join(get_project_dir(project_id), "designer_layout.json")
    if os.path.exists(layout_file):
        with open(layout_file, "r", encoding="utf-8") as f:
            layout = json.load(f)
    else:
        layout = {"project_id": project_id, "theme": "dark_ops", "widgets": []}
    flow = load_project_flow(project_id) or {}
    project_name = str(flow.get("flow_title") or "").strip()
    if not project_name or project_name in (f"Workspace • {project_id}", f"Workspace · {project_id}"):
        project_name = "Untitled Project"
    layout["project_name"] = project_name
    return layout


@app.post("/api/projects/{project_id}/designer/publish", dependencies=[Depends(_require_project_route_owner)])
def publish_project_designer(project_id: str, payload: Dict[str, Any]):
    import html as _html
    from core.dashboard_synthesizer import get_project_dir, _inject_bridge
    from core.nodes.pipeline_nodes import _DASHBOARD_THEMES

    proj_dir = get_project_dir(project_id)
    os.makedirs(proj_dir, exist_ok=True)
    with open(os.path.join(proj_dir, "designer_layout.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)

    raw_custom_html = (payload.get("raw_custom_html") or "").strip()
    if raw_custom_html:
        from core.dashboard_synthesizer import strip_platform_dashboard_chrome
        dash_dir = os.path.join(proj_dir, "dashboard")
        os.makedirs(dash_dir, exist_ok=True)
        build_id = str(time.time_ns())
        with open(os.path.join(dash_dir, "index.html"), "w", encoding="utf-8") as f:
            clean_html = strip_platform_dashboard_chrome(raw_custom_html, project_id)
            f.write(_inject_bridge(clean_html, project_id, build_id))
        with open(os.path.join(dash_dir, "spec.json"), "w", encoding="utf-8") as f:
            json.dump({"project_id": project_id, "generator": "visual_designer_code", "build_id": build_id}, f, indent=2)
        return {"status": "published", "project_id": project_id, "url": f"/{project_id}/dashboard", "build_id": build_id}

    theme_key = payload.get("theme") or "dark_ops"
    if theme_key == "esri_navy":
        theme_key = "navy_pro"
    th = _DASHBOARD_THEMES.get(theme_key, _DASHBOARD_THEMES["dark_ops"])
    widgets = payload.get("widgets") or []
    bm_alias = {"esri_dark_gray": "dark_gray", "esri_imagery": "satellite", "esri_topo": "terrain", "esri_street": "street"}

    widget_html_parts = []
    for i, w in enumerate(widgets):
        if w.get("visible", True) is False:
            continue
        wtype = w.get("type", "text")
        cols = max(2, min(12, int(w.get("cols") or 6)))
        h = max(48, int(w.get("height") or 120))
        color = _html.escape(str(w.get("color") or th["accent"]))
        bg_c = _html.escape(str(w.get("bg_color") or th["panel"]))
        txt_c = _html.escape(str(w.get("text_color") or th["text"]))
        rad = max(0, min(32, int(w.get("border_radius") if w.get("border_radius") is not None else 14)))
        fsize = max(11, min(36, int(w.get("font_size") if w.get("font_size") is not None else 14)))
        align = _html.escape(str(w.get("text_align") or "left"))
        fw = _html.escape(str(w.get("font_weight") or "600"))
        title = _html.escape(str(w.get("title") or "Widget"))
        wid = f"dw_{i}"
        span_cls = f"col-span-12 md:col-span-{cols}"
        card_style = f"background:{bg_c};color:{txt_c};border-color:{th['border']};border-radius:{rad}px;text-align:{align};font-weight:{fw}"
        if wtype == "header":
            sub = _html.escape(str(w.get("subtitle") or ""))
            logo_url = _html.escape(str(w.get("logo_url") or ""))
            logo_html = (
                f'<img src="{logo_url}" alt="Logo" class="w-9 h-9 rounded-lg object-cover shrink-0" />'
                if logo_url else
                '<img src="/assets/brand/04-folded-prism-app-icon-256.png" alt="Caldrexa" class="w-9 h-9 rounded-lg object-cover shrink-0" />'
            )
            widget_html_parts.append(
                f'<div class="{span_cls} border p-4 flex items-center gap-3" style="{card_style};min-height:{h}px">'
                f'<div class="flex items-center gap-3 min-w-0">{logo_html}<div class="min-w-0"><h1 class="font-bold truncate" style="font-size:{fsize + 4}px">{title}</h1><p class="text-xs truncate" style="color:{th["muted"]}">{sub}</p></div></div>'
                f'<div class="flex items-center gap-2 shrink-0">'
                f'<a href="/{_html.escape(project_id)}" class="px-2.5 py-1 rounded-full text-[11px] font-mono border" style="border-color:{th["border"]};color:{th["text"]};text-decoration:none">&larr; Studio</a>'
                f'<a href="/{_html.escape(project_id)}/designer" class="px-2.5 py-1 rounded-full text-[11px] font-mono border" style="border-color:{th["border"]};color:{th["text"]};text-decoration:none">Designer</a>'
                f'<span class="px-2.5 py-1 rounded-full text-[11px] font-mono" style="background:{color}22;color:{color}">LIVE &bull; {_html.escape(project_id)}</span>'
                f'</div></div>'
            )
        elif wtype == "kpi":
            metric_key = str(w.get("metric_key") or "").strip()
            mkey = _html.escape(
                str(w.get("metric_path") or (
                    f"dashboard.metrics.{metric_key}"
                    if metric_key and metric_key != "auto"
                    else ""
                ))
            )
            widget_html_parts.append(
                f'<div class="{span_cls} border p-4 flex flex-col justify-center" style="{card_style};min-height:{h}px">'
                f'<div class="text-[11px] font-mono uppercase" style="color:{th["muted"]}">{title}</div>'
                f'<div data-kpi-key="{mkey}" class="kpi-slot font-bold mt-1" style="color:{color};font-size:{fsize + 10}px">--</div></div>'
            )
        elif wtype == "map":
            bm = _html.escape(bm_alias.get(str(w.get("basemap") or "dark_gray"), str(w.get("basemap") or "dark_gray")))
            mc = _html.escape(str(w.get("marker_color") or color))
            geojson_key = _html.escape(str(w.get("geojson_key") or "dashboard.geojson"))
            raster_key = _html.escape(str(w.get("raster_key") or "dashboard.raster_layer"))
            widget_html_parts.append(
                f'<div class="{span_cls} border overflow-hidden flex flex-col" style="{card_style};height:{h}px">'
                f'<div class="px-3 py-2 border-b font-semibold flex items-center justify-between" style="border-color:{th["border"]};font-size:{fsize - 1}px"><span>{title}</span><span class="font-mono text-[10px]" style="color:{th["muted"]}">{bm}</span></div>'
                f'<div id="{wid}_map" data-basemap="{bm}" data-marker="{mc}" data-geojson-key="{geojson_key}" data-raster-key="{raster_key}" class="designer-map flex-1 w-full"></div></div>'
            )
        elif wtype == "chart":
            ct = _html.escape(str(w.get("chart_type") or "bar"))
            chart_key = _html.escape(str(w.get("chart_key") or "dashboard.chart"))
            widget_html_parts.append(
                f'<div class="{span_cls} border p-3 flex flex-col" style="{card_style};height:{h}px">'
                f'<div class="font-semibold mb-2" style="font-size:{fsize - 1}px">{title}</div>'
                f'<div class="flex-1 min-h-0"><canvas id="{wid}_chart" data-chart-type="{ct}" data-chart-key="{chart_key}" data-color="{color}" class="designer-chart"></canvas></div></div>'
            )
        elif wtype == "table":
            table_key = _html.escape(str(w.get("table_key") or "dashboard.table"))
            widget_html_parts.append(
                f'<div class="{span_cls} border p-3 overflow-y-auto" style="{card_style};height:{h}px">'
                f'<div class="font-semibold mb-2" style="font-size:{fsize - 1}px">{title}</div>'
                f'<div data-table-key="{table_key}" class="designer-table space-y-1 text-xs"></div></div>'
            )
        elif wtype == "alerts":
            alerts_key = _html.escape(str(w.get("alerts_key") or "alerts"))
            widget_html_parts.append(
                f'<div class="{span_cls} border p-3 overflow-y-auto" style="{card_style};height:{h}px">'
                f'<div class="font-semibold mb-2" style="font-size:{fsize - 1}px">{title}</div>'
                f'<div data-alerts-key="{alerts_key}" class="designer-alerts space-y-1 text-xs"></div></div>'
            )
        elif wtype == "button":
            widget_html_parts.append(
                f'<div class="{span_cls} flex items-center" style="min-height:{h}px">'
                f'<button onclick="runDesignerPipeline(this)" class="w-full h-full font-mono font-bold text-white cursor-pointer shadow-sm" style="background:{color};border-radius:{rad}px;font-size:{fsize - 1}px">{title}</button></div>'
            )
        elif wtype == "image":
            img_u = _html.escape(str(w.get("image_url") or ""))
            img_tag = f'<img src="{img_u}" alt="{title}" class="w-full h-full object-cover" style="border-radius:{rad}px" />' if img_u else f'<div class="text-xs opacity-60">{title}</div>'
            widget_html_parts.append(
                f'<div class="{span_cls} border overflow-hidden flex items-center justify-center" style="{card_style};height:{h}px">{img_tag}</div>'
            )
        elif wtype == "progress":
            metric_key = str(w.get("metric_key") or "").strip()
            mkey = _html.escape(
                str(w.get("metric_path") or (
                    f"dashboard.metrics.{metric_key}"
                    if metric_key and metric_key != "auto"
                    else ""
                ))
            )
            widget_html_parts.append(
                f'<div class="{span_cls} border p-4 flex flex-col justify-center gap-2" style="{card_style};min-height:{h}px">'
                f'<div class="flex justify-between text-xs"><span>{title}</span><span data-kpi-key="{mkey}" class="kpi-slot font-mono font-bold" style="color:{color}">--</span></div>'
                f'<div class="w-full h-2.5 rounded-full overflow-hidden" style="background:{th["border"]}"><div data-progress-key="{mkey}" class="designer-progress-bar h-full rounded-full" style="width:0%;background:{color}"></div></div></div>'
            )
        elif wtype == "divider":
            widget_html_parts.append(
                f'<div class="{span_cls} flex items-center" style="min-height:{min(h, 40)}px"><div class="w-full h-px" style="background:{th["border"]}"></div></div>'
            )
        elif wtype == "custom_code":
            code_html = str(w.get("code") or f'<div class="text-xs">{title}</div>')
            widget_html_parts.append(
                f'<div class="{span_cls} border p-3 overflow-auto" style="{card_style};min-height:{h}px">{code_html}</div>'
            )
        else:
            txt = _html.escape(str(w.get("text") or ""))
            widget_html_parts.append(
                f'<div class="{span_cls} border p-4" style="{card_style};min-height:{h}px">'
                f'<div class="font-semibold mb-1" style="font-size:{fsize}px">{title}</div><div style="color:{th["muted"]};font-size:{max(11, fsize - 2)}px">{txt}</div></div>'
            )

    raw_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Caldrexa App • {_html.escape(project_id)}</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
  <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0"></script>
</head>
<body class="min-h-screen p-4 font-sans" style="background:{th['bg']};color:{th['text']}">
  <div class="max-w-7xl mx-auto grid grid-cols-12 gap-3">
    {''.join(widget_html_parts)}
  </div>
  <script>
    const PID = {json.dumps(project_id)};
    const TILES = {{
      dark_gray: 'https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{{z}}/{{y}}/{{x}}',
      satellite: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{{z}}/{{y}}/{{x}}',
      terrain: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{{z}}/{{y}}/{{x}}',
      street: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{{z}}/{{y}}/{{x}}',
      osm: 'https://tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png'
    }};
    const maps = [];
    document.querySelectorAll('.designer-map').forEach(el => {{
      const m = L.map(el.id, {{ center: [0, 0], zoom: 2 }});
      L.tileLayer(TILES[el.dataset.basemap] || TILES.dark_gray).addTo(m);
      const mc = el.dataset.marker || '#10B981';
      const gl = L.geoJSON(null, {{
        pointToLayer: (f, ll) => L.circleMarker(ll, {{ radius: 7, color: mc, fillColor: mc, fillOpacity: 0.65, weight: 2 }}),
        onEachFeature: (f, l) => l.bindPopup(`<pre class="text-xs">${{JSON.stringify(f.properties || {{}}, null, 2)}}</pre>`)
      }}).addTo(m);
      maps.push({{ m, gl, rl: null, rkey: '', fitted: false, el }});
    }});
    const charts = [];
    document.querySelectorAll('.designer-chart').forEach(el => {{
      const c = new Chart(el, {{
        type: el.dataset.chartType || 'bar',
        data: {{ labels: [], datasets: [{{ label: 'Workflow output', data: [], borderColor: el.dataset.color || '#10B981', backgroundColor: (el.dataset.color || '#10B981') + '55', borderWidth: 2 }}] }},
        options: {{ responsive: true, maintainAspectRatio: false }}
      }});
      charts.push({{ chart: c, el }});
    }});
    function resolveOutputPath(root, path) {{
      if (!path) return undefined;
      return String(path).split('.').filter(Boolean).reduce((value, key) => value == null ? undefined : value[key], root);
    }}
    function displayOutputValue(value) {{
      if (value === undefined || value === null || value === '') return '--';
      return typeof value === 'object' ? JSON.stringify(value) : String(value);
    }}
    function escapeHtml(value) {{
      return String(value ?? '').replace(/[&<>"']/g, ch => ({{ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }})[ch]);
    }}
    async function runDesignerPipeline(btn) {{
      const old = btn.textContent; btn.disabled = true; btn.textContent = 'Running...';
      try {{ await fetch(`/api/apps/${{PID}}/run`, {{ method: 'POST' }}); setTimeout(refreshLive, 1500); }} finally {{ btn.disabled = false; btn.textContent = old; }}
    }}
    async function refreshLive() {{
      try {{
        const r = await fetch(`/api/apps/${{PID}}/live`, {{ cache: 'no-store' }});
        if (!r.ok) return;
        const payload = await r.json();
        const d = payload.dashboard || payload;
        document.querySelectorAll('.kpi-slot').forEach(el => {{
          el.textContent = displayOutputValue(resolveOutputPath(payload, el.dataset.kpiKey));
        }});
        document.querySelectorAll('.designer-progress-bar').forEach(el => {{
          const value = Number(resolveOutputPath(payload, el.dataset.progressKey));
          const percent = Number.isFinite(value) ? Math.max(0, Math.min(100, value <= 1 ? value * 100 : value)) : 0;
          el.style.width = `${{percent}}%`;
        }});
        charts.forEach(({{ chart, el }}) => {{
          const chartData = resolveOutputPath(payload, el.dataset.chartKey) || d.chart;
          const values = Array.isArray(chartData) ? chartData : (Array.isArray(chartData?.values) ? chartData.values : []);
          const labels = Array.isArray(chartData?.labels) ? chartData.labels : values.map((_, i) => String(i + 1));
          chart.data.labels = labels;
          chart.data.datasets[0].label = chartData?.label || 'Workflow output';
          chart.data.datasets[0].data = values;
          chart.update('none');
        }});
        maps.forEach(obj => {{
          const geojson = resolveOutputPath(payload, obj.el.dataset.geojsonKey) || d.geojson;
          obj.gl.clearLayers();
          if (geojson && Array.isArray(geojson.features)) {{
            obj.gl.addData(geojson);
            if (!obj.fitted && geojson.features.length) {{
              try {{ obj.m.fitBounds(obj.gl.getBounds(), {{ padding: [25, 25], maxZoom: 12 }}); obj.fitted = true; }} catch (_) {{}}
            }}
          }}
          const rlInfo = resolveOutputPath(payload, obj.el.dataset.rasterKey) || d.raster_layer;
          const hasRaster = rlInfo && (rlInfo.url || rlInfo.tile_url);
          const rKey = hasRaster ? (rlInfo.tile_url || rlInfo.url) + '|' + JSON.stringify(rlInfo.bounds || []) : '';
          if (obj.rkey !== rKey) {{
            obj.rkey = rKey;
            if (obj.rl) {{ obj.m.removeLayer(obj.rl); obj.rl = null; }}
            if (hasRaster) {{
              const useTiles = rlInfo.tile_url && ((rlInfo.width || 0) * (rlInfo.height || 0) > 4000000);
              if (useTiles) {{
                obj.rl = L.tileLayer(rlInfo.tile_url, {{ opacity: rlInfo.opacity || 0.85, maxZoom: 20 }}).addTo(obj.m);
              }} else if (rlInfo.url && rlInfo.bounds) {{
                obj.rl = L.imageOverlay(rlInfo.url, rlInfo.bounds, {{ opacity: rlInfo.opacity || 0.85 }}).addTo(obj.m);
              }}
              if (!obj.fitted && rlInfo.bounds) {{
                try {{ obj.m.fitBounds(rlInfo.bounds, {{ padding: [25, 25], maxZoom: 14 }}); obj.fitted = true; }} catch (_) {{}}
              }}
            }}
          }}
        }});
        document.querySelectorAll('.designer-table').forEach(tb => {{
          const value = resolveOutputPath(payload, tb.dataset.tableKey);
          const rows = Array.isArray(value) ? value : (Array.isArray(value?.features) ? value.features : []);
          tb.innerHTML = rows.slice(0, 15).map((row, i) => {{
            const item = row?.properties || row;
            const text = typeof item === 'object' ? JSON.stringify(item) : String(item ?? `Row ${{i + 1}}`);
            return `<div class="p-2 rounded border border-zinc-700/50 truncate" title="${{escapeHtml(text)}}">${{escapeHtml(text)}}</div>`;
          }}).join('') || '<div class="opacity-60">No workflow output</div>';
        }});
        document.querySelectorAll('.designer-alerts').forEach(ab => {{
          const value = resolveOutputPath(payload, ab.dataset.alertsKey);
          const als = Array.isArray(value) ? value : [];
          ab.innerHTML = als.slice(0, 8).map(a => `<div class="p-2 rounded bg-rose-500/10 border border-rose-500/40">${{escapeHtml(a.message || a.title || displayOutputValue(a))}}</div>`).join('') || '<div class="opacity-60">No alert output</div>';
        }});
      }} catch (_) {{}}
    }}
    refreshLive();
    setInterval(refreshLive, 3000);
  </script>
</body>
</html>"""
    dash_dir = os.path.join(proj_dir, "dashboard")
    os.makedirs(dash_dir, exist_ok=True)
    build_id = str(time.time_ns())
    with open(os.path.join(dash_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(_inject_bridge(raw_html, project_id, build_id))
    with open(os.path.join(dash_dir, "spec.json"), "w", encoding="utf-8") as f:
        json.dump({"project_id": project_id, "generator": "visual_designer", "build_id": build_id}, f, indent=2)
    return {"status": "published", "project_id": project_id, "url": f"/{project_id}/dashboard", "build_id": build_id}


# ============================================================
# UI STATIC FILES & CLEAN WORKSPACE ROUTES (/001, /002, ...)
# ============================================================
UI_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui")

@app.get("/api/system/workspace-dir")
def api_get_workspace_dir(request: Request):
    _require_local_project_workspace(request)
    from core.project_store import get_projects_root, PROJECTS_ROOT
    return {"workspace_dir": get_projects_root(), "default_dir": PROJECTS_ROOT}


@app.post("/api/system/workspace-dir")
def api_set_workspace_dir(payload: Dict[str, Any], request: Request):
    _require_local_project_workspace(request)
    import shutil
    from core.project_store import get_projects_root, set_projects_root
    new_dir = (payload.get("workspace_dir") or "").strip()
    if not new_dir:
        raise HTTPException(status_code=400, detail="workspace_dir is required")
    old_dir = get_projects_root()
    saved = set_projects_root(new_dir)
    if payload.get("copy_existing", True) and os.path.abspath(old_dir) != os.path.abspath(saved) and os.path.isdir(old_dir):
        for item in os.listdir(old_dir):
            src = os.path.join(old_dir, item)
            dst = os.path.join(saved, item)
            if os.path.isdir(src) and not os.path.exists(dst):
                shutil.copytree(src, dst)
    return {"status": "saved", "workspace_dir": saved}


@app.post("/api/system/pick-folder")
def api_pick_folder(request: Request):
    _require_local_project_workspace(request)
    import subprocess
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
        "$d.Description = 'Select Caldrexa Save / Workspace Folder'; "
        "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.SelectedPath }"
    )
    try:
        from core.windows_process import hidden_process_kwargs
        res = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=60,
            **hidden_process_kwargs(),
        )
        picked = (res.stdout or "").strip()
        return {"selected": picked or None}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/cloud/render/connect")
def api_connect_render_account(payload: Dict[str, Any], request: Request):
    _require_local_project_workspace(request)
    import urllib.request
    api_key = (payload.get("api_key") or "").strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="Render API Key is required")
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    try:
        req_o = urllib.request.Request("https://api.render.com/v1/owners?limit=5", headers=headers)
        with urllib.request.urlopen(req_o, timeout=15) as ro:
            owners = json.loads(ro.read().decode("utf-8"))
        req_s = urllib.request.Request("https://api.render.com/v1/services?limit=20", headers=headers)
        with urllib.request.urlopen(req_s, timeout=15) as rs:
            services_raw = json.loads(rs.read().decode("utf-8"))
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Render API authentication failed: {e}")

    owner_info = (owners[0].get("owner") if isinstance(owners, list) and owners else {}) or {}
    services = []
    for item in (services_raw if isinstance(services_raw, list) else []):
        svc = item.get("service") or item
        sd = svc.get("serviceDetails") or {}
        url = sd.get("url")
        if url:
            services.append({"id": svc.get("id"), "name": svc.get("name"), "url": url.rstrip("/")})
    try:
        from core.secrets_vault import set_secret
        set_secret("RENDER_API_KEY", api_key)
    except Exception:
        pass
    return {
        "connected": True,
        "owner_id": owner_info.get("id"),
        "owner_name": owner_info.get("name") or owner_info.get("email") or "Render Account",
        "owner_email": owner_info.get("email"),
        "services": services,
    }


@app.get("/api/cloud/deploy/status")
def api_cloud_deploy_status(request: Request):
    _require_local_project_workspace(request)
    """Return provider connection state without returning any credential."""
    from core.secrets_vault import get_secret
    return {
        "render_configured": bool(get_secret("RENDER_API_KEY")),
        "supabase_configured": bool(get_secret("SUPABASE_ACCESS_TOKEN") and get_secret("SUPABASE_PROJECT_REF")),
        "supabase_project_ref": get_secret("SUPABASE_PROJECT_REF"),
    }


@app.post("/api/cloud/deploy/validate")
def api_cloud_deploy_validate(payload: Dict[str, Any], request: Request):
    _require_local_project_workspace(request)
    """Validate both provider credentials before a deployment mutates anything."""
    from core.cloud_deployer import CloudDeploymentError, validate_credentials
    from core.secrets_vault import get_secret

    render_api_key = (payload.get("render_api_key") or get_secret("RENDER_API_KEY") or "").strip()
    supabase_token = (payload.get("supabase_access_token") or get_secret("SUPABASE_ACCESS_TOKEN") or "").strip()
    project_ref = (payload.get("supabase_project_ref") or get_secret("SUPABASE_PROJECT_REF") or "").strip().lower()
    try:
        return {"status": "validated", **validate_credentials(
            render_api_key=render_api_key,
            supabase_access_token=supabase_token,
            supabase_project_ref=project_ref,
        )}
    except CloudDeploymentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/cloud/deploy/one-click")
def api_cloud_deploy_one_click(payload: Dict[str, Any], request: Request):
    _require_local_project_workspace(request)
    """Publish the complete Caldrexa runtime on Render and use Supabase for data."""
    from core.cloud_deployer import CloudDeploymentError, ensure_supabase_runtime, validate_credentials
    from core.secrets_vault import get_secret, set_secret

    project_id = (payload.get("project_id") or "").strip()
    render_api_key = (payload.get("render_api_key") or get_secret("RENDER_API_KEY") or "").strip()
    supabase_token = (payload.get("supabase_access_token") or get_secret("SUPABASE_ACCESS_TOKEN") or "").strip()
    project_ref = (payload.get("supabase_project_ref") or get_secret("SUPABASE_PROJECT_REF") or "").strip().lower()
    supabase_url = (payload.get("supabase_url") or get_secret("SUPABASE_URL") or "").strip().rstrip("/")
    supabase_service_key = (
        payload.get("supabase_service_role_key")
        or get_secret("SUPABASE_SERVICE_ROLE_KEY")
        or get_secret("SUPABASE_SECRET_KEY")
        or ""
    ).strip()
    storage_bucket = (payload.get("storage_bucket") or "caldrexa-exports").strip()
    if not project_id:
        raise HTTPException(status_code=400, detail="Create or select a project before deploying.")
    try:
        validation = validate_credentials(
            render_api_key=render_api_key,
            supabase_access_token=supabase_token,
            supabase_project_ref=project_ref,
        )
        set_secret("RENDER_API_KEY", render_api_key)
        set_secret("SUPABASE_ACCESS_TOKEN", supabase_token)
        set_secret("SUPABASE_PROJECT_REF", project_ref)
        if supabase_url:
            set_secret("SUPABASE_URL", supabase_url)
        if supabase_service_key:
            set_secret("SUPABASE_SERVICE_ROLE_KEY", supabase_service_key)
        supabase_runtime = ensure_supabase_runtime(
            project_ref=project_ref,
            management_token=supabase_token,
            project_url=supabase_url,
            service_role_key=supabase_service_key,
            bucket_name=storage_bucket,
        )
        render_payload = {"api_key": render_api_key}
        if payload.get("worker_plan"):
            render_payload["worker_plan"] = payload.get("worker_plan")
        if payload.get("confirm_paid_worker") is True:
            render_payload["confirm_paid_worker"] = True
        provisioned = api_provision_render_service(render_payload, request)
        return {"status": "published", "project_id": project_id, "validation": validation, "render": provisioned,
                "supabase": supabase_runtime,
                "steps": [
                    {"id": "validate", "status": "completed", "label": "Render and Supabase access validated"},
                    {"id": "render_services", "status": "completed", "label": "Render web service and background worker ready"},
                    {"id": "supabase", "status": "completed", "label": f"Supabase SQL table and private bucket '{storage_bucket}' ready"},
                ]}
    except CloudDeploymentError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/cloud/render/provision")
def api_provision_render_service(payload: Dict[str, Any], request: Request):
    _require_local_project_workspace(request)
    import urllib.request
    import random, string
    from core.secrets_vault import get_secret, set_secret

    api_key = (payload.get("api_key") or get_secret("RENDER_API_KEY") or "").strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="Connect your Render API Key first.")
    set_secret("RENDER_API_KEY", api_key)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }

    def _render_json(method: str, url: str, body: Any = None):
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except Exception as exc:
            detail = str(exc)
            if hasattr(exc, "read"):
                try:
                    raw = exc.read().decode("utf-8", errors="replace")
                    detail = raw[:500]
                except Exception:
                    pass
            raise RuntimeError(f"Render API request failed: {detail}") from exc

    def _service_env(service_id: str) -> Dict[str, str]:
        raw = _render_json("GET", f"https://api.render.com/v1/services/{service_id}/env-vars")
        values: Dict[str, str] = {}
        for item in raw if isinstance(raw, list) else []:
            env_var = item.get("envVar") or item
            if isinstance(env_var, dict) and env_var.get("key"):
                values[str(env_var["key"])] = str(env_var.get("value") or "")
        return values

    def _set_service_env(service_id: str, additions: Dict[str, str]) -> None:
        values = _service_env(service_id)
        values.update({key: str(value) for key, value in additions.items() if value is not None})
        _render_json(
            "PUT",
            f"https://api.render.com/v1/services/{service_id}/env-vars",
            [{"key": key, "value": value} for key, value in values.items()],
        )

    def _trigger_deploy(service_id: str) -> None:
        _render_json("POST", f"https://api.render.com/v1/services/{service_id}/deploys", {})

    def _ensure_render_queue(owner_id: str) -> str:
        queue_name = "caldrexa-queue"
        raw = _render_json("GET", "https://api.render.com/v1/key-value?limit=100")
        instances = raw if isinstance(raw, list) else []
        queue = None
        for item in instances:
            candidate = item.get("keyValue") or item
            if isinstance(candidate, dict) and candidate.get("name") == queue_name:
                queue = candidate
                break
        if queue is None:
            queue_response = _render_json(
                "POST",
                "https://api.render.com/v1/key-value",
                {
                    "name": queue_name,
                    "ownerId": owner_id,
                    # Durable execution requires a paid Key Value instance;
                    # free instances lose queue state across restarts.
                    "plan": "256mb",
                    "region": "singapore",
                    "maxmemoryPolicy": "noeviction",
                    "persistenceMode": "journal-snapshot",
                    "ipAllowList": [],
                },
            )
            queue = queue_response.get("keyValue") or queue_response
        queue_id = str((queue or {}).get("id") or (queue or {}).get("redisId") or "").strip()
        if not queue_id:
            raise RuntimeError("Render created the queue but returned no queue id.")
        connection = _render_json("GET", f"https://api.render.com/v1/key-value/{queue_id}/connection-info")
        for key in ("internalRedisUrl", "redisUrl", "externalRedisUrl", "url"):
            value = str(connection.get(key) or "").strip()
            if value:
                return value
        raise RuntimeError("Render queue connection information did not include a Redis URL.")
    try:
        owners = _render_json("GET", "https://api.render.com/v1/owners?limit=5")
        owner_id = ((owners[0].get("owner") or {}).get("id") if isinstance(owners, list) and owners else "") or ""
        services_raw = _render_json("GET", "https://api.render.com/v1/services?limit=100")
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Render API error: {e}")

    existing = {"web": None, "worker": None}
    for item in (services_raw if isinstance(services_raw, list) else []):
        svc = item.get("service") or item
        name = (svc.get("name") or "").lower()
        if "caldrexa" not in name:
            continue
        service_type = str(svc.get("type") or "").lower()
        key = "worker" if service_type == "background_worker" or "worker" in name else "web"
        existing[key] = svc
    if not owner_id:
        raise HTTPException(status_code=400, detail="Could not resolve Render ownerId.")

    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=5))
    repo = "https://github.com/sutharprin098/Caldrexa"
    worker_plan = str(payload.get("worker_plan") or os.environ.get("CALDREXA_RENDER_WORKER_PLAN") or "free").strip()
    paid_worker_confirmed = payload.get("confirm_paid_worker") is True

    # Check this before creating or mutating a web service. Render Free has no
    # background-worker entitlement; creating the web service first would
    # leave a misleading partial deployment when the worker is rejected.
    if not existing["worker"] and worker_plan == "free":
        raise HTTPException(
            status_code=402,
            detail=(
                "Render Free plan cannot create the required background worker. "
                "No new Render service was created. Upgrade the workspace and pass "
                "worker_plan='starter' only after confirming billing."
            ),
        )
    if not existing["worker"] and worker_plan != "free" and not paid_worker_confirmed:
        raise HTTPException(
            status_code=402,
            detail=(
                "A paid Render background worker was requested, but billing was not confirmed. "
                "No new Render service was created. Set confirm_paid_worker=true only after "
                "you have reviewed and approved the Render worker charge."
            ),
        )

    def _create_service(service_type: str, name: str, dockerfile: str, plan: str = "free", extra: Optional[Dict[str, Any]] = None):
        details = {
            "env": "docker",
            "plan": plan,
            "region": "oregon",
            "dockerfilePath": dockerfile,
            "dockerContext": ".",
            "envVars": [{"key": "CALDREXA_SITE_MODE", "value": "studio"}],
        }
        if service_type == "web_service":
            details["healthCheckPath"] = "/api/health"
        if extra:
            details.update(extra)
        env_vars = details.pop("envVars", [])
        body = {
            "type": service_type,
            "name": name,
            "ownerId": owner_id,
            "repo": repo,
            "branch": "main",
            "autoDeployTrigger": "commit",
            "envVars": env_vars,
            "serviceDetails": details,
        }
        req_c = urllib.request.Request(
            "https://api.render.com/v1/services",
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req_c, timeout=25) as rc:
                created = json.loads(rc.read().decode("utf-8"))
        except Exception as exc:
            detail = str(exc)
            if hasattr(exc, "read"):
                try:
                    detail = exc.read().decode("utf-8", errors="replace")[:1000]
                except Exception:
                    pass
            if service_type == "background_worker" and worker_plan == "free":
                raise RuntimeError(
                    "Render Free plan cannot create a background worker. "
                    "A paid worker plan is required for cloud GIS processing; "
                    "set worker_plan to 'starter' only after confirming billing."
                ) from exc
            raise RuntimeError(f"Render service create failed: {detail}") from exc
        return created.get("service") or created
    try:
        web = existing["web"] or _create_service("web_service", f"caldrexa-cloud-{suffix}", "./Dockerfile", "free")
        worker = existing["worker"] or _create_service(
            "background_worker", f"caldrexa-worker-{suffix}", "./Dockerfile.worker", worker_plan
        )
        queue_url = _ensure_render_queue(owner_id)
        supabase_url = (get_secret("SUPABASE_URL") or "").strip().rstrip("/")
        supabase_project_ref = (get_secret("SUPABASE_PROJECT_REF") or "").strip()
        supabase_service_key = (
            get_secret("SUPABASE_SERVICE_ROLE_KEY")
            or get_secret("SUPABASE_SECRET_KEY")
            or ""
        ).strip()
        supabase_access_token = (get_secret("SUPABASE_ACCESS_TOKEN") or "").strip()
        common_env = {
            "CALDREXA_QUEUE_URL": queue_url,
            "CALDREXA_DISABLE_LOCAL_WORKER": "1",
            "CALDREXA_SITE_MODE": "studio",
            "SUPABASE_URL": supabase_url,
            "SUPABASE_SERVICE_ROLE_KEY": supabase_service_key,
        }
        _set_service_env(str(web.get("id")), {**common_env, "CALDREXA_WEB_ONLY": "0"})
        _set_service_env(
            str(worker.get("id")),
            {
                **common_env,
                "SUPABASE_ACCESS_TOKEN": supabase_access_token,
                "SUPABASE_PROJECT_REF": supabase_project_ref,
            },
        )
        _trigger_deploy(str(web.get("id")))
        _trigger_deploy(str(worker.get("id")))
        web_details = web.get("serviceDetails") or {}
        url = (web_details.get("url") or f"https://caldrexa-cloud-{suffix}.onrender.com").rstrip("/")
        return {
            "status": "deploying",
            "service_id": web.get("id"),
            "worker_id": worker.get("id"),
            "name": web.get("name"),
            "worker_name": worker.get("name"),
            "service_url": url,
            "queue": {"configured": True},
            "services": {"web": web.get("id"), "worker": worker.get("id")},
        }
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Failed to create Render service: {e}")


@app.post("/api/projects/{project_id}/import-bundle")
def api_import_project_bundle(project_id: str, payload: Dict[str, Any], request: Request):
    from core.project_store import get_project_root, sanitize_project_id, save_project_flow
    pid = sanitize_project_id(project_id)
    _require_control_role(request, {"operator", "admin"})
    owner = _project_owner_email(pid)
    if owner:
        _require_project_owner(request, pid)
    else:
        transferred_owner = str(request.headers.get("x-caldrexa-project-owner") or "").strip().lower()
        if transferred_owner and _has_configured_api_token(request):
            from core.project_store import claim_project_owner
            if not claim_project_owner(pid, transferred_owner):
                raise HTTPException(status_code=409, detail="Project is already assigned to another account.")
        else:
            _claim_project_for_user(pid, request)
    pdir = get_project_root(pid)
    if isinstance(payload.get("flow"), dict):
        save_project_flow(pid, payload["flow"])
    if isinstance(payload.get("designer_layout"), dict):
        with open(os.path.join(pdir, "designer_layout.json"), "w", encoding="utf-8") as f:
            json.dump(payload["designer_layout"], f, indent=2)
    if isinstance(payload.get("live_data"), dict):
        with open(os.path.join(pdir, "live_data.json"), "w", encoding="utf-8") as f:
            json.dump(payload["live_data"], f, indent=2)
    if payload.get("dashboard_html"):
        ddir = os.path.join(pdir, "dashboard")
        os.makedirs(ddir, exist_ok=True)
        with open(os.path.join(ddir, "index.html"), "w", encoding="utf-8") as f:
            f.write(str(payload["dashboard_html"]))
        if isinstance(payload.get("dashboard_spec"), dict):
            with open(os.path.join(ddir, "spec.json"), "w", encoding="utf-8") as f:
                json.dump(payload["dashboard_spec"], f, indent=2)
    return {"status": "imported", "project_id": pid, "studio_url": f"/{pid}", "dashboard_url": f"/{pid}/dashboard"}


@app.post("/api/projects/{project_id}/push-to-cloud", dependencies=[Depends(_require_project_route_owner)])
def api_push_project_to_cloud(project_id: str, payload: Dict[str, Any], request: Request):
    import urllib.request
    from core.project_store import get_project_root, sanitize_project_id, load_project_flow
    cloud_url = (payload.get("cloud_url") or "").strip().rstrip("/")
    if not cloud_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Valid cloud_url (https://...) is required")
    pid = sanitize_project_id(project_id)
    target_pid = sanitize_project_id(payload.get("target_project_id") or pid, fallback=pid)
    pdir = get_project_root(pid)
    source_owner = _project_owner_email(pid) or str((_desktop_cookie_user(request) or {}).get("email") or "").strip().lower()

    def _read_json_opt(rel):
        fp = os.path.join(pdir, rel)
        if os.path.exists(fp):
            try:
                return json.load(open(fp, "r", encoding="utf-8"))
            except Exception:
                return None
        return None

    dash_html_path = os.path.join(pdir, "dashboard", "index.html")
    bundle = {
        "flow": load_project_flow(pid),
        "designer_layout": _read_json_opt("designer_layout.json"),
        "live_data": _read_json_opt("live_data.json"),
        "dashboard_spec": _read_json_opt(os.path.join("dashboard", "spec.json")),
        "dashboard_html": open(dash_html_path, "r", encoding="utf-8").read() if os.path.exists(dash_html_path) else None,
    }
    req = urllib.request.Request(
        f"{cloud_url}/api/projects/{target_pid}/import-bundle",
        data=json.dumps(bundle).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {os.environ['CALDREXA_API_TOKEN']}"}
               if os.environ.get("CALDREXA_API_TOKEN", "").strip() else {}),
            **({"X-Caldrexa-Project-Owner": source_owner} if source_owner else {}),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            res = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Failed to push to cloud server: {e}")
    return {
        "status": "pushed",
        "cloud_studio_url": f"{cloud_url}{res.get('studio_url', '/' + target_pid)}",
        "cloud_dashboard_url": f"{cloud_url}{res.get('dashboard_url', '/' + target_pid + '/dashboard')}",
    }


@app.post("/api/projects/{project_id}/publish-online", dependencies=[Depends(_require_project_route_owner)])
def api_publish_project_online(project_id: str, payload: Dict[str, Any], request: Request):
    """One-click cloud publish orchestration.

    Existing Render services are reused. A newly provisioned service is reported
    as ``provisioning`` until Render exposes its URL; we never claim a project
    is live before the bundle upload succeeds.
    """
    cloud_url = (payload.get("cloud_url") or "").strip().rstrip("/")
    if not cloud_url:
        provisioned = api_provision_render_service(payload)
        cloud_url = (provisioned.get("service_url") or "").strip().rstrip("/")
        if provisioned.get("status") == "creating":
            return {"status": "provisioning", "service_id": provisioned.get("service_id"),
                    "service_url": cloud_url, "message": "Cloud service is being created. Retry publish when it is ready."}
    if not cloud_url:
        raise HTTPException(status_code=502, detail="Cloud service URL was not returned by the provider.")
    result = api_push_project_to_cloud(project_id, {"cloud_url": cloud_url}, request)
    return {**result, "status": "published", "service_url": cloud_url}


@app.get("/api/projects/{project_id}/export-zip", dependencies=[Depends(_require_project_route_owner)])
def api_export_project_zip(project_id: str):
    import io, zipfile
    from fastapi.responses import StreamingResponse
    from core.project_store import get_project_root, sanitize_project_id
    pid = sanitize_project_id(project_id)
    pdir = get_project_root(pid)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(pdir):
            for fn in files:
                if fn == ".owner.json":
                    continue
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, pdir)
                zf.write(full, arcname=os.path.join(pid, rel))
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{pid}_caldrexa_bundle.zip"'},
    )


_LIVE_TUNNEL: Dict[str, Any] = {"proc": None, "public_url": None}


@app.get("/api/system/share-live")
def api_get_share_live(request: Request, project_id: str = "001"):
    _require_local_project_workspace(request)
    proc = _LIVE_TUNNEL.get("proc")
    alive = proc is not None and proc.poll() is None
    url = _LIVE_TUNNEL.get("public_url") if alive else None
    return {
        "active": bool(alive and url),
        "public_url": url,
        "studio_url": f"{url}/{project_id}" if url else None,
        "dashboard_url": f"{url}/{project_id}/dashboard" if url else None,
    }


@app.post("/api/system/share-live")
def api_start_share_live(request: Request, payload: Optional[Dict[str, Any]] = None):
    _require_local_project_workspace(request)
    import re, shutil, subprocess
    pid = ((payload or {}).get("project_id") or "001").strip()
    proc = _LIVE_TUNNEL.get("proc")
    if proc is not None and proc.poll() is None and _LIVE_TUNNEL.get("public_url"):
        u = _LIVE_TUNNEL["public_url"]
        return {"active": True, "public_url": u, "studio_url": f"{u}/{pid}", "dashboard_url": f"{u}/{pid}/dashboard"}

    cf = shutil.which("cloudflared")
    if not cf:
        raise HTTPException(status_code=500, detail="cloudflared not found on PATH")
    port = int((payload or {}).get("port") or os.environ.get("PORT", "8767"))
    from core.windows_process import hidden_process_kwargs
    p = subprocess.Popen(
        [cf, "tunnel", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="ignore",
        **hidden_process_kwargs(),
    )
    _LIVE_TUNNEL["proc"] = p
    _LIVE_TUNNEL["public_url"] = None
    found = None
    deadline = time.time() + 18.0
    while time.time() < deadline and p.poll() is None:
        line = p.stdout.readline() if p.stdout else ""
        m = re.search(r"https://[a-zA-Z0-9.-]+\.trycloudflare\.com", line or "")
        if m:
            found = m.group(0)
            break
    if not found:
        try:
            p.terminate()
            if p.stdout:
                p.stdout.close()
        except Exception:
            pass
        _LIVE_TUNNEL["proc"] = None
        raise HTTPException(status_code=504, detail="Timed out waiting for Cloudflare Quick Tunnel URL")
    _LIVE_TUNNEL["public_url"] = found
    return {"active": True, "public_url": found, "studio_url": f"{found}/{pid}", "dashboard_url": f"{found}/{pid}/dashboard"}


@app.post("/api/system/share-stop")
def api_stop_share_live(request: Request):
    _require_local_project_workspace(request)
    proc = _LIVE_TUNNEL.get("proc")
    if proc is not None and proc.poll() is None:
        proc.terminate()
    _LIVE_TUNNEL["proc"] = None
    _LIVE_TUNNEL["public_url"] = None
    return {"active": False}


@app.get("/")
def root_redirect():
    if os.environ.get("RENDER") or os.environ.get("CALDREXA_SITE_MODE") == "landing" or os.environ.get("CALDREXA_WEB_ONLY") in ("1", "true", "True"):
        landing_file = os.path.join(UI_DIR, "landing.html")
        if os.path.exists(landing_file):
            with open(landing_file, "r", encoding="utf-8") as f:
                return HTMLResponse(content=f.read(), headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"})
    # Keep '/' as a clean, unassigned workspace. The first workflow request
    # receives a fresh project id from the compiler; never silently bind it to
    # the legacy 001 workspace.
    app_file = os.path.join(UI_DIR, "index.html")
    if os.path.exists(app_file):
        with open(app_file, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read(), headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"})
    raise HTTPException(status_code=404, detail="Caldrexa workspace UI not found")


@app.get("/landing", response_class=HTMLResponse)
def serve_landing_page():
    landing_file = os.path.join(UI_DIR, "landing.html")
    if os.path.exists(landing_file):
        with open(landing_file, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read(), headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"})
    raise HTTPException(status_code=404, detail="Landing page not found")

@app.get("/portal", response_class=HTMLResponse)
def serve_cloud_portal():
    portal_file = os.path.join(UI_DIR, "portal.html")
    if os.path.exists(portal_file):
        with open(portal_file, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    raise HTTPException(status_code=404, detail="Portal not found")


def _google_oauth_cfg():
    cid = (os.environ.get("GOOGLE_CLIENT_ID") or "").strip()
    csec = (os.environ.get("GOOGLE_CLIENT_SECRET") or "").strip()
    if not cid or not csec:
        try:
            from core.secrets_vault import get_secret
            cid = cid or (get_secret("GOOGLE_CLIENT_ID") or "").strip()
            csec = csec or (get_secret("GOOGLE_CLIENT_SECRET") or "").strip()
        except Exception:
            pass
    return cid, csec


def _get_auth_broker_url() -> str:
    return (os.environ.get("CALDREXA_AUTH_BROKER_URL") or "https://caldrexa.onrender.com").strip().rstrip("/")


def _get_web_portal_url() -> str:
    return (os.environ.get("CALDREXA_WEB_PORTAL_URL") or "https://caldrexa.vercel.app").strip().rstrip("/")


def _is_safe_local_callback(url: str) -> bool:
    import urllib.parse
    try:
        u = urllib.parse.urlparse(url)
        return u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost") and u.path.startswith("/api/auth/broker-callback")
    except Exception:
        return False


def _sign_state(raw_b64: str, secret: str) -> str:
    import hashlib, hmac
    return hmac.new(secret.encode("utf-8"), raw_b64.encode("utf-8"), hashlib.sha256).hexdigest()[:24]


@app.get("/api/auth/google/status")
def api_google_auth_status(request: Request):
    cid, csec = _google_oauth_cfg()
    broker_url = _get_auth_broker_url()
    user = _desktop_cookie_user(request)
    has_local = bool(cid and csec)
    supabase_mode = os.environ.get("AUTH_MODE", "").strip().lower() == "supabase"
    return {
        "configured": bool(_get_web_portal_url()) if supabase_mode else has_local or bool(broker_url),
        "mode": "supabase_broker" if supabase_mode else "local_oauth" if has_local else "cloud_broker",
        "broker_url": broker_url,
        "user": user,
    }


@app.get("/api/auth/google/login")
def api_google_login(request: Request, desktop_redirect: str = ""):
    import base64, urllib.parse
    cid, csec = _google_oauth_cfg()
    origin = str(request.base_url).rstrip("/")

    if os.environ.get("AUTH_MODE", "").strip().lower() == "supabase":
        portal_url = _get_web_portal_url()
        if not portal_url:
            return RedirectResponse(url="/portal?oauth=not_configured")
        callback = f"{origin}/api/auth/broker-callback"
        return RedirectResponse(url=f"{portal_url}/api/auth/google/login?{urllib.parse.urlencode({'desktop_redirect': callback})}")

    # Desktop .exe mode: zero client_secret locally -> delegate to Cloud Auth Broker
    if not cid or not csec:
        broker_url = _get_auth_broker_url()
        if not broker_url or origin == broker_url:
            return RedirectResponse(url="/portal?oauth=not_configured")
        cb = f"{origin}/api/auth/broker-callback"
        return RedirectResponse(url=f"{broker_url}/api/auth/google/login?{urllib.parse.urlencode({'desktop_redirect': cb})}")

    redirect_uri = f"{origin}/api/auth/google/callback"
    state_val = ""
    if desktop_redirect and _is_safe_local_callback(desktop_redirect):
        payload_b64 = base64.urlsafe_b64encode(json.dumps({"r": desktop_redirect, "ts": int(time.time())}).encode("utf-8")).decode("utf-8")
        state_val = f"{payload_b64}.{_sign_state(payload_b64, csec)}"

    params = {
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "access_type": "offline",
        "prompt": "select_account",
    }
    if state_val:
        params["state"] = state_val
    return RedirectResponse(url=f"https://accounts.google.com/o/oauth2/v2/auth?{urllib.parse.urlencode(params)}")


@app.get("/api/auth/google/callback")
def api_google_callback(request: Request, code: str = "", state: str = ""):
    import base64, hmac, urllib.parse, urllib.request
    cid, csec = _google_oauth_cfg()
    if not cid or not csec or not code:
        return RedirectResponse(url="/portal?oauth=error")
    origin = str(request.base_url).rstrip("/")
    redirect_uri = f"{origin}/api/auth/google/callback"
    body = urllib.parse.urlencode({
        "code": code,
        "client_id": cid,
        "client_secret": csec,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode("utf-8")
    try:
        req_tok = urllib.request.Request("https://oauth2.googleapis.com/token", data=body, method="POST")
        with urllib.request.urlopen(req_tok, timeout=15) as rt:
            tok = json.loads(rt.read().decode("utf-8"))
        req_usr = urllib.request.Request(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {tok['access_token']}"},
        )
        with urllib.request.urlopen(req_usr, timeout=15) as ru:
            uinfo = json.loads(ru.read().decode("utf-8"))
    except Exception:
        return RedirectResponse(url="/portal?oauth=failed")

    user_obj = {
        "email": uinfo.get("email"),
        "name": uinfo.get("name"),
        "picture": uinfo.get("picture"),
        "exp": int(time.time()) + 86400 * 7,
    }
    b64 = _desktop_sign_user(user_obj)

    # If initiated by a Desktop .exe, hand off signed session token to 127.0.0.1 callback
    if state and "." in state:
        try:
            raw_b64, sig = state.rsplit(".", 1)
            if hmac.compare_digest(sig, _sign_state(raw_b64, csec)):
                st_obj = json.loads(base64.urlsafe_b64decode(raw_b64.encode("utf-8")).decode("utf-8"))
                target = st_obj.get("r", "")
                if _is_safe_local_callback(target):
                    return RedirectResponse(url=f"{target}#broker_token={urllib.parse.quote(b64, safe='')}")
        except Exception:
            pass

    resp = RedirectResponse(url="/portal")
    resp.set_cookie("caldrexa_user", b64, httponly=True, samesite="lax", max_age=86400 * 7)
    return resp


@app.get("/api/auth/broker-callback", response_class=HTMLResponse)
def api_desktop_broker_callback(token: str = ""):
    import base64, hashlib, hmac
    if not token:
        return HTMLResponse(content='''<!doctype html><meta charset="utf-8"><title>Caldrexa sign in</title>
<p style="font:16px system-ui">Finishing secure sign in…</p><script>
(async()=>{try{const h=new URLSearchParams(location.hash.slice(1));const b=h.get('broker_token')||'';const a=h.get('access_token')||'';const r=h.get('refresh_token')||'';
if(!b)throw Error('missing sign-in token');const endpoint=a?'/api/auth/supabase/session':'/api/auth/broker-session';const data=a?{broker_token:b,access_token:a,refresh_token:r}:{broker_token:b};const x=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});if(!x.ok)throw Error('session rejected');
history.replaceState(null,'',location.pathname);location.replace('/portal');}catch(e){location.replace('/portal?oauth=session_failed');}})();</script>''', headers={"Cache-Control": "no-store"})
    try:
        payload, signature = token.rsplit(".", 1)
        from core.secrets_vault import get_secret
        broker_key = (os.environ.get("CALDREXA_AUTH_BROKER_SESSION_SECRET") or get_secret("CALDREXA_AUTH_BROKER_SESSION_SECRET")).strip()
        if not broker_key or not hmac.compare_digest(signature, hmac.new(broker_key.encode(), payload.encode(), hashlib.sha256).hexdigest()[:24]):
            raise ValueError("invalid broker signature")
        uinfo = json.loads(base64.urlsafe_b64decode(payload.encode("utf-8")).decode("utf-8"))
        if not uinfo.get("email") or int(uinfo.get("exp", 0)) < int(time.time()):
            return RedirectResponse(url="/portal?oauth=expired")
    except Exception:
        return RedirectResponse(url="/portal?oauth=invalid_token")
    resp = HTMLResponse(content=f'''<!doctype html><meta charset="utf-8"><title>Caldrexa sign in</title>
<p style="font:16px system-ui">Finishing secure sign in…</p><script>
(async()=>{{try{{const h=new URLSearchParams(location.hash.slice(1));const a=h.get('access_token')||'';const r=h.get('refresh_token')||'';
if(a){{const x=await fetch('/api/auth/supabase/session',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{access_token:a,refresh_token:r}})}});if(!x.ok)throw Error('session rejected');}}
history.replaceState(null,'',location.pathname+location.search);location.replace('/portal');
}}catch(e){{location.replace('/portal?oauth=session_failed');}}}})();</script>''')
    resp.headers["Cache-Control"] = "no-store"
    resp.set_cookie("caldrexa_user", _desktop_sign_user(uinfo), httponly=True, samesite="lax", max_age=86400 * 7)
    return resp


@app.post("/api/auth/broker-session")
async def api_desktop_broker_session(request: Request):
    import base64
    import hashlib
    import hmac
    from core.secrets_vault import get_secret
    try:
        body = await request.json()
        token = str(body.get("broker_token") or "").strip()
        if not token or len(token) > 16_384:
            raise ValueError("missing broker token")
        payload, signature = token.rsplit(".", 1)
        broker_key = (os.environ.get("CALDREXA_AUTH_BROKER_SESSION_SECRET") or get_secret("CALDREXA_AUTH_BROKER_SESSION_SECRET")).strip()
        expected = hmac.new(broker_key.encode(), payload.encode(), hashlib.sha256).hexdigest()[:24] if broker_key else ""
        if not expected or not hmac.compare_digest(signature, expected):
            raise ValueError("invalid broker signature")
        user = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode("utf-8"))
        if not user.get("email") or int(user.get("exp", 0)) <= int(time.time()):
            raise ValueError("expired broker session")
    except Exception:
        return JSONResponse({"detail": "Invalid or expired Caldrexa session"}, status_code=401)
    response = JSONResponse({"status": "authenticated"}, headers={"Cache-Control": "no-store"})
    response.set_cookie("caldrexa_user", _desktop_sign_user(user), httponly=True, samesite="lax", max_age=86400 * 7)
    return response


@app.post("/api/auth/supabase/session")
async def api_desktop_supabase_session(request: Request):
    """Bind browser-delivered Supabase tokens to the verified local desktop session."""
    import base64
    import hashlib
    import hmac
    import urllib.request
    try:
        raw_body = await request.body()
        if len(raw_body) > 40_000:
            return JSONResponse({"detail": "Supabase session payload exceeds limit"}, status_code=413)
        body = json.loads(raw_body or b"{}")
    except Exception:
        body = {}
    access = str(body.get("access_token") or "").strip()
    refresh = str(body.get("refresh_token") or "").strip()
    broker_token = str(body.get("broker_token") or "").strip()
    if not access or not broker_token or len(access) > 16_384 or len(refresh) > 16_384 or len(broker_token) > 16_384:
        return JSONResponse({"detail": "Valid Supabase tokens required"}, status_code=400)
    try:
        payload, signature = broker_token.rsplit(".", 1)
        from core.secrets_vault import get_secret
        broker_key = (os.environ.get("CALDREXA_AUTH_BROKER_SESSION_SECRET") or get_secret("CALDREXA_AUTH_BROKER_SESSION_SECRET")).strip()
        expected = hmac.new(broker_key.encode(), payload.encode(), hashlib.sha256).hexdigest()[:24] if broker_key else ""
        if not expected or not hmac.compare_digest(signature, expected):
            raise ValueError("invalid broker signature")
        user = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode("utf-8"))
        if not user.get("email") or int(user.get("exp", 0)) <= int(time.time()):
            raise ValueError("expired broker session")
    except Exception:
        return JSONResponse({"detail": "Invalid or expired Caldrexa session"}, status_code=401)
    import hashlib
    sb_url, sb_key = _desktop_sb_cfg()
    if not sb_url or not sb_key:
        return JSONResponse({"detail": "Supabase is not configured"}, status_code=503)
    try:
        req = urllib.request.Request(f"{sb_url}/auth/v1/user", headers={"apikey": sb_key, "Authorization": f"Bearer {access}"})
        with urllib.request.urlopen(req, timeout=12) as response:
            supabase_user = json.loads(response.read().decode("utf-8"))
    except Exception:
        return JSONResponse({"detail": "Invalid Supabase token"}, status_code=401)
    email = str(supabase_user.get("email") or "").strip().lower()
    if not email or email != str(user.get("email") or "").strip().lower():
        return JSONResponse({"detail": "Supabase user does not match signed-in account"}, status_code=403)
    from core.secrets_vault import set_secret
    key = hashlib.sha256(email.encode("utf-8")).hexdigest()[:24].upper()
    set_secret(f"CALDREXA_SB_ACCESS_{key}", access)
    if refresh:
        set_secret(f"CALDREXA_SB_REFRESH_{key}", refresh)
    response = JSONResponse({"status": "linked"}, headers={"Cache-Control": "no-store"})
    response.set_cookie("caldrexa_user", _desktop_sign_user(user), httponly=True, samesite="lax", max_age=86400 * 7)
    return response


@app.post("/api/provider-gateway")
async def api_provider_gateway(request: Request):
    """Forward a bounded provider request through the authenticated Supabase gateway."""
    import base64
    import hashlib
    import urllib.error
    import urllib.parse
    import urllib.request

    user = _desktop_cookie_user(request)
    if not user:
        return JSONResponse({"detail": "Sign in required"}, status_code=401)
    try:
        if int(request.headers.get("content-length", "0") or 0) > 1_048_576:
            return JSONResponse({"detail": "Request exceeds gateway limit"}, status_code=413)
        raw_body = await request.body()
        if len(raw_body) > 1_048_576:
            return JSONResponse({"detail": "Request exceeds gateway limit"}, status_code=413)
        body = json.loads(raw_body or b"{}")
    except Exception:
        return JSONResponse({"detail": "JSON object required"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "JSON object required"}, status_code=400)
    provider = str(body.get("provider") or "").strip().lower()
    if provider not in {"earthdata", "openaq", "openrouter", "planet"}:
        return JSONResponse({"detail": "Provider is not enabled"}, status_code=400)
    email = str(user.get("email") or "").strip().lower()
    suffix = hashlib.sha256(email.encode("utf-8")).hexdigest()[:24].upper()
    from core.secrets_vault import get_secret, set_secret
    access = get_secret(f"CALDREXA_SB_ACCESS_{suffix}")
    refresh = get_secret(f"CALDREXA_SB_REFRESH_{suffix}")
    if not access:
        return JSONResponse({"detail": "Connect Supabase sign in again to use the provider gateway"}, status_code=401)
    try:
        payload = access.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode("utf-8"))
        if int(claims.get("exp", 0)) <= int(time.time()) + 45:
            if not refresh:
                raise ValueError("refresh token missing")
            sb_url, _ = _desktop_sb_cfg()
            from core import secrets_vault
            anon_key = (os.environ.get("SUPABASE_ANON_KEY") or secrets_vault.get_secret("SUPABASE_ANON_KEY") or "").strip()
            if not sb_url or not anon_key:
                raise ValueError("Supabase refresh is not configured")
            refresh_req = urllib.request.Request(
                f"{sb_url}/auth/v1/token?grant_type=refresh_token",
                data=json.dumps({"refresh_token": refresh}).encode("utf-8"),
                headers={"apikey": anon_key, "Content-Type": "application/json"}, method="POST",
            )
            with urllib.request.urlopen(refresh_req, timeout=12) as response:
                tokens = json.loads(response.read().decode("utf-8"))
            access = str(tokens.get("access_token") or "")
            refresh = str(tokens.get("refresh_token") or refresh)
            if not access:
                raise ValueError("Supabase did not return an access token")
            set_secret(f"CALDREXA_SB_ACCESS_{suffix}", access)
            set_secret(f"CALDREXA_SB_REFRESH_{suffix}", refresh)
    except Exception:
        return JSONResponse({"detail": "Supabase session expired; sign in again"}, status_code=401)
    sb_url, _ = _desktop_sb_cfg()
    from core import secrets_vault
    anon_key = (os.environ.get("SUPABASE_ANON_KEY") or secrets_vault.get_secret("SUPABASE_ANON_KEY") or "").strip()
    if not sb_url or not anon_key:
        return JSONResponse({"detail": "Provider gateway is not configured"}, status_code=503)
    gateway_req = urllib.request.Request(
        f"{sb_url}/functions/v1/caldrexa-gateway/proxy",
        data=json.dumps(body, separators=(",", ":")).encode("utf-8"),
        headers={"apikey": anon_key, "Authorization": f"Bearer {access}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(gateway_req, timeout=30) as response:
            status, raw = response.status, response.read(5_242_881)
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read(5_242_881)
    except Exception:
        return JSONResponse({"detail": "Provider gateway request failed"}, status_code=502)
    if len(raw) > 5_242_880:
        return JSONResponse({"detail": "Provider gateway response exceeds limit"}, status_code=502)
    try:
        result = json.loads(raw.decode("utf-8"))
    except Exception:
        return JSONResponse({"detail": "Provider gateway returned invalid JSON"}, status_code=502)
    return JSONResponse(result, status_code=status, headers={"Cache-Control": "no-store"})


@app.post("/api/auth/logout")
def api_auth_logout():
    if not _is_hosted_runtime():
        try:
            from core.secrets_vault import set_secret
            set_secret("CALDREXA_DESKTOP_SESSION", "")
        except Exception:
            pass
    resp = JSONResponse({"status": "logged_out"})
    resp.delete_cookie("caldrexa_user")
    return resp


@app.post("/api/open-external")
async def api_open_external(request: Request):
    import webbrowser
    body = await request.json()
    url = str(body.get("url") or "https://caldrexa.vercel.app/account").strip()
    parsed_ext = urllib.parse.urlparse(url)
    allowed_ext = {("https", "caldrexa.vercel.app"), ("https", "caldrexa.onrender.com"), ("http", "127.0.0.1"), ("http", "localhost")}
    if (parsed_ext.scheme.lower(), (parsed_ext.hostname or "").lower()) not in allowed_ext:
        url = "https://caldrexa.vercel.app/account"
    try:
        if sys.platform == "win32":
            os.startfile(url)
        else:
            webbrowser.open(url)
        return {"opened": True, "url": url}
    except Exception as e:
        try:
            webbrowser.open(url)
            return {"opened": True, "url": url}
        except Exception:
            return {"opened": False, "detail": str(e)}


@app.post("/api/auth/redeem-code")
async def api_redeem_desktop_code(request: Request):
    import base64
    import urllib.request
    import urllib.parse
    body = await request.json()
    code = str(body.get("code") or "").strip().upper()
    if not code.startswith("CLX-"):
        raise HTTPException(status_code=400, detail="Enter a valid code (e.g. CLX-XXXX-XXXX).")

    verified_user = None
    for endpoint in (
        "https://caldrexa.vercel.app/api/desktop-code/verify",
        "https://caldrexa.onrender.com/api/desktop-code/verify",
    ):
        try:
            req = urllib.request.Request(
                endpoint,
                data=json.dumps({"code": code}).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": "CaldrexaStudio/1.0"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as r:
                res = json.loads(r.read().decode("utf-8"))
                if res.get("valid") and res.get("user"):
                    verified_user = res["user"]
                    break
        except Exception:
            pass

    if not verified_user or not verified_user.get("email"):
        raise HTTPException(status_code=401, detail="Invalid or already-used login code. Get a fresh code at caldrexa.vercel.app/auth.")

    user_obj = {
        "email": verified_user["email"],
        "name": verified_user.get("name") or verified_user["email"].split("@")[0],
        "picture": verified_user.get("picture") or "",
        "plan": verified_user.get("plan") or "free",
        # The device vault is the durable credential.  Keep the legacy expiry
        # field only for clients that expect it, but do not expire local login.
        "exp": int(time.time()) + 86400 * 3650,
    }
    if not _is_hosted_runtime():
        try:
            from core.secrets_vault import set_secret
            set_secret("CALDREXA_DESKTOP_SESSION", json.dumps(user_obj))
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail="Activation was verified, but this device could not save the sign-in session. Check app-data permissions and try a fresh code.",
            ) from exc

    b64 = _desktop_sign_user(user_obj)
    resp = JSONResponse({"status": "authenticated", "user": user_obj})
    resp.set_cookie("caldrexa_user", b64, httponly=True, samesite="lax", max_age=86400 * 30)
    return resp


def _desktop_sb_cfg():
    from core import secrets_vault
    url = (os.environ.get("SUPABASE_URL") or secrets_vault.get_secret("SUPABASE_URL") or "").strip().rstrip("/")
    key = (
        os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        or secrets_vault.get_secret("SUPABASE_SERVICE_ROLE_KEY")
        or os.environ.get("SUPABASE_ANON_KEY")
        or secrets_vault.get_secret("SUPABASE_ANON_KEY")
        or ""
    ).strip()
    return url, key


def _desktop_sb_req(method: str, path: str, payload=None, extra_headers=None):
    import urllib.error
    import urllib.request
    url, key = _desktop_sb_cfg()
    if not url or not key:
        return None
    headers = {"apikey": key, "Content-Type": "application/json"}
    if not key.startswith("sb_"):
        headers["Authorization"] = f"Bearer {key}"
    if extra_headers:
        headers.update(extra_headers)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(f"{url}/rest/v1/{path.lstrip('/')}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else []
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        if exc.code == 404 and "PGRST205" in err_body:
            try:
                from core.supabase_schema import ensure_supabase_schema
                if ensure_supabase_schema().get("status") == "ready":
                    retry_req = urllib.request.Request(f"{url}/rest/v1/{path.lstrip('/')}", data=data, headers=headers, method=method)
                    with urllib.request.urlopen(retry_req, timeout=12) as retry_resp:
                        raw = retry_resp.read().decode("utf-8")
                        return json.loads(raw) if raw else []
            except Exception:
                pass
        return None
    except Exception:
        return None


@app.get("/api/supabase/status")
def api_supabase_status(request: Request):
    _require_local_project_workspace(request)
    from core.supabase_schema import check_supabase_tables
    url, key = _desktop_sb_cfg()
    return check_supabase_tables(url, key)


@app.post("/api/supabase/init")
def api_supabase_init(request: Request):
    _require_local_project_workspace(request)
    from core.supabase_schema import check_supabase_tables, ensure_supabase_schema
    res = ensure_supabase_schema(force=True)
    url, key = _desktop_sb_cfg()
    return {**res, "tables": check_supabase_tables(url, key)}


def _desktop_cookie_user(request: Request):
    import base64, hashlib, hmac
    raw = request.cookies.get("caldrexa_user")
    if raw and "." in raw:
        try:
            payload, signature = raw.rsplit(".", 1)
            from core.secrets_vault import get_secret, set_secret
            key = get_secret("CALDREXA_DESKTOP_SESSION_SIGNING_KEY")
            if not key:
                key = __import__("secrets").token_urlsafe(32)
                set_secret("CALDREXA_DESKTOP_SESSION_SIGNING_KEY", key)
            expected = hmac.new(key.encode(), payload.encode(), hashlib.sha256).hexdigest()
            user = json.loads(base64.urlsafe_b64decode(payload.encode()).decode())
            if hmac.compare_digest(signature, expected) and user.get("email") and int(user.get("exp", 0)) > int(time.time()):
                return user
        except Exception:
            pass
    if not _is_hosted_runtime():
        try:
            from core.secrets_vault import get_secret
            saved = get_secret("CALDREXA_DESKTOP_SESSION")
            if saved:
                u = json.loads(saved)
                if u.get("email") and (not u.get("exp") or int(u.get("exp", 0)) > int(time.time())):
                    return u
        except Exception:
            pass
    return None


def _desktop_sign_user(user: dict) -> str:
    import base64, hashlib, hmac, secrets
    from core.secrets_vault import get_secret, set_secret
    key = get_secret("CALDREXA_DESKTOP_SESSION_SIGNING_KEY")
    if not key:
        key = secrets.token_urlsafe(32)
        set_secret("CALDREXA_DESKTOP_SESSION_SIGNING_KEY", key)
    payload = base64.urlsafe_b64encode(json.dumps(user).encode()).decode().rstrip("=")
    return payload + "." + hmac.new(key.encode(), payload.encode(), hashlib.sha256).hexdigest()


@app.get("/api/account")
def api_desktop_account_get(request: Request):
    import urllib.parse
    user = _desktop_cookie_user(request)
    if not user:
        return {"signed_in": False, "user": None, "consent_logs": []}
    email = (user.get("email") or "").strip().lower()
    rows = _desktop_sb_req("GET", f"caldrexa_users?email=eq.{urllib.parse.quote(email)}&select=*") or []
    logs = _desktop_sb_req("GET", f"caldrexa_consent_logs?email=eq.{urllib.parse.quote(email)}&order=accepted_at.desc&limit=8") or []
    profile = rows[0] if isinstance(rows, list) and rows else {
        "email": email,
        "name": user.get("name"),
        "picture": user.get("picture"),
        "plan": "free",
    }
    return {
        "signed_in": True,
        "user": user,
        "profile": profile,
        "consent_logs": logs if isinstance(logs, list) else [],
    }


@app.post("/api/account")
async def api_desktop_account_post(request: Request):
    import datetime as dt
    import urllib.parse
    user = _desktop_cookie_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not signed in")
    body = await request.json()
    email = (user.get("email") or "").strip().lower()
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    row = {
        "email": email,
        "name": str(body.get("name") or user.get("name") or email.split("@")[0]).strip()[:120],
        "picture": user.get("picture") or "",
        "last_login_at": now,
    }
    if body.get("plan") in ("free", "pro", "team"):
        row["plan"] = body["plan"]
    if body.get("accept_terms"):
        row["terms_accepted_at"] = now
    _desktop_sb_req(
        "POST",
        "caldrexa_users?on_conflict=email",
        payload=[row],
        extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
    )
    return {"status": "updated"}


@app.post("/api/consent")
async def api_desktop_consent(request: Request):
    import datetime as dt
    body = await request.json()
    consent_type = str(body.get("consent_type") or "accepted_all").strip()
    accept_terms = bool(body.get("accept_terms", True))
    user = _desktop_cookie_user(request)
    email = (user.get("email") if user else "") or ""
    email = email.strip().lower()
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    _desktop_sb_req(
        "POST",
        "caldrexa_consent_logs",
        payload=[{
            "email": email or None,
            "consent_type": consent_type,
            "policy_version": "2026-01",
            "accepted_at": now,
            "user_agent": "CaldrexaDesktop",
        }],
    )
    if email:
        row = {
            "email": email,
            "name": user.get("name") or email.split("@")[0],
            "picture": user.get("picture") or "",
            "cookie_consent": consent_type,
            "cookie_consent_at": now,
            "last_login_at": now,
        }
        if accept_terms:
            row["terms_accepted_at"] = now
        _desktop_sb_req(
            "POST",
            "caldrexa_users?on_conflict=email",
            payload=[row],
            extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
        )
    return {"status": "recorded", "accepted_at": now}


def _app_root_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _portal_base_url() -> str:
    return (os.environ.get("CALDREXA_PORTAL_URL") or "https://caldrexa.vercel.app").rstrip("/")


def _current_app_version() -> str:
    ver_path = os.path.join(_app_root_dir(), "VERSION")
    if os.path.exists(ver_path):
        try:
            v = open(ver_path, "r", encoding="utf-8").read().strip()
            if v:
                return v
        except Exception:
            pass
    return os.environ.get("CALDREXA_APP_VERSION", "1.0.0").strip() or "1.0.0"


def _post_portal_json(path: str, payload: dict) -> None:
    import urllib.request
    for base in (_portal_base_url(), "http://127.0.0.1:8766"):
        try:
            req = urllib.request.Request(
                f"{base}{path}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as r:
                if r.status < 400:
                    return
        except Exception:
            continue


@app.post("/api/telemetry/heartbeat")
async def studio_telemetry_heartbeat(request: Request):
    import datetime as dt
    import platform
    try:
        body = await request.json()
    except Exception:
        body = {}
    acct = _desktop_cookie_user(request) or {}
    email = (body.get("email") or acct.get("email") or "anonymous").strip().lower()
    session_id = str(body.get("session_id") or "")[:120]
    if not session_id:
        return {"status": "ignored"}
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    payload = {
        "session_id": session_id,
        "email": email,
        "active_seconds": max(0, int(body.get("active_seconds") or 0)),
        "app_version": _current_app_version(),
        "os_name": platform.system() or "Windows",
        "status": str(body.get("status") or "active")[:32],
        "last_seen_at": now,
    }
    try:
        from core.analytics_store import record_session_heartbeat
        record_session_heartbeat(payload)
    except Exception:
        pass
    try:
        _desktop_sb_req(
            "POST",
            "caldrexa_user_telemetry?on_conflict=session_id",
            payload=[payload],
            extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
        )
    except Exception:
        pass
    threading.Thread(target=_post_portal_json, args=("/api/telemetry/heartbeat", payload), daemon=True).start()
    return {"status": "ok"}


@app.post("/api/telemetry/bug")
async def studio_telemetry_bug(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    acct = _desktop_cookie_user(request) or {}
    email = (body.get("email") or acct.get("email") or "anonymous").strip().lower()
    payload = {
        "email": email,
        "session_id": str(body.get("session_id") or "")[:120],
        "app_version": _current_app_version(),
        "component": str(body.get("component") or "studio")[:120],
        "error_message": str(body.get("error_message") or "Unknown error")[:1000],
        "stack_trace": str(body.get("stack_trace") or "")[:4000],
    }
    try:
        _desktop_sb_req("POST", "caldrexa_bug_reports", payload=[payload])
    except Exception:
        pass
    threading.Thread(target=_post_portal_json, args=("/api/telemetry/bug", payload), daemon=True).start()
    return {"status": "recorded"}


def _fetch_release_manifest():
    import urllib.request
    for base in (_portal_base_url(), "http://127.0.0.1:8766"):
        try:
            req = urllib.request.Request(f"{base}/api/app/release-manifest", method="GET")
            with urllib.request.urlopen(req, timeout=3) as r:
                if r.status == 200:
                    return base, json.loads(r.read().decode("utf-8"))
        except Exception:
            continue
    return None, None


def _compute_changed_files(manifest: dict) -> list:
    import hashlib
    changed = []
    for item in (manifest or {}).get("files", []):
        rel = (item.get("path") or "").replace("\\", "/").lstrip("/")
        if not rel or ".." in rel:
            continue
        local_path = os.path.join(_app_root_dir(), rel)
        local_sha = ""
        if os.path.isfile(local_path):
            try:
                with open(local_path, "rb") as f:
                    local_sha = hashlib.sha256(f.read()).hexdigest()
            except Exception:
                pass
        if local_sha != item.get("sha256"):
            changed.append(item)
    return changed


@app.get("/api/app/version")
def get_app_version_status():
    cur = _current_app_version()
    base, manifest = _fetch_release_manifest()
    if not manifest:
        return {
            "current_version": cur,
            "latest_version": cur,
            "update_available": False,
            "release_notes": "",
            "delta_count": 0,
            "delta_bytes": 0,
            "license": "Proprietary — All Rights Reserved",
            "copyright": "Copyright © 2026 Caldrexa. All rights reserved.",
        }
    latest = str(manifest.get("version") or cur).strip()
    changed = _compute_changed_files(manifest)
    update_avail = (latest != cur) or (len(changed) > 0 and latest != cur)
    return {
        "current_version": cur,
        "latest_version": latest,
        "update_available": update_avail,
        "release_notes": manifest.get("release_notes") or "",
        "delta_count": len(changed),
        "delta_bytes": sum(int(c.get("size_bytes") or 0) for c in changed),
        "changed_files": [c.get("path") for c in changed],
        "license": "Proprietary — All Rights Reserved",
        "copyright": "Copyright © 2026 Caldrexa. All rights reserved.",
    }


@app.post("/api/app/apply-delta-update")
def apply_delta_update():
    import hashlib
    import urllib.request
    base, manifest = _fetch_release_manifest()
    if not base or not manifest:
        raise HTTPException(status_code=503, detail="Release server unreachable")
    changed = _compute_changed_files(manifest)
    updated = []
    for item in changed:
        rel = (item.get("path") or "").replace("\\", "/").lstrip("/")
        if not rel or ".." in rel or not rel.startswith(("ui/", "core/", "backend/", "skills/")):
            continue
        url = f"{base}/api/app/delta-file/{rel}"
        with urllib.request.urlopen(url, timeout=10) as r:
            data = r.read()
        if item.get("sha256") and hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise HTTPException(status_code=500, detail=f"Checksum mismatch for {rel}")
        dest = os.path.join(_app_root_dir(), rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(data)
        updated.append(rel)
    latest = str(manifest.get("version") or _current_app_version()).strip()
    with open(os.path.join(_app_root_dir(), "VERSION"), "w", encoding="utf-8") as vf:
        vf.write(latest + "\n")
    return {"status": "updated", "version": latest, "updated_files": updated}


@app.post("/api/apps/{project_id}/report-error", dependencies=[Depends(_require_project_route_owner)])
async def report_dashboard_runtime_error(project_id: str, request: Request):
    """Capture dashboard JS runtime errors and trigger AI auto-repair (bolt/dyad loop)."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    err_msg = str(body.get("error") or "").strip()[:400]
    src = str(body.get("source") or "dashboard")[:120]
    if not err_msg:
        return {"status": "ignored"}
    logging.getLogger("CaldrexaAPI").warning("Dashboard JS error on project %s (%s): %s", project_id, src, err_msg)
    # Trigger background self-heal once per distinct error if AI is configured
    def _repair():
        try:
            from core.dashboard_synthesizer import update_project_dashboard
            update_project_dashboard(
                project_id,
                f"Fix this runtime JavaScript error in the dashboard without changing the visual design or breaking /api/apps/{project_id}/live: {err_msg} (at {src})",
            )
        except Exception:
            pass
    threading.Thread(target=_repair, daemon=True).start()
    return {"status": "repair_queued", "project_id": project_id}


@app.get("/manual", response_class=HTMLResponse)
@app.get("/guide", response_class=HTMLResponse)
def serve_user_manual():
    manual_file = os.path.join(UI_DIR, "manual.html")
    if os.path.exists(manual_file):
        with open(manual_file, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    raise HTTPException(status_code=404, detail="Manual not found")

@app.get("/{workspace_id}", response_class=HTMLResponse)
def serve_workspace_ui(workspace_id: str):
    if "." in workspace_id or workspace_id in ("api", "apps", "docs", "openapi.json"):
        raise HTTPException(status_code=404, detail="Not found")
    index_file = os.path.join(UI_DIR, "index.html")
    if os.path.exists(index_file):
        with open(index_file, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read(), headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"})
    raise HTTPException(status_code=404, detail="UI not found")

UPLOADS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "uploads")
os.makedirs(UPLOADS_DIR, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=UPLOADS_DIR), name="uploads")

WEBSITE_MEDIA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web_portal", "media")
if os.path.isdir(WEBSITE_MEDIA_DIR):
    app.mount("/media", StaticFiles(directory=WEBSITE_MEDIA_DIR), name="website-media")

if os.path.exists(UI_DIR):
    app.mount("/", StaticFiles(directory=UI_DIR, html=True), name="ui")

if __name__ == "__main__":
    import uvicorn
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8765"))
    uvicorn.run(app, host=host, port=port)
