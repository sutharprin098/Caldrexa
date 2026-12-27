# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Execute real provider workflows through the HTTP queue and record terminal results."""
import json, os, time, requests
BASE=os.environ.get("CALDREXA_TEST_URL","http://127.0.0.1:8877")
PROMPTS={
 "weather":"Live weather forecast for Ahmedabad with conditional alert",
 "usgs":"USGS Earthquakes Nepal magnitude >= 4.0 AI summary dark tactical dashboard",
 "aqi":"Open-Meteo Air Quality PM2.5 AQI comparison Delhi vs Mumbai",
 "eonet":"NASA EONET active wildfires and storms",
 "osm":"OpenStreetMap buildings and roads extraction at GIFT City Gandhinagar",
 "large_bbox":"Satellite imagery for bbox 68.0,8.0,97.0,37.0 with bounded tiles",
 "sam3":"Esri World Imagery and Replicate SAM3 ship detection at Mundra Port bbox 69.68,22.72,69.74,22.77",
 "aircraft":"High resolution basemap with aircraft detection at IGI Airport Delhi",
 "ndvi":"Sentinel-2 NDVI calculation at Anand Gujarat",
}
only = [x.strip() for x in os.environ.get("CALDREXA_PROVIDER_ONLY", "").split(",") if x.strip()]
if only:
    PROMPTS = {k:v for k,v in PROMPTS.items() if k in only}
out=[]
for name,prompt in PROMPTS.items():
    started=time.perf_counter()
    row={"test":name}
    try:
        compiled=requests.post(BASE+"/api/synthesize/flow",json={"prompt":prompt},timeout=240)
        compiled.raise_for_status(); flow=compiled.json()
        row["node_count"]=len(flow.get("nodes") or []); row["project_id"]=flow.get("project_id")
        queued=requests.post(BASE+"/api/jobs/run-pipeline",json={"nodes":flow["nodes"],"edges":flow.get("edges",[]),"context":{"project_id":flow.get("project_id") or "provider_e2e","prompt":prompt}},timeout=60)
        if queued.status_code >= 400:
            row.update({"status":"blocked_or_failed_at_queue","http":queued.status_code,"error":queued.text[:500]})
        else:
            rid=queued.json()["run_id"]; row["run_id"]=rid
            deadline=time.time()+240
            while time.time()<deadline:
                state=requests.get(BASE+f"/api/jobs/run/{rid}",timeout=30).json()
                if state.get("status") in {"completed","failed","cancelled"}:
                    row.update({"status":state.get("status"),"error":state.get("error"),"jobs":[{"node_id":j.get("node_id"),"status":j.get("status"),"error":j.get("error")} for j in state.get("jobs",[])]}); break
                time.sleep(.5)
            else: row["status"]="timeout"
    except Exception as exc: row.update({"status":"error","error":repr(exc)})
    row["duration_ms"]=round((time.perf_counter()-started)*1000,1); out.append(row); print(json.dumps(row),flush=True)
print("REPORT",json.dumps(out,indent=2))
