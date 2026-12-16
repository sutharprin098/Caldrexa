# Caldrexa state and migration reference

The local execution database is SQLite in WAL mode, created and migrated by
`core/queue/job_store.py`. CICE adds its records through
`core/cice.py`. Existing databases are migrated additively at startup; no
workflow or result rows are discarded by these migrations.

## Core tables

| Table | Purpose |
|---|---|
| `pipeline_runs` | One durable workflow execution, status, timestamps, context, and resume state. |
| `jobs` | One node execution, dependency JSON, priority, retry policy, claim state, result, and error. |
| `job_logs` | Timestamped redacted execution logs. |
| `workers` | Worker registration, tag, status, and heartbeat timestamp. |
| `alerts` | Durable execution and threshold alerts. |
| `cice_lineage` | Input/output digests, type/schema/size metadata, and transformation metadata. |
| `cice_audit` | Control-plane actions, actor, run reference, and JSON details. |

## Migration rules

- `jobs.priority` is added when absent and defaults to zero.
- Lineage byte-size and structural-schema columns are added when absent.
- New indexes are created with `IF NOT EXISTS`.
- Startup migration is transactional through the database connection
  context manager.

## Integrity and recovery

`JobStore.backup_to`, `verify_backup`, and `restore_backup` use SQLite backup
and `PRAGMA integrity_check`. Backups are restored to a distinct target and
verified again before use. Retention tooling prunes logs, lineage, and audit
records by age/count while preserving workflow results and artifacts.

Production deployments must place the database/artifacts on persistent
storage, back up the secrets-vault recovery material separately, and rehearse
restore against an isolated deployment image.

