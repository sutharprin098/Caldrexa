# Node input/output contracts

Every registered node derives from `core.nodes.base.BaseNode` and exposes a
schema through `NodeRegistry.get_catalog(include_extended=True)` and
`GET /api/nodes/catalog?extended=true`.

## Static contract

Each node declares:

- `node_type`, `typeVersion`, title, category, and worker tag.
- Named `inputs` and `outputs`, each with a `PortType` (`raster`, `vector`,
  `image`, `model`, `json`, `text`, or `any`) and required flag.
- `config_schema`, containing typed UI/runtime fields and bounded options.
- Retry and continue-on-failure policy exposed in the catalog schema.

The graph validator rejects duplicate IDs, missing endpoints, invalid node
types, cycles, and dependency violations before a run is persisted.

## Runtime contract

```python
NodeResult(
    status="success" | "failed",
    outputs={"named_output": value},
    items=[{"json": value}],
    items_by_output={"named_output": [{"json": value}]},
    preview={...},
    metrics={...},
    summary="human-readable result",
    error=None,
)
```

The worker passes every node an `ExecutionContext` containing the job ID, run
ID, node ID, work directory, cancellation check, structured logging callback,
and execution metadata. Legacy nodes that return ordinary dictionaries are
normalized at the worker boundary so existing workflows remain compatible.

## Provenance requirements

For each executed node, the worker/CICE records the run and node IDs, input
and output SHA-256 digests, Python type names, serialized byte sizes,
structural schemas, timestamps, status metadata, and artifact references when
provided by the node. Large raster/vector payloads are referenced and hashed;
they are not duplicated into the lineage database.

## Compatibility and validation

Fan-in uses `merge_input_values` and preserves feature collections and dataset
references instead of silently dropping earlier inputs. User/LLM Python nodes
must pass the static code policy before compilation, and external API nodes use
the bounded SSRF-safe HTTP client with timeout, response-size, retry, and
circuit-breaker controls.

For the live catalog and exact node-specific fields, query:

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/nodes/catalog?extended=true
```

