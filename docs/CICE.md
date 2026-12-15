# Caldrexa Intelligence & Control Engine

CICE is the control-plane facade for workflow validation, durable submission,
execution inspection, cancellation/resume, provenance, and audit records. It
uses the existing SQLite/WAL `JobStore`, so queued work survives an API
restart and remains compatible with the existing worker and n8n-shaped graph
envelope.

## API surface

All endpoints are subject to the configured API token. Stable versioned aliases
are available under `/api/v1/cice`; the unversioned `/api/cice` routes remain
for backwards compatibility:

- `GET /api/cice/health` — database-backed engine health.
- `GET /api/cice/metrics` — live queue/run counts and pending age from SQLite.
- `POST /api/cice/validate` — validates node IDs, endpoints, and DAG cycles.
- `GET /api/cice/run/{run_id}` — durable run status plus lineage records.
- `GET /api/cice/run/{run_id}/lineage` — input/output digest records.
- `GET /api/cice/audit?run_id=...` — control-plane audit records.

Metrics include registered worker heartbeats and healthy/stale counts, plus
measured host CPU, memory, process memory, and disk usage when `psutil` is
available. GPU utilization and memory are reported from `nvidia-smi` when an
NVIDIA device and utility are present; otherwise GPU state is explicitly
reported as unavailable.
- `POST /api/cice/run/{run_id}/pause` and `/resume` — safe-boundary run control.

The standard `/api/jobs/run/*` endpoints remain the queue control API. CICE
does not claim an execution succeeded when a node fails; the stored status is
the source of truth.

Each job accepts a bounded priority from `-100` to `100`; higher-priority
queued jobs are claimed first, with creation time as the stable tie-breaker.

## Provenance model

Lineage stores SHA-256 digests, Python type names, node IDs, run IDs, serialized
input/output sizes, structural schema metadata, and execution metadata. It
intentionally stores references and hashes rather than copying
large raster/vector payloads. Consumers that need reproducibility should retain
the source artifact at the location recorded by the node output and preserve
the workflow JSON and environment lockfile alongside the run record.

## Release gates

The repository must pass the automated suite before release. The suite covers
workflow validation, queue state transitions, node contracts, geospatial
processing, API behavior, security boundaries, and CICE records. Load and
external-provider benchmarks must be run in the deployment environment; local
unit-test success is not evidence for 1, 100, or 1,000 concurrent workflow
targets.

Run the submission benchmark to produce local evidence:

```powershell
python scripts/benchmark_cice.py --submissions 10,100,1000
```

It reports submission latency, throughput, unique run IDs, and durable queue
depth. It does not execute external providers or claim worker throughput.

Create and verify a consistent execution-state backup:

```powershell
python scripts/backup_caldrexa.py --output .\backups\caldrexa-jobs.db
python scripts/backup_caldrexa.py --verify .\backups\caldrexa-jobs.db
```

Keep backups outside the source checkout, protect them as sensitive workflow
metadata, and rehearse restoration in an isolated environment before release.

## Security gate

Run `python scripts/security_audit.py` in an environment with `pip-audit`
installed. The repository scanner checks tracked text files for high-confidence
committed secrets, and `pip-audit` checks the pinned runtime requirements. The
CI workflow runs both checks and the test suite on pushes and pull requests.

External API integrations can opt into the thread-safe `CircuitBreaker` in
`core.api_client`: repeated transient failures open the circuit for a bounded
cooldown, preventing a provider outage from consuming all worker capacity.

User/LLM Python nodes also pass through the static policy in
`core.code_sandbox`, which rejects process spawning, dangerous imports, and
destructive OS calls before execution. This is a defense-in-depth policy; a
multi-tenant deployment must still isolate custom code at the worker/container
boundary.

Deployment control roles use `CALDREXA_API_ROLE` for the primary token, or
`CALDREXA_ROLE_TOKENS` as a JSON object mapping `viewer`, `operator`, and
`admin` to token arrays. Read-only inspection is available to viewers;
submission, pause, resume, retry, and cancellation require operator or admin
access. Tokens are compared but never written to audit records.

Queue admission is bounded with `CALDREXA_MAX_QUEUE_DEPTH` (0 disables the
limit) and `CALDREXA_MAX_NODES_PER_RUN` (default 10,000). Rejected submissions
return a validation error instead of allowing unbounded resource growth.

Durable job logs pass through centralized redaction for bearer credentials and
common query/body secret fields before being written to SQLite.

Run `python scripts/maintenance.py --retention-days 30 --max-rows 1000000`
from a scheduler to prune old job logs, lineage, and audit records while
preserving workflow results and artifacts.

Known limitation: full production release gates still require deployment-
environment stress testing, security scanning, backup/restore rehearsal, and
external-provider failure simulations; therefore this repository should not
be represented as having passed every production gate in the pasted
specification solely from local tests.
