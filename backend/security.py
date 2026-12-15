from __future__ import annotations

import re
import secrets
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from fastapi import Depends, Header, HTTPException, Request

SESSION_TTL_SECONDS = 7200
MAX_SESSIONS = 100
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_FASTA_RECORDS = 100
VALID_IUPAC = set("ATGCNWRYSKMBDHV-")
SAFE_FILENAME = re.compile(r"^[A-Za-z0-9._-]+$")
_SESSION_LOCK = threading.RLock()
_ACTIVE_SESSION_USES: dict[tuple[int, str], int] = {}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def new_access_token() -> str:
    return secrets.token_urlsafe(32)


def cleanup_sessions(sessions: dict[str, dict[str, Any]]) -> None:
    with _SESSION_LOCK:
        cutoff = time.time() - SESSION_TTL_SECONDS
        expired = [sid for sid, item in sessions.items() if item.get("created_at_epoch", 0) < cutoff and not _session_in_use(sessions, sid)]
        for sid in expired:
            sessions.pop(sid, None)
        while len(sessions) > MAX_SESSIONS:
            candidates = [sid for sid in sessions if not _session_in_use(sessions, sid)]
            if not candidates:
                break
            oldest = min(candidates, key=lambda sid: sessions[sid].get("created_at_epoch", 0))
            sessions.pop(oldest, None)


def _session_in_use(sessions: dict[str, dict[str, Any]], session_id: str) -> bool:
    return _ACTIVE_SESSION_USES.get((id(sessions), session_id), 0) > 0


def create_session(result: dict[str, Any], sessions: dict[str, dict[str, Any]]) -> tuple[str, str]:
    with _SESSION_LOCK:
        cleanup_sessions(sessions)
        session_id = __import__("uuid").uuid4().hex
        access_token = new_access_token()
        result["session_id"] = session_id
        result["access_token"] = access_token
        result["created_at"] = now_utc().isoformat()
        result["created_at_epoch"] = time.time()
        sessions[session_id] = result
        cleanup_sessions(sessions)
        return session_id, access_token


def require_session(
    session_id: str,
    sessions: dict[str, dict[str, Any]],
    x_session_token: str | None,
) -> dict[str, Any]:
    with _SESSION_LOCK:
        cleanup_sessions(sessions)
        return _authorized_session(session_id, sessions, x_session_token)


def _authorized_session(session_id: str, sessions: dict[str, dict[str, Any]], x_session_token: str | None) -> dict[str, Any]:
    session = sessions.get(session_id)
    if not session or not x_session_token or not secrets.compare_digest(str(session.get("access_token", "")), x_session_token):
        raise HTTPException(status_code=403, detail="Forbidden")
    return session


@contextmanager
def use_session(session_id: str, sessions: dict[str, dict[str, Any]], x_session_token: str | None) -> Iterator[dict[str, Any]]:
    with _SESSION_LOCK:
        cleanup_sessions(sessions)
        session = _authorized_session(session_id, sessions, x_session_token)
        key = (id(sessions), session_id)
        _ACTIVE_SESSION_USES[key] = _ACTIVE_SESSION_USES.get(key, 0) + 1
    try:
        yield session
    finally:
        with _SESSION_LOCK:
            active = _ACTIVE_SESSION_USES.get(key, 0)
            if active <= 1:
                _ACTIVE_SESSION_USES.pop(key, None)
            else:
                _ACTIVE_SESSION_USES[key] = active - 1


def session_dependency(sessions: dict[str, dict[str, Any]]):
    def dependency(session_id: str, x_session_token: str | None = Header(default=None, alias="X-Session-Token")):
        with use_session(session_id, sessions, x_session_token) as session:
            yield session
    return dependency


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self.events: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def check(self, request: Request, bucket: str, limit: int, window: int = 60) -> None:
        ip = request.client.host if request.client else "unknown"
        key = (ip, bucket)
        now = time.monotonic()
        events = self.events[key]
        while events and events[0] <= now - window:
            events.popleft()
        if len(events) >= limit:
            raise HTTPException(status_code=429, detail="Rate limit exceeded")
        events.append(now)


def sanitized_filename(filename: str | None) -> str:
    name = Path(filename or "").name
    if not name or not SAFE_FILENAME.fullmatch(name):
        raise HTTPException(status_code=400, detail="Invalid filename")
    extension = Path(name).suffix.lower()
    if extension not in {".fasta", ".fa", ".seq", ".txt"}:
        raise HTTPException(status_code=400, detail="Only .fasta, .fa, .seq, and .txt files are supported")
    return name


def validate_fasta_bytes(content: bytes, validate_sequences: bool = True) -> None:
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Uploaded file exceeds the 5 MB limit")
    if b"\x00" in content:
        raise HTTPException(status_code=400, detail="Binary or null-byte content is not allowed")
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="FASTA must be valid UTF-8 text") from exc
    if validate_sequences:
        sequence_lines = [line.strip().replace(" ", "").upper() for line in text.splitlines() if line.strip() and not line.lstrip().startswith(">")]
        if not sequence_lines or any(not set(line) <= VALID_IUPAC for line in sequence_lines):
            raise HTTPException(status_code=400, detail="FASTA contains invalid IUPAC nucleotide characters")
