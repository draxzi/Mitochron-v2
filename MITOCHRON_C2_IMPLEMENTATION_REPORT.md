# MITOCHRON V2 Phase C2 implementation report

## Scope and branch preservation

Phase C2 was implemented on `phase-c2-scientific-classification`, created from frozen C1 commit `56bdc442eae1f941b568fe14bcb339e130c795b6`.

The verified `main` baseline remains `e4afc83da276a74cc56d8ed1ec0c57e9bb13f155`. The frozen C1 branch was not modified. No push, merge, or deployment was performed.

C2 is limited to scientific classification, stable record identity, duplicate-safe handling, classification-aware frequency summaries, and consistent output propagation. Variant alignment, process-pool architecture, upload limits, session authorization, chat, and AI behavior were not redesigned.

## Scientific classification definitions

- **Observed:** An unambiguous A, C, G, or T substitution with a uniquely interpretable allele.
- **Uncertain:** An ambiguous IUPAC nucleotide observation such as N, R, or W. The call remains visible, but it is not counted as a confirmed allele.
- **Missing:** An alignment gap representing unavailable coverage at a reference coordinate. Missing data is not converted to the reference allele.
- **Unresolved:** An insertion or other observation whose coordinate or allele cannot be uniquely established by the current caller. Such calls remain visible without invented coordinates.
- **Rejected:** An invalid input record or failed input processing path. Rejected records do not enter accepted specimens or analytical denominators.

Substitutions receive `Observed` or `Uncertain` based on the query allele. Deletion calls are marked `Missing` because the alignment gap does not establish callable coverage. Insertions are marked `Unresolved` because placement is not uniquely established by the current representation.

## Stable record identity

Every accepted FASTA record now receives a deterministic `record_id` based on its source and record position. The original FASTA identifier is preserved as `source_identifier` and the existing `specimen_id` display field. Duplicate headers therefore remain separate records, including records with identical sequence content and records with different sequences.

Internal variant grouping, clustering, session result joins, and export joins use `record_id`. Display fields remain available for existing UI behavior. Record IDs are data identifiers only and are never used as authentication credentials.

## Duplicate FASTA handling

A file named `duplicates.fasta` produces IDs such as `duplicates.fasta::record-1`, `duplicates.fasta::record-2`, and `duplicates.fasta::record-3`. Identical source identifiers do not overwrite dictionary entries because all analytical maps are keyed by `record_id`.

## Frequency denominators

Each frequency row reports:

- `eligible_count`: accepted records in the cohort.
- `callable_count`: accepted records whose sequence covers the reported coordinate.
- `confirmed_count`: calls classified as `Observed`.
- `uncertain_count`, `missing_count`, and `unresolved_count`: non-confirmed observations reported separately.
- `denominator`: `callable samples at coordinate`.
- `confirmed_frequency_pct`: confirmed observed count divided by callable count.
- `frequency_pct`: the primary confirmed frequency, equal to `confirmed_frequency_pct`.
- `observation_frequency_pct`: reported-observation count divided by callable count, retained as a separate uncertainty-aware metric.

Rejected records are excluded from `eligible_count`. Uncertain, missing, and unresolved observations do not contribute to `confirmed_count`, `frequency_pct`, or `confirmed_frequency_pct`. The existing `count` and `total` fields remain available for compatibility. Frontend charts, hotspot detection, tables, and PDF exports now consume the primary confirmed `frequency_pct`.

## Output changes

Analysis results now contain `record_id`, `source_identifier`, and `classification` fields. Summary output contains classification counts and denominator fields. Excel exports retain existing sheets and add `Classification_QC`; variant and cluster sheets include identity and classification data. CSV metadata includes classification counts, and its variant table includes classification and record identity fields. Cluster outputs use record-ID assignments and duplicate-safe record objects without a specimen-ID keyed map.

The frontend received only a minimal display update. Frequency rows show confirmed and callable counts plus uncertainty. Variant rows show the classification field. Existing routes, session authorization, and layout remain intact.

## Files changed

- `backend/ingestion.py`: stable IDs, full source identifiers, accession-based NCBI identity, and rejected-input classification.
- `backend/variant_caller.py`: explicit call classification and alignment-derived coverage.
- `backend/analytics.py`: observed-only confirmed counts, callable denominators, QC counts, and record-ID clustering joins.
- `backend/main.py`: record-ID normalization, coverage propagation, and classification-aware summaries.
- `backend/exporter.py`: identity, classification, denominator, and QC export fields.
- `frontend/src/DashboardOverview.jsx`: minimal classification and denominator display.
- `README.md`: scientific classification and frequency documentation.
- `backend/README.md`: C2 output and test documentation.
- `backend/test_pipeline.py`: updated confirmed-frequency regression contract.
- `backend/test_c2_scientific_classification.py`: focused deterministic and real-alignment C2 tests.
- `MITOCHRON_C2_IMPLEMENTATION_REPORT.md`: this report.

## Tests and actual results

Focused C2 tests passed:

```text
python3 -m unittest backend.test_c2_scientific_classification -v
Ran 7 tests in 5.673s
OK
```

C1 tests passed:

```text
python3 -m unittest backend.test_c1_reference -v
Ran 7 tests in 0.047s
OK
```

The existing regression harness passed:

```text
python3 backend/test_pipeline.py
PASS: root/health, CORS, upload, mocked NCBI, variants, frequencies, anomaly flag, clustering, secured exports/chat, general chat, filename and size validation
```

Compilation and diff checks passed:

```text
python3 -m compileall -q backend
git diff --check
```

The frontend production build passed:

```text
npm run build --prefix frontend
✓ built in 1.68s
```

The existing frontend warning remains: the main minified chunk is approximately 1,069.22 kB. No new build failure was introduced.

## Scientific assumptions and limitations

The current global alignment does not infer read-level coverage or laboratory quality. C2 uses actual aligned reference/query columns as the available sequence-level coverage signal. Deletion calls are marked `Missing`, and insertion calls are marked `Unresolved`; neither is converted into a confirmed allele. NCBI records use accession-based IDs with occurrence suffixes for duplicate accessions.

The legacy `count` and `total` fields remain for compatibility. Confirmed consumers should use `frequency_pct`, `confirmed_count`, `confirmed_frequency_pct`, and the explicit denominator fields. Observation-only reporting uses `observation_frequency_pct`.

No pathogenicity, clinical, identity, ancestry, or haplogroup conclusions were added.

## Commit

The completed implementation is committed locally on `phase-c2-scientific-classification`. The final commit hash is available with `git rev-parse HEAD` after the local commit is created. No push, merge into `main`, or deployment is performed.
