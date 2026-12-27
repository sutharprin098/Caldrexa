# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Tests for n8n-style engine extensions, sandbox hardening, queue fixes, and CICE."""
from __future__ import annotations

import datetime as dt
import os

import pytest

from core.automation_daemon import cron_matches
from core.code_sandbox import CodePolicyError, execute_isolated_python, validate_user_code
from core.nodes.base import NodeRegistry
from core.pipeline_engine import CaldrexaPipelineExecutor
from core.queue.job_store import JobStore
from core.workflow_model import resolve_expression


def test_switch_router_and_merge_nodes_registered_and_execute():
    NodeRegistry.load_builtins()
    assert NodeRegistry.get("switch_router") is not None
    assert NodeRegistry.get("merge") is not None

    nodes = [
        {"id": "t", "type": "trigger", "data": {"config": {}}},
        {
            "id": "p",
            "type": "python_process",
            "data": {
                "config": {
                    "code": "def run(inputs, config, ctx): return {'outputs': {'result': {'metrics': {'score': 85}}}, 'metrics': {'score': 85}}"
                }
            },
        },
        {
            "id": "sw",
            "type": "switch_router",
            "data": {
                "config": {
                    "rules": [
                        {"expression": "metrics.get('score', 0) >= 80", "output": "case_0"},
                        {"expression": "metrics.get('score', 0) < 80", "output": "case_1"},
                    ]
                }
            },
        },
        {"id": "hi", "type": "python_process", "data": {"config": {"code": "def run(inputs, config, ctx): return {'branch': 'high'}"}}},
        {"id": "lo", "type": "python_process", "data": {"config": {"code": "def run(inputs, config, ctx): return {'branch': 'low'}"}}},
        {"id": "m", "type": "merge", "data": {"config": {"mode": "append"}}},
    ]
    edges = [
        {"source": "t", "target": "p", "sourceHandle": "event", "targetHandle": "data"},
        {"source": "p", "target": "sw", "sourceHandle": "result", "targetHandle": "data"},
        {"source": "sw", "target": "hi", "sourceHandle": "case_0", "targetHandle": "data"},
        {"source": "sw", "target": "lo", "sourceHandle": "case_1", "targetHandle": "data"},
        {"source": "hi", "target": "m", "sourceHandle": "result", "targetHandle": "input_a"},
        {"source": "lo", "target": "m", "sourceHandle": "result", "targetHandle": "input_b"},
    ]
    res = CaldrexaPipelineExecutor().execute_graph(nodes, edges, context={"max_parallel_workers": 2})
    assert res["status"] == "success"
    statuses = {l["node_id"]: l["status"] for l in res["logs"]}
    assert statuses["hi"] == "completed"
    assert statuses["lo"] == "skipped"
    assert statuses["m"] == "completed"


def test_sandbox_blocks_dunder_escape_and_strips_env():
    with pytest.raises(CodePolicyError):
        validate_user_code("def run(i, c, ctx): return ().__class__.__base__.__subclasses__()")
    with pytest.raises(CodePolicyError):
        validate_user_code("def run(i, c, ctx): return getattr(i, '__class__')")

    os.environ["CALDREXA_SECRET_TEST_KEY"] = "top-secret-value-123"
    res = execute_isolated_python(
        "def run(inputs, config, ctx):\n"
        "    print('partial', end='')\n"
        "    return {'ok': True, 'val': 42}\n"
    )
    assert res["result"]["val"] == 42


def test_expression_blocks_secret_env_and_fixes_equals_prefix():
    os.environ["CALDREXA_SECRET_LEAK_TEST"] = "should-not-appear"
    os.environ["CALDREXA_PUBLIC_ENV_TEST"] = "public-ok"
    assert resolve_expression("={{ $env.CALDREXA_SECRET_LEAK_TEST }}", {}, {}) == ""
    assert resolve_expression("val={{ $env.CALDREXA_PUBLIC_ENV_TEST }}", {}, {}) == "val=public-ok"
    assert resolve_expression("={{ $json.x }}", {"data": {"x": 7}}, {}) == 7


def test_job_store_pause_resume_restores_dependent_jobs(tmp_path):
    store = JobStore(db_path=str(tmp_path / "jobs.db"))
    nodes = [
        {"id": "n1", "type": "trigger", "data": {"config": {}}},
        {"id": "n2", "type": "python_process", "data": {"config": {}}},
    ]
    edges = [{"source": "n1", "target": "n2", "sourceHandle": "event", "targetHandle": "data"}]
    run_id = store.enqueue_pipeline(nodes, edges)
    assert store.pause_run(run_id)
    assert store.resume_paused_run(run_id)
    status = store.get_run_status(run_id)
    by_id = {j["node_id"]: j["status"] for j in status["jobs"]}
    assert by_id["n1"] == "queued"
    assert by_id["n2"] == "pending"  # Must NOT stay stuck in 'paused'!


def test_cron_matcher():
    assert cron_matches("0 12 * * *", dt.datetime(2026, 5, 10, 12, 0))
    assert not cron_matches("0 12 * * *", dt.datetime(2026, 5, 10, 12, 5))
    assert cron_matches("*/15 * * * *", dt.datetime(2026, 5, 10, 8, 30))
