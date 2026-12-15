from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from Bio.Seq import Seq
from Bio.SeqRecord import SeqRecord
from openpyxl import load_workbook

from backend import main
from backend.analytics import summarize
from backend.ingestion import _ncbi_specimens, parse_fasta_detailed
from backend.reference_manager import _offline_reference, _validate_record
from backend.variant_caller import _record
from backend.variant_caller import call_variants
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
            {"record_id": "r1", "specimen_id": "a", "sequence": "A" * 20, "_coverage": set(range(1, 21))},
            {"record_id": "r2", "specimen_id": "b", "sequence": "A" * 20, "_coverage": set(range(1, 21))},
            {"record_id": "r3", "specimen_id": "c", "sequence": "A" * 9, "_coverage": set(range(1, 10))},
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
        self.assertEqual(rows["10A>G"]["frequency_pct"], 50.0)
        self.assertEqual(rows["10A>G"]["observation_frequency_pct"], 100.0)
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
            def mocked_parallel(records, reference, deadline=None):
                for record in records:
                    record["_coverage"] = set(range(1, len(reference) + 1))
                return calls, []

            with patch.object(main, "_parallel_variants", side_effect=mocked_parallel), patch.object(main, "summarize", wraps=main.summarize) as summarize_mock:
                result = main._run(specimens)
            self.assertEqual([item["record_id"] for item in result["specimens"]], ["upload::record-1", "upload::record-2"])
            self.assertNotIn("_coverage", result["specimens"][0])
            self.assertNotIn("sequence", result["specimens"][0])
            analytics_specimens = summarize_mock.call_args.args[0]
            self.assertTrue(analytics_specimens[0]["_coverage"])
            self.assertIn(310, analytics_specimens[0]["_coverage"])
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

    def test_real_alignment_pipeline_classifies_observed_uncertain_missing_unresolved_and_partial(self):
        reference = "ACGTACGT"
        cases = {
            "observed": "ACGTTCGT",
            "uncertain": "ACGTNCGT",
            "deletion": "ACGTACG",
            "insertion": "ACGTGACGT",
            "partial": "ACGT",
        }
        results = {}
        specimens = []
        for name, sequence in cases.items():
            specimen = {"record_id": name, "specimen_id": name, "source_identifier": name, "region": "NW", "sequence": sequence}
            results[name] = call_variants(specimen, reference)
            specimens.append(specimen)
        self.assertEqual(results["observed"][0]["classification"], "Observed")
        self.assertEqual(results["uncertain"][0]["classification"], "Uncertain")
        self.assertTrue(any(call["classification"] == "Missing" for call in results["deletion"]))
        self.assertTrue(any(call["classification"] == "Unresolved" for call in results["insertion"]))
        self.assertTrue(any(call["classification"] == "Missing" for call in results["partial"]))
        calls = [call for group in results.values() for call in group]
        summary = summarize(specimens, calls)
        missing_row = next(row for row in summary["frequencies"] if row["classification"] == "Missing")
        self.assertLess(missing_row["callable_count"], len(specimens))

    def test_ncbi_identity_is_accession_based_and_order_independent(self):
        records = [
            SeqRecord(Seq("ACGT"), id="gi|1|ref|NC_1.1|", description="NC_1.1 record"),
            SeqRecord(Seq("TGCA"), id="gi|2|ref|NC_2.1|", description="NC_2.1 record"),
        ]
        records[0].annotations["accessions"] = ["NC_1.1"]
        records[1].annotations["accessions"] = ["NC_2.1"]
        first = {item["source_identifier"]: item["record_id"] for item in _ncbi_specimens(records)}
        second = {item["source_identifier"]: item["record_id"] for item in _ncbi_specimens(list(reversed(records)))}
        self.assertEqual(first, second)
        self.assertTrue(first["NC_1.1 record"].startswith("ncbi::NC_1.1::content-"))

    def test_duplicate_accessions_use_content_identity_and_identical_duplicates_stay_distinct(self):
        records = [
            SeqRecord(Seq("ACGT"), id="gi|1|ref|NC_1.1|", description="shared A"),
            SeqRecord(Seq("TGCA"), id="gi|2|ref|NC_1.1|", description="shared B"),
        ]
        for record in records:
            record.annotations["accessions"] = ["NC_1.1"]
        first = {item["source_identifier"]: item["record_id"] for item in _ncbi_specimens(records)}
        second = {item["source_identifier"]: item["record_id"] for item in _ncbi_specimens(list(reversed(records)))}
        self.assertEqual(first, second)
        self.assertEqual(len(set(first.values())), 2)

        identical = [
            SeqRecord(Seq("ACGT"), id="same", description="same record"),
            SeqRecord(Seq("ACGT"), id="same", description="same record"),
        ]
        for record in identical:
            record.annotations["accessions"] = ["NC_1.1"]
        ids = [item["record_id"] for item in _ncbi_specimens(identical)]
        reversed_ids = [item["record_id"] for item in _ncbi_specimens(list(reversed(identical)))]
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual(set(ids), set(reversed_ids))
        self.assertTrue(all("::occurrence-" in record_id for record_id in ids))

    def test_worker_returns_variants_and_alignment_coverage_together(self):
        specimen = {"record_id": "worker-1", "specimen_id": "worker-1", "source_identifier": "worker-1", "region": "NW", "sequence": "ACGTTCGT"}
        variants, coverage = main._call_variants_job(specimen, "ACGTACGT")
        self.assertEqual(coverage, specimen["_coverage"])
        self.assertEqual(variants[0]["classification"], "Observed")
        self.assertEqual(coverage, set(range(1, 9)))


if __name__ == "__main__":
    unittest.main()
