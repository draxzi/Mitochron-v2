from __future__ import annotations

import io
import hashlib
import os
import re
from collections import Counter
from Bio import Entrez, SeqIO
from .security import MAX_FASTA_RECORDS, VALID_IUPAC

REGION_RE = re.compile(r"\b(NW|NE|SE|SW|North(?:west|east)?|South(?:west|east)?)\b", re.I)


def infer_region(text: str, default: str = "Unknown") -> str:
    match = REGION_RE.search(text or "")
    if not match:
        return default
    value = match.group(1).upper()
    return {"NORTHWEST": "NW", "NORTHEAST": "NE", "SOUTHWEST": "SW", "SOUTHEAST": "SE"}.get(value, value)


def _specimen(record, region_label: str | None = None, record_id: str | None = None) -> dict:
    sequence = str(record.seq).upper().replace(" ", "").replace("-", "")
    if not sequence or not set(sequence) <= (VALID_IUPAC - {"-"}):
        raise ValueError(f"Invalid IUPAC nucleotide sequence for {record.id}")
    specimen_id = str(record.id)
    source_identifier = str(record.description)
    return {
        "record_id": record_id or specimen_id,
        "specimen_id": specimen_id,
        "source_identifier": source_identifier,
        "region": region_label or infer_region(f"{record.id} {record.description}"),
        "title": str(record.description),
        "sequence": sequence,
    }


def parse_fasta_detailed(content: bytes, region_label: str | None = None, source_name: str = "upload") -> tuple[list[dict], list[dict]]:
    """Parse every FASTA record independently so one bad record does not discard a batch."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return [], [{"source": source_name, "record_index": None, "specimen_id": None, "record_id": None, "classification": "Rejected", "error": f"FASTA is not valid UTF-8: {exc}"}]

    specimens: list[dict] = []
    errors: list[dict] = []
    try:
        with io.StringIO(text) as handle:
            iterator = SeqIO.parse(handle, "fasta")
            for record_index, record in enumerate(iterator, start=1):
                try:
                    specimens.append(_specimen(record, region_label, f"{source_name}::record-{record_index}"))
                except Exception as exc:
                    errors.append({"source": source_name, "record_index": record_index, "specimen_id": str(getattr(record, "id", "unknown")), "record_id": f"{source_name}::record-{record_index}", "classification": "Rejected", "error": str(exc)})
    except Exception as exc:
        errors.append({"source": source_name, "record_index": None, "specimen_id": None, "record_id": None, "classification": "Rejected", "error": f"FASTA parser error: {exc}"})

    if not specimens and not errors:
        errors.append({"source": source_name, "record_index": None, "specimen_id": None, "record_id": None, "classification": "Rejected", "error": "No FASTA records were found"})
    if len(specimens) > MAX_FASTA_RECORDS:
        errors.append({"source": source_name, "record_index": None, "specimen_id": None, "record_id": None, "classification": "Rejected", "error": f"A maximum of {MAX_FASTA_RECORDS} FASTA records is allowed per upload"})
        specimens = specimens[:MAX_FASTA_RECORDS]
    return specimens, errors


def parse_fasta(content: bytes, region_label: str | None = None) -> list[dict]:
    specimens, errors = parse_fasta_detailed(content, region_label)
    if errors:
        raise ValueError(errors[0]["error"])
    return specimens


def _ncbi_identity_base(record) -> str:
    accessions = record.annotations.get("accessions", []) if getattr(record, "annotations", None) else []
    return str(accessions[0] if accessions else record.id or record.description.split()[0])


def _ncbi_content_fingerprint(record) -> str:
    """Hash stable record content; identical records remain explicitly scoped duplicates."""
    payload = "\x1f".join((str(record.id), str(record.description), str(record.seq).upper())).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def _ncbi_specimens(records, region_label: str | None = None) -> list[dict]:
    records = list(records)
    identity_keys = [(_ncbi_identity_base(record), _ncbi_content_fingerprint(record)) for record in records]
    duplicate_counts = Counter(identity_keys)
    occurrences = Counter()
    specimens = []
    for record, (base, fingerprint) in zip(records, identity_keys):
        identity_key = (base, fingerprint)
        occurrences[identity_key] += 1
        suffix = f"::occurrence-{occurrences[identity_key]}" if duplicate_counts[identity_key] > 1 else ""
        record_id = f"ncbi::{base}::content-{fingerprint}{suffix}"
        specimens.append(_specimen(record, region_label, record_id))
    return specimens


def fetch_ncbi(query: str, max_samples: int = 20, region_label: str | None = None) -> list[dict]:
    normalized_query = " ".join(query.split())
    if not normalized_query:
        raise ValueError("NCBI query cannot be empty")
    max_samples = max(15, min(int(max_samples), 100))
    email = os.getenv("NCBI_EMAIL")
    if not email:
        raise RuntimeError("NCBI_EMAIL is required for NCBI ingestion")
    Entrez.email = email
    Entrez.tool = "MITOCHRON"
    with Entrez.esearch(db="nuccore", term=normalized_query, retmax=max_samples, retmode="xml") as handle:
        ids = Entrez.read(handle).get("IdList", [])
    if not ids:
        return []
    with Entrez.efetch(db="nuccore", id=ids, rettype="fasta", retmode="text") as handle:
        records = list(SeqIO.parse(handle, "fasta"))
    if len(records) > MAX_FASTA_RECORDS:
        records = records[:MAX_FASTA_RECORDS]
    return _ncbi_specimens(records, region_label)
