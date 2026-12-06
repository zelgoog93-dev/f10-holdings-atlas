use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File};
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::time::Instant;

use anyhow::{Context, Result, anyhow, bail};
use duckdb::{Connection, params};
use serde::Serialize;

const RECONCILE_SQL: &str = include_str!("../sql/reconcile.sql");
const RECONCILE_STATEMENT_MARKER: &str = "-- holdings-engine:statement ";

#[derive(Debug, Clone)]
pub struct ReconcileConfig {
    pub database_path: PathBuf,
    pub snapshot_table: String,
    pub f10_dir: PathBuf,
    pub pair_file: PathBuf,
    pub output_dir: PathBuf,
    pub run_id: String,
    pub share_abs_tol: f64,
    pub share_rel_tol: f64,
    pub value_abs_tol: f64,
    pub value_rel_tol: f64,
    pub threads: usize,
    pub memory_limit: String,
    pub write_parquet: bool,
    pub overwrite: bool,
}

#[derive(Debug, Serialize)]
pub struct ReconcileManifest {
    pub status: String,
    pub run_id: String,
    pub engine_version: String,
    pub duckdb_version: String,
    pub database_path: String,
    pub snapshot_table: String,
    pub pair_count: i64,
    pub detail_available_pairs: i64,
    pub summary_available_pairs: i64,
    pub f10_detail_rows: i64,
    pub local_detail_rows: i64,
    pub code_level_rows: i64,
    pub product_level_rows: i64,
    pub exception_rows: i64,
    pub summary_rows: i64,
    pub summary_difference_pairs: i64,
    pub requested_threads: usize,
    pub effective_threads: usize,
    pub compute_attempts: u32,
    pub pair_probe_ms: u128,
    pub database_compute_ms: u128,
    pub output_publish_ms: u128,
    pub elapsed_ms: u128,
    pub outputs: BTreeMap<String, String>,
}

#[derive(Debug, Clone, Eq, PartialEq, Ord, PartialOrd)]
struct PairInput {
    stock_code: String,
    report_date: String,
    detail_path: PathBuf,
    summary_path: PathBuf,
    detail_available: bool,
    summary_available: bool,
}

#[derive(Debug, Clone, Eq, PartialEq, Ord, PartialOrd)]
struct PairProbeInput {
    stock_code: String,
    report_date: String,
    detail_path: PathBuf,
    summary_path: PathBuf,
    detail_allowed: bool,
    summary_allowed: bool,
}

struct OutputSpec<'a> {
    name: &'a str,
    query: &'a str,
}

