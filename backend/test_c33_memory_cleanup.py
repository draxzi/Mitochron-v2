from __future__ import annotations

import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from backend import main
from backend.analytics import summarize
from backend.exporter import excel_report
from backend.reference_manager import _offline_reference, _validate_record


class C33MemoryCleanupTests(unittest.TestCase):
    def test_sequence_is_released_before_cohort_analytics_but_coverage_remains(self):
        original_reference, original_mode, original_sessions = main.REFERENCE, main.OFFLINE_TEST_MODE, main.SESSIONS
        try:
            main.REFERENCE = _validate_record(_offline_reference(), authoritative=False)
            main.OFFLINE_TEST_MODE = True
            main.SESSIONS = {}
            specimen = {
                "record_id": "cleanup::record-1",
                "specimen_id": "cleanup",
                "source_identifier": "cleanup",
                "region": "NW",
                "sequence": str(main.REFERENCE.seq),
            }
            captured = {}

            def worker(records, reference, deadline=None):
                records[0]["_coverage"] = {1, 2, 3}
                return [], []

            def analytics_probe(records, variants, rejected_count=0):
                captured["records"] = records
                return summarize(records, variants, rejected_count)

            with patch.object(main, "_parallel_variants", side_effect=worker), patch.object(main, "summarize", side_effect=analytics_probe):
                result = main._run([specimen])
            self.assertNotIn("sequence", captured["records"][0])
            self.assertEqual(captured["records"][0]["_coverage"], {1, 2, 3})
            self.assertNotIn("sequence", result["specimens"][0])
            self.assertNotIn("_coverage", result["specimens"][0])
        finally:
            main.REFERENCE, main.OFFLINE_TEST_MODE, main.SESSIONS = original_reference, original_mode, original_sessions

    def test_excel_cluster_counts_use_record_id_without_cross_record_leakage(self):
        result = {
            "specimens": [
                {"record_id": "r1", "specimen_id": "same", "source_identifier": "one", "region": "NW"},
                {"record_id": "r2", "specimen_id": "same", "source_identifier": "two", "region": "SE"},
            ],
            "variants": [
                {"record_id": "r1", "base_change": "1A>G", "classification": "Observed"},
                {"record_id": "r2", "base_change": "2A>G", "classification": "Uncertain"},
            ],
            "summary": {"frequencies": [], "classification_counts": {}},
            "clustering": {"cluster_assignments": {"r1": "Cluster 1", "r2": "Cluster 2"}},
        }
        workbook = load_workbook(excel_report(result), read_only=True)
        rows = list(workbook["Specimen_Clusters"].iter_rows(values_only=True))
        headers = rows[0]
        records = {row[headers.index("record_id")]: row for row in rows[1:]}
        self.assertEqual(records["r1"][headers.index("mutation_count")], 1)
        self.assertEqual(records["r2"][headers.index("mutation_count")], 1)
        self.assertEqual(records["r1"][headers.index("cluster")], "Cluster 1")
        self.assertEqual(records["r2"][headers.index("cluster")], "Cluster 2")


if __name__ == "__main__":
    unittest.main()
