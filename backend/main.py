from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ProcessPoolExecutor, TimeoutError as FutureTimeoutError, as_completed
from concurrent.futures.process import BrokenProcessPool
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .ai_copilot import ask_groq
from .analytics import clustering, summarize
from .exporter import csv_report, excel_report
from .ingestion import fetch_ncbi, parse_fasta_detailed
from .reference_manager import REFERENCE_ID, ReferenceArtifact, load_reference_or_none
from .security import SlidingWindowLimiter, cleanup_sessions, create_session, sanitized_filename, use_session, validate_fasta_bytes
from .variant_caller import call_variants

load_dotenv()
DATA_DIR = Path(os.getenv("REFERENCE_DIR", str(Path(__file__).parent / "data")))
SESSIONS: dict[str, dict] = {}
REFERENCE = None
REFERENCE_ERROR: str | None = None
LIMITER = SlidingWindowLimiter()
production = os.getenv("ENV", "development").lower() == "production"
OFFLINE_TEST_MODE = (not production) and os.getenv("MITOCHRON_OFFLINE_TEST_MODE", "0").lower() in {"1", "true", "yes"}
try:
    BATCH_DEADLINE_SECONDS = min(110.0, max(0.1, float(os.getenv("ANALYSIS_BATCH_DEADLINE_SECONDS", "105"))))
except ValueError:
    BATCH_DEADLINE_SECONDS = 105.0
ANALYSIS_ADMISSION = threading.BoundedSemaphore(1)


class AnalysisExecutionTimeout(RuntimeError):
    """The batch exceeded its execution deadline and has no complete result."""


class AnalysisExecutionError(RuntimeError):
    """The process pool failed before a complete batch result was available."""


def _origins() -> list[str]:
    configured = [item.strip() for item in os.getenv("ALLOWED_ORIGINS", "").split(",") if item.strip()]
    return sorted(set(["https://mitochronai.vercel.app", "https://mitochron-bmfik38gm-draxzi16.vercel.app", "http://localhost:5173", "http://localhost:3000", *configured]))


@asynccontextmanager
async def lifespan(app: FastAPI):
    global REFERENCE, REFERENCE_ERROR
    REFERENCE, REFERENCE_ERROR = load_reference_or_none(DATA_DIR, offline_test_mode=OFFLINE_TEST_MODE)
    yield


