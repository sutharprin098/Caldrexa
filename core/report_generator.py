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
import hashlib
import os
import tempfile
import time
import urllib.parse
from typing import Any, Dict, List, Optional


_PROVENANCE_FIELDS = {
    "source", "provider", "collection", "dataset", "item_id", "asset_id", "doi",
    "license", "license_url", "source_url", "download_url", "url", "retrieved_at",
    "datetime", "acquisition_date", "start_datetime", "end_datetime", "sha256",
    "size_bytes", "downloaded_bytes", "duration_seconds", "cache_hit", "crs",
    "resolution", "bbox", "bands", "units", "method", "algorithm", "formula",
}
_METHOD_FIELDS = {
    "analysis", "analysis_method", "method", "methodology", "algorithm", "formula",
    "index", "bands", "date_range", "datetime_range", "resolution", "units",
}
_PROVENANCE_IDENTIFIERS = {"source", "provider", "collection", "dataset", "item_id", "asset_id", "doi", "source_url"}


def _safe_public_url(value: Any) -> str:
    """Keep stable URL identity while dropping credentials and signed query data."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parts = urllib.parse.urlsplit(raw)
        if parts.scheme and parts.hostname:
            host = parts.hostname
            if parts.port:
                host = f"{host}:{parts.port}"
            return urllib.parse.urlunsplit((parts.scheme.lower(), host, parts.path, "", ""))[:1000]
        if parts.scheme:
            return f"{parts.scheme.lower()}://[local or opaque source omitted]"
    except (TypeError, ValueError):
        return "[redacted URL]"
    return raw[:1000]


def _safe_evidence_value(key: str, value: Any) -> Any:
    if key in {"source_url", "download_url", "url", "license_url"}:
        return _safe_public_url(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return str(value)[:1000] if isinstance(value, str) else value
    if isinstance(value, (list, tuple)):
        return [_safe_evidence_value(key, item) for item in list(value)[:32] if isinstance(item, (str, int, float, bool)) or item is None]
    return None


def _collect_provenance(value: Any, rows: List[Dict[str, Any]], seen: set[str], depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(value, dict):
        row: Dict[str, Any] = {}
        for key, item in value.items():
            normalized = str(key).lower()
            if normalized in _PROVENANCE_FIELDS:
                safe = _safe_evidence_value(normalized, item)
                if safe not in (None, "", []):
                    row[normalized] = safe
        if row and _PROVENANCE_IDENTIFIERS.intersection(row):
            signature = json.dumps(row, sort_keys=True, default=str)
            if signature not in seen and len(rows) < 100:
                seen.add(signature)
                rows.append(row)
        for item in value.values():
            if isinstance(item, (dict, list, tuple)):
                _collect_provenance(item, rows, seen, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in list(value)[:100]:
            if isinstance(item, (dict, list, tuple)):
                _collect_provenance(item, rows, seen, depth + 1)


def _methodology(flow: Dict[str, Any], run_results: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for node in flow.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        config = data.get("config") if isinstance(data.get("config"), dict) else {}
        parameters = node.get("parameters") if isinstance(node.get("parameters"), dict) else {}
        row: Dict[str, Any] = {
            "node_id": str(node.get("id") or ""),
            "title": str(data.get("title") or node.get("name") or node.get("id") or "Node")[:200],
            "node_type": str(node.get("type") or data.get("node_type") or "unknown")[:100],
        }
        for key in _METHOD_FIELDS:
            val = config.get(key, parameters.get(key))
            if val is not None and val != "":
                row[key] = _safe_evidence_value(key, val)
        code = config.get("code") or config.get("generated_code")
        if isinstance(code, str) and code.strip():
            row["code_sha256"] = hashlib.sha256(code.encode("utf-8")).hexdigest()
            row["code_bytes"] = len(code.encode("utf-8"))
        items.append(row)
    for node_id, result in run_results.items():
        if not isinstance(result, dict):
            continue
        method = result.get("analysis_method") or result.get("methodology") or result.get("algorithm")
        if method:
            items.append({"node_id": str(node_id), "observed_method": _safe_evidence_value("method", method)})
    return items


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
        methodology = _methodology(flow, run_results)
        provenance: List[Dict[str, Any]] = []
        provenance_seen: set[str] = set()
        _collect_provenance(flow, provenance, provenance_seen)
        _collect_provenance(run_results, provenance, provenance_seen)
        try:
            from core.secrets_vault import redact_secrets
        except Exception:
            redact_secrets = lambda value: value
        safe_flow = redact_secrets(flow)
        flow_digest = hashlib.sha256(
            json.dumps(safe_flow, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).hexdigest()
        reproducibility = {
            "project_id": str(project_id),
            "run_id": str(run_results.get("run_id") or "") if isinstance(run_results, dict) else "",
            "workflow_sha256": flow_digest,
            "workflow_node_count": len(flow.get("nodes") or []),
            "method_record_count": len(methodology),
            "provenance_record_count": len(provenance),
            "verification_record_count": len(verigeo_reports),
        }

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

        md_lines.extend(["", "## 2. Methodology and Reproducibility", ""])
        if methodology:
            md_lines.extend(["| Node | Operation | Recorded parameters |", "| :--- | :--- | :--- |"])
            for method in methodology:
                operation = method.get("observed_method") or method.get("methodology") or method.get("method") or method.get("algorithm") or method.get("formula") or method.get("index") or method.get("analysis") or method.get("node_type", "")
                params = {key: value for key, value in method.items() if key not in {"node_id", "title", "node_type", "observed_method"}}
                md_lines.append(
                    f"| `{method.get('node_id', '')}` {method.get('title', '')} | {json.dumps(operation, ensure_ascii=False, default=str)} | `{json.dumps(params, ensure_ascii=False, sort_keys=True, default=str)[:1000]}` |"
                )
        else:
            md_lines.append("No workflow methodology or processing parameters were recorded.")
        md_lines.extend([
            "",
            f"Workflow SHA-256: `{flow_digest}`; nodes: {reproducibility['workflow_node_count']}; "
            f"VeriGeo records: {reproducibility['verification_record_count']}.",
            "",
            "## 3. Data Provenance and Retrieval", "",
        ])
        if provenance:
            for record in provenance:
                md_lines.append("- " + "; ".join(f"**{key}:** `{value}`" for key, value in record.items()))
        else:
            md_lines.append("No source or retrieval provenance was present in the supplied workflow or run outputs.")

        md_lines.extend(["", "## 4. Observed Metrics", ""])
        if metrics:
            md_lines.extend(["| Metric | Value |", "| :--- | :--- |"])
            for k, v in metrics.items():
                md_lines.append(f"| `{k}` | `{v}` |")
        else:
            md_lines.append("No numeric or scalar metrics were reported by executed nodes.")

        md_lines.extend(["", "## 5. VeriGeo Scientific Verification Summary", ""])
        if verigeo_reports:
            for rep in verigeo_reports:
                subj = rep.get("subject") or rep.get("node_id") or "artifact"
                ok = rep.get("ok")
                errs = len(rep.get("errors") or [])
                warns = len(rep.get("warnings") or [])
                md_lines.append(f"- **`{subj}`**: ok=`{ok}`, unresolved_errors=`{errs}`, warnings=`{warns}`")
        else:
            md_lines.append("No VeriGeo verification records were attached.")

        md_lines.extend(["", "## 6. Uncertainty", ""])
        if uncertainty:
            md_lines.extend(f"- {item}" for item in uncertainty)
        else:
            md_lines.append("Uncertainty was not quantified in the supplied execution records.")
        md_lines.extend(["", "## 7. Limitations", ""])
        if limitations:
            md_lines.extend(f"- {item}" for item in limitations)
        else:
            md_lines.append("No limitations were supplied; this report does not infer independent scientific accuracy from execution success.")

        if artifacts:
            md_lines.extend(["", "## 8. Artifacts", ""])
            for art in dict.fromkeys(artifacts):
                md_lines.append(f"- `{art}`")

        if citations:
            md_lines.extend(["", "## 9. References (Live Retrieved)", ""])
            for c in citations:
                md_lines.append(
                    f"- {c.get('authors', 'Unknown')} ({c.get('year', 'n.d.')}). "
                    f"*{c.get('title', '')}*. {c.get('journal', '')} "
                    f"{('DOI: ' + c['doi']) if c.get('doi') else ''}".strip()
                )

        md_content = redact_secrets("\n".join(md_lines) + "\n")
        md_path = os.path.join(target_dir, "report.md")
        _atomic_write_text(md_path, md_content)

        json_path = os.path.join(target_dir, "report.json")
        json_content = json.dumps(
            {
                "project_id": project_id,
                "title": report_title,
                "generated_at": timestamp,
                "node_summaries": node_summaries,
                "methodology": methodology,
                "provenance": provenance,
                "reproducibility": reproducibility,
                "metrics": metrics,
                "artifacts": list(dict.fromkeys(artifacts)),
                "verigeo_reports": verigeo_reports,
                "citations": citations,
                "uncertainty": uncertainty,
                "limitations": limitations,
            },
            indent=2,
            default=str,
        )
        _atomic_write_text(json_path, redact_secrets(json_content))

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
        tex_lines.extend([r"\section{Methodology and Reproducibility}"])
        tex_lines.append(rf"Workflow SHA-256: \texttt{{{_latex_escape(flow_digest)}}}. Method records: {len(methodology)}. Provenance records: {len(provenance)}.")
        for method in methodology:
            operation = method.get("observed_method") or method.get("methodology") or method.get("method") or method.get("algorithm") or method.get("formula") or method.get("index") or method.get("analysis") or method.get("node_type", "")
            tex_lines.append(rf"\paragraph{{{_latex_escape(method.get('title') or method.get('node_id') or 'Node')}}} {_latex_escape(str(operation))}")
        tex_lines.append(r"\section{Data Provenance and Retrieval}")
        for record in provenance:
            rendered = "; ".join(f"{key}: {value}" for key, value in record.items())
            tex_lines.append(rf"\paragraph{{Source record}} {_latex_escape(rendered)}")
        tex_lines.append(r"\section{Uncertainty and Limitations}")
        for item in uncertainty + limitations:
            tex_lines.append(rf"\paragraph{{Evidence note}} {_latex_escape(str(item))}")
        if citations:
            tex_lines.append(r"\section{References}")
            for citation in citations:
                entry = f"{citation.get('authors', 'Unknown')} ({citation.get('year', 'n.d.')}). {citation.get('title', '')}. {citation.get('journal', '')}. DOI: {citation.get('doi', '')}"
                tex_lines.append(rf"\paragraph{{Reference}} {_latex_escape(entry)}")
        tex_lines.append(r"\end{document}")
        tex_path = os.path.join(target_dir, "report.tex")
        _atomic_write_text(tex_path, redact_secrets("\n".join(tex_lines) + "\n"))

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