pub fn run_reconcile(config: &ReconcileConfig) -> Result<ReconcileManifest> {
    let started = Instant::now();
    validate_run_id(&config.run_id)?;
    validate_qualified_identifier(&config.snapshot_table)?;
    if config.threads == 0 {
        bail!("threads must be at least 1");
    }
    if !config.share_abs_tol.is_finite()
        || !config.share_rel_tol.is_finite()
        || !config.value_abs_tol.is_finite()
        || !config.value_rel_tol.is_finite()
    {
        bail!("reconciliation tolerances must be finite");
    }

    let database_path = canonical_file(&config.database_path, "database")?;
    let f10_dir = canonical_dir(&config.f10_dir, "F10 directory")?;
    let pair_file = canonical_file(&config.pair_file, "pair file")?;
    fs::create_dir_all(&config.output_dir).with_context(|| {
        format!(
            "failed to create output directory: {}",
            config.output_dir.display()
        )
    })?;
    let output_dir = fs::canonicalize(&config.output_dir).with_context(|| {
        format!(
            "failed to resolve output directory: {}",
            config.output_dir.display()
        )
    })?;

    let pair_probe_started = Instant::now();
    let pairs = read_pairs(&pair_file, &f10_dir, config.threads)?;
    let pair_probe_ms = pair_probe_started.elapsed().as_millis();
    if pairs.is_empty() {
        bail!("pair file contains no valid stock/report-date pairs");
    }
    let detail_files: Vec<PathBuf> = pairs
        .iter()
        .filter(|pair| pair.detail_available)
        .map(|pair| pair.detail_path.clone())
        .collect();
    let summary_files: Vec<PathBuf> = pairs
        .iter()
        .filter(|pair| pair.summary_available)
        .map(|pair| pair.summary_path.clone())
        .collect();

    let database_compute_started = Instant::now();
    let requested_threads = config.threads;
    let mut effective_threads = requested_threads;
    let mut compute_attempts = 0_u32;
    let conn = loop {
        compute_attempts += 1;
        match build_reconciliation_connection(
            config,
            &database_path,
            &pairs,
            &detail_files,
            &summary_files,
            effective_threads,
        ) {
            Ok(conn) => break conn,
            Err(error)
                if compute_attempts == 1
                    && effective_threads > 1
                    && retryable_native_duckdb_error(&error) =>
            {
                effective_threads = (effective_threads / 2).max(1);
                eprintln!(
                    "holdings_engine warning: DuckDB bad_weak_ptr; retrying once with {effective_threads} threads"
                );
            }
            Err(error) => return Err(error),
        }
    };

    let duckdb_version: String = conn.query_row("SELECT version()", [], |row| row.get(0))?;
    let pair_count = scalar_count(&conn, "SELECT COUNT(*) FROM requested_pairs")?;
    let detail_available_pairs = scalar_count(
        &conn,
        "SELECT COUNT(*) FROM requested_pairs WHERE detail_available",
    )?;
    let summary_available_pairs = scalar_count(
        &conn,
        "SELECT COUNT(*) FROM requested_pairs WHERE summary_available",
    )?;
    let f10_detail_rows = scalar_count(&conn, "SELECT COUNT(*) FROM f10_detail_norm")?;
    let local_detail_rows = scalar_count(&conn, "SELECT COUNT(*) FROM local_detail_norm")?;
    let code_level_rows = scalar_count(
        &conn,
        "SELECT COUNT(*) FROM comparison_rows WHERE level = 'fund_code'",
    )?;
    let product_level_rows = scalar_count(
        &conn,
        "SELECT COUNT(*) FROM comparison_rows WHERE level = 'fund_product'",
    )?;
    let exception_rows = scalar_count(
        &conn,
        "SELECT COUNT(*) FROM comparison_rows WHERE classification <> 'matched_within_tolerance'",
    )?;
    let summary_rows = scalar_count(&conn, "SELECT COUNT(*) FROM reconciliation_summary")?;
    let summary_difference_pairs = scalar_count(
        &conn,
        "SELECT COUNT(*) FROM pair_status WHERE summary_reconcile_status = 'summary_difference'",
    )?;
    let database_compute_ms = database_compute_started.elapsed().as_millis();

    let specs = [
        OutputSpec {
            name: "code_level",
            query: "SELECT * FROM comparison_rows WHERE level = 'fund_code' ORDER BY stock_code, report_date, match_key",
        },
        OutputSpec {
            name: "product_level",
            query: "SELECT * FROM comparison_rows WHERE level = 'fund_product' ORDER BY stock_code, report_date, match_key",
        },
        OutputSpec {
            name: "exceptions",
            query: "SELECT * FROM comparison_rows WHERE classification <> 'matched_within_tolerance' ORDER BY level, stock_code, report_date, match_key",
        },
        OutputSpec {
            name: "summary",
            query: "SELECT * FROM reconciliation_summary ORDER BY level, stock_code, report_date, classification",
        },
        OutputSpec {
            name: "pair_status",
            query: "SELECT * FROM pair_status ORDER BY stock_code, report_date",
        },
    ];
    let output_publish_started = Instant::now();
    let outputs = publish_outputs(
        &conn,
        &output_dir,
        &config.run_id,
        &specs,
        config.write_parquet,
        config.overwrite,
    )?;
    let output_publish_ms = output_publish_started.elapsed().as_millis();

    let mut manifest = ReconcileManifest {
        status: "PASSED".to_owned(),
        run_id: config.run_id.clone(),
        engine_version: env!("CARGO_PKG_VERSION").to_owned(),
        duckdb_version,
        database_path: database_path.display().to_string(),
        snapshot_table: config.snapshot_table.clone(),
        pair_count,
        detail_available_pairs,
        summary_available_pairs,
        f10_detail_rows,
        local_detail_rows,
        code_level_rows,
        product_level_rows,
        exception_rows,
        summary_rows,
        summary_difference_pairs,
        requested_threads,
        effective_threads,
        compute_attempts,
        pair_probe_ms,
        database_compute_ms,
        output_publish_ms,
        elapsed_ms: started.elapsed().as_millis(),
        outputs,
    };
    let manifest_path = output_dir.join(format!(
        "f10_reconciliation_{}_manifest.json",
        config.run_id
    ));
    manifest.outputs.insert(
        "manifest_json".to_owned(),
        manifest_path.display().to_string(),
    );
    publish_manifest(&manifest_path, &manifest, config.overwrite)?;
    Ok(manifest)
}