app = FastAPI(title="Forensic mtDNA & SNP Analysis API", version="1.1.0", lifespan=lifespan, docs_url=None if production else "/docs", redoc_url=None if production else "/redoc")
app.add_middleware(CORSMiddleware, allow_origins=_origins(), allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Content-Type", "X-Session-Token"], allow_credentials=False)


@app.get("/")
def root_health():
    return {"status": "online", "service": "MITOCHRON Bio-Forensic API"}


@app.middleware("http")
async def security_and_limits(request: Request, call_next):
    cleanup_sessions(SESSIONS)
    path = request.url.path
    try:
        if path.startswith("/api/analyze/"):
            LIMITER.check(request, "analyze", 10)
        elif path == "/api/chat":
            LIMITER.check(request, "chat", 20)
    except HTTPException as exc:
        response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    else:
        response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NcbiRequest(StrictModel):
    query: str = Field(min_length=1, max_length=300)
    max_samples: int = Field(default=20, ge=15, le=100)
    region_label: str = Field(default="Unknown", max_length=32)


class ChatRequest(StrictModel):
    session_id: str | None = Field(default=None, max_length=64)
    message: str = Field(min_length=1, max_length=1000)


def _public_session(session: dict) -> dict:
    return {key: value for key, value in session.items() if key != "created_at_epoch"}


def _call_variants_job(specimen: dict, reference: str) -> tuple[list[dict], set[int]]:
    variants = call_variants(specimen, reference)
    return variants, specimen["_coverage"]


@contextmanager
def _analysis_slot():
    if not ANALYSIS_ADMISSION.acquire(blocking=False):
        raise HTTPException(503, "Analysis capacity is busy; retry after the active batch completes")
    try:
        yield
    finally:
        ANALYSIS_ADMISSION.release()


async def _close_upload(upload: UploadFile, closed_upload_ids: set[int]) -> None:
    upload_id = id(upload)
    if upload_id in closed_upload_ids:
        return
    closed_upload_ids.add(upload_id)
    try:
        await upload.close()
    except Exception:
        # Preserve the original upload or cancellation error. Framework cleanup
        # remains a secondary safety net if an upload object cannot be closed.
        pass


def _analysis_reference() -> ReferenceArtifact:
    if REFERENCE is None:
        raise HTTPException(503, "Authoritative reference unavailable; analysis is temporarily disabled")
    if not REFERENCE.authoritative and (production or not OFFLINE_TEST_MODE):
        raise HTTPException(503, "Authoritative reference unavailable; analysis is temporarily disabled")
    return REFERENCE


def _parallel_variants(specimens: list[dict], reference: str, deadline: float | None = None) -> tuple[list[dict], list[dict]]:
    variants_by_record: dict[str, list[dict]] = {specimen["record_id"]: [] for specimen in specimens}
    errors: list[dict] = []
    if not specimens:
        return [], errors
    configured_workers = int(os.getenv("ANALYSIS_WORKERS", "4"))
    workers = min(len(specimens), max(1, configured_workers), max(1, os.cpu_count() or 1))
    try:
        pool = ProcessPoolExecutor(max_workers=workers)
    except Exception as exc:
        raise AnalysisExecutionError(f"Unable to start variant worker pool: {exc}") from exc
    futures = {}
    terminate_workers = False
    try:
        for specimen in specimens:
            if deadline is not None and time.monotonic() >= deadline:
                raise AnalysisExecutionTimeout("Analysis batch deadline expired before all records were submitted")
            futures[pool.submit(_call_variants_job, specimen, reference)] = specimen
        timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
        completed = as_completed(futures, timeout=timeout)
        for future in completed:
            specimen = futures[future]
            record_id = specimen["record_id"]
            try:
                variants_by_record[record_id], specimen["_coverage"] = future.result()
            except BrokenProcessPool as exc:
                raise AnalysisExecutionError(f"Variant worker pool failed: {exc}") from exc
            except Exception as exc:
                errors.append({"source": "variant_caller", "record_index": None, "record_id": record_id, "specimen_id": specimen["specimen_id"], "classification": "ExecutionError", "error_type": "worker_exception", "error": f"Variant analysis failed: {exc}"})
    except FutureTimeoutError as exc:
        terminate_workers = True
        raise AnalysisExecutionTimeout("Analysis batch exceeded its execution deadline") from exc
    except BrokenProcessPool as exc:
        terminate_workers = True
        raise AnalysisExecutionError(f"Variant worker pool failed: {exc}") from exc
    except (AnalysisExecutionTimeout, AnalysisExecutionError):
        terminate_workers = True
        raise
    finally:
        for future in futures:
            if not future.done():
                future.cancel()
        if terminate_workers:
            # ProcessPoolExecutor has no public terminate method. This private
            # process handle is used for best-effort cleanup on this timeout path.
            for process in getattr(pool, "_processes", {}).values():
                if process.is_alive():
                    process.terminate()
        pool.shutdown(wait=not terminate_workers, cancel_futures=True)
    flattened = [variant for specimen in specimens for variant in variants_by_record[specimen["record_id"]]]
    return flattened, errors


def _run(specimens: list[dict], error_logs: list[dict] | None = None) -> dict:
    specimens = [
        {
            **specimen,
            "record_id": specimen.get("record_id", f"analysis::record-{index}"),
            "source_identifier": specimen.get("source_identifier", specimen.get("specimen_id", f"record-{index}")),
        }
        for index, specimen in enumerate(specimens, start=1)
    ]
    reference = _analysis_reference()
    reference_sequence = str(reference.seq)
    deadline = time.monotonic() + BATCH_DEADLINE_SECONDS
    variants, variant_errors = _parallel_variants(specimens, reference_sequence, deadline)
    for specimen in specimens:
        specimen.pop("sequence", None)
    all_errors = [*(error_logs or []), *variant_errors]
    variant_groups = {specimen["record_id"]: [] for specimen in specimens}
    for variant in variants:
        variant_groups.setdefault(variant["record_id"], []).append(variant)
    public_specimens = [
        {key: value for key, value in specimen.items() if key != "_coverage"}
        for specimen in specimens
    ]
    result = {
        "specimens": public_specimens,
        "variants": variants,
        "specimen_variants": [{"record_id": specimen["record_id"], "specimen_id": specimen["specimen_id"], "source_identifier": specimen.get("source_identifier", specimen["specimen_id"]), "variants": variant_groups.get(specimen["record_id"], [])} for specimen in specimens],
        "error_logs": all_errors,
        "reference_provenance": reference.provenance(),
    }
    result["summary"] = summarize(specimens, variants, sum(error.get("classification") == "Rejected" for error in all_errors))
    result["aggregate_metrics"] = result["summary"]
    result["clustering"] = clustering(specimens, variants)
    create_session(result, SESSIONS)
    return _public_session(result)


def _ai_context(session: dict | None) -> dict:
    if not session:
        return {"session_loaded": False, "note": "No active dataset is loaded; answer only general bio-forensic questions."}
    return {
        "session_loaded": True,
        "summary": session.get("summary", {}),
        "specimens": session.get("specimens", [])[:100],
        "variants": session.get("variants", [])[:250],
        "clustering": session.get("clustering", {}),
    }


@app.get("/api/health")
def health():
    provenance = REFERENCE.provenance() if REFERENCE else None
    return {
        "status": "ok",
        "reference": REFERENCE_ID,
        "reference_loaded": REFERENCE is not None,
        "reference_available": REFERENCE is not None,
        "analysis_available": REFERENCE is not None and (REFERENCE.authoritative or OFFLINE_TEST_MODE),
        "reference_error": REFERENCE_ERROR,
        "reference_provenance": provenance,
        "reference_length": len(REFERENCE.seq) if REFERENCE else 0,
    }


@app.post("/api/analyze/ncbi")
def analyze_ncbi(request: NcbiRequest):
    try:
        with _analysis_slot():
            specimens = fetch_ncbi(request.query, request.max_samples, request.region_label)
            if not specimens:
                raise HTTPException(404, "No NCBI records matched the query")
            return _run(specimens)
    except AnalysisExecutionTimeout as exc:
        raise HTTPException(504, str(exc)) from exc
    except AnalysisExecutionError as exc:
        raise HTTPException(503, str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"NCBI ingestion failed: {exc}")


@app.post("/api/analyze/upload")
async def analyze_upload(files: Annotated[list[UploadFile], File(...)], region_label: Annotated[str, Form()] = "Unknown"):
    specimens = []
    error_logs: list[dict] = []
    closed_upload_ids: set[int] = set()
    try:
        with _analysis_slot():
            if len(region_label) > 32:
                raise HTTPException(422, "region_label is too long")
            for upload in files:
                content: bytes | None = None
                try:
                    sanitized_filename(upload.filename)
                    content = await upload.read(5 * 1024 * 1024 + 1)
                    validate_fasta_bytes(content, validate_sequences=False)
                    remaining = 100 - len(specimens)
                    if remaining <= 0:
                        raise HTTPException(400, "A maximum of 100 FASTA records is allowed per request")
                    parsed, parse_errors = parse_fasta_detailed(content, region_label if region_label != "Unknown" else None, upload.filename or "upload")
                    error_logs.extend(parse_errors)
                    specimens.extend(parsed[:remaining])
                    if len(parsed) > remaining:
                        raise HTTPException(400, "A maximum of 100 FASTA records is allowed per request")
                finally:
                    content = None
                    await _close_upload(upload, closed_upload_ids)
            if not specimens:
                detail = {"message": "No valid FASTA records were found", "errors": error_logs}
                raise HTTPException(400, detail)
            return _run(specimens, error_logs)
    except AnalysisExecutionTimeout as exc:
        raise HTTPException(504, str(exc)) from exc
    except AnalysisExecutionError as exc:
        raise HTTPException(503, str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"Upload parsing failed: {exc}")
    finally:
        for upload in files:
            await _close_upload(upload, closed_upload_ids)


def get_session(session_id: str, x_session_token: str | None = Header(default=None, alias="X-Session-Token")):
    with use_session(session_id, SESSIONS, x_session_token) as session:
        yield session


@app.get("/api/export/{session_id}/excel")
def export_excel(session_id: str, session: dict = Depends(get_session)):
    return StreamingResponse(excel_report(session), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f'attachment; filename="mtDNA_{session_id}.xlsx"'})


@app.get("/api/export/{session_id}/csv")
def export_csv(session_id: str, session: dict = Depends(get_session)):
    return StreamingResponse(iter([csv_report(session).getvalue()]), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="mtDNA_{session_id}.csv"'})


@app.post("/api/chat")
def chat(request: ChatRequest, x_session_token: str | None = Header(default=None, alias="X-Session-Token")):
    try:
        if request.session_id:
            with use_session(request.session_id, SESSIONS, x_session_token) as session:
                response = ask_groq(request.message, _ai_context(session))
        else:
            response = ask_groq(request.message, _ai_context(None))
        return {"session_id": request.session_id, "response": response}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"Groq request failed: {exc}")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.main:app", host="0.0.0.0", port=8000, reload=False)
