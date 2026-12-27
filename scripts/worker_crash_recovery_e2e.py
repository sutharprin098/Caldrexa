# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Controlled real uvicorn process interruption and stale-job recovery test."""
import json, os, subprocess, sys, time
from pathlib import Path
import requests

ROOT=Path(__file__).resolve().parents[1]
PORT="8878"
BASE=f"http://127.0.0.1:{PORT}"
env=os.environ.copy(); env["CALDREXA_JOB_STALE_SECONDS"]="60"
flow=([
 {"id":"trigger","type":"trigger","data":{"node_type":"trigger","config":{"mode":"manual"}}},
 {"id":"slow","type":"python_process","data":{"node_type":"python_process","config":{"code":"import time\ndef run(inputs, config, ctx):\n    time.sleep(120)\n    return {'metrics': {'feature_count': 1}}\n"}}},
], [{"source":"trigger","target":"slow","sourceHandle":"event","targetHandle":"data"}])

def start():
    return subprocess.Popen([sys.executable,"-m","uvicorn","backend.server:app","--host","127.0.0.1","--port",PORT,"--log-level","warning"],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
def wait_health():
    for _ in range(60):
        try:
            if requests.get(BASE+"/api/health",timeout=1).status_code==200:return True
        except Exception: pass
        time.sleep(.5)
    return False

p=start(); result={}
try:
    assert wait_health(), "server did not start"
    queued=requests.post(BASE+"/api/jobs/run-pipeline",json={"nodes":flow[0],"edges":flow[1],"context":{"project_id":"crash_recovery_e2e"}},timeout=20); queued.raise_for_status(); rid=queued.json()["run_id"]
    running=False
    for _ in range(30):
        state=requests.get(BASE+f"/api/jobs/run/{rid}",timeout=5).json()
        if state.get("status")=="running":running=True;break
        time.sleep(.5)
    result["run_id"]=rid; result["running_before_kill"]=running
    p.kill(); p.wait(timeout=15); p=None
    result["process_interrupted"]=True
    time.sleep(65)
    p=start(); assert wait_health(), "replacement server did not start"
    deadline=time.time()+30; final=None
    while time.time()<deadline:
        final=requests.get(BASE+f"/api/jobs/run/{rid}",timeout=5).json()
        if final.get("status") in {"failed","completed","cancelled"}:break
        time.sleep(1)
    result["final_status"]=final.get("status") if final else None
    result["final_error"]=final.get("error") if final else None
    print(json.dumps(result,indent=2))
    raise SystemExit(0 if running and result["final_status"] in {"failed","cancelled","completed"} else 1)
finally:
    if p and p.poll() is None:p.kill()
