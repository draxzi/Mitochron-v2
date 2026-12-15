from __future__ import annotations
from io import BytesIO, StringIO
import json
from collections import Counter
import pandas as pd


def excel_report(result: dict) -> BytesIO:
    output = BytesIO()
    source_variants = result.get("variants", [])
    variants = pd.DataFrame(source_variants)
    frequencies = pd.DataFrame(result.get("summary", {}).get("frequencies", []))
    mutation_counts = Counter(variant.get("record_id") for variant in source_variants)
    cluster_assignments = result.get("clustering", {}).get("cluster_assignments", {})
    clusters = pd.DataFrame([{"record_id": s.get("record_id", s["specimen_id"]), "specimen_id": s["specimen_id"], "source_identifier": s.get("source_identifier", s["specimen_id"]), "region": s["region"], "mutation_count": mutation_counts.get(s.get("record_id", s["specimen_id"]), 0), "cluster": cluster_assignments.get(s.get("record_id", s["specimen_id"]), "")} for s in result.get("specimens", [])])
    provenance = pd.DataFrame([result.get("reference_provenance", {})])
    classification = pd.DataFrame([result.get("summary", {}).get("classification_counts", {})])
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        variants.to_excel(writer, sheet_name="Variant_Calls", index=False)
        frequencies.to_excel(writer, sheet_name="SNP_Frequencies", index=False)
        clusters.to_excel(writer, sheet_name="Specimen_Clusters", index=False)
        provenance.to_excel(writer, sheet_name="Reference_Provenance", index=False)
        classification.to_excel(writer, sheet_name="Classification_QC", index=False)
    output.seek(0)
    return output


def csv_report(result: dict) -> StringIO:
    output = StringIO()
    provenance = json.dumps(result.get("reference_provenance", {}), separators=(",", ":"), sort_keys=True)
    output.write(f"# reference_provenance={provenance}\n")
    classification = json.dumps(result.get("summary", {}).get("classification_counts", {}), separators=(",", ":"), sort_keys=True)
    output.write(f"# classification_counts={classification}\n")
    pd.DataFrame(result.get("variants", [])).to_csv(output, index=False)
    output.seek(0)
    return output
