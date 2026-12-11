from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from Bio import Entrez, SeqIO
from Bio.Seq import Seq
from Bio.SeqRecord import SeqRecord

REFERENCE_ID = "NC_012920"
REFERENCE_ACCESSION = "NC_012920.1"
REFERENCE_VERSION = "1"
REFERENCE_LENGTH = 16569
REFERENCE_SOURCE = "NCBI RefSeq"
REFERENCE_ENDPOINT = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
# Verified from an NCBI efetch response for NC_012920.1 on 2026-12-12.
# The digest is over the canonical uppercase sequence only, encoded as ASCII.
AUTHORITATIVE_SEQUENCE_SHA256 = "f156ff3f65bbcc80c7ebb9936dceb96b1477b4f8f535c4e1dbe7baea225cbc66"

AUTHORITATIVE_FASTA_FILENAME = "NC_012920.1.fasta"
AUTHORITATIVE_METADATA_FILENAME = "NC_012920.1.json"
SYNTHETIC_FASTA_FILENAME = "NC_012920.synthetic.fasta"
SYNTHETIC_METADATA_FILENAME = "NC_012920.synthetic.json"
VALID_REFERENCE_ALPHABET = frozenset("ACGTN")


class ReferenceValidationError(RuntimeError):
    """Raised when a reference cache or downloaded record is not acceptable."""


@dataclass(frozen=True)
class ReferenceArtifact:
    record: SeqRecord
    reference_id: str
    accession: str | None
    source: str
    version: str | None
    sha256: str
    sequence_length: int
    alphabet_valid: bool
    authoritative: bool
    validation_status: str
    loaded_at: str

    @property
    def seq(self) -> Seq:
        """Compatibility property for existing callers that use ``REFERENCE.seq``."""
        return self.record.seq

    def provenance(self) -> dict[str, Any]:
        return {
            "reference_id": self.reference_id,
            "accession": self.accession,
            "source": self.source,
            "version": self.version,
            "sha256": self.sha256,
            "sequence_length": self.sequence_length,
            "alphabet_valid": self.alphabet_valid,
            "authoritative": self.authoritative,
            "validation_status": self.validation_status,
            "loaded_at": self.loaded_at,
        }


def canonical_sequence(sequence: str | Seq) -> str:
    """Normalize a sequence for validation and hashing: remove whitespace and uppercase."""
    return "".join(str(sequence).split()).upper()


def sequence_sha256(sequence: str | Seq) -> str:
    """Hash canonical sequence characters, not FASTA headers or line wrapping."""
    return hashlib.sha256(canonical_sequence(sequence).encode("ascii")).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _offline_reference() -> SeqRecord:
    """Deterministic synthetic fixture. It is never an authoritative rCRS reference."""
    seq = ["A"] * REFERENCE_LENGTH
    for pos, base in {310: "T", 415: "A", 16223: "C", 16519: "T"}.items():
        seq[pos - 1] = base
    return SeqRecord(Seq("".join(seq)), id="NC_012920.synthetic", description="MITOCHRON synthetic test fixture")


def _metadata_path(data_path: Path, authoritative: bool) -> Path:
    return data_path / (AUTHORITATIVE_METADATA_FILENAME if authoritative else SYNTHETIC_METADATA_FILENAME)


def _fasta_path(data_path: Path, authoritative: bool) -> Path:
    return data_path / (AUTHORITATIVE_FASTA_FILENAME if authoritative else SYNTHETIC_FASTA_FILENAME)


def _validate_record(
    record: SeqRecord,
    *,
    authoritative: bool,
    metadata: dict[str, Any] | None = None,
) -> ReferenceArtifact:
    sequence = canonical_sequence(record.seq)
    alphabet_valid = bool(sequence) and set(sequence) <= VALID_REFERENCE_ALPHABET
    if not alphabet_valid:
        raise ReferenceValidationError("Reference contains an empty sequence or invalid nucleotide characters")
    if len(sequence) != REFERENCE_LENGTH:
        raise ReferenceValidationError(f"Reference length must be {REFERENCE_LENGTH} bases")

    expected_id = REFERENCE_ACCESSION if authoritative else "NC_012920.synthetic"
    if authoritative and str(record.id) != REFERENCE_ACCESSION:
        raise ReferenceValidationError(f"Expected accession {REFERENCE_ACCESSION}, received {record.id}")
    if not authoritative and str(record.id) != expected_id:
        raise ReferenceValidationError(f"Expected synthetic fixture id {expected_id}, received {record.id}")

    digest = sequence_sha256(sequence)
    if authoritative and digest != AUTHORITATIVE_SEQUENCE_SHA256:
        raise ReferenceValidationError("Reference checksum does not match the verified NC_012920.1 checksum")

    expected = {
        "reference_id": REFERENCE_ID,
        "accession": REFERENCE_ACCESSION if authoritative else None,
        "source": REFERENCE_SOURCE if authoritative else "MITOCHRON synthetic test fixture",
        "version": REFERENCE_VERSION if authoritative else None,
        "sha256": digest,
        "sequence_length": REFERENCE_LENGTH,
        "alphabet_valid": True,
        "authoritative": authoritative,
        "validation_status": "valid",
    }
    if metadata is not None:
        for key, value in expected.items():
            if metadata.get(key) != value:
                raise ReferenceValidationError(f"Reference metadata mismatch for {key}")
        loaded_at = str(metadata.get("loaded_at", ""))
        if not loaded_at:
            raise ReferenceValidationError("Reference metadata is missing loaded_at")
    else:
        loaded_at = _now_iso()

    return ReferenceArtifact(
        record=SeqRecord(Seq(sequence), id=record.id, description=record.description),
        reference_id=REFERENCE_ID,
        accession=expected["accession"],
        source=expected["source"],
        version=expected["version"],
        sha256=digest,
        sequence_length=REFERENCE_LENGTH,
        alphabet_valid=True,
        authoritative=authoritative,
        validation_status="valid",
        loaded_at=loaded_at,
    )


