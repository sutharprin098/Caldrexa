# Third-Party Notices and Dependency License Audit

This document lists third-party software components, embedded packages, and
runtime dependencies used by **Caldrexa**. All third-party components remain
the intellectual property of their respective authors and are governed by their
original licenses. Caldrexa claims no ownership over third-party code and does
not alter any legally granted third-party rights or permissions.

---

## 1. Embedded Third-Party Components

### 1.1 Geospatial Agentic Services (GAS) (`services/gas/`)
- **Source / Author**: Geoinformation and Big Data Research Lab (GIBD), Penn State (`https://github.com/GIBD2015/geospatial-agentic-services`)
- **Licenses**:
  - `services/gas/` (Python server & core): **MIT License** — Copyright (c) 2026 Geoinformation and Big Data Research Lab (GIBD), Penn State (see `services/gas/LICENSE`)
  - `services/gas/packages/gas-client/` (Python SDK): **MIT License** — Copyright (c) 2026 Geoinformation and Big Data Research Lab (GIBD) (see `services/gas/packages/gas-client/LICENSE`)
  - `services/gas/gas_client/JS/` (`@gibd/gas-client` JS SDK): **ISC License** — Author: Ali Khosravi Kazazi (`abk6234@psu.edu`) (see `services/gas/gas_client/JS/package.json`)

### 1.2 VeriGeo (`third_party/VeriGeo/`, `core/verigeo/`)
- **Description**: VeriGeo (NS-VGP 1.0) runtime pre-checks and repair for selected spatial GIS operations.
- **License**: **MIT License** — Copyright (c) 2026 Prince (see `third_party/VeriGeo/LICENSE` / `core/verigeo/upstream/LICENSE` when present).
- **VeriGeo Dependencies** (all permissive open-source licenses preserved):
  - `numpy` — BSD-3-Clause
  - `geopandas` — BSD-3-Clause
  - `shapely` — BSD-3-Clause
  - `pyproj` — MIT
  - `matplotlib` — PSF-based (Matplotlib License)
  - `pytest` (dev/test) — MIT

---

## 2. Core Python Dependencies (`requirements.txt` & `web_portal/requirements.txt`)

| Package | Audited License | Source Manifest |
| --- | --- | --- |
| `fastapi` | MIT | `requirements.txt`, `web_portal/requirements.txt` |
| `uvicorn` | BSD-3-Clause | `requirements.txt`, `web_portal/requirements.txt` |
| `pydantic` | MIT | `requirements.txt` |
| `python-multipart` | Apache-2.0 | `requirements.txt` |
| `numpy` | BSD-3-Clause | `requirements.txt` |
| `Pillow` | HPND (Historical Permission Notice and Disclaimer) | `requirements.txt` |
| `rasterio` | BSD-3-Clause | `requirements.txt` |
| `shapely` | BSD-3-Clause | `requirements.txt` |
| `geopandas` | BSD-3-Clause | `requirements.txt` |
| `pyogrio` | MIT | `requirements.txt` |
| `earthengine-api` | Apache-2.0 | `requirements.txt` |
| `requests` | Apache-2.0 | `requirements.txt`, `web_portal/requirements.txt` |
| `redis` | MIT | `requirements.txt` |
| `cryptography` | Apache-2.0 OR BSD-3-Clause | `requirements.txt` |
| `pypdf` | BSD-3-Clause | `requirements.txt` |
| `psutil` | BSD-3-Clause | `requirements.txt` |

---

## 3. Desktop Packaging & Runtime Dependencies

| Component | Audited License | Notes |
| --- | --- | --- |
| `PyInstaller` | GPL-2.0-or-later with Bootloader Exception | Build/packaging tool; bootloader exception permits proprietary frozen executables |
| `pywebview` | BSD-3-Clause | Desktop WebView wrapper (`scripts/desktop_launcher.py`) |
| `pythonnet` | MIT | .NET interop for Windows WebView2/WinForms |
| Tcl/Tk (`_tk_data`) | Tcl/Tk License (BSD-style) | Bundled Python standard library GUI runtime (`license.terms`) |

---

## 4. GAS Service Python Dependencies (`services/gas/pyproject.toml`)

| Package | Audited License |
| --- | --- |
| `Flask` | BSD-3-Clause |
| `flask-cors` | MIT |
| `python-dotenv` | BSD-3-Clause |
| `openai` | Apache-2.0 |
| `rioxarray` | Apache-2.0 |
| `pandas` | BSD-3-Clause |
| `networkx` | BSD-3-Clause |
| `scipy` | BSD-3-Clause |
| `mapclassify` | BSD-3-Clause |
| `folium` | MIT |
| `google-cloud-storage` | Apache-2.0 |
| `PySAL` ecosystem (`libpysal`, `esda`, `giddy`, `inequality`, `momepy`, `pointpats`, `segregation`, `spaghetti`, `access`, `gwlearn`, `mgwr`, `spglm`, `spint`, `spopt`, `spreg`, `splot`, `tobler`) | BSD-3-Clause |
| `tomli` | MIT |
| `openpyxl` | MIT |
| `pyarrow` | Apache-2.0 |

---

## 5. GAS Canvas JavaScript/TypeScript Dependencies (`services/gas/gas_canvas/package.json`)

| Package | Typical License |
| --- | --- |
| `react`, `react-dom` | MIT |
| `vite`, `@vitejs/plugin-react` | MIT |
| `tailwindcss`, `@tailwindcss/vite`, `autoprefixer` | MIT |
| `lucide-react` | ISC |
| `motion` | MIT |
| `papaparse` | MIT |
| `express` | MIT |
| `better-sqlite3` | MIT |
| `canvas` | MIT |
| `dotenv` | BSD-2-Clause |
| `@google/genai` | Apache-2.0 |
| `@ngageoint/geopackage` | MIT |
| `mapbox-gl` | 3-Clause BSD / Mapbox ToS (version-dependent) |
| `esbuild`, `tsx`, `typescript` | MIT / Apache-2.0 |

---

## 6. Map Data, Fonts & Web Services

- **OpenStreetMap Tiles**: Map data &copy; OpenStreetMap contributors, available under the **Open Database License (ODbL)**. Required attribution is preserved in Caldrexa dashboards and `README.md`.
- **Tailwind CSS / Google Fonts / Leaflet**: Used under their respective open-source licenses / service terms.
- **Vercel Web Analytics**: Standard analytics snippet in `web_portal/` HTML pages subject to Vercel terms.