fn build_reconciliation_connection(
    config: &ReconcileConfig,
    database_path: &Path,
    pairs: &[PairInput],
    detail_files: &[PathBuf],
    summary_files: &[PathBuf],
    threads: usize,
) -> Result<Connection> {
    let conn = Connection::open_in_memory().context("failed to open in-memory DuckDB")?;
    configure_connection(&conn, config, threads)?;
    attach_source(&conn, database_path, &config.snapshot_table)?;
    load_requested_pairs(&conn, pairs)?;
    create_csv_source_views(&conn, detail_files, summary_files)?;
    create_reconcile_options(&conn, config)?;
    execute_reconcile_sql(&conn)?;
    Ok(conn)
}

fn execute_reconcile_sql(conn: &Connection) -> Result<()> {
    for (name, sql) in reconcile_statements(RECONCILE_SQL)? {
        let started = Instant::now();
        conn.execute_batch(&sql)
            .with_context(|| format!("Rust batch reconciliation SQL failed at phase {name}"))?;
        eprintln!(
            "holdings_engine phase={name} status=PASSED elapsed_ms={}",
            started.elapsed().as_millis()
        );
    }
    Ok(())
}

fn reconcile_statements(sql: &str) -> Result<Vec<(String, String)>> {
    let mut statements = Vec::new();
    let mut current_name: Option<String> = None;
    let mut current_sql = String::new();

    for line in sql.lines() {
        if let Some(name) = line.strip_prefix(RECONCILE_STATEMENT_MARKER) {
            if let Some(previous_name) = current_name.take() {
                let statement = current_sql.trim();
                if statement.is_empty() {
                    bail!("reconciliation SQL phase {previous_name} is empty");
                }
                statements.push((previous_name, statement.to_owned()));
                current_sql.clear();
            } else if !current_sql.trim().is_empty() {
                bail!("reconciliation SQL contains content before its first phase marker");
            }
            let name = name.trim();
            if name.is_empty()
                || !name
                    .chars()
                    .all(|ch| ch.is_ascii_alphanumeric() || ch == '_')
            {
                bail!("invalid reconciliation SQL phase name: {name}");
            }
            current_name = Some(name.to_owned());
        } else {
            current_sql.push_str(line);
            current_sql.push('\n');
        }
    }

    if let Some(name) = current_name {
        let statement = current_sql.trim();
        if statement.is_empty() {
            bail!("reconciliation SQL phase {name} is empty");
        }
        statements.push((name, statement.to_owned()));
    }
    if statements.is_empty() {
        bail!("reconciliation SQL contains no named phases");
    }
    Ok(statements)
}

fn retryable_native_duckdb_error(error: &anyhow::Error) -> bool {
    error.chain().any(|cause| {
        cause
            .to_string()
            .to_ascii_lowercase()
            .contains("bad_weak_ptr")
    })
}

fn configure_connection(conn: &Connection, config: &ReconcileConfig, threads: usize) -> Result<()> {
    conn.execute_batch(&format!(
        "SET threads = {}; SET memory_limit = '{}'; SET preserve_insertion_order = false;",
        threads,
        sql_escape(&config.memory_limit)
    ))
    .context("failed to configure DuckDB execution limits")?;
    Ok(())
}