def _read_cached(data_path: Path, *, authoritative: bool) -> ReferenceArtifact | None:
    fasta_path = _fasta_path(data_path, authoritative)
    metadata_path = _metadata_path(data_path, authoritative)
    if not fasta_path.exists() and not metadata_path.exists():
        return None
    if not fasta_path.exists() or not metadata_path.exists():
        raise ReferenceValidationError("Reference FASTA and provenance metadata must exist together")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        record = SeqIO.read(str(fasta_path), "fasta")
    except Exception as exc:
        raise ReferenceValidationError(f"Unable to read cached reference: {exc}") from exc
    return _validate_record(record, authoritative=authoritative, metadata=metadata)


def _write_artifact(data_path: Path, artifact: ReferenceArtifact) -> None:
    data_path.mkdir(parents=True, exist_ok=True)
    authoritative = artifact.authoritative
    fasta_path = _fasta_path(data_path, authoritative)
    metadata_path = _metadata_path(data_path, authoritative)
    metadata = artifact.provenance()
    # Write both files through temporary paths so a partial download is not accepted.
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=data_path, delete=False) as fasta_tmp:
        SeqIO.write(artifact.record, fasta_tmp, "fasta")
        fasta_tmp_path = Path(fasta_tmp.name)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=data_path, delete=False) as metadata_tmp:
        json.dump(metadata, metadata_tmp, indent=2, sort_keys=True)
        metadata_tmp.write("\n")
        metadata_tmp_path = Path(metadata_tmp.name)
    try:
        fasta_tmp_path.replace(fasta_path)
        metadata_tmp_path.replace(metadata_path)
    finally:
        fasta_tmp_path.unlink(missing_ok=True)
        metadata_tmp_path.unlink(missing_ok=True)


def _fetch_authoritative() -> ReferenceArtifact:
    email = os.getenv("NCBI_EMAIL")
    if not email:
        raise ReferenceValidationError("NCBI_EMAIL is required to retrieve the authoritative reference")
    Entrez.email = email
    Entrez.tool = "MITOCHRON"
    try:
        with Entrez.efetch(db="nuccore", id=REFERENCE_ACCESSION, rettype="fasta", retmode="text") as handle:
            record = SeqIO.read(handle, "fasta")
    except Exception as exc:
        raise ReferenceValidationError(f"Unable to retrieve authoritative reference from NCBI: {exc}") from exc
    return _validate_record(record, authoritative=True)


def ensure_reference(
    data_dir: str | Path = "./data",
    *,
    offline_test_mode: bool | None = None,
) -> ReferenceArtifact:
    """Load a validated authoritative reference or an explicitly enabled test fixture."""
    data_path = Path(data_dir)
    data_path.mkdir(parents=True, exist_ok=True)
    if offline_test_mode is None:
        offline_test_mode = os.getenv("MITOCHRON_OFFLINE_TEST_MODE", "0").lower() in {"1", "true", "yes"}
    if os.getenv("ENV", "development").lower() == "production":
        offline_test_mode = False

    authoritative = _read_cached(data_path, authoritative=True)
    if authoritative is not None:
        return authoritative

    try:
        artifact = _fetch_authoritative()
        _write_artifact(data_path, artifact)
        return artifact
    except ReferenceValidationError:
        if not offline_test_mode:
            raise

    synthetic = _read_cached(data_path, authoritative=False)
    if synthetic is not None:
        return synthetic
    artifact = _validate_record(_offline_reference(), authoritative=False)
    _write_artifact(data_path, artifact)
    return artifact


def load_reference_or_none(
    data_dir: str | Path = "./data",
    *,
    offline_test_mode: bool | None = None,
) -> tuple[ReferenceArtifact | None, str | None]:
    """Return degraded-service state instead of hiding an unavailable reference at startup."""
    try:
        return ensure_reference(data_dir, offline_test_mode=offline_test_mode), None
    except ReferenceValidationError as exc:
        return None, str(exc)


def reference_loaded(data_dir: str | Path = "./data") -> bool:
    try:
        return _read_cached(Path(data_dir), authoritative=True) is not None
    except ReferenceValidationError:
        return False
