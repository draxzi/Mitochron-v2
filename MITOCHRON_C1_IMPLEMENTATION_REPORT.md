# MITOCHRON V2 Phase C1 implementation report

## Scope and outcome

Phase C1 adds reference integrity, validation, provenance, and safe separation between authoritative and synthetic mitochondrial references. Existing variant calling, analytics, clustering, session handling, upload limits, security behavior, export routes, and AI behavior remain in place.

Production analysis now requires a validated authoritative reference. If NCBI retrieval fails or a cached authoritative reference is invalid, the service starts in degraded mode, reports the failure through health, and returns HTTP 503 for analysis. Synthetic data is available only with explicit `MITOCHRON_OFFLINE_TEST_MODE=1`.

## Baseline verification

The work was performed in `/home/ubuntu/work/mitochron-v2` on branch `phase-c1-reference-provenance`.

The verified baseline commit was:

```text
e4afc83da276a74cc56d8ed1ec0c57e9bb13f155
```

The baseline branch `main` was unchanged. The baseline backend harness passed before C1 changes. The baseline frontend production build passed with the existing large-bundle warning and the existing transitive `dompurify` advisory noted in the inherited audit.

## Authoritative reference and checksum method

The intended authoritative record is NCBI RefSeq accession `NC_012920.1`, described by NCBI as the complete human mitochondrial genome. It was retrieved independently through NCBI Entrez and verified as follows:

- Accession/header: `NC_012920.1 Homo sapiens mitochondrion, complete genome`
- Length: `16,569` bases
- Observed alphabet: `A`, `C`, `G`, `N`, `T`
- Canonical SHA-256: `f156ff3f65bbcc80c7ebb9936dceb96b1477b4f8f535c4e1dbe7baea225cbc66`

Checksum canonicalization is implemented in `backend/reference_manager.py`. The sequence is converted to text, all FASTA whitespace is removed with `split()` and `join()`, and bases are uppercased. The canonical sequence is encoded as ASCII and hashed with SHA-256. FASTA headers and line wrapping are excluded from the digest.

## Architecture changes

`ReferenceArtifact` now carries the sequence together with accession, source, version, digest, length, alphabet validity, authoritative status, validation status, and load time. Its `seq` compatibility property preserves existing callers.

Authoritative runtime files are `NC_012920.1.fasta` and `NC_012920.1.json`. Synthetic runtime files are `NC_012920.synthetic.fasta` and `NC_012920.synthetic.json`. Both files in each pair are written through temporary files and atomically renamed. A partial cache is rejected.

Cached records are validated before loading. Validation checks the expected accession, length, allowed alphabet, metadata, and authoritative checksum. Synthetic records have a separate identifier and are never accepted as authoritative.

`backend.main` uses degraded startup through `load_reference_or_none()`. The health response now includes availability, analysis availability, error state, and `reference_provenance`. Analysis results include the same provenance object. Excel exports add a `Reference_Provenance` worksheet. CSV exports include a `reference_provenance` metadata line before the existing variant table.

The frontend performs the health request and distinguishes `Verified authoritative`, `Synthetic test fixture`, and `Unavailable` in the existing hero status area. No layout redesign was introduced.

## Modified files

- `.env.example`: documents `MITOCHRON_OFFLINE_TEST_MODE`.
- `.gitignore`: ignores authoritative and synthetic runtime cache files.
- `README.md`: documents C1 reference behavior, checksum canonicalization, provenance, and test mode.
- `backend/.env.example`: documents the explicit offline-test setting.
- `backend/README.md`: documents backend reference behavior, health fields, provenance, and test commands.
- `backend/data/README.md`: documents cache separation and degraded behavior.
- `backend/reference_manager.py`: implements validated artifacts, checksum enforcement, cache separation, atomic writes, and degraded loading.
- `backend/main.py`: integrates validated references, analysis gating, health provenance, and result provenance.
- `backend/exporter.py`: adds provenance to Excel and CSV outputs.
- `backend/test_pipeline.py`: uses isolated explicit synthetic mode and checks provenance.
- `backend/test_c1_reference.py`: adds deterministic mocked C1 validation and provenance tests.
- `frontend/src/App.jsx`: displays authoritative, synthetic, or unavailable reference status.

## Tests and build results

The dedicated C1 suite passed:

```text
python3 -m unittest backend.test_c1_reference -v
Ran 5 tests in 0.096s
OK
```

The existing backend regression and security harness passed:

```text
python3 backend/test_pipeline.py
PASS: root/health, CORS, upload, mocked NCBI, variants, frequencies, anomaly flag, clustering, secured exports/chat, general chat, filename and size validation
```

The suite covers mocked authoritative retrieval, accession validation, invalid length, invalid alphabet, checksum/cache corruption, explicit synthetic mode, synthetic filename separation, production analysis gating, health provenance, Excel provenance, and CSV provenance.

Syntax and whitespace checks passed:

```text
python3 -m compileall -q backend
git diff --check
```

The frontend production build passed:

```text
npm run build --prefix frontend
```

The build retained the pre-existing warning that the main minified chunk is approximately 1,068.95 kB. No new build failure was introduced.

## Known limitations

The authoritative reference is retrieved at runtime and is not committed to the repository. Production deployment therefore requires a working NCBI retrieval path or a previously validated authoritative cache.

The synthetic fixture is deterministic and structurally valid, but it is not a scientific replacement for the rCRS and is intended only for offline tests. The C1 tests use mocked network responses and do not depend on live NCBI availability.

The existing frontend still uses the root endpoint for its initial wake-up flow. The added health request supplies reference status after the backend responds. Existing frontend chunk-size and dependency advisory findings remain outside C1.

## Diff summary

The C1 change adds reference validation and provenance across the backend, tests, documentation, and a minimal frontend status indicator. It does not alter variant-calling algorithms, SNP/indel calculations, frequencies, distances, clustering, memory execution architecture, upload limits, session architecture, or AI behavior.

## Commit

Final C1 commit hash: the immutable commit containing this report, available with `git rev-parse HEAD` on `phase-c1-reference-provenance`. No push, merge into `main`, or deployment is performed by this work.
