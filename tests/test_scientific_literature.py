"""Provider normalization tests for live scholarly literature discovery."""
# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import unittest
from unittest.mock import patch

from core.scientific_literature import ScientificLiteratureEngine


class TestScientificLiterature(unittest.TestCase):
    def test_unpaywall_reads_wrapped_api_payload(self):
        payload = {"data": {"is_oa": True, "oa_status": "gold", "best_oa_location": {"url_for_pdf": "https://repository.example/paper.pdf", "license": "cc-by", "host_type": "repository"}}}
        with patch("core.scientific_literature.request_json", return_value=payload):
            result = ScientificLiteratureEngine()._unpaywall("10.1/test", "audit@example.org", 2)
        self.assertTrue(result["is_open_access"])
        self.assertEqual(result["oa_status"], "gold")
        self.assertEqual(result["oa_url"], "https://repository.example/paper.pdf")
        self.assertFalse(result["abstract_only"])

    def test_results_are_balanced_across_providers_before_limit(self):
        engine = ScientificLiteratureEngine()
        with patch.object(engine, "_search_openalex", return_value=[{"provider": "openalex", "title": f"A{i}"} for i in range(5)]), \
             patch.object(engine, "_search_crossref", return_value=[{"provider": "crossref", "title": f"B{i}"} for i in range(5)]), \
             patch.object(engine, "_search_europe_pmc", return_value=[{"provider": "europe_pmc", "title": f"C{i}"} for i in range(5)]), \
             patch.object(engine, "_search_arxiv", return_value=[{"provider": "arxiv", "title": f"D{i}"} for i in range(5)]):
            rows = engine.search_literature("topic", limit=4)
        self.assertEqual([row["provider"] for row in rows], ["openalex", "crossref", "europe_pmc", "arxiv"])

    def test_europe_pmc_normalizes_open_access_metadata(self):
        payload = {"data": {"resultList": {"result": [{"title": "A paper", "authorString": "A Author", "doi": "10.1/x", "isOpenAccess": "Y", "inEPMC": "Y", "source": "PMC", "id": "123", "abstractText": "Methods"}]}}}
        with patch("core.scientific_literature.request_json", return_value=payload):
            rows = ScientificLiteratureEngine()._search_europe_pmc("topic", 5, 2)
        self.assertEqual(rows[0]["provider"], "europe_pmc")
        self.assertTrue(rows[0]["is_open_access"])
        self.assertFalse(rows[0]["abstract_only"])
        self.assertTrue(rows[0]["full_text_url"].endswith("/PMC/123/fullTextXML"))
        self.assertEqual(rows[0]["doi"], "10.1/x")

    def test_arxiv_atom_normalizes_preprint(self):
        xml = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>https://arxiv.org/abs/1234.5678</id><title>Paper title</title><summary>Abstract text</summary><published>2024-01-01T00:00:00Z</published><author><name>A Author</name></author></entry></feed>'''
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, size): return xml
        with patch("urllib.request.urlopen", return_value=Response()):
            rows = ScientificLiteratureEngine()._search_arxiv("topic", 5, 2)
        self.assertEqual(rows[0]["title"], "Paper title")
        self.assertTrue(rows[0]["is_preprint"])
        self.assertEqual(rows[0]["year"], "2024")

    def test_unpaywall_enrichment_is_optional_and_deduplicated(self):
        engine = ScientificLiteratureEngine()
        with patch.dict("os.environ", {"UNPAYWALL_EMAIL": "audit@example.org"}), \
             patch.object(engine, "_search_openalex", return_value=[{"provider": "openalex", "title": "Same paper", "doi": "10.1/x"}]), \
             patch.object(engine, "_search_crossref", return_value=[{"provider": "crossref", "title": "Same paper", "doi": "10.1/x"}]), \
             patch.object(engine, "_search_europe_pmc", return_value=[]), \
             patch.object(engine, "_search_arxiv", return_value=[]), \
             patch.object(engine, "_unpaywall", return_value={"is_open_access": True, "oa_url": "https://example.org/paper.pdf"}):
            rows = engine.search_literature("topic")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["is_open_access"])
        self.assertTrue(rows[0]["oa_url"].endswith("paper.pdf"))


if __name__ == "__main__":
    unittest.main()
