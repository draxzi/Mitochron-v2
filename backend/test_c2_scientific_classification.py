from __future__ import annotations

import io
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

from backend import main
from backend.analytics import summarize
from backend.ingestion import parse_fasta_detailed
from backend.reference_manager import _offline_reference, _validate_record
from backend.variant_caller import _record
from backend.exporter import csv_report, excel_report


class C2ScientificClassificationTests(unittest.TestCase):
    def test_duplicate_headers_receive_unique_stable_record_ids(self):
        fasta = b">duplicate header\nACGT\n>duplicate header\nACGA\n>duplicate header\nACGT\n"
        specimens, errors = parse_fasta_detailed(fasta, source_name="duplicates.fasta")
        self.assertEqual(errors, [])
        self.assertEqual([specimen["specimen_id"] for specimen in specimens], ["duplicate", "duplicate", "duplicate"])
        self.assertEqual([specimen["source_identifier"] for specimen in specimens], ["duplicate header"] * 3)
        self.assertEqual([specimen["record_id"] for specimen in specimens], [
            "duplicates.fasta::record-1", "duplicates.fasta::record-2", "duplicates.fasta::record-3"
        ])
        self.assertEqual(len({specimen["record_id"] for specimen in specimens}), 3)
        self.assertEqual(specimens[0]["sequence"], specimens[2]["sequence"])

    def test_all_classification_categories_are_explicit(self):
        specimen = {"record_id": "record-1", "specimen_id": "sample", "source_identifier": "sample", "region": "NW"}
        observed = _record(specimen, "10A>G", 10, 1, "Sub", 40, "Observed")
        uncertain = _record(specimen, "11A>R", 11, 1, "Sub", 3, "Uncertain")
        missing = _record(specimen, "12delA", 12, 1, "Del", 35, "Missing")
        unresolved = _record(specimen, "12_13insG", 12, 1, "Ins", 30, "Unresolved")
        rejected = {"record_id": "record-2", "specimen_id": "bad", "classification": "Rejected"}
        self.assertEqual({observed["classification"], uncertain["classification"], missing["classification"], unresolved["classification"], rejected["classification"]}, {"Observed", "Uncertain", "Missing", "Unresolved", "Rejected"})

    def test_frequency_denominators_separate_observed_and_uncertain_calls(self):
        specimens = [
            {"record_id": "r1", "specimen_id": "a", "sequence": "A" * 20},
            {"record_id": "r2", "specimen_id": "b", "sequence": "A" * 20},
            {"record_id": "r3", "specimen_id": "c", "sequence": "A" * 9},
        ]
        calls = [
            {"record_id": "r1", "base_change": "10A>G", "position": 10, "classification": "Observed"},
            {"record_id": "r2", "base_change": "10A>G", "position": 10, "classification": "Uncertain"},
            {"record_id": "r1", "base_change": "12delA", "position": 12, "classification": "Missing"},
            {"record_id": "r2", "base_change": "12_13insG", "position": 12, "classification": "Unresolved"},
        ]
        summary = summarize(specimens, calls, rejected_count=1)
        rows = {row["base_change"]: row for row in summary["frequencies"]}
        self.assertEqual(rows["10A>G"]["eligible_count"], 3)
        self.assertEqual(rows["10A>G"]["callable_count"], 2)
        self.assertEqual(rows["10A>G"]["confirmed_count"], 1)
        self.assertEqual(rows["10A>G"]["uncertain_count"], 1)
        self.assertEqual(rows["10A>G"]["confirmed_frequency_pct"], 50.0)
        self.assertEqual(summary["classification_counts"], {"Observed": 1, "Uncertain": 1, "Missing": 1, "Unresolved": 1, "Rejected": 1})
        self.assertEqual(summary["rejected_record_count"], 1)

    def test_analysis_and_exports_preserve_record_identity_and_classification(self):
        original_reference, original_mode = main.REFERENCE, main.OFFLINE_TEST_MODE
        try:
            main.REFERENCE = _validate_record(_offline_reference(), authoritative=False)
            main.OFFLINE_TEST_MODE = True
            specimens = [
                {"record_id": "upload::record-1", "specimen_id": "same", "source_identifier": "same", "region": "NW", "title": "same", "sequence": str(_offline_reference().seq)},
                {"record_id": "upload::record-2", "specimen_id": "same", "source_identifier": "same", "region": "SE", "title": "same", "sequence": str(_offline_reference().seq)},
            ]
            calls = [
                _record(specimens[0], "310A>T", 310, 1, "Sub", 40, "Observed"),
                _record(specimens[1], "310A>R", 310, 1, "Sub", 3, "Uncertain"),
            ]
            with patch.object(main, "_parallel_variants", return_value=(calls, [])):
                result = main._run(specimens)
            self.assertEqual([item["record_id"] for item in result["specimens"]], ["upload::record-1", "upload::record-2"])
            self.assertEqual({item["record_id"] for item in result["variants"]}, {"upload::record-1", "upload::record-2"})
            self.assertEqual(result["summary"]["classification_counts"]["Uncertain"], 1)
            self.assertEqual(len(result["clustering"]["cluster_assignments"]), 2)
            workbook = load_workbook(excel_report(result))
            self.assertIn("Classification_QC", workbook.sheetnames)
            self.assertIn("classification_counts", csv_report(result).getvalue())
            self.assertIn("classification", csv_report(result).getvalue())
        finally:
            main.REFERENCE, main.OFFLINE_TEST_MODE = original_reference, original_mode

    def test_invalid_input_is_rejected_and_not_eligible(self):
        specimens, errors = parse_fasta_detailed(b">good\nACGT\n>bad\nATGX\n", source_name="invalid.fasta")
        self.assertEqual(len(specimens), 1)
        self.assertEqual(errors[0]["classification"], "Rejected")
        self.assertEqual(errors[0]["specimen_id"], "bad")


if __name__ == "__main__":
    unittest.main()
