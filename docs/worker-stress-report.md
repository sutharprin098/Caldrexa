# CICE end-to-end worker stress benchmark

Date: 2026-12-14 (Asia/Calcutta)  
Commands: `python scripts/stress_workers.py --submissions 10,100 --workers 4 --timeout 120` and `python scripts/stress_workers.py --submissions 1000 --workers 4 --timeout 600`  
Environment: local Windows development host; SQLite queue; four worker
threads; one manual trigger node per run.

| submissions | workers | elapsed seconds | completed | failed | unfinished | workflows/sec |
|---:|---:|---:|---:|---:|---:|---:|
| 10 | 4 | 6.9439 | 10 | 0 | 0 | 1.44 |
| 100 | 4 | 43.0264 | 100 | 0 | 0 | 2.32 |
| 1,000 | 4 | 422.5959 | 1,000 | 0 | 0 | 2.37 |

This verifies end-to-end local queue execution and truthful terminal status for
the tested workload. The 1,000-row run used four workers, not 1,000 workers;
it is not evidence for remote Redis throughput, GPU workloads, or external-provider
latency. The benchmark also exposed and fixed a process-global stdout/stderr
redirection race in concurrent workers; output redirection is now serialized at
the boundary.
