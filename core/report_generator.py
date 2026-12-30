# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Dynamic, data-driven scientific report generator.

Generates Markdown and optional LaTeX reports strictly from actual workflow
execution outputs, metrics, artifacts, and VeriGeo Scientific Verification
Records (SVRs). Contains zero hardcoded domain templates or fabricated figures.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from typing import Any, Dict, List, Optional


def _atomic_write_text(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _latex_escape(text: str) -> str:
    repl = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    return "".join(repl.get(ch, ch) for ch in str(text))


class DynamicReportGenerator:
    """Build reproducible technical reports from real project execution records."""

    def __init__(self, exports_dir: Optional[str] = None):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.exports_dir = exports_dir or os.path.join(base_dir, "data", "exports")
        os.makedirs(self.exports_dir, exist_ok=True)

    def generate_report(
        self,
        project_id: str,
        flow: Optional[Dict[str, Any]] = None,
        run_results: Optional[Dict[str, Any]] = None,
        verigeo_reports: Optional[List[Dict[str, Any]]] = None,
        title: Optional[str] = None,
        citations: Optional[List[Dict[str, Any]]] = None,
        uncertainty: Optional[List[str]] = None,
        limitations: Optional[List[str]] = None,
        out_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Generate a dynamic Markdown & LaTeX report strictly from observed inputs."""
        flow = flow or {}
        run_results = run_results or {}
        verigeo_reports = verigeo_reports or []
        citations = citations or []
        uncertainty = uncertainty or []
        limitations = limitations or []

        report_title = (title or flow.get("title") or f"Caldrexa Project Report: {project_id}").strip()
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
        target_dir = out_dir or os.path.join(self.exports_dir, f"report_{project_id}")
        os.makedirs(target_dir, exist_ok=True)

        metrics: Dict[str, Any] = {}
        artifacts: List[str] = []
        node_summaries: List[Dict[str, Any]] = []

        for node_id, payload in (run_results.items() if isinstance(run_results, dict) else []):
            if not isinstance(payload, dict):
                continue
            status = payload.get("status", "unknown")
            node_metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
            for k, v in node_metrics.items():
                if v is not None:
                    metrics[f"{node_id}.{k}"] = v
            out = payload.get("outputs") if isinstance(payload.get("outputs"), dict) else {}
            for key in ("path", "file_path", "output_path", "raster_path", "geojson_path"):
                val = out.get(key) or payload.get(key)
                if isinstance(val, str) and val:
                    artifacts.append(val)
            node_summaries.append(
                {
                    "node_id": str(node_id),
                    "status": str(status),
                    "duration_ms": payload.get("duration_ms") or payload.get("execution_time_ms"),
                    "metric_count": len(node_metrics),
                }
            )

        md_lines = [
            f"# {report_title}",
            "",
            f"- **Project ID:** `{project_id}`",
            f"- **Generated:** {timestamp}",
            f"- **Nodes in Workflow:** {len(flow.get('nodes') or [])}",
            f"- **Observed Node Results:** {len(node_summaries)}",
            f"- **VeriGeo Verification Records:** {len(verigeo_reports)}",
            "",
            "## 1. Execution Summary",
            "",
        ]
        if node_summaries:
            md_lines.extend(
                [
                    "| Node ID | Status | Duration (ms) | Metrics |",
                    "| :--- | :--- | :---: | :---: |",
                ]
            )
            for ns in node_summaries:
                md_lines.append(
                    f"| `{ns['node_id']}` | `{ns['status']}` | {ns['duration_ms'] if ns['duration_ms'] is not None else '—'} | {ns['metric_count']} |"
                )
        else:
            md_lines.append("No executed node results were supplied for this report.")

        md_lines.extend(["", "## 2. Observed Metrics", ""])
        if metrics:
            md_lines.extend(["| Metric | Value |", "| :--- | :--- |"])
            for k, v in metrics.items():
                md_lines.append(f"| `{k}` | `{v}` |")
        else:
            md_lines.append("No numeric or scalar metrics were reported by executed nodes.")

        md_lines.extend(["", "## 3. VeriGeo Scientific Verification Summary", ""])
        if verigeo_reports:
            for rep in verigeo_reports:
                subj = rep.get("subject") or rep.get("node_id") or "artifact"
                ok = rep.get("ok")
                errs = len(rep.get("errors") or [])
                warns = len(rep.get("warnings") or [])
                md_lines.append(f"- **`{subj}`**: ok=`{ok}`, unresolved_errors=`{errs}`, warnings=`{warns}`")
        else:
            md_lines.append("No VeriGeo verification records were attached.")

        md_lines.extend(["", "## 4. Uncertainty", ""])
        if uncertainty:
            md_lines.extend(f"- {item}" for item in uncertainty)
        else:
            md_lines.append("Uncertainty was not quantified in the supplied execution records.")
        md_lines.extend(["", "## 5. Limitations and Reproducibility", ""])
        if limitations:
            md_lines.extend(f"- {item}" for item in limitations)
        else:
            md_lines.append("No limitations were supplied; this report does not infer independent scientific accuracy from execution success.")

        if artifacts:
            md_lines.extend(["", "## 4. Artifacts", ""])
            for art in dict.fromkeys(artifacts):
                md_lines.append(f"- `{art}`")

        if citations:
            md_lines.extend(["", "## 5. References (Live Retrieved)", ""])
            for c in citations:
                md_lines.append(
                    f"- {c.get('authors', 'Unknown')} ({c.get('year', 'n.d.')}). "
                    f"*{c.get('title', '')}*. {c.get('journal', '')} "
                    f"{('DOI: ' + c['doi']) if c.get('doi') else ''}".strip()
                )

        md_content = "\n".join(md_lines) + "\n"
        md_path = os.path.join(target_dir, "report.md")
        _atomic_write_text(md_path, md_content)

        json_path = os.path.join(target_dir, "report.json")
        _atomic_write_text(
            json_path,
            json.dumps(
                {
                    "project_id": project_id,
                    "title": report_title,
                    "generated_at": timestamp,
                    "node_summaries": node_summaries,
                    "metrics": metrics,
                    "artifacts": list(dict.fromkeys(artifacts)),
                    "verigeo_reports": verigeo_reports,
                    "citations": citations,
                    "uncertainty": uncertainty,
                    "limitations": limitations,
                },
                indent=2,
                default=str,
            ),
        )

        tex_lines = [
            "% Generated by Caldrexa Dynamic Report Generator",
            r"\documentclass[11pt]{article}",
            r"\usepackage{booktabs}",
            r"\begin{document}",
            rf"\title{{{_latex_escape(report_title)}}}",
            r"\author{Caldrexa Autonomous Geospatial Platform}",
            rf"\date{{{_latex_escape(timestamp)}}}",
            r"\maketitle",
            r"\section{Execution Summary}",
            rf"Workflow nodes: {len(flow.get('nodes') or [])}. Observed node results: {len(node_summaries)}. Verification records: {len(verigeo_reports)}.",
        ]
        if metrics:
            tex_lines.append(r"\section{Observed Metrics}")
            tex_lines.append(r"\begin{itemize}")
            for k, v in list(metrics.items())[:50]:
                tex_lines.append(rf"\item \texttt{{{_latex_escape(k)}}}: {_latex_escape(str(v))}")
            tex_lines.append(r"\end{itemize}")
        tex_lines.append(r"\end{document}")
        tex_path = os.path.join(target_dir, "report.tex")
        _atomic_write_text(tex_path, "\n".join(tex_lines) + "\n")

        return {
            "status": "success",
            "title": report_title,
            "report_markdown": md_path,
            "report_json": json_path,
            "report_latex": tex_path,
            "metrics_count": len(metrics),
            "verification_count": len(verigeo_reports),
        }


# Backward-compatible class alias without hardcoded burn-severity behavior.
ScientificReportGenerator = DynamicReportGenerator
