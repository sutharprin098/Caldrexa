# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Architectural safeguard tests ensuring removed hardcoded templates and mocks never return."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace")


def test_removed_hardcoded_modules_stay_deleted():
    assert not (ROOT / "core" / "agents" / "prompt_to_flow.py").exists()
    assert not (ROOT / "core" / "scientific_burn_severity.py").exists()


def test_no_hardcoded_templates_or_mocks_in_core_backend_ui():
    forbidden = {
        "backend/server.py": ["final_mAP", "mAP_50", "28.6139, 77.2090", "GAS_AGENTS = ["],
        "core/api_registry.py": ["DEFAULT_SEED_APIS", "api_seed_usgs"],
        "core/scientific_literature.py": ["SCIENTIFIC_PAPERS_DATABASE"],
        "core/report_generator.py": ["Forest Fire Burn Severity Analysis", "caldrexa_burn_scar_polygons"],
        "core/automation_daemon.py": ["PASS-0001", "satellite_passes_processed"],
        "core/memory_store.py": ['("mumbai", "delhi", "pune"'],
        "core/web_search.py": ["_SEARCH_TRIGGERS"],
        "core/agent_orchestrator.py": ["dn_b10", "chandra", "gepang"],
        "core/agents/multi_agent_swarm.py": ["Drone Aerial Telemetry Streamer", "time.sleep(0.1)"],
        "core/nodes/pipeline_nodes.py": ["isAirportDash", "Passenger airplane viewed from above.", "core.ndvi_processing", "aircraft_type"],
        "ui/index.html": ["28.6139, 77.2090", "39.4699", "32.25", "Sample 1", "peak = round(max(scores) if scores else 0.72"],
        "ui/designer.html": ["const DASHBOARD_TEMPLATES ="],
    }
    for rel, needles in forbidden.items():
        text = _read(rel)
        for needle in needles:
            assert needle not in text, f"Forbidden hardcoded pattern {needle!r} reappeared in {rel}"
