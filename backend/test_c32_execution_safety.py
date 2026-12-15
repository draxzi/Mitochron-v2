from __future__ import annotations

import asyncio
import threading
import time
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from unittest.mock import patch

from backend import main
from backend.reference_manager import _offline_reference, _validate_record


class _FakeProcess:
    def __init__(self):
        self.terminated = False

    def is_alive(self):
        return True

    def terminate(self):
        self.terminated = True


class _FakePool:
    mode = "success"
    instances = []

    def __init__(self, max_workers):
        self.max_workers = max_workers
        self._processes = {1: _FakeProcess()}
        self.futures = []
        self.shutdown_args = None
        type(self).instances.append(self)

    def submit(self, function, specimen, reference):
        future = Future()
        self.futures.append(future)
        if self.mode == "pending":
            return future
        if self.mode == "broken":
            future.set_exception(BrokenProcessPool("worker process exited"))
        elif self.mode == "error":
            future.set_exception(RuntimeError("worker failed"))
        else:
            future.set_result(([], {1}))
        return future

    def shutdown(self, wait=True, cancel_futures=False):
        self.shutdown_args = (wait, cancel_futures)


class C32ExecutionSafetyTests(unittest.TestCase):
    def setUp(self):
        self.original_admission = main.ANALYSIS_ADMISSION
        self.original_reference = main.REFERENCE
        self.original_offline = main.OFFLINE_TEST_MODE
        self.original_sessions = main.SESSIONS
        main.ANALYSIS_ADMISSION = threading.BoundedSemaphore(1)
        main.SESSIONS = {}
        _FakePool.instances = []

    def tearDown(self):
        main.ANALYSIS_ADMISSION = self.original_admission
        main.REFERENCE = self.original_reference
        main.OFFLINE_TEST_MODE = self.original_offline
        main.SESSIONS = self.original_sessions

    @staticmethod
    def _specimen(record_id="record-1"):
        return {
            "record_id": record_id,
            "specimen_id": record_id,
            "source_identifier": record_id,
            "region": "NW",
            "sequence": "ACGT",
        }

    def test_concurrent_request_overload_returns_503_and_releases_slot(self):
        started = threading.Event()
        release = threading.Event()

        def slow_run(specimens, error_logs=None):
            started.set()
            release.wait(2)
            return {"session_id": "first"}

        with patch.object(main, "fetch_ncbi", return_value=[self._specimen()]), patch.object(main, "_run", side_effect=slow_run):
            executor = ThreadPoolExecutor(max_workers=2)
            first = executor.submit(main.analyze_ncbi, main.NcbiRequest(query="test"))
            self.assertTrue(started.wait(1))
            with self.assertRaises(main.HTTPException) as rejected:
                main.analyze_ncbi(main.NcbiRequest(query="test"))
            self.assertEqual(rejected.exception.status_code, 503)
            release.set()
            self.assertEqual(first.result(timeout=2), {"session_id": "first"})
            executor.shutdown(wait=True)

        with patch.object(main, "fetch_ncbi", return_value=[self._specimen()]), patch.object(main, "_run", return_value={"session_id": "second"}):
            self.assertEqual(main.analyze_ncbi(main.NcbiRequest(query="test")), {"session_id": "second"})

    def test_cancelled_admission_context_releases_slot(self):
        with self.assertRaises(asyncio.CancelledError):
            with main._analysis_slot():
                raise asyncio.CancelledError()
        with main._analysis_slot():
            pass

    def test_endpoint_maps_execution_timeout_to_504_and_releases_slot(self):
        with patch.object(main, "fetch_ncbi", return_value=[self._specimen()]), patch.object(main, "_run", side_effect=main.AnalysisExecutionTimeout("expired")):
            with self.assertRaises(main.HTTPException) as timeout:
                main.analyze_ncbi(main.NcbiRequest(query="test"))
        self.assertEqual(timeout.exception.status_code, 504)
        with main._analysis_slot():
            pass

    def test_worker_exception_is_execution_error_not_scientific_rejected(self):
        _FakePool.mode = "error"
        with patch.object(main, "ProcessPoolExecutor", _FakePool):
            variants, errors = main._parallel_variants([self._specimen()], "ACGT")
        self.assertEqual(variants, [])
        self.assertEqual(errors[0]["classification"], "ExecutionError")
        self.assertEqual(errors[0]["error_type"], "worker_exception")

    def test_process_failure_aborts_without_partial_result(self):
        _FakePool.mode = "broken"
        with patch.object(main, "ProcessPoolExecutor", _FakePool):
            with self.assertRaises(main.AnalysisExecutionError):
                main._parallel_variants([self._specimen()], "ACGT")
        self.assertEqual(_FakePool.instances[-1].shutdown_args, (False, True))
        self.assertTrue(_FakePool.instances[-1]._processes[1].terminated)

    def test_timeout_cancels_pending_futures_and_terminates_workers(self):
        _FakePool.mode = "pending"
        with patch.object(main, "ProcessPoolExecutor", _FakePool), patch.object(main, "as_completed", side_effect=main.FutureTimeoutError()):
            with self.assertRaises(main.AnalysisExecutionTimeout):
                main._parallel_variants([self._specimen()], "ACGT", deadline=time.monotonic() + 100.0)
        pool = _FakePool.instances[-1]
        self.assertTrue(pool.futures[0].cancelled())
        self.assertEqual(pool.shutdown_args, (False, True))
        self.assertTrue(pool._processes[1].terminated)

    def test_timeout_creates_no_session_or_partial_public_result(self):
        main.REFERENCE = _validate_record(_offline_reference(), authoritative=False)
        main.OFFLINE_TEST_MODE = True
        before = dict(main.SESSIONS)
        with patch.object(main, "_parallel_variants", side_effect=main.AnalysisExecutionTimeout("expired")):
            with self.assertRaises(main.AnalysisExecutionTimeout):
                main._run([self._specimen()])
        self.assertEqual(main.SESSIONS, before)

    def test_two_sessions_keep_record_data_isolated(self):
        main.REFERENCE = _validate_record(_offline_reference(), authoritative=False)
        main.OFFLINE_TEST_MODE = True

        def isolated_parallel(records, reference, deadline=None):
            for record in records:
                record["_coverage"] = {1}
            return [], []

        with patch.object(main, "_parallel_variants", side_effect=isolated_parallel):
            first = main._run([self._specimen("first")])
            second = main._run([self._specimen("second")])
        self.assertEqual(len(main.SESSIONS), 2)
        self.assertEqual(first["specimens"][0]["record_id"], "first")
        self.assertEqual(second["specimens"][0]["record_id"], "second")
        self.assertNotIn("second", {item["record_id"] for item in first["specimens"]})
        self.assertNotIn("first", {item["record_id"] for item in second["specimens"]})
        self.assertNotIn("_coverage", first["specimens"][0])
        self.assertNotIn("sequence", first["specimens"][0])


if __name__ == "__main__":
    unittest.main()
