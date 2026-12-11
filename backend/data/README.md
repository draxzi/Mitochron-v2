# Runtime reference cache

Authoritative files `NC_012920.1.fasta` and `NC_012920.1.json` are intentionally not committed. The backend downloads and validates the human mitochondrial reference sequence `NC_012920.1` from NCBI RefSeq when `NCBI_EMAIL` is configured. The cache is runtime-generated and ignored by Git.

For offline tests without NCBI access, set `MITOCHRON_OFFLINE_TEST_MODE=1`. The deterministic fixture is stored only as `NC_012920.synthetic.fasta` and `NC_012920.synthetic.json`, and is a test convenience rather than a validated replacement. Without explicit offline mode, unavailable or corrupted authoritative references produce degraded health and analysis is disabled.
