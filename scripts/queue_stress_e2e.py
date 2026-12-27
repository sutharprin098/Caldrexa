# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Real queue, local ingestion, concurrency and recovery checks."""
from __future__ import annotations
import csv, json, os, tempfile, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlparse
import requests
import psutil
import threading

BASE=os.environ.get("CALDREXA_TEST_URL","http://127.0.0.1:8877")
DASHBOARD_MODE=os.environ.get("CALDREXA_STRESS_DASHBOARD_MODE", "instant_no_ai")
S=requests.Session()

def run_once(flow, project, timeout=120):
    t=time.perf_counter(); r=S.post(BASE+"/api/jobs/run-pipeline",json={"nodes":flow[0],"edges":flow[1],"context":{"project_id":project,"mode":"stress"}},timeout=30)
    r.raise_for_status(); rid=r.json()["run_id"]
    end=time.time()+timeout
    while time.time()<end:
        state=S.get(BASE+f"/api/jobs/run/{rid}",timeout=30).json()
        if state.get("status") in {"completed","failed","cancelled"}:
            return rid,state,round((time.perf_counter()-t)*1000,1)
        time.sleep(.25)
    return rid,{"status":"timeout"},round((time.perf_counter()-t)*1000,1)

with tempfile.TemporaryDirectory() as td:
    root=Path(td); geo=root/"points.geojson"; csvp=root/"points.csv"
    features=[{"type":"Feature","geometry":{"type":"Point","coordinates":[72.5+i*.001,23+i*.001]},"properties":{"i":i}} for i in range(100)]
    geo.write_text(json.dumps({"type":"FeatureCollection","features":features}),encoding="utf-8")
    with csvp.open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=["lat","lon","value"]); w.writeheader()
        for i in range(100): w.writerow({"lat":23+i*.001,"lon":72.5+i*.001,"value":i})
    code="def run(inputs, config, ctx):\n    data=inputs.get('data') or {}\n    return {'outputs': {'result': data}, 'metrics': {'feature_count': 100}, 'summary': 'local stress complete'}\n"
    nodes=[
      {"id":"trigger","type":"trigger","data":{"title":"Trigger","node_type":"trigger","config":{"mode":"manual"}}},
      {"id":"local","type":"local_data","data":{"title":"Local Data","node_type":"local_data","config":{"file_path":str(root)}}},
      {"id":"python","type":"python_process","data":{"title":"Python","node_type":"python_process","config":{"code":code}}},
      {"id":"dashboard","type":"output_dashboard","data":{"title":"Dashboard","node_type":"output_dashboard","config":{"project_id":"stress_e2e","title":"Stress Dashboard","theme":"dark","render_mode":DASHBOARD_MODE}}},
    ]
    edges=[{"source":"trigger","target":"local","sourceHandle":"event","targetHandle":"event"},{"source":"local","target":"python","sourceHandle":"data","targetHandle":"data"},{"source":"python","target":"dashboard","sourceHandle":"result","targetHandle":"result"}]
    invalid=dict(nodes[1]); invalid["data"]={**invalid["data"],"config":{"file_path":str(root/"missing")}}
    bad=S.post(BASE+"/api/execute/test-step",json={"node":invalid},timeout=30); bad.raise_for_status()
    print("INVALID_LOCAL",bad.json().get("status"),bad.json().get("error"))
    samples=[]; stop_sample=threading.Event()
    def sample_process():
        target=urlparse(BASE)
        if target.hostname not in {"localhost", "127.0.0.1", "::1"}:
            return
        port=target.port or (443 if target.scheme == "https" else 80)
        proc=None
        while not stop_sample.is_set():
            try:
                if proc is None or not proc.is_running():
                    conns=psutil.net_connections(kind="tcp")
                    owner=next((c.pid for c in conns if c.laddr and c.laddr.port==port and c.status==psutil.CONN_LISTEN),None)
                    proc=psutil.Process(owner) if owner else None
                    if proc:
                        proc.cpu_percent(None)
                if proc:
                    samples.append((proc.memory_info().rss/1024/1024,proc.cpu_percent(None)))
            except (psutil.Error, OSError):
                proc=None
            time.sleep(.25)
    sampler=threading.Thread(target=sample_process,daemon=True); sampler.start()
    lifecycle=[]
    for i in range(15):
        rid,state,dur=run_once((nodes,edges),"stress_e2e")
        lifecycle.append((i+1,rid,state.get("status"),dur,state.get("error")))
    print("SEQUENTIAL",json.dumps(lifecycle))
    concurrent=[]
    with ThreadPoolExecutor(max_workers=5) as pool:
        fs=[pool.submit(run_once,(nodes,edges),"stress_e2e") for _ in range(5)]
        for i,f in enumerate(as_completed(fs),1):
            rid,state,dur=f.result(); concurrent.append((i,rid,state.get("status"),dur,state.get("error")))
    print("CONCURRENT",json.dumps(concurrent))
    dash=S.get(BASE+"/stress_e2e/dashboard",timeout=30)
    print("DASHBOARD",dash.status_code,len(dash.text))
    stop_sample.set(); sampler.join(timeout=2)
    print("SUMMARY",json.dumps({"dashboard_mode":DASHBOARD_MODE,"sequential_pass":sum(x[2]=="completed" for x in lifecycle),"concurrent_pass":sum(x[2]=="completed" for x in concurrent),"max_ms":max(x[3] for x in lifecycle+concurrent),"samples":len(samples),"peak_ram_mb":round(max(x[0] for x in samples),2) if samples else None,"min_ram_mb":round(min(x[0] for x in samples),2) if samples else None,"peak_cpu_percent":round(max(x[1] for x in samples),2) if samples else None}))
    if (bad.json().get("status") not in {"failed", "error"} or dash.status_code != 200
            or any(item[2] != "completed" for item in lifecycle+concurrent)):
        raise SystemExit(1)