fn attach_source(conn: &Connection, database_path: &Path, snapshot_table: &str) -> Result<()> {
    let database_sql_path = sql_escape(&duckdb_path(database_path));
    conn.execute_batch(&format!(
        "ATTACH '{database_sql_path}' AS source_db (READ_ONLY); \
         CREATE TEMP VIEW source_snapshot AS \
         SELECT \
             CAST(fund_share_code AS VARCHAR) AS fund_code, \
             CAST(stock_code AS VARCHAR) AS stock_code, \
             CAST(report_period_end AS VARCHAR) AS report_date, \
             CAST(COALESCE(fund_name, '') AS VARCHAR) AS fund_name, \
             CAST(COALESCE(shares, 0.0) AS DOUBLE) AS shares, \
             CAST(COALESCE(market_value, 0.0) AS DOUBLE) AS market_value, \
             CAST(COALESCE(asset_type, '') AS VARCHAR) AS asset_type \
         FROM source_db.{snapshot_table};"
    ))
    .with_context(|| {
        format!(
            "failed to attach source database read-only or bind snapshot table {snapshot_table}"
        )
    })?;
    Ok(())
}

fn load_requested_pairs(conn: &Connection, pairs: &[PairInput]) -> Result<()> {
    conn.execute_batch(
        "CREATE TEMP TABLE requested_pairs_input ( \
             stock_code VARCHAR, report_date_text VARCHAR, \
             detail_available BOOLEAN, summary_available BOOLEAN \
         );",
    )?;
    {
        let mut appender = conn.appender("requested_pairs_input")?;
        for pair in pairs {
            appender.append_row(params![
                &pair.stock_code,
                &pair.report_date,
                pair.detail_available,
                pair.summary_available
            ])?;
        }
        appender.flush()?;
    }
    conn.execute_batch(
        "CREATE TEMP TABLE requested_pairs AS \
         SELECT stock_code, CAST(report_date_text AS DATE) AS report_date, \
                detail_available, summary_available \
         FROM requested_pairs_input;",
    )?;
    Ok(())
}

fn create_csv_source_views(
    conn: &Connection,
    detail_files: &[PathBuf],
    summary_files: &[PathBuf],
) -> Result<()> {
    if detail_files.is_empty() {
        conn.execute_batch(
            "CREATE TEMP TABLE f10_detail_raw ( \
                 query_stock_code VARCHAR, query_report_date VARCHAR, SECUCODE VARCHAR, \
                 SECURITY_CODE VARCHAR, REPORT_DATE VARCHAR, FUND_DERIVECODE VARCHAR, \
                 HOLDER_CODE VARCHAR, HOLDER_NAME VARCHAR, TOTAL_SHARES VARCHAR, \
                 HOLD_VALUE VARCHAR, HOLD_MARKET_CAP VARCHAR, filename VARCHAR \
             );",
        )?;
    } else {
        conn.execute_batch(&format!(
            "CREATE TEMP VIEW f10_detail_raw AS \
             SELECT * FROM read_csv_auto({}, header = true, all_varchar = true, \
                 union_by_name = true, ignore_errors = true, filename = true);",
            sql_path_list(detail_files)
        ))
        .context("failed to bind F10 detail CSV files")?;
    }

    if summary_files.is_empty() {
        conn.execute_batch(
            "CREATE TEMP TABLE f10_summary_raw ( \
                 query_stock_code VARCHAR, query_report_date VARCHAR, SECUCODE VARCHAR, \
                 SECURITY_CODE VARCHAR, REPORT_DATE VARCHAR, ORG_TYPE VARCHAR, \
                 ORG_TYPE_NAME VARCHAR, HOULD_NUM VARCHAR, TOTAL_SHARES VARCHAR, \
                 HOLD_VALUE VARCHAR, FREE_MARKET_CAP VARCHAR, filename VARCHAR \
             );",
        )?;
    } else {
        conn.execute_batch(&format!(
            "CREATE TEMP VIEW f10_summary_raw AS \
             SELECT * FROM read_csv_auto({}, header = true, all_varchar = true, \
                 union_by_name = true, ignore_errors = true, filename = true);",
            sql_path_list(summary_files)
        ))
        .context("failed to bind F10 summary CSV files")?;
    }
    Ok(())
}

