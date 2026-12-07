# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import re

raw = """** - I need to describe the pipeline I'm creating based on the request. - 2-3 sentences, professional, scientific, precise, no emojis. - Should outline the DAG/workflow: Sentinel data ingest → Cloud masking/filter → NDVI computation → Stress threshold evaluation → Real-time dashboard update + email trigger. Let's draft: "I will synthesize a multi-node DAG that pulls Sentinel-2 Level-2A data for the Delhi region via the Copernicus API, applies a cloud-masking filter using SWIR-based probability thresholds, computes NDVI per pixel, evaluates against vegetation stress thresholds, and routes real-time metrics to a Streamlit dashboard while triggering email alerts when NDVI falls below the defined stress baseline." Check against constraints: - 2-3 sentences? Yes (3 sentences) - No emojis? Yes - Professional, scientific, precise tone? Yes - Covers all user components? Yes Maybe make it slightly more concise and exactly 2-3 sentences. I'll aim for 3 sentences max. Let's refine: "I will construct an automated geospatial DAG that ingests Sentinel-2 Level-2A scenes for Delhi via the Copernicus API, applies a deterministic cloud-masking filter using SWIR spectral thresholds, computes per-pixel NDVI, evaluates stress via dynamic NDVI thresholds, and publishes real-time metrics to a web dashboard while triggering email alerts upon crossing the vegetation stress baseline." Count sentences: 1. "I will construct..." 2. "applies..." 3. "computes..." 4. "evaluates..." 5. "and publishes..." Wait, that's one sentence if I use commas properly. Let me restructure. Better: "I will synthesize a multi-node DAG that ingests Sentinel-2 Level-2A data for Delhi via the Copernicus API, applies a SWIR-based cloud-masking filter, computes NDVI per pixel, evaluates stress against dynamic thresholds, and streams real-time metrics to a dashboard while triggering email alerts when NDVI falls below the stress baseline." That's one sentence. But user said "2 to 3 sentences". I can do 2 or 3. Let me make it 2 sentences for clarity and precision. "I will synthesize a multi-node DAG that ingests Sentinel-2 Level-2A data for Delhi via the Copernicus API, applies a SWIR-based cloud-masking filter, computes NDVI per pixel, evaluates stress against"""

def sanitize_llm_reply(text: str) -> str:
    full_quotes = re.findall(r'"([A-Z][^"]{50,}?\.)"', text)
    if full_quotes:
        for q in reversed(full_quotes):
            if "synthesize" in q or "construct" in q or "workflow" in q:
                return q.strip()
        return full_quotes[-1].strip()

    if any(text.strip().startswith(x) for x in ['**', "Let's", 'I need', 'Thinking Process']):
        if ':' in text:
            after_colon = text.split(':')[-1].replace('"', '').strip()
            if len(after_colon) > 30:
                return after_colon

    return text.strip()

print("SANITIZED:\n", sanitize_llm_reply(raw))
