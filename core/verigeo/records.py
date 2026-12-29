# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Shared record types for the Caldrexa VeriGeo verification layer.

Every verifier (vector, raster, workflow) reports through these types so that
a single Spatial Verification Record (SVR) can be assembled for a run.

Severity semantics
------------------
info      informational fact about the data (never blocks)
warning   a scientific risk that is *recorded*; results remain usable
error     a scientific defect: the result must not be reported as valid unless
          a repair resolved it (``repaired=True``)

A repair is only ever applied when it preserves the meaning of the user's
request (``repair_class == "semantics_preserving"``).  Repairs that change the
requested method are reported as recommendations (``repair_class ==
"method_changing"``) and are applied only under an explicit policy.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

SEVERITIES = ("info", "warning", "error")


@dataclass
class Finding:
    check: str                      # stable id, e.g. "raster.nodata.undefined"
    severity: str                   # info | warning | error
    message: str                    # human readable, specific, with numbers
    evidence: Dict[str, Any] = field(default_factory=dict)
    repair: Optional[str] = None    # description of the repair applied or recommended
    repaired: bool = False
    repair_class: Optional[str] = None  # semantics_preserving | method_changing

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            raise ValueError(f"invalid severity {self.severity!r}")

    def to_dict(self) -> Dict[str, Any]:
        return _jsonable(asdict(self))


@dataclass
class VerificationReport:
    subject: str                                  # what was verified (path / layer / node id)
    kind: str                                     # raster | vector | workflow | alignment | ...
    findings: List[Finding] = field(default_factory=list)
    profile: Dict[str, Any] = field(default_factory=dict)
    repairs: List[Dict[str, Any]] = field(default_factory=list)

    def add(
        self,
        finding: Any,
        severity: Optional[str] = None,
        message: Optional[str] = None,
        evidence: Optional[Dict[str, Any]] = None,
        repair: Optional[str] = None,
        repaired: bool = False,
        repair_class: Optional[str] = None,
    ) -> Finding:
        if isinstance(finding, Finding):
            f_obj = finding
        else:
            f_obj = Finding(
                check=str(finding),
                severity=str(severity or "info"),
                message=str(message or ""),
                evidence=dict(evidence) if isinstance(evidence, dict) else {},
                repair=repair,
                repaired=bool(repaired),
                repair_class=repair_class,
            )
        self.findings.append(f_obj)
        return f_obj

    @property
    def errors(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == "error" and not f.repaired]

    @property
    def warnings(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == "warning"]

    @property
    def ok(self) -> bool:
        """True when no unresolved scientific error remains."""
        return not self.errors

    def merge(self, other: "VerificationReport") -> "VerificationReport":
        self.findings.extend(other.findings)
        self.repairs.extend(other.repairs)
        return self

    def to_dict(self) -> Dict[str, Any]:
        sci_verified = bool(self.profile.get("scientifically_verified", False))
        acc_status = self.profile.get("accuracy_status") or ("structural_checks_only" if self.ok and not sci_verified else ("verified_against_ground_truth" if sci_verified else "verification_failed"))
        return _jsonable({
            "subject": self.subject,
            "kind": self.kind,
            "ok": self.ok,
            "scientifically_verified": sci_verified,
            "structural_checks_only": bool(self.ok and not sci_verified),
            "accuracy_status": acc_status,
            "n_errors": len(self.errors),
            "n_warnings": len(self.warnings),
            "findings": [f.to_dict() for f in self.findings],
            "profile": self.profile,
            "repairs": self.repairs,
        })


def _jsonable(obj: Any) -> Any:
    """Convert numpy / pathlib / datetime values to JSON-safe python values."""
    try:
        import numpy as np  # local import: keep module importable without numpy
    except Exception:  # pragma: no cover
        np = None
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in obj]
    if np is not None:
        if isinstance(obj, np.generic):
            return _jsonable(obj.item())
        if isinstance(obj, np.ndarray):
            return _jsonable(obj.tolist())
    if isinstance(obj, float):
        if obj != obj or obj in (float("inf"), float("-inf")):
            return None
        return obj
    if isinstance(obj, (_dt.datetime, _dt.date)):
        return obj.isoformat()
    if hasattr(obj, "__fspath__"):
        return str(obj)
    if isinstance(obj, (str, int, bool)) or obj is None:
        return obj
    return str(obj)


def canonical_digest(payload: Any) -> str:
    """SHA-256 of a canonical JSON encoding (audit digest, not a signature)."""
    return hashlib.sha256(
        json.dumps(_jsonable(payload), sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def file_digest(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()
