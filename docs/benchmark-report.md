# CICE submission benchmark

Date: 2026-12-14 (Asia/Calcutta)  
Command: `python scripts/benchmark_cice.py --submissions 10,100,1000 --workers 32`  
Environment: local Windows development host; SQLite queue; submissions only;
workers did not execute the queued nodes.

| submissions | elapsed seconds | submissions/sec | unique run IDs | queue depth after batch |
|---:|---:|---:|---:|---:|
| 10 | 0.5773 | 17.32 | 10 | 10 |
| 100 | 3.6835 | 27.15 | 100 | 110 |
| 1,000 | 37.0690 | 26.98 | 1,000 | 1,110 |

These results demonstrate durable submission behavior and unique IDs for this
local configuration. They do not establish end-to-end workflow throughput,
worker capacity, geospatial processing performance, or cloud scalability.
Those require deployment-specific runs with workers executing representative
workflows and recording latency, memory, failure rate, recovery time, and queue
depth under load.
