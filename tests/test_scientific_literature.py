"""Provider normalization tests for live scholarly literature discovery."""
# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import unittest
from unittest.mock import patch

from core.scientific_literature import ScientificLiteratureEngine


class TestScientificLiterature(unittest.TestCase):
    def test_open_access_text_is_fetched_through_bounded_client(self):
        record = {"provider": "europe_pmc", "doi": "10.1/x", "is_open_access": True,
                  "abstract_only": False, "full_text_url": "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC/123/fullTextXML",
                  "oa_license": "cc-by"}
        with patch("core.scientific_literature.request_json", return_value={"data": {"text": "<article><body><p>Observed method</p></body></article>"}}) as fetch:
            result = ScientificLiteratureEngine().retrieve_open_access_text(record)
        self.assertEqual(result["status"], "retrieved")
        self.assertIn("Observed method", result["text"])
        self.assertEqual(result["license"], "cc-by")
        self.assertEqual(fetch.call_args.kwargs["max_response_bytes"], 2_000_000)

    def test_abstract_only_record_is_never_fetched(self):
        with patch("core.scientific_literature.request_json") as fetch:
            result = ScientificLiteratureEngine().retrieve_open_access_text({"abstract_only": True, "is_open_access": False})
        self.assertEqual(result["status"], "abstract_only")
        fetch.assert_not_called()

    def test_unknown_open_access_payload_is_not_reported_as_retrieved(self):
        record = {"provider": "test", "is_open_access": True, "abstract_only": False,
                  "full_text_url": "https://example.org/paper"}
        with patch("core.scientific_literature.request_json", return_value={"data": {"text": "login required"},
                                                                            "content_type": "text/plain"}):
            result = ScientificLiteratureEngine().retrieve_open_access_text(record)
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["text"])
        self.assertIn("recognized XML or HTML", result["reason"])

    def test_unpaywall_reads_wrapped_api_payload(self):
        payload = {"data": {"is_oa": True, "oa_status": "gold", "best_oa_location": {"url_for_pdf": "https://repository.example/paper.pdf", "license": "cc-by", "host_type": "repository"}}}
        with patch("core.scientific_literature.request_json", return_value=payload):
            result = ScientificLiteratureEngine()._unpaywall("10.1/test", "audit@example.org", 2)
        self.assertTrue(result["is_open_access"])
        self.assertEqual(result["oa_status"], "gold")
        self.assertEqual(result["oa_url"], "https://repository.example/paper.pdf")
        self.assertFalse(result["abstract_only"])

    def test_open_access_pmc_record_uses_bioc_full_text(self):
        record = {
            "provider": "europe_pmc", "pmcid": "PMC123", "doi": "10.1/oa",
            "is_open_access": True, "abstract_only": False, "oa_license": "cc by",
            "full_text_url": "https://www.ebi.ac.uk/example/fullTextXML",
        }
        response = {"data": [{"documents": [{"passages": [{"text": "Methods and results from the open paper."}]}]}]}
        with patch("core.scientific_literature.request_json", return_value=response) as fetch:
            result = ScientificLiteratureEngine().retrieve_open_access_text(record)
        self.assertEqual(result["status"], "retrieved")
        self.assertIn("Methods and results", result["text"])
        self.assertEqual(result["license"], "cc by")
        self.assertIn("BioC_json/PMC123/unicode", fetch.call_args.args[0])

    def test_open_access_arxiv_pdf_is_bounded_and_text_extracted(self):
        from types import SimpleNamespace
        record = {
            "provider": "arxiv", "is_open_access": True, "abstract_only": False,
            "full_text_url": "https://arxiv.org/pdf/1234.5678",
        }
        with patch("core.scientific_literature.request_bytes", return_value={"data": b"%PDF fixture", "url": record["full_text_url"]}) as download, \
             patch("pypdf.PdfReader", return_value=SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "Verified arXiv methodology")])):
            result = ScientificLiteratureEngine().retrieve_open_access_text(record)
        self.assertEqual(result["status"], "retrieved")
        self.assertIn("Verified arXiv methodology", result["text"])
        self.assertEqual(download.call_args.kwargs["max_response_bytes"], 8 * 1024 * 1024)

    def test_results_are_balanced_across_providers_before_limit(self):
        engine = ScientificLiteratureEngine()
        with patch.object(engine, "_search_openalex", return_value=[{"provider": "openalex", "title": f"Topic A{i}"} for i in range(5)]), \
             patch.object(engine, "_search_crossref", return_value=[{"provider": "crossref", "title": f"Topic B{i}"} for i in range(5)]), \
             patch.object(engine, "_search_europe_pmc", return_value=[{"provider": "europe_pmc", "title": f"Topic C{i}"} for i in range(5)]), \
             patch.object(engine, "_search_arxiv", return_value=[{"provider": "arxiv", "title": f"Topic D{i}"} for i in range(5)]):
            rows = engine.search_literature("topic", limit=4)
        self.assertEqual([row["provider"] for row in rows], ["openalex", "crossref", "europe_pmc", "arxiv"])

    def test_results_are_ranked_by_query_coverage_in_title_and_abstract(self):
        engine = ScientificLiteratureEngine()
        with patch.object(engine, "_search_openalex", return_value=[{"provider": "openalex", "title": "Unrelated climate study"}]), \
             patch.object(engine, "_search_crossref", return_value=[{"provider": "crossref", "title": "NDVI crop monitoring from satellite imagery"}]), \
             patch.object(engine, "_search_europe_pmc", return_value=[{"provider": "europe_pmc", "title": "Crop monitoring", "abstract": "NDVI methods"}]), \
             patch.object(engine, "_search_arxiv", return_value=[]):
            rows = engine.search_literature("NDVI crop monitoring", limit=3)
        self.assertEqual(rows[0]["provider"], "crossref")
        self.assertGreater(rows[0]["relevance_score"], rows[1]["relevance_score"])

    def test_results_with_insufficient_query_coverage_are_excluded(self):
        engine = ScientificLiteratureEngine()
        with patch.object(engine, "_search_openalex", return_value=[{"provider": "openalex", "title": "Climate impacts"}]), \
             patch.object(engine, "_search_crossref", return_value=[{"provider": "crossref", "title": "Malaria transmission climate"}]), \
             patch.object(engine, "_search_europe_pmc", return_value=[]), \
             patch.object(engine, "_search_arxiv", return_value=[]):
            rows = engine.search_literature("malaria spatial epidemiology climate", limit=5)
        self.assertEqual([row["provider"] for row in rows], ["crossref"])

    def test_europe_pmc_normalizes_open_access_metadata(self):
        payload = {"data": {"resultList": {"result": [{"title": "A paper", "authorString": "A Author", "doi": "10.1/x", "isOpenAccess": "Y", "pmcid": "PMC123", "fullTextUrlList": {"fullTextUrl": [{"availabilityCode": "OA", "url": "https://europepmc.org/articles/PMC123"}]}, "abstractText": "Methods"}]}}}
        with patch("core.scientific_literature.request_json", return_value=payload):
            rows = ScientificLiteratureEngine()._search_europe_pmc("topic", 5, 2)
        self.assertEqual(rows[0]["provider"], "europe_pmc")
        self.assertTrue(rows[0]["is_open_access"])
        self.assertFalse(rows[0]["abstract_only"])
        self.assertTrue(rows[0]["full_text_url"].endswith("/PMC/PMC123/fullTextXML"))
        self.assertEqual(rows[0]["doi"], "10.1/x")

    def test_openalex_normalizes_open_access_location(self):
        payload = {"data": {"results": [{
            "display_name": "Open methods study", "doi": "https://doi.org/10.1234/open",
            "open_access": {"is_oa": True},
            "best_oa_location": {"pdf_url": "https://repo.example/paper.pdf", "landing_page_url": "https://repo.example/paper", "license": "cc-by", "host_type": "repository"},
        }]}}
        with patch("core.scientific_literature.request_json", return_value=payload):
            rows = ScientificLiteratureEngine()._search_openalex("topic", 5, 2)
        self.assertTrue(rows[0]["is_open_access"])
        self.assertFalse(rows[0]["abstract_only"])
        self.assertEqual(rows[0]["full_text_url"], "https://repo.example/paper.pdf")
        self.assertEqual(rows[0]["oa_url"], "https://repo.example/paper")
        self.assertEqual(rows[0]["oa_license"], "cc-by")

    def test_crossref_extracts_plain_abstract_text(self):
        payload = {"data": {"message": {"items": [{
            "title": ["NDVI crop monitoring"],
            "DOI": "10.1234/crossref-abstract",
            "abstract": "<jats:abstract xmlns:jats=\"http://www.ncbi.nlm.nih.gov/JATS1\"><jats:p>We estimate NDVI &amp; crop yield.</jats:p></jats:abstract>",
        }]}}}
        with patch("core.scientific_literature.request_json", return_value=payload):
            rows = ScientificLiteratureEngine()._search_crossref("NDVI crop monitoring", 5, 2)
        self.assertEqual(rows[0]["abstract"], "We estimate NDVI & crop yield.")

    def test_duplicate_provider_metadata_is_merged_with_provenance(self):
        engine = ScientificLiteratureEngine()
        with patch.object(engine, "_search_openalex", return_value=[{"provider": "openalex", "title": "Topic Shared study", "doi": "10.1/shared"}]), \
             patch.object(engine, "_search_crossref", return_value=[{"provider": "crossref", "title": "Topic Shared study", "doi": "10.1/shared", "abstract": "Indexed abstract"}]), \
             patch.object(engine, "_search_europe_pmc", return_value=[]), \
             patch.object(engine, "_search_arxiv", return_value=[]):
            rows = engine.search_literature("topic")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_providers"], ["openalex", "crossref"])
        self.assertEqual(rows[0]["abstract"], "Indexed abstract")
        self.assertEqual(rows[0]["abstract_provider"], "crossref")

    def test_arxiv_atom_normalizes_preprint(self):
        xml = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/1234.5678</id><title>Paper title</title><summary>Abstract text</summary><published>2024-01-01T00:00:00Z</published><author><name>A Author</name></author></entry></feed>'''
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, size): return xml
        with patch("urllib.request.urlopen", return_value=Response()):
            rows = ScientificLiteratureEngine()._search_arxiv("topic", 5, 2)
        self.assertEqual(rows[0]["title"], "Paper title")
        self.assertTrue(rows[0]["is_preprint"])
        self.assertEqual(rows[0]["year"], "2024")
        self.assertTrue(rows[0]["url"].startswith("https://"))
        self.assertTrue(rows[0]["full_text_url"].startswith("https://"))

    def test_unpaywall_enrichment_is_optional_and_deduplicated(self):
        engine = ScientificLiteratureEngine()
        with patch.dict("os.environ", {"UNPAYWALL_EMAIL": "audit@example.org"}), \
             patch.object(engine, "_search_openalex", return_value=[{"provider": "openalex", "title": "Topic Same paper", "doi": "10.1/x"}]), \
             patch.object(engine, "_search_crossref", return_value=[{"provider": "crossref", "title": "Topic Same paper", "doi": "10.1/x"}]), \
             patch.object(engine, "_search_europe_pmc", return_value=[]), \
             patch.object(engine, "_search_arxiv", return_value=[]), \
             patch.object(engine, "_unpaywall", return_value={"is_open_access": True, "oa_url": "https://example.org/paper.pdf"}):
            rows = engine.search_literature("topic")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["is_open_access"])
        self.assertTrue(rows[0]["oa_url"].endswith("paper.pdf"))

    def test_verified_metadata_cache_persists_and_is_project_scoped(self):
        with patch.dict("os.environ", {"UNPAYWALL_EMAIL": ""}):
            import tempfile
            with tempfile.TemporaryDirectory() as root:
                cache_db = f"{root}/literature.sqlite3"
                first = ScientificLiteratureEngine(project_id="project-a", cache_db=cache_db, cache_ttl_seconds=3600)
                paper = {"provider": "openalex", "title": "NDVI drought Verified study", "doi": "10.1/cache", "abstract": "Published abstract"}
                with patch.object(first, "_search_openalex", return_value=[paper]) as openalex, \
                     patch.object(first, "_search_crossref", return_value=[]), \
                     patch.object(first, "_search_europe_pmc", return_value=[]), \
                     patch.object(first, "_search_arxiv", return_value=[]):
                    initial = first.search_literature("  NDVI   drought ", limit=3)
                self.assertEqual(initial, [paper])
                self.assertFalse(first.last_cache_hit)
                openalex.assert_called_once()

                second = ScientificLiteratureEngine(project_id="project-a", cache_db=cache_db, cache_ttl_seconds=3600)
                with patch.object(second, "_search_openalex", side_effect=AssertionError("cache miss")), \
                     patch.object(second, "_search_crossref", side_effect=AssertionError("cache miss")), \
                     patch.object(second, "_search_europe_pmc", side_effect=AssertionError("cache miss")), \
                     patch.object(second, "_search_arxiv", side_effect=AssertionError("cache miss")):
                    cached = second.search_literature("ndvi drought", limit=3)
                self.assertEqual(cached, [paper])
                self.assertTrue(second.last_cache_hit)

                other_project = ScientificLiteratureEngine(project_id="project-b", cache_db=cache_db)
                with patch.object(other_project, "_search_openalex", return_value=[{"provider": "openalex", "title": "NDVI drought Different project"}]), \
                     patch.object(other_project, "_search_crossref", return_value=[]), \
                     patch.object(other_project, "_search_europe_pmc", return_value=[]), \
                     patch.object(other_project, "_search_arxiv", return_value=[]):
                    isolated = other_project.search_literature("ndvi drought", limit=3)
                self.assertEqual(isolated[0]["title"], "NDVI drought Different project")
                self.assertFalse(other_project.last_cache_hit)

    def test_empty_provider_results_are_not_cached(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            engine = ScientificLiteratureEngine(project_id="project", cache_db=f"{root}/literature.sqlite3")
            with patch.object(engine, "_search_openalex", return_value=[]), \
                 patch.object(engine, "_search_crossref", return_value=[]), \
                 patch.object(engine, "_search_europe_pmc", return_value=[]), \
                 patch.object(engine, "_search_arxiv", return_value=[]):
                self.assertEqual(engine.search_literature("a query"), [])
            with patch.object(engine, "_search_openalex", return_value=[{"provider": "openalex", "title": "Query Recovered"}]), \
                 patch.object(engine, "_search_crossref", return_value=[]), \
                 patch.object(engine, "_search_europe_pmc", return_value=[]), \
                 patch.object(engine, "_search_arxiv", return_value=[]):
                self.assertEqual(engine.search_literature("a query")[0]["title"], "Query Recovered")
            self.assertFalse(engine.last_cache_hit)


if __name__ == "__main__":
    unittest.main()
