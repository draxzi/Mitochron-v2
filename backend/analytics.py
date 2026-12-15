from __future__ import annotations

from collections import Counter

CLASSIFICATIONS = ("Observed", "Uncertain", "Missing", "Unresolved", "Rejected")


def _callable_count(specimens: list[dict], position: int) -> int:
    return sum(position in coverage for specimen in specimens if (coverage := specimen.get("_coverage")))


def summarize(specimens: list[dict], variants: list[dict], rejected_count: int = 0) -> dict:
    eligible = len(specimens)
    by_change: dict[str, dict] = {}
    for variant in variants:
        change = variant["base_change"]
        aggregate = by_change.get(change)
        if aggregate is None:
            aggregate = {"position": int(variant["position"]), "count": 0, "counts": Counter()}
            by_change[change] = aggregate
        aggregate["count"] += 1
        aggregate["counts"][variant.get("classification", "Observed")] += 1

    frequencies = []
    for change, aggregate in by_change.items():
        position = aggregate["position"]
        counts = aggregate["counts"]
        callable_count = _callable_count(specimens, position)
        observation_count = aggregate["count"]
        confirmed_count = counts["Observed"]
        observation_frequency = round(observation_count / callable_count * 100, 2) if callable_count else 0.0
        confirmed_frequency = round(confirmed_count / callable_count * 100, 2) if callable_count else 0.0
        frequencies.append({
            "base_change": change,
            "position": position,
            "count": observation_count,
            "confirmed_count": confirmed_count,
            "uncertain_count": counts["Uncertain"],
            "missing_count": counts["Missing"],
            "unresolved_count": counts["Unresolved"],
            "eligible_count": eligible,
            "callable_count": callable_count,
            "total": eligible,
            "denominator": "callable samples at coordinate",
            "frequency_pct": confirmed_frequency,
            "confirmed_frequency_pct": confirmed_frequency,
            "observation_frequency_pct": observation_frequency,
            "classification": "Observed" if confirmed_count else next((name for name in CLASSIFICATIONS if counts[name]), "Unresolved"),
            "category": "Common" if confirmed_frequency >= 20 else "Rare/Unique",
        })
    frequencies.sort(key=lambda row: (-row["frequency_pct"], row["base_change"]))

    classification_counts = Counter(call.get("classification", "Observed") for call in variants)
    classification_counts["Rejected"] = rejected_count
    classification_summary = {name: classification_counts[name] for name in CLASSIFICATIONS}
    return {
        "total_specimens": eligible,
        "eligible_cohort_count": eligible,
        "rejected_record_count": rejected_count,
        "frequencies": frequencies,
        "common_variants": [x for x in frequencies if x["category"] == "Common" and x["confirmed_count"] > 0],
        "rare_unique_variants": [x for x in frequencies if x["category"] == "Rare/Unique" and x["confirmed_count"] > 0],
        "classification_counts": classification_summary,
        "confirmed_observation_count": classification_counts["Observed"],
        "uncertain_observation_count": classification_counts["Uncertain"],
        "missing_observation_count": classification_counts["Missing"],
        "unresolved_observation_count": classification_counts["Unresolved"],
    }


def clustering(specimens: list[dict], variants: list[dict]) -> dict:
    ids = [s["record_id"] for s in specimens]
    specimen_by_id = {specimen["record_id"]: specimen for specimen in specimens}
    mutation_sets = {record_id: {v["base_change"] for v in variants if v.get("record_id") == record_id and v.get("classification") == "Observed"} for record_id in ids}
    matrix = {a: {b: len(mutation_sets[a] ^ mutation_sets[b]) for b in ids} for a in ids}
    unassigned = set(ids)
    groups = []
    while unassigned:
        seed = sorted(unassigned)[0]
        group = {x for x in unassigned if matrix[seed][x] <= 1}
        unassigned -= group
        groups.append(sorted(group))
    assignments = {record_id: f"Cluster {index + 1}" for index, group in enumerate(groups) for record_id in group}
    return {
        "distance_matrix": matrix,
        "cluster_assignments": assignments,
        "tree": "(" + ",".join(f"{record_id}:0" for record_id in ids) + ");",
        "clusters": [{"name": f"Cluster {index + 1}", "record_ids": group, "specimens": [{"record_id": record_id, "specimen_id": specimen_by_id[record_id]["specimen_id"]} for record_id in group], "specimen_ids": [specimen_by_id[record_id]["specimen_id"] for record_id in group]} for index, group in enumerate(groups)],
    }
