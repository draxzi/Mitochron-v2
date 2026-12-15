from __future__ import annotations

import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from backend import main, security
from backend.reference_manager import _offline_reference, _validate_record


class C42SessionReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.original_sessions = main.SESSIONS
        self.original_reference = main.REFERENCE
        self.original_offline = main.OFFLINE_TEST_MODE
        main.SESSIONS = {}
        main.REFERENCE = _validate_record(_offline_reference(), authoritative=False)
        main.OFFLINE_TEST_MODE = True
        with security._SESSION_LOCK:
            security._ACTIVE_SESSION_USES.clear()

    def tearDown(self):
        main.SESSIONS = self.original_sessions
        main.REFERENCE = self.original_reference
        main.OFFLINE_TEST_MODE = self.original_offline
        with security._SESSION_LOCK:
            security._ACTIVE_SESSION_USES.clear()

    @staticmethod
    def _specimen(record_id: str):
        return {
            "record_id": record_id,
            "specimen_id": record_id,
            "source_identifier": record_id,
            "region": "NW",
            "sequence": "ACGT",
        }

    def test_concurrent_analyses_create_isolated_sessions(self):
        def parallel(records, reference, deadline=None):
            time.sleep(0.01)
            for record in records:
                record["_coverage"] = {1}
            return [], []

        with patch.object(main, "_parallel_variants", side_effect=parallel):
            with ThreadPoolExecutor(max_workers=2) as executor:
                first_future = executor.submit(main._run, [self._specimen("first")])
                second_future = executor.submit(main._run, [self._specimen("second")])
                first = first_future.result(timeout=2)
                second = second_future.result(timeout=2)

        self.assertEqual(len(main.SESSIONS), 2)
        self.assertNotEqual(first["session_id"], second["session_id"])
        self.assertEqual(first["specimens"][0]["record_id"], "first")
        self.assertEqual(second["specimens"][0]["record_id"], "second")
        self.assertEqual(main.SESSIONS[first["session_id"]]["specimens"][0]["record_id"], "first")
        self.assertEqual(main.SESSIONS[second["session_id"]]["specimens"][0]["record_id"], "second")

    def test_expired_session_is_removed_by_ttl_cleanup(self):
        now = 100_000.0
        sessions = {"expired": {"created_at_epoch": now - security.SESSION_TTL_SECONDS - 1, "access_token": "token"}}
        with patch.object(security.time, "time", return_value=now):
            security.cleanup_sessions(sessions)
        self.assertNotIn("expired", sessions)

    def test_active_session_is_not_removed_until_use_finishes(self):
        now = 100_000.0
        sessions = {"active": {"created_at_epoch": now, "access_token": "token"}}
        with patch.object(security.time, "time", return_value=now):
            with security.use_session("active", sessions, "token") as session:
                self.assertIs(sessions["active"], session)
                with patch.object(security.time, "time", return_value=now + security.SESSION_TTL_SECONDS + 1):
                    security.cleanup_sessions(sessions)
                    self.assertIn("active", sessions)
            with patch.object(security.time, "time", return_value=now + security.SESSION_TTL_SECONDS + 1):
                security.cleanup_sessions(sessions)
        self.assertNotIn("active", sessions)

    def test_active_session_is_preserved_during_max_session_eviction(self):
        sessions = {
            "active": {"created_at_epoch": 1000, "access_token": "active-token"},
            **{f"sid-{index}": {"created_at_epoch": index, "access_token": str(index)} for index in range(security.MAX_SESSIONS)},
        }
        with patch.object(security.time, "time", return_value=1000):
            with security.use_session("active", sessions, "active-token"):
                sessions["active"]["created_at_epoch"] = 0
                sessions["new"] = {"created_at_epoch": security.MAX_SESSIONS + 1, "access_token": "new-token"}
                security.cleanup_sessions(sessions)
                self.assertEqual(len(sessions), security.MAX_SESSIONS)
                self.assertIn("active", sessions)

    def test_invalid_session_authorization_is_rejected(self):
        sessions = {"session": {"created_at_epoch": time.time(), "access_token": "correct"}}
        with self.assertRaises(main.HTTPException) as rejected:
            with security.use_session("session", sessions, "wrong"):
                pass
        self.assertEqual(rejected.exception.status_code, 403)

    def test_export_dependency_holds_active_use_until_generator_closes(self):
        session_id, token = security.create_session({"specimens": [], "variants": []}, main.SESSIONS)
        dependency = main.get_session(session_id, token)
        session = next(dependency)
        self.assertIs(session, main.SESSIONS[session_id])
        with security._SESSION_LOCK:
            self.assertEqual(security._ACTIVE_SESSION_USES[(id(main.SESSIONS), session_id)], 1)
        dependency.close()
        with security._SESSION_LOCK:
            self.assertNotIn((id(main.SESSIONS), session_id), security._ACTIVE_SESSION_USES)

    def test_authenticated_chat_holds_active_use_during_ai_call(self):
        session_id, token = security.create_session({"summary": {}, "specimens": [], "variants": [], "clustering": {}}, main.SESSIONS)

        def fake_chat(message, context):
            with security._SESSION_LOCK:
                self.assertEqual(security._ACTIVE_SESSION_USES[(id(main.SESSIONS), session_id)], 1)
            self.assertTrue(context["session_loaded"])
            return "ok"

        with patch.object(main, "ask_groq", side_effect=fake_chat):
            response = main.chat(main.ChatRequest(session_id=session_id, message="Explain"), token)
        self.assertEqual(response, {"session_id": session_id, "response": "ok"})
        with security._SESSION_LOCK:
            self.assertNotIn((id(main.SESSIONS), session_id), security._ACTIVE_SESSION_USES)


if __name__ == "__main__":
    unittest.main()
