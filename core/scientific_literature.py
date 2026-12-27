# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import json
from typing import Dict, List, Any, Optional

SCIENTIFIC_PAPERS_DATABASE = {
    "burn_severity": [
        {
            "citation_key": "KeyBenson2006",
            "title": "Landscape Assessment: Ground measure of severity, the Composite Burn Index; and Remote sensing of severity, the Normalized Burn Ratio",
            "authors": "Key, C. H., & Benson, N. C.",
            "journal": "USGS Rocky Mountain Research Station, General Technical Report RMRS-GTR-164-CD",
            "year": 2006,
            "doi": "10.2737/RMRS-GTR-164",
            "formula_latex": "\\text{NBR} = \\frac{\\rho_{\\text{NIR}} - \\rho_{\\text{SWIR}}}{\\rho_{\\text{NIR}} + \\rho_{\\text{SWIR}}}, \\quad \\Delta\\text{NBR} = (\\text{NBR}_{\\text{pre}} - \\text{NBR}_{\\text{post}}) \\times 1000",
            "methodology": "Normalized Burn Ratio using NIR and SWIR bands to detect chlorophyll loss and ash charcoal deposition. Defines standard USGS FIREMON 5-class severity boundaries.",
            "bands_required": ["NIR", "SWIR2"]
        },
        {
            "citation_key": "MillerThode2007",
            "title": "Quantifying burn severity in a heterogeneous landscape with a relative version of the delta Normalized Burn Ratio (RdNBR)",
            "authors": "Miller, J. D., & Thode, A. E.",
            "journal": "Remote Sensing of Environment, 109(1), 66-80",
            "year": 2007,
            "doi": "10.1016/j.rse.2006.12.006",
            "formula_latex": "\\text{RdNBR} = \\frac{\\Delta\\text{NBR}}{\\sqrt{|\\text{NBR}_{\\text{pre}}| / 1000}}",
            "methodology": "Corrects canopy density bias across rugged mountainous ecosystems. Removes pre-fire biomass dependency for accurate cross-regional comparisons.",
            "bands_required": ["NIR", "SWIR2"]
        },
        {
            "citation_key": "ParksEtAl2014",
            "title": "A new metric for quantifying burn severity: the Relativized Burn Ratio (RBR)",
            "authors": "Parks, S. A., Dillon, G. K., & Miller, C.",
            "journal": "Remote Sensing, 6(3), 1827-1844",
            "year": 2014,
            "doi": "10.3390/rs6031827",
            "formula_latex": "\\text{RBR} = \\frac{\\Delta\\text{NBR}}{\\text{NBR}_{\\text{pre}} + 1.001}",
            "methodology": "Prevents denominator singularities when pre-fire NBR approaches zero in sparse alpine or post-disturbance stands.",
            "bands_required": ["NIR", "SWIR2"]
        },
        {
            "citation_key": "ChuviecoEtAl2002",
            "title": "Burned area index (BAI) for fire scar mapping from multi-spectral satellite data",
            "authors": "Chuvieco, E., Martin, M. P., & Palacios, A.",
            "journal": "International Journal of Remote Sensing, 23(23), 5101-5110",
            "year": 2002,
            "doi": "10.1080/01431160210153129",
            "formula_latex": "\\text{BAI} = \\frac{1}{(0.1 - \\rho_{\\text{Red}})^2 + (0.06 - \\rho_{\\text{NIR}})^2}",
            "methodology": "Calculates spectral convergence distance to pure charcoal in the Red-NIR feature space.",
            "bands_required": ["Red", "NIR"]
        }
    ],
    "glof_hazard": [
        {
            "citation_key": "BolchEtAl2012",
            "title": "The state and fate of Himalayan glaciers",
            "authors": "Bolch, T., Kulkarni, A., Kaab, A., Huggel, C., Paul, F., Cogley, J. G., Frey, H., et al.",
            "journal": "Science, 336(6079), 310-314",
            "year": 2012,
            "doi": "10.1126/science.1215828",
            "formula_latex": "\\text{NDWI} = \\frac{\\rho_{\\text{Green}} - \\rho_{\\text{NIR}}}{\\rho_{\\text{Green}} + \\rho_{\\text{NIR}}}, \\quad V = 0.0435 \\cdot A^{1.23}",
            "methodology": "Glacier recession and expansion of moraine-dammed proglacial lakes in the Himalayas. Multi-temporal lake area-volume scaling relations.",
            "bands_required": ["Green", "NIR", "SWIR", "DEM"]
        },
        {
            "citation_key": "HuggelEtAl2002",
            "title": "Remote sensing based assessment of hazards from glacier lake outbursts: a case study in the Swiss Alps",
            "authors": "Huggel, C., Kaab, A., Haeberli, W., Teysseire, P., & Paul, F.",
            "journal": "Canadian Geotechnical Journal, 39(2), 316-330",
            "year": 2002,
            "doi": "10.1139/t01-099",
            "formula_latex": "\\tan(\\alpha) = \\frac{\\Delta H}{L} \\le 0.05",
            "methodology": "Downstream peak discharge modeling and empirical runout angle calculation for catastrophic dam breaches.",
            "bands_required": ["DEM", "Slope", "FlowAccumulation"]
        }
    ],
    "topographic_correction": [
        {
            "citation_key": "TeilletEtAl1982",
            "title": "On the slope-aspect correction of multispectral scanner data",
            "authors": "Teillet, P. M., Guindon, B., & Goodenough, D. G.",
            "journal": "Canadian Journal of Remote Sensing, 8(2), 84-106",
            "year": 1982,
            "doi": "10.1080/07038992.1982.10855028",
            "formula_latex": "\\rho_H = \\rho_T \\frac{\\cos(\\theta_s) + C}{\\cos(i) + C}, \\quad \\cos(i) = \\cos(\\theta_s)\\cos(S) + \\sin(\\theta_s)\\sin(S)\\cos(\\phi_s - A)",
            "methodology": "Semi-empirical C-correction method accounting for diffuse sky irradiance to normalize solar illumination across rugged mountain topography.",
            "bands_required": ["DEM", "Slope", "Aspect", "SolarZenith", "SolarAzimuth"]
        }
    ],
    "cloud_masking": [
        {
            "citation_key": "ZhuWoodcock2012",
            "title": "Object-based cloud and cloud shadow detection in Landsat imagery",
            "authors": "Zhu, Z., & Woodcock, C. E.",
            "journal": "Remote Sensing of Environment, 118, 83-94",
            "year": 2012,
            "doi": "10.1016/j.rse.2011.10.028",
            "formula_latex": "\\text{BT}_{\\text{cirrus}} < T_{\\text{thresh}} \\land \\text{NDSI} > S_{\\text{thresh}}",
            "methodology": "Fmask (Function of mask) algorithm separating clouds, cirrus, cloud shadows, and snow using spectral probability tests and match-based geometric projection.",
            "bands_required": ["Cirrus", "SWIR1", "Thermal", "QA_PIXEL"]
        }
    ]
}

class ScientificLiteratureEngine:
    def __init__(self):
        self.db = SCIENTIFIC_PAPERS_DATABASE

    def get_papers_by_domain(self, domain: str) -> List[Dict[str, Any]]:
        return self.db.get(domain, [])

    def search_literature(self, query: str) -> List[Dict[str, Any]]:
        q = query.lower()
        results = []
        for domain, papers in self.db.items():
            for p in papers:
                combined_text = f"{p['title']} {p['methodology']} {p['authors']}".lower()
                if any(term in combined_text for term in q.split()):
                    results.append({"domain": domain, **p})
        return results

    def get_full_database(self) -> Dict[str, Any]:
        return self.db