fn create_reconcile_options(conn: &Connection, config: &ReconcileConfig) -> Result<()> {
    conn.execute_batch(
        "CREATE TEMP TABLE reconcile_options ( \
             share_abs_tol DOUBLE, share_rel_tol DOUBLE, \
             value_abs_tol DOUBLE, value_rel_tol DOUBLE \
         );",
    )?;
    conn.execute(
        "INSERT INTO reconcile_options VALUES (?, ?, ?, ?)",
        params![
            config.share_abs_tol,
            config.share_rel_tol,
            config.value_abs_tol,
            config.value_rel_tol
        ],
    )?;
    Ok(())
}

fn publish_outputs(
    conn: &Connection,
    output_dir: &Path,
    run_id: &str,
    specs: &[OutputSpec<'_>],
    write_parquet: bool,
    overwrite: bool,
) -> Result<BTreeMap<String, String>> {
    let mut pending: Vec<(PathBuf, PathBuf, String)> = Vec::new();
    for spec in specs {
        let stem = format!("f10_reconciliation_{run_id}_{}", spec.name);
        let csv_final = output_dir.join(format!("{stem}.csv"));
        let csv_temp = output_dir.join(format!(".{stem}.csv.tmp-{}", std::process::id()));
        remove_if_exists(&csv_temp)?;
        if csv_final.exists() && !overwrite {
            bail!("output already exists: {}", csv_final.display());
        }
        if let Err(error) = conn.execute_batch(&format!(
            "COPY ({}) TO '{}' (FORMAT CSV, HEADER, DELIMITER ',');",
            spec.query,
            sql_escape(&duckdb_path(&csv_temp))
        )) {
            cleanup_pending(&pending);
            remove_if_exists(&csv_temp)?;
            return Err(error).with_context(|| format!("failed to export {} CSV", spec.name));
        }
        pending.push((csv_temp, csv_final, format!("{}_csv", spec.name)));

        if write_parquet {
            let parquet_final = output_dir.join(format!("{stem}.parquet"));
            let parquet_temp =
                output_dir.join(format!(".{stem}.parquet.tmp-{}", std::process::id()));
            remove_if_exists(&parquet_temp)?;
            if parquet_final.exists() && !overwrite {
                cleanup_pending(&pending);
                bail!("output already exists: {}", parquet_final.display());
            }
            if let Err(error) = conn.execute_batch(&format!(
                "COPY ({}) TO '{}' (FORMAT PARQUET, COMPRESSION ZSTD);",
                spec.query,
                sql_escape(&duckdb_path(&parquet_temp))
            )) {
                cleanup_pending(&pending);
                remove_if_exists(&parquet_temp)?;
                return Err(error)
                    .with_context(|| format!("failed to export {} Parquet", spec.name));
            }
            pending.push((
                parquet_temp,
                parquet_final,
                format!("{}_parquet", spec.name),
            ));
        }
    }

    let mut outputs = BTreeMap::new();
    for (temp, final_path, key) in &pending {
        if overwrite {
            remove_if_exists(final_path)?;
        }
        fs::rename(temp, final_path).with_context(|| {
            format!(
                "failed to publish output {} -> {}",
                temp.display(),
                final_path.display()
            )
        })?;
        outputs.insert(key.clone(), final_path.display().to_string());
    }
    Ok(outputs)
}

fn publish_manifest(path: &Path, manifest: &ReconcileManifest, overwrite: bool) -> Result<()> {
    if path.exists() && !overwrite {
        bail!("manifest already exists: {}", path.display());
    }
    let temp = path.with_file_name(format!(
        ".{}.tmp-{}",
        path.file_name()
            .and_then(|value| value.to_str())
            .unwrap_or("manifest.json"),
        std::process::id()
    ));
    remove_if_exists(&temp)?;
    fs::write(&temp, serde_json::to_vec_pretty(manifest)?)
        .with_context(|| format!("failed to write manifest temp file: {}", temp.display()))?;
    if overwrite {
        remove_if_exists(path)?;
    }
    fs::rename(&temp, path)
        .with_context(|| format!("failed to publish manifest: {}", path.display()))?;
    Ok(())
}

fn read_pairs(pair_file: &Path, f10_dir: &Path, probe_threads: usize) -> Result<Vec<PairInput>> {
    let mut reader = csv::ReaderBuilder::new()
        .flexible(true)
        .from_path(pair_file)
        .with_context(|| format!("failed to open pair CSV: {}", pair_file.display()))?;
    let headers = reader.headers()?.clone();
    let stock_index = find_header(&headers, &["stock_code", "holding_code", "symbol"])
        .context("pair CSV is missing stock_code")?;
    let report_index = find_header(
        &headers,
        &["report_date", "report_period_end", "period_end_date"],
    )
    .context("pair CSV is missing report_date")?;
    let detail_available_index = find_header(&headers, &["detail_available"]);
    let summary_available_index = find_header(&headers, &["summary_available"]);

    let mut probes = BTreeSet::new();
    for row in reader.records() {
        let row = row?;
        let stock_code = normalize_stock_code(row.get(stock_index).unwrap_or(""));
        let report_date = normalize_report_date(row.get(report_index).unwrap_or(""));
        if stock_code.is_empty() || report_date.is_empty() {
            continue;
        }
        let (plain, exchange) = stock_code
            .split_once('.')
            .context("normalized stock code has no exchange suffix")?;
        let date_token = report_date.replace('-', "");
        let detail_path = f10_dir.join(format!(
            "f10_eastmoney_{plain}_{exchange}_{date_token}_fund_detail.csv"
        ));
        let summary_path = f10_dir.join(format!(
            "f10_eastmoney_{plain}_{exchange}_{date_token}_org_summary.csv"
        ));
        let detail_allowed = detail_available_index
            .and_then(|index| row.get(index))
            .map(parse_bool)
            .unwrap_or(true);
        let summary_allowed = summary_available_index
            .and_then(|index| row.get(index))
            .map(parse_bool)
            .unwrap_or(true);
        probes.insert(PairProbeInput {
            stock_code,
            report_date,
            detail_path,
            summary_path,
            detail_allowed,
            summary_allowed,
        });
    }
    probe_pair_files(probes.into_iter().collect(), probe_threads)
}

fn probe_pair_files(probes: Vec<PairProbeInput>, probe_threads: usize) -> Result<Vec<PairInput>> {
    if probes.is_empty() {
        return Ok(Vec::new());
    }
    let worker_count = probe_threads.max(1).min(probes.len());
    let chunk_size = probes.len().div_ceil(worker_count);

    std::thread::scope(|scope| -> Result<Vec<PairInput>> {
        let mut handles = Vec::with_capacity(worker_count);
        for chunk in probes.chunks(chunk_size) {
            handles.push(scope.spawn(move || -> Result<Vec<PairInput>> {
                chunk
                    .iter()
                    .map(|probe| {
                        Ok(PairInput {
                            stock_code: probe.stock_code.clone(),
                            report_date: probe.report_date.clone(),
                            detail_available: probe.detail_allowed
                                && csv_has_data(&probe.detail_path)?,
                            summary_available: probe.summary_allowed
                                && csv_has_data(&probe.summary_path)?,
                            detail_path: probe.detail_path.clone(),
                            summary_path: probe.summary_path.clone(),
                        })
                    })
                    .collect()
            }));
        }

        let mut pairs = Vec::with_capacity(probes.len());
        for handle in handles {
            pairs.extend(
                handle
                    .join()
                    .map_err(|_| anyhow!("pair-file probe worker panicked"))??,
            );
        }
        pairs.sort();
        pairs.dedup();
        Ok(pairs)
    })
}

fn parse_bool(value: &str) -> bool {
    matches!(
        value.trim().to_ascii_lowercase().as_str(),
        "1" | "true" | "yes" | "y"
    )
}

fn find_header(headers: &csv::StringRecord, candidates: &[&str]) -> Option<usize> {
    headers.iter().position(|header| {
        let normalized = header.trim_start_matches('\u{feff}').trim();
        candidates
            .iter()
            .any(|candidate| normalized.eq_ignore_ascii_case(candidate))
    })
}

fn normalize_stock_code(value: &str) -> String {
    let text = value.trim().to_ascii_uppercase();
    if text.is_empty() {
        return String::new();
    }
    let text = text.split_whitespace().next().unwrap_or("");
    if let Some((plain, exchange)) = text.split_once('.') {
        let exchange = match exchange {
            "XSHG" => "SH",
            "XSHE" => "SZ",
            other => other,
        };
        return format!("{plain}.{exchange}");
    }
    if text.len() >= 8
        && ["SH", "SZ", "BJ"]
            .iter()
            .any(|prefix| text.starts_with(prefix))
    {
        return format!("{}.{}", &text[2..], &text[..2]);
    }
    let exchange = match text.chars().next() {
        Some('6') => "SH",
        Some('0' | '3') => "SZ",
        Some('4' | '8' | '9') => "BJ",
        _ => return text.to_owned(),
    };
    format!("{text}.{exchange}")
}

fn normalize_report_date(value: &str) -> String {
    let digits: String = value.chars().filter(char::is_ascii_digit).collect();
    if digits.len() < 8 {
        return String::new();
    }
    format!("{}-{}-{}", &digits[..4], &digits[4..6], &digits[6..8])
}

fn csv_has_data(path: &Path) -> Result<bool> {
    if !path.is_file() {
        return Ok(false);
    }
    let file = File::open(path)
        .with_context(|| format!("failed to inspect CSV file: {}", path.display()))?;
    let mut lines = BufReader::new(file).lines();
    if lines.next().transpose()?.is_none() {
        return Ok(false);
    }
    for line in lines {
        if !line?.trim().is_empty() {
            return Ok(true);
        }
    }
    Ok(false)
}

fn sql_path_list(paths: &[PathBuf]) -> String {
    let values = paths
        .iter()
        .map(|path| format!("'{}'", sql_escape(&duckdb_path(path))))
        .collect::<Vec<_>>()
        .join(",");
    format!("[{values}]")
}

fn scalar_count(conn: &Connection, sql: &str) -> Result<i64> {
    Ok(conn.query_row(sql, [], |row| row.get(0))?)
}

fn canonical_file(path: &Path, label: &str) -> Result<PathBuf> {
    let canonical = fs::canonicalize(path)
        .with_context(|| format!("{label} does not exist: {}", path.display()))?;
    if !canonical.is_file() {
        bail!("{label} is not a file: {}", canonical.display());
    }
    Ok(canonical)
}

fn canonical_dir(path: &Path, label: &str) -> Result<PathBuf> {
    let canonical = fs::canonicalize(path)
        .with_context(|| format!("{label} does not exist: {}", path.display()))?;
    if !canonical.is_dir() {
        bail!("{label} is not a directory: {}", canonical.display());
    }
    Ok(canonical)
}

fn validate_run_id(run_id: &str) -> Result<()> {
    if run_id.is_empty()
        || !run_id
            .chars()
            .all(|ch| ch.is_ascii_alphanumeric() || ch == '_' || ch == '-')
    {
        bail!("run_id must contain only ASCII letters, digits, underscore, or hyphen");
    }
    Ok(())
}

fn validate_qualified_identifier(value: &str) -> Result<()> {
    let parts: Vec<&str> = value.split('.').collect();
    if parts.len() != 2
        || parts.iter().any(|part| {
            part.is_empty()
                || !part
                    .chars()
                    .all(|ch| ch.is_ascii_alphanumeric() || ch == '_')
        })
    {
        bail!("snapshot_table must be a schema.table identifier");
    }
    Ok(())
}

fn duckdb_path(path: &Path) -> String {
    let display = path.display().to_string();
    display.strip_prefix(r"\\?\").unwrap_or(&display).to_owned()
}

fn sql_escape(value: &str) -> String {
    value.replace('\'', "''")
}

fn remove_if_exists(path: &Path) -> Result<()> {
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error).with_context(|| format!("failed to remove {}", path.display())),
    }
}

