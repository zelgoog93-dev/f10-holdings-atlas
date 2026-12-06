# holdings_engine

Rust compute-engine foundation for the F10 Holdings Atlas project. It pins
`duckdb-rs 1.10503.1` to the DuckDB 1.5.3 warehouse format and bundles the
Parquet extension into the executable.

## Read-only Warehouse Doctor

Build the binary with Cargo and run the read-only health check against a
release configuration:

```bash
cargo build --release --manifest-path rust/holdings_engine/Cargo.toml
./rust/holdings_engine/target/release/holdings_engine doctor \
  --config config/q1-baseline.example.toml
```

`doctor` resolves the database path from TOML, opens it with DuckDB
`AccessMode::ReadOnly`, and checks the v2.1 release manifest, schema version,
maximum report period, disclosure-boundary exclusion, continuity/strength
invariants, price-date safety, quality separation, and critical table counts.
The required nonempty relations are the two core disclosure facts,
`mart.fact_top10_transition`, `core.fact_stock_period_price`, the stock and
industry continuity marts, and the three presentation relations.
`staging.f10_quality_metadata` is optional: `doctor` reports its row count only
when present and never uses it as a publication gate.

## Batch F10 Reconciliation

Batch F10 reconciliation uses one in-memory DuckDB connection and attaches the
base warehouse read-only:

```bash
./rust/holdings_engine/target/release/holdings_engine reconcile \
  --database ./data/warehouse/holdings.duckdb \
  --f10-dir ./data/f10_deep \
  --pair-file ./data/f10_pairs.csv \
  --out-dir ./data/reconciled \
  --run-id q1_f10_batch
```

The command writes combined code-level, product-level, exception, summary, and
pair-status CSV/Parquet files. Every output is written to a temporary file
first; the manifest is published last as the completion marker. Cache-file
probing is bounded and parallel, while DuckDB uses an eight-thread default. If
DuckDB returns the observed native `bad_weak_ptr` error, the command retries
once at half the requested thread count; other SQL and data errors fail
immediately. Reconciliation SQL runs as 19 named statements so stderr
identifies the exact failing phase.
