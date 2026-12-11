from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from Bio.Seq import Seq
from Bio.SeqRecord import SeqRecord
from fastapi import HTTPException
from openpyxl import load_workbook

from backend import main
from backend import reference_manager as rm
from backend.exporter import csv_report, excel_report

os.environ.setdefault("NCBI_EMAIL", "test@example.com")


class C1ReferenceTests(unittest.TestCase):
    def synthetic_record(self, record_id: str = rm.REFERENCE_ACCESSION) -> SeqRecord:
        return SeqRecord(Seq("A" * rm.REFERENCE_LENGTH), id=record_id, description="mocked NCBI record")

    def test_mocked_authoritative_fetch_is_validated_and_cached_separately(self):
        record = self.synthetic_record()
        digest = rm.sequence_sha256(record.seq)
        with tempfile.TemporaryDirectory() as tmp, patch.object(rm, "AUTHORITATIVE_SEQUENCE_SHA256", digest), patch.object(rm.Entrez, "efetch") as efetch:
            class Handle:
                def __enter__(self):
                    return io.StringIO(">NC_012920.1 mocked\n" + ("A" * rm.REFERENCE_LENGTH) + "\n")
                def __exit__(self, *args):
                    return False
            efetch.return_value = Handle()
            artifact = rm.ensure_reference(tmp, offline_test_mode=False)
            self.assertTrue(artifact.authoritative)
            self.assertEqual(artifact.accession, "NC_012920.1")
            self.assertEqual(artifact.sha256, digest)
            self.assertTrue((Path(tmp) / rm.AUTHORITATIVE_FASTA_FILENAME).exists())
            self.assertTrue((Path(tmp) / rm.AUTHORITATIVE_METADATA_FILENAME).exists())
            self.assertFalse((Path(tmp) / rm.SYNTHETIC_FASTA_FILENAME).exists())

    def test_invalid_authoritative_records_are_rejected(self):
        cases = [
            (SeqRecord(Seq("A" * (rm.REFERENCE_LENGTH - 1)), id=rm.REFERENCE_ACCESSION), "length"),
            (SeqRecord(Seq("X" * rm.REFERENCE_LENGTH), id=rm.REFERENCE_ACCESSION), "alphabet"),
            (SeqRecord(Seq("A" * rm.REFERENCE_LENGTH), id="WRONG.1"), "accession"),
        ]
        for record, _label in cases:
            with self.subTest(label=_label):
                with self.assertRaises(rm.ReferenceValidationError):
                    rm._validate_record(record, authoritative=True)

    def test_checksum_mismatch_and_corrupted_cache_degrade_without_fallback_in_production(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            fasta = data / rm.AUTHORITATIVE_FASTA_FILENAME
            metadata = data / rm.AUTHORITATIVE_METADATA_FILENAME
            fasta.write_text(f">{rm.REFERENCE_ACCESSION}\n{'A' * rm.REFERENCE_LENGTH}\n", encoding="utf-8")
            metadata.write_text(json.dumps({"reference_id": rm.REFERENCE_ID}), encoding="utf-8")
            artifact, error = rm.load_reference_or_none(tmp, offline_test_mode=False)
            self.assertIsNone(artifact)
            self.assertIsNotNone(error)

    def test_synthetic_requires_explicit_mode_and_is_marked_non_authoritative(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(rm, "_fetch_authoritative", side_effect=rm.ReferenceValidationError("NCBI unavailable")):
                with self.assertRaises(rm.ReferenceValidationError):
                    rm.ensure_reference(tmp, offline_test_mode=False)
                artifact = rm.ensure_reference(tmp, offline_test_mode=True)
            self.assertFalse(artifact.authoritative)
            self.assertEqual(artifact.record.id, "NC_012920.synthetic")
            self.assertTrue((Path(tmp) / rm.SYNTHETIC_FASTA_FILENAME).exists())
            self.assertFalse((Path(tmp) / rm.AUTHORITATIVE_FASTA_FILENAME).exists())

    def test_analysis_gate_and_export_provenance(self):
        original_reference, original_mode = main.REFERENCE, main.OFFLINE_TEST_MODE
        try:
            main.REFERENCE = rm._validate_record(rm._offline_reference(), authoritative=False)
            main.OFFLINE_TEST_MODE = False
            with self.assertRaises(HTTPException) as ctx:
                main._analysis_reference()
            self.assertEqual(ctx.exception.status_code, 503)
            main.OFFLINE_TEST_MODE = True
            result = {"reference_provenance": main.REFERENCE.provenance(), "variants": [], "summary": {}, "specimens": [], "clustering": {}}
            workbook = load_workbook(excel_report(result))
            self.assertIn("Reference_Provenance", workbook.sheetnames)
            self.assertIn("reference_provenance", csv_report(result).getvalue())
        finally:
            main.REFERENCE, main.OFFLINE_TEST_MODE = original_reference, original_mode


if __name__ == "__main__":
    unittest.main()
