from __future__ import annotations

from Bio.Align import PairwiseAligner

AMBIGUOUS = set("NWRYSMKBDHV")


def _effect(position: int, length: int, kind: str) -> str:
    dloop = position <= 576 or position >= 16024
    if dloop:
        return "Non-coding / D-Loop"
    return "Frameshift" if kind in {"Del", "Ins"} and length % 3 else "Coding Region Variant"


def _qv(base: str, exact: bool) -> int:
    if base.upper() in AMBIGUOUS:
        return 3
    return 40 if exact else 30


def _aligned_columns(specimen: dict, reference: str) -> list[tuple[str, str, int]]:
    aligner = PairwiseAligner()
    aligner.mode = "global"
    aligner.match_score = 2
    aligner.mismatch_score = -3
    aligner.open_gap_score = -8
    aligner.extend_gap_score = -1
    alignment = aligner.align(reference, specimen["sequence"])[0]
    blocks_ref, blocks_query = alignment.aligned
    columns: list[tuple[str, str, int]] = []
    ref_cursor = 0
    q_cursor = 0
    for (r0, r1), (q0, q1) in zip(blocks_ref, blocks_query):
        while ref_cursor < r0:
            columns.append((reference[ref_cursor], "-", ref_cursor + 1)); ref_cursor += 1
        while q_cursor < q0:
            columns.append(("-", specimen["sequence"][q_cursor], ref_cursor + 1)); q_cursor += 1
        for rpos, qpos in zip(range(r0, r1), range(q0, q1)):
            columns.append((reference[rpos], specimen["sequence"][qpos], rpos + 1))
        ref_cursor, q_cursor = r1, q1
    while ref_cursor < len(reference):
        columns.append((reference[ref_cursor], "-", ref_cursor + 1)); ref_cursor += 1
    while q_cursor < len(specimen["sequence"]):
        columns.append(("-", specimen["sequence"][q_cursor], ref_cursor + 1)); q_cursor += 1
    return columns


def alignment_coverage(specimen: dict, reference: str) -> set[int]:
    """Return reference coordinates with a non-gap query base in the actual alignment."""
    return {position for ref_base, query_base, position in _aligned_columns(specimen, reference) if ref_base != "-" and query_base != "-"}


def _calls_from_columns(specimen: dict, columns: list[tuple[str, str, int]]) -> list[dict]:
    calls = []
    i = 0
    while i < len(columns):
        ref_base, query_base, pos = columns[i]
        if ref_base == query_base:
            i += 1; continue
        if ref_base != "-" and query_base != "-":
            j = i
            while j < len(columns) and columns[j][0] != "-" and columns[j][1] != "-" and columns[j][0] != columns[j][1]: j += 1
            for k in range(i, j):
                rb, qb, p = columns[k]
                qv = _qv(qb, False)
                classification = "Uncertain" if qb.upper() in AMBIGUOUS else "Observed"
                calls.append(_record(specimen, f"{p}{rb}>{qb}", p, 1, "Sub", qv, classification))
            i = j; continue
        if ref_base == "-":
            inserted = []
            j = i
            while j < len(columns) and columns[j][0] == "-": inserted.append(columns[j][1]); j += 1
            anchor = max(1, pos - 1)
            calls.append(_record(specimen, f"{anchor}_{pos}ins{''.join(inserted)}", anchor, len(inserted), "Ins", _qv(inserted[0], False), "Unresolved"))
            i = j; continue
        deleted = []
        j = i
        while j < len(columns) and columns[j][1] == "-": deleted.append(columns[j][0]); j += 1
        calls.append(_record(specimen, f"{pos}del{''.join(deleted)}", pos, len(deleted), "Del", 35, "Missing"))
        i = j
    return calls


def call_variants(specimen: dict, reference: str) -> list[dict]:
    columns = _aligned_columns(specimen, reference)
    specimen["_coverage"] = {position for ref_base, query_base, position in columns if ref_base != "-" and query_base != "-"}
    return _calls_from_columns(specimen, columns)


def _record(specimen, change: str, position: int, length: int, kind: str, qv: int, classification: str) -> dict:
    return {
        "record_id": specimen.get("record_id", specimen["specimen_id"]), "specimen_id": specimen["specimen_id"], "source_identifier": specimen.get("source_identifier", specimen["specimen_id"]), "region": specimen["region"], "base_change": change, "classification": classification,
        "roi": "NC_012920", "position": int(position), "length": int(length), "type": kind,
        "qv_score": max(1, min(50, int(qv))), "effect": _effect(position, length, kind),
        "is_anomaly": qv < 15,
    }
