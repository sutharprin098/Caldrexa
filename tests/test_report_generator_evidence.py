# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import json

from core.report_generator import DynamicReportGenerator


def test_scientific_report_contains_method_provenance_and_reproducibility_without_signed_query(tmp_path):
    signed_url = "https://private-user:PRIVATE_PASSWORD@data.example.test/cop-dem.tif?sig=VERY_SECRET_SIGNATURE&se=2030-01-01"
    flow = {
        "title": "DEM and vegetation study",
        "nodes": [
            {"id": "data-1", "type": "data", "data": {"title": "Copernicus DEM", "config": {
                "source": "planetary_computer", "collection": "cop-dem-glo-30", "bbox": [77.0, 28.0, 77.1, 28.1],
            }}},
            {"id": "proc-1", "type": "processing", "data": {"title": "NDVI", "config": {
                "algorithm": "normalized difference vegetation index",
                "formula": "(NIR - Red) / (NIR + Red)",
                "bands": ["B08", "B04"],
                "code": "def run(i,c,ctx): return {'result': 1}  # api_key='sk-FAKESECRET1234567890'",
            }}},
        ],
    }
    run_results = {
        "run_id": "run-evidence-1",
        "data-1": {"status": "completed", "duration_ms": 100, "metrics": {"downloaded_bytes": 129600}, "outputs": {
            "retrieval_metadata": {
                "provider": "Microsoft Planetary Computer",
                "collection": "cop-dem-glo-30",
                "source_url": signed_url,
                "sha256": "abc123",
                "size_bytes": 129600,
                "downloaded_bytes": 129600,
                "cache_hit": False,
                "crs": "EPSG:4326",
                "resolution": 30,
            },
            "api_key": "VERY_SECRET_CREDENTIAL",
        }},
        "proc-1": {"status": "completed", "analysis_method": "NDVI=(NIR-Red)/(NIR+Red)", "metrics": {"rmse": 0.12}},
    }

    result = DynamicReportGenerator().generate_report(
        project_id="report-evidence-test",
        flow=flow,
        run_results=run_results,
        citations=[{"authors": "A Researcher", "year": 2025, "title": "Verified study", "doi": "10.1234/verified"}],
        uncertainty=["Cloud contamination may affect the scene."],
        limitations=["Independent ground truth was not attached."],
        out_dir=str(tmp_path),
    )

    json_report = json.loads(open(result["report_json"], encoding="utf-8").read())
    markdown = open(result["report_markdown"], encoding="utf-8").read()
    latex = open(result["report_latex"], encoding="utf-8").read()
    assert json_report["methodology"][1]["formula"] == "(NIR - Red) / (NIR + Red)"
    assert json_report["methodology"][1]["code_sha256"]
    retrieval = next(row for row in json_report["provenance"] if row.get("provider"))
    assert retrieval["provider"] == "Microsoft Planetary Computer"
    assert retrieval["source_url"] == "https://data.example.test/cop-dem.tif"
    assert json_report["reproducibility"]["run_id"] == "run-evidence-1"
    assert "Data Provenance and Retrieval" in markdown
    assert "Methodology and Reproducibility" in markdown
    assert "Independent ground truth was not attached." in markdown
    assert "Verified study" in latex
    for content in (json.dumps(json_report), markdown, latex):
        assert "VERY_SECRET_SIGNATURE" not in content
        assert "PRIVATE_PASSWORD" not in content
        assert "VERY_SECRET_CREDENTIAL" not in content
        assert "sk-FAKESECRET1234567890" not in content
