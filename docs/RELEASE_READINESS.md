# Caldrexa release-readiness record

This document is an evidence register, not a production certification. A gate
is marked complete only when the repository or a recorded deployment run proves
it.

## Delivered artifacts

> See also the comprehensive autonomous platform transformation report: [`docs/AUTONOMOUS_PLATFORM_AUDIT_AND_READINESS_REPORT.md`](AUTONOMOUS_PLATFORM_AUDIT_AND_READINESS_REPORT.md).

| Area | Evidence | State |
|---|---|---|
| Native control engine | [`core/cice.py`](../core/cice.py) | implemented |
| Durable queue and worker | [`core/queue/job_store.py`](../core/queue/job_store.py), [`core/queue/worker.py`](../core/queue/worker.py) | implemented |
| Control APIs | `/api/v1/cice/*` plus compatibility routes in `backend/server.py` | implemented |
| Control Center | CICE panel in [`ui/index.html`](../ui/index.html) | implemented |
| Node contracts | `core/nodes/base.py` and `/api/nodes/catalog` | implemented |
| Data lineage | CICE SHA-256 lineage records and worker ingestion | implemented |
| Backup/restore | [`scripts/backup_caldrexa.py`](../scripts/backup_caldrexa.py) | implemented and tested |
| Security gate | [`scripts/security_audit.py`](../scripts/security_audit.py), [`core/code_sandbox.py`](../core/code_sandbox.py) | implemented; deployment scan pending |
| Security audit record | [`docs/security-audit-report.md`](security-audit-report.md) | local scan passed |
| Benchmark harness | [`scripts/benchmark_cice.py`](../scripts/benchmark_cice.py) | implemented |
| Benchmark report | [`docs/benchmark-report.md`](benchmark-report.md) | local submission evidence |
| Worker stress report | [`docs/worker-stress-report.md`](worker-stress-report.md) | local 10/100 execution evidence |
| Deployment | `Dockerfile`, `docker-compose.yml`, `render.yaml`, `docs/DEPLOY.md` | configured |
| Architecture reference | [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) | delivered |
| Database schema/migrations | [`docs/DATABASE.md`](DATABASE.md) | delivered |
| Node input/output specifications | [`docs/NODE_CONTRACTS.md`](NODE_CONTRACTS.md) | delivered |

## Verification record

- **Current branch audit (2026-12-30, `refactor/unified-autonomous-platform`)**: full repository suite passed (**252 passed, 2 warnings, 17 subtests passed in 318.30s**); compileall and copyright checks pass. The live connector test used an ephemeral allowlist of its named public provider hosts because of this environment's resolver policy. `pip-audit` found Pillow 13.0.0 / CVE-2026-137940; the advisory currently lists no patched version. GitHub Actions did not start because the account is locked due to billing. The browser E2E verified API metric fidelity and dashboard rendering separately; visible metric rendering remains unverified. See [`FINAL_AUDIT_2026-12-29.md`](FINAL_AUDIT_2026-12-29.md) for scope and release gates.
- **Latest full automated suite (2026-12-27, `feat/autonomous-geospatial-platform`)**: **230 passed, 2 warnings, 17 subtests passed in 392.17s** (0 failures, exit 0); `compileall`, `scripts/check_copyright.py`, and `scripts/security_audit.py --skip-dependencies` all passed. See [`AUTONOMOUS_PLATFORM_AUDIT_AND_READINESS_REPORT.md`](AUTONOMOUS_PLATFORM_AUDIT_AND_READINESS_REPORT.md) for all 7 live production validation benchmarks (97/100 unseen multilingual prompts, 30/30 surgical edits with 0 preservation violations, 30-node DAG in 6.328s, 99.82% VeriGeo ground-truth accuracy, 99.69% COG bytes avoided, Playwright E2E 0 errors, and 50-cycle soak with +0.04 MB RSS drift).
- Prior automated suite: **114 passed, 7 subtests passed** (local run on 2026-12-14).
- Local CICE submission benchmark: 10, 100, and 1,000 submissions completed
  with unique run IDs; see [`benchmark-report.md`](benchmark-report.md).
- Local end-to-end worker benchmark: 10, 100, and 1,000 workflows completed
  with four workers and zero failures; see [`worker-stress-report.md`](worker-stress-report.md).
- Queue admission limits and oversized-graph rejection: tested.
- Local tracked-file secret scan: passed.
- `pip-audit 2.10.1`: no known vulnerabilities found; see
  [`security-audit-report.md`](security-audit-report.md).
- CI includes Docker builds for the API, GIS worker, and package-worker
  images; the development host does not have Docker, so those CI gates remain
  deployment-environment evidence rather than local evidence.
- Backup, integrity verification, and isolated restore: tested.
- Static Python policy, circuit breaker, priority queue, and pause/resume:
  tested.
- Provider connection failure simulation: circuit opens after repeated failures
  and rejects subsequent calls during cooldown.
- Local LLM gateway timeout/connection failures are normalized into truthful
  provider errors and covered by regression tests.
- Stale claimed-job recovery after a simulated worker crash: tested.
- Database outage health degradation and corrupted-backup rejection: tested.
- Worker lineage now captures bounded per-node CPU, process memory, host memory,
  and disk snapshots when `psutil` is available; a live smoke execution verified
  the metadata is persisted.
- Local Studio submissions route through CICE; Redis deployments preserve the
  remote queue adapter contract.

## Release gates still required

These cannot be proven from the local test suite and must be run against the
target deployment before declaring production-ready:

1. Execute representative geospatial workflows at 10/100/1,000 concurrent
   *worker executions*, recording throughput, latency, RAM, CPU/GPU, disk,
   failures, queue depth, and recovery time.
2. Simulate provider timeouts, HTTP 429/5xx responses, database outage,
   worker termination, corrupted output, and network partition; verify safe
   retry, circuit opening, recovery, and truthful failure status.
3. Run `pip-audit` and container/dependency scanning in CI and retain the
   output for the release commit.
4. Rehearse backup restoration on the deployment image, including project
   metadata, artifacts, secrets-vault recovery procedure, and rollback.
5. Validate authentication, RBAC/approval policy, tenant isolation, SSRF,
   path traversal, prompt injection, resource quotas, and destructive-action
   authorization with a security test environment.
6. Confirm live telemetry in the deployed Control Center and verify graceful
   shutdown/restart with queued and running jobs.

## Rollback procedure

1. Stop new submissions at the load balancer or API token boundary.
2. Drain or cancel active runs at safe checkpoints and record the run IDs.
3. Create a backup with `scripts/backup_caldrexa.py` and verify its integrity.
4. Deploy the previous immutable application image and compatible migrations.
5. Restore into an isolated database first; verify schema and representative
   run status before switching traffic.
6. Re-enable submissions and monitor `/api/cice/health`, `/api/cice/metrics`,
   worker logs, and failed-run rate.

## Known limitations

- The local benchmark measures SQLite submission throughput, not full worker
  or geospatial-processing throughput.
- Static code policy is defense in depth; untrusted multi-tenant custom code
  still requires OS/container isolation and a restrictive network policy.
- Cloud-provider availability, GPU scheduling, external data licensing, and
  credentials are deployment-specific and are not simulated by unit tests.
