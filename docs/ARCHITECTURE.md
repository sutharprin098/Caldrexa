# Caldrexa production architecture

## Runtime topology

```text
Studio / API clients
        |
        v
FastAPI control plane
  |-- authentication, RBAC, CICE APIs, telemetry
  |-- legacy compatibility routes
  |-- SQLite/WAL execution state (local mode)
  `-- Redis queue adapter (cloud mode)
        |
        v
Caldrexa workers
  |-- durable claim/heartbeat/recovery loop
  |-- node registry and standardized NodeResult contract
  |-- bounded external API client and circuit breakers
  `-- lineage, redacted logs, resource metrics
        |
        v
Artifacts / secrets vault / external geospatial providers
```

CICE is the control-plane facade in `core/cice.py`. It validates and
normalizes workflow graphs, submits durable runs, exposes pause/resume/cancel
control, records audit events, and stores lineage references and hashes. The
existing executor and node registry remain compatible with existing workflow
documents; workers execute jobs through the same durable `JobStore` contract.

## Reliability boundaries

- SQLite WAL is the local durable source of truth. Cloud deployments use the
  configured Redis queue for distributed claims and retain application state
  on persistent storage.
- Worker heartbeats identify stale claims; a later worker converts stale work
  into a truthful failed/retryable state.
- Queue depth and graph-node limits provide admission backpressure.
- External API calls have URL/SSRF policy, bounded response sizes, timeouts,
  retries, and provider circuit breakers.
- User/LLM Python is rejected by a static policy and must still run in an
  OS/container-isolated worker for multi-tenant deployments.

## Request and execution flow

1. The API authenticates the request and resolves its control role.
2. CICE normalizes and validates node IDs, edges, dependencies, and limits.
3. The queue persists the run and jobs before returning a run ID.
4. A worker claims an eligible job, executes its node, and records status,
   logs, output, resource telemetry, and lineage.
5. The control center reads durable status and live metrics; it never infers
   success from a client-side timer.

## Deployment shapes

- Self-hosted Docker Compose: API plus private package worker, shared
  persistent data volumes.
- Render: web service, background GIS worker, and private persistent Key Value
  queue; see `render.yaml` and `docs/DEPLOY.md`.
- Local desktop: API and worker can run in-process with the same CICE and node
  contracts.

