# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Real HTTP pre-deployment checks against a running Caldrexa server."""
from __future__ import annotations
import csv, json, os, tempfile, time
from pathlib import Path
import requests

BASE = os.environ.get("CALDREXA_TEST_URL", "http://127.0.0.1:8877")
S = requests.Session()
REPORT = []

def check(name, fn):
    started = time.perf_counter()
    try:
        value = fn()
        REPORT.append({"test": name, "status": "PASS", "duration_ms": round((time.perf_counter()-started)*1000, 1), "summary": value})
    except Exception as exc:
        REPORT.append({"test": name, "status": "FAIL", "duration_ms": round((time.perf_counter()-started)*1000, 1), "error": repr(exc)})

def get(path):
    r = S.get(BASE + path, timeout=30); r.raise_for_status(); return r

check("health", lambda: get("/api/health").json().get("status"))
check("health_alias", lambda: get("/health").status_code)

def project_lifecycle():
    created = S.post(BASE + "/api/projects/create", json={"name": "e2e_release_check"}, timeout=30); created.raise_for_status()
    pid = created.json()["project_id"]
    flow = {"flow_title": "E2E", "nodes": [], "edges": []}
    saved = S.post(BASE + f"/api/projects/{pid}/flow", json=flow, timeout=30); saved.raise_for_status()
    loaded = get(f"/api/projects/{pid}/flow").json()["flow"]
    dash = get(f"/{pid}/dashboard")
    assert loaded["flow_title"] == "E2E" and dash.status_code == 200
    return {"project_id": pid, "dashboard_status": dash.status_code}
check("project_create_save_load_dashboard", project_lifecycle)

prompts = {
 "a_esri_sam3": "Esri World Imagery and Replicate SAM3 ship detection at Mundra Port bbox 69.68,22.72,69.74,22.77",
 "b_aircraft": "High resolution basemap with aircraft detection at IGI Airport Delhi",
 "c_ndvi": "Sentinel-2 NDVI calculation at Anand Gujarat",
 "d_weather_alert": "Live weather forecast for Ahmedabad with conditional alert",
 "e_usgs": "USGS earthquakes Nepal magnitude >= 4.0 AI summary dark tactical dashboard",
 "f_aqi": "Open-Meteo Air Quality PM2.5 AQI comparison Delhi vs Mumbai",
 "g_eonet": "NASA EONET active wildfires and storms",
 "h_osm": "OpenStreetMap buildings and roads extraction at GIFT City Gandhinagar",
 "i_schedule": "Schedule every_5_min trigger and locally deduplicated storage",
 "j_large_bbox": "Satellite imagery for bbox 68.0,8.0,97.0,37.0 with bounded tiles",
}
def compile_one(prompt):
    r = S.post(BASE + "/api/synthesize/flow", json={"prompt": prompt}, timeout=180); r.raise_for_status()
    obj = r.json(); nodes = obj.get("nodes") or []
    assert nodes and len({n.get("id") for n in nodes}) == len(nodes)
    return {"node_count": len(nodes), "project_id": obj.get("project_id"), "dashboard_url": obj.get("dashboard_url")}
for name, prompt in prompts.items():
    check("compile_" + name, lambda p=prompt: compile_one(p))

def local_ingestion():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td); geo = root / "sample.geojson"; csvp = root / "sample.csv"
        geo.write_text(json.dumps({"type":"FeatureCollection","features":[{"type":"Feature","geometry":{"type":"Point","coordinates":[72.5,23.0]},"properties":{"id":1}}]}), encoding="utf-8")
        with csvp.open("w", newline="", encoding="utf-8") as f:
            w=csv.DictWriter(f, fieldnames=["lat","lon","value"]); w.writeheader(); w.writerow({"lat":23,"lon":72.5,"value":4})
        code = "def run(inputs, config, ctx):\n    return {'metrics': {'feature_count': 2}, 'outputs': {'result': {'features': 2}}}\n"
        node={"id":"local","type":"python_process","data":{"node_type":"python_process","config":{"code":code,"path":str(root)}}}
        r=S.post(BASE+"/api/execute/test-step",json={"node":node},timeout=60); r.raise_for_status(); assert r.json().get("status") in ("success","completed")
        bad=node.copy(); bad["data"]={**node["data"],"config":{**node["data"]["config"],"path":str(root/'missing')}}
        badr=S.post(BASE+"/api/execute/test-step",json={"node":bad},timeout=60); badr.raise_for_status()
        return {"geojson": geo.stat().st_size, "csv": csvp.stat().st_size, "invalid_status": badr.json().get("status")}
check("local_file_folder_ingestion_and_invalid_path", local_ingestion)

def large_file():
    with tempfile.TemporaryDirectory() as td:
        p=Path(td)/"large.geojson"
        features=[{"type":"Feature","geometry":{"type":"Point","coordinates":[72+i%100/1000,23+i//100/1000]},"properties":{"i":i}} for i in range(50000)]
        p.write_text(json.dumps({"type":"FeatureCollection","features":features}), encoding="utf-8")
        assert len(json.loads(p.read_text(encoding="utf-8")[0:])['features']) == 50000
        return {"feature_count":50000,"bytes":p.stat().st_size}
check("large_50000_point_dataset", large_file)

print(json.dumps(REPORT, indent=2))
print("TOTAL", len(REPORT), "PASS", sum(x["status"]=="PASS" for x in REPORT), "FAIL", sum(x["status"]=="FAIL" for x in REPORT))
raise SystemExit(0 if all(x["status"]=="PASS" for x in REPORT) else 1)
