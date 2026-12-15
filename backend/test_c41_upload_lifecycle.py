from __future__ import annotations

import asyncio
import tempfile
import threading
import unittest
from unittest.mock import patch

from backend import main
from starlette.datastructures import UploadFile as StarletteUploadFile


class _FakeUpload:
    def __init__(self, filename: str, content: bytes, cancelled: bool = False):
        self.filename = filename
        self.content = content
        self.cancelled = cancelled
        self.close_calls = 0
        self.closed = False

    async def read(self, limit: int):
        if self.cancelled:
            raise asyncio.CancelledError()
        return self.content

    async def close(self):
        self.close_calls += 1
        self.closed = True


class C41UploadLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.original_admission = main.ANALYSIS_ADMISSION
        main.ANALYSIS_ADMISSION = threading.BoundedSemaphore(1)

    def tearDown(self):
        main.ANALYSIS_ADMISSION = self.original_admission

    @staticmethod
    def _run_uploads(uploads):
        return asyncio.run(main.analyze_upload(uploads, "Unknown"))

    def test_valid_upload_closes_handle_and_returns_result(self):
        upload = _FakeUpload("valid.fasta", b">sample\nACGT\n")
        with patch.object(main, "_run", return_value={"session_id": "test"}) as run:
            result = self._run_uploads([upload])
        self.assertEqual(result, {"session_id": "test"})
        self.assertEqual(upload.close_calls, 1)
        self.assertTrue(upload.closed)
        run.assert_called_once()

    def test_spooled_upload_file_handle_is_closed(self):
        with tempfile.SpooledTemporaryFile(mode="w+b") as file_handle:
            file_handle.write(b">sample\nACGT\n")
            file_handle.seek(0)
            upload = StarletteUploadFile(file=file_handle, filename="spooled.fasta")
            with patch.object(main, "_run", return_value={"session_id": "test"}):
                self.assertEqual(self._run_uploads([upload]), {"session_id": "test"})
            self.assertTrue(file_handle.closed)

    def test_empty_upload_is_rejected_and_closed(self):
        upload = _FakeUpload("empty.fasta", b"")
        with self.assertRaises(main.HTTPException) as rejected:
            self._run_uploads([upload])
        self.assertEqual(rejected.exception.status_code, 400)
        self.assertEqual(upload.close_calls, 1)

    def test_malformed_and_oversized_uploads_are_rejected_and_closed(self):
        malformed = _FakeUpload("malformed.fasta", b"\xff\xfe")
        with self.assertRaises(main.HTTPException) as malformed_error:
            self._run_uploads([malformed])
        self.assertEqual(malformed_error.exception.status_code, 400)
        self.assertEqual(malformed.close_calls, 1)

        oversized = _FakeUpload("oversized.fasta", b">sample\n" + b"A" * (5 * 1024 * 1024))
        with self.assertRaises(main.HTTPException) as oversized_error:
            self._run_uploads([oversized])
        self.assertEqual(oversized_error.exception.status_code, 413)
        self.assertEqual(oversized.close_calls, 1)

    def test_later_multifile_failure_closes_processed_and_unprocessed_uploads(self):
        first = _FakeUpload("first.fasta", b">first\nACGT\n")
        second = _FakeUpload("second.fasta", b"\x00")
        third = _FakeUpload("third.fasta", b">third\nACGT\n")
        with self.assertRaises(main.HTTPException) as rejected:
            self._run_uploads([first, second, third])
        self.assertEqual(rejected.exception.status_code, 400)
        self.assertEqual(first.close_calls, 1)
        self.assertEqual(second.close_calls, 1)
        self.assertEqual(third.close_calls, 1)

    def test_cancellation_closes_current_and_remaining_uploads(self):
        current = _FakeUpload("current.fasta", b">current\nACGT\n", cancelled=True)
        remaining = _FakeUpload("remaining.fasta", b">remaining\nACGT\n")
        with self.assertRaises(asyncio.CancelledError):
            self._run_uploads([current, remaining])
        self.assertEqual(current.close_calls, 1)
        self.assertEqual(remaining.close_calls, 1)


if __name__ == "__main__":
    unittest.main()