fn cleanup_pending(pending: &[(PathBuf, PathBuf, String)]) {
    for (temp, _, _) in pending {
        let _ = fs::remove_file(temp);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    #[test]
    fn normalizes_stock_and_report_date() {
        assert_eq!(normalize_stock_code("sh600000"), "600000.SH");
        assert_eq!(normalize_stock_code("000001.XSHE"), "000001.SZ");
        assert_eq!(normalize_stock_code("689009"), "689009.SH");
        assert_eq!(normalize_report_date("2026-03-31 00:00:00"), "2026-03-31");
    }

    #[test]
    fn rejects_unsafe_identifiers() {
        assert!(validate_qualified_identifier("canonical.fact_snapshot").is_ok());
        assert!(validate_qualified_identifier("canonical.fact;DROP").is_err());
        assert!(validate_run_id("batch_20260715-01").is_ok());
        assert!(validate_run_id("../bad").is_err());
    }

    #[test]
    fn retries_only_the_observed_native_duckdb_error() {
        let retryable =
            anyhow!("Invalid Error: bad_weak_ptr").context("Rust batch reconciliation SQL failed");
        let ordinary =
            anyhow!("Binder Error: missing column").context("Rust batch reconciliation SQL failed");
        assert!(retryable_native_duckdb_error(&retryable));
        assert!(!retryable_native_duckdb_error(&ordinary));
    }

    #[test]
    fn reconciliation_sql_has_named_single_statements() -> Result<()> {
        let statements = reconcile_statements(RECONCILE_SQL)?;
        assert_eq!(statements.len(), 19);
        assert_eq!(
            statements.first().map(|item| item.0.as_str()),
            Some("normalize_stock_code")
        );
        assert_eq!(
            statements.last().map(|item| item.0.as_str()),
            Some("pair_status")
        );
        assert!(
            statements
                .iter()
                .all(|(_, sql)| sql.trim_end().ends_with(';'))
        );
        Ok(())
    }

    #[test]
    fn pair_file_can_disable_partial_detail() -> Result<()> {
        let temp = TempDir::new()?;
        fs::write(
            temp.path().join("pairs.csv"),
            "stock_code,report_date,detail_available,summary_available\n000001.SZ,2026-03-31,false,true\n",
        )?;
        fs::write(
            temp.path()
                .join("f10_eastmoney_000001_SZ_20260331_fund_detail.csv"),
            "query_stock_code,query_report_date\n000001.SZ,2026-03-31\n",
        )?;
        fs::write(
            temp.path()
                .join("f10_eastmoney_000001_SZ_20260331_org_summary.csv"),
            "query_stock_code,query_report_date\n000001.SZ,2026-03-31\n",
        )?;

        let pairs = read_pairs(&temp.path().join("pairs.csv"), temp.path(), 2)?;
        assert_eq!(pairs.len(), 1);
        assert!(!pairs[0].detail_available);
        assert!(pairs[0].summary_available);
        Ok(())
    }

    #[test]
    fn pair_file_probe_detects_data_in_parallel() -> Result<()> {
        let temp = TempDir::new()?;
        fs::write(
            temp.path().join("pairs.csv"),
            "stock_code,report_date\n000001.SZ,2026-03-31\n600000.SH,2026-03-31\n",
        )?;
        fs::write(
            temp.path()
                .join("f10_eastmoney_000001_SZ_20260331_fund_detail.csv"),
            "query_stock_code,query_report_date\n000001.SZ,2026-03-31\n",
        )?;
        fs::write(
            temp.path()
                .join("f10_eastmoney_000001_SZ_20260331_org_summary.csv"),
            "query_stock_code,query_report_date\n000001.SZ,2026-03-31\n",
        )?;
        fs::write(
            temp.path()
                .join("f10_eastmoney_600000_SH_20260331_fund_detail.csv"),
            "query_stock_code,query_report_date\n",
        )?;

        let pairs = read_pairs(&temp.path().join("pairs.csv"), temp.path(), 4)?;
        assert_eq!(pairs.len(), 2);
        assert!(pairs[0].detail_available);
        assert!(pairs[0].summary_available);
        assert!(!pairs[1].detail_available);
        assert!(!pairs[1].summary_available);
        Ok(())
    }
}
