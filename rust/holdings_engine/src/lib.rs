use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};
use duckdb::{AccessMode, Config as DuckDbConfig, Connection, params};
use serde::{Deserialize, Serialize};

pub mod reconcile;

const EXPECTED_PROJECT_NAME: &str = "fund_holdings";
const EXPECTED_SCHEMA_VERSION: &str = "2.1.0";
const EXPECTED_MAX_PERIOD: &str = "2026-03-31";
const EXPECTED_MAX_LABEL: &str = "2026Q1";
const EXPECTED_DUCKDB_VERSION: &str = "v1.5.3";
const OPTIONAL_F10_TABLE: &str = "staging.f10_quality_metadata";
const CRITICAL_NONEMPTY_TABLES: &[&str] = &[
    "core.fact_product_stock_disclosure",
    "core.fact_share_stock_disclosure",
    "mart.fact_top10_transition",
    "core.fact_stock_period_price",
    "mart.stock_period_metrics",
    "mart.stock_period_continuity",
    "mart.industry_period_metrics",
    "presentation.stock_quadrant",
    "presentation.stock_timeline",
    "presentation.industry_quadrant",
];
const PERIOD_TABLES: &[&str] = CRITICAL_NONEMPTY_TABLES;
const DELTA_PERIOD_PAIRS_TABLE: &str = "staging.top10_period_pairs";
const INDUSTRY_PRODUCT_TRANSITION_TABLE: &str = "mart.fact_product_industry_transition";
const PRODUCT_TOP10_INDUSTRY_TABLE: &str = "staging.product_top10_industry";

#[derive(Debug, Deserialize)]
struct RawConfig {
    project: RawProject,
    release: RawRelease,
    paths: RawPaths,
}

#[derive(Debug, Deserialize)]
struct RawProject {
    name: String,
    schema_version: String,
}

#[derive(Debug, Deserialize)]
struct RawRelease {
    max_period_end: String,
    max_period_label: String,
}

#[derive(Debug, Deserialize)]
struct RawPaths {
    output_db: PathBuf,
}

#[derive(Debug, Clone)]
pub struct ProjectConfig {
    pub config_path: PathBuf,
    pub project_name: String,
    pub schema_version: String,
    pub max_period_end: String,
    pub max_period_label: String,
    pub output_db: PathBuf,
}

#[derive(Debug, Serialize)]
pub struct ManifestSummary {
    pub run_id: String,
    pub schema_version: String,
    pub status: String,
}

#[derive(Debug, Serialize)]
pub struct CheckResult {
    pub id: String,
    pub status: String,
    pub detail: String,
}

#[derive(Debug, Serialize)]
pub struct DoctorReport {
    pub status: String,
    pub engine_version: String,
    pub database_path: String,
    pub database_bytes: u64,
    pub duckdb_version: String,
    pub project_name: String,
    pub configured_schema_version: String,
    pub contract_max_period: String,
    pub contract_max_label: String,
    pub table_count: i64,
    pub schema_count: i64,
    pub manifest: ManifestSummary,
    pub max_report_period: Option<String>,
    pub rows_after_contract_max: i64,
    pub rows_in_2026_q2: i64,
    pub row_counts: BTreeMap<String, i64>,
    pub checks: Vec<CheckResult>,
}

impl DoctorReport {
    pub fn passed(&self) -> bool {
        self.status == "PASSED"
    }
}

pub fn load_project_config(path: &Path) -> Result<ProjectConfig> {
    let config_path = fs::canonicalize(path)
        .with_context(|| format!("config file does not exist: {}", path.display()))?;
    let content = fs::read_to_string(&config_path)
        .with_context(|| format!("failed to read config: {}", config_path.display()))?;
    let raw: RawConfig = toml::from_str(&content)
        .with_context(|| format!("invalid TOML: {}", config_path.display()))?;

    let base_dir = config_path
        .parent()
        .context("config path has no parent directory")?;
    let output_db = if raw.paths.output_db.is_absolute() {
        raw.paths.output_db
    } else {
        base_dir.join(raw.paths.output_db)
    };
    let output_db = fs::canonicalize(&output_db)
        .with_context(|| format!("output database does not exist: {}", output_db.display()))?;

    Ok(ProjectConfig {
        config_path,
        project_name: raw.project.name,
        schema_version: raw.project.schema_version,
        max_period_end: raw.release.max_period_end,
        max_period_label: raw.release.max_period_label,
        output_db,
    })
}

pub fn run_doctor(config: &ProjectConfig) -> Result<DoctorReport> {
    let metadata = fs::metadata(&config.output_db).with_context(|| {
        format!(
            "failed to read database metadata: {}",
            config.output_db.display()
        )
    })?;
    if !metadata.is_file() {
        bail!(
            "database path is not a file: {}",
            config.output_db.display()
        );
    }

    let flags = DuckDbConfig::default()
        .access_mode(AccessMode::ReadOnly)
        .context("failed to configure DuckDB read-only mode")?;
    let conn = Connection::open_with_flags(&config.output_db, flags).with_context(|| {
        format!(
            "failed to open database read-only: {}",
            config.output_db.display()
        )
    })?;

    let duckdb_version: String = conn
        .query_row("SELECT version()", [], |row| row.get(0))
        .context("failed to query DuckDB version")?;
    let table_count: i64 = conn
        .query_row(
            "SELECT COUNT(*) FROM information_schema.tables \
             WHERE table_schema NOT IN ('information_schema', 'pg_catalog')",
            [],
            |row| row.get(0),
        )
        .context("failed to count database tables")?;
    let schema_count: i64 = conn
        .query_row(
            "SELECT COUNT(DISTINCT table_schema) FROM information_schema.tables \
             WHERE table_schema NOT IN ('information_schema', 'pg_catalog')",
            [],
            |row| row.get(0),
        )
        .context("failed to count database schemas")?;
    let manifest = conn
        .query_row(
            "SELECT run_id, schema_version, status FROM meta.run_manifest \
             ORDER BY completed_at DESC NULLS LAST LIMIT 1",
            [],
            |row| {
                Ok(ManifestSummary {
                    run_id: row.get(0)?,
                    schema_version: row.get(1)?,
                    status: row.get(2)?,
                })
            },
        )
        .context("failed to read meta.run_manifest")?;
    let mut table_presence = BTreeMap::new();
    for table in CRITICAL_NONEMPTY_TABLES.iter().chain(
        [
            OPTIONAL_F10_TABLE,
            DELTA_PERIOD_PAIRS_TABLE,
            INDUSTRY_PRODUCT_TRANSITION_TABLE,
            PRODUCT_TOP10_INDUSTRY_TABLE,
        ]
        .iter(),
    ) {
        table_presence.insert((*table).to_owned(), relation_exists(&conn, table)?);
    }

    let critical_tables_present = CRITICAL_NONEMPTY_TABLES
        .iter()
        .all(|table| table_presence.get(*table).copied().unwrap_or(false));
    let mut row_counts = BTreeMap::new();
    for table in CRITICAL_NONEMPTY_TABLES {
        let count = if table_presence.get(*table).copied().unwrap_or(false) {
            relation_row_count(&conn, table)?
        } else {
            0
        };
        row_counts.insert((*table).to_owned(), count);
    }
    if table_presence
        .get(OPTIONAL_F10_TABLE)
        .copied()
        .unwrap_or(false)
    {
        row_counts.insert(
            OPTIONAL_F10_TABLE.to_owned(),
            relation_row_count(&conn, OPTIONAL_F10_TABLE)?,
        );
    }

    let (max_report_period, rows_after_contract_max, rows_in_2026_q2) = if PERIOD_TABLES
        .iter()
        .all(|table| table_presence.get(*table).copied().unwrap_or(false))
    {
        conn.query_row(
            "WITH periods AS (\
                 SELECT report_period_end FROM core.fact_product_stock_disclosure \
                 UNION ALL SELECT report_period_end FROM core.fact_share_stock_disclosure \
                 UNION ALL SELECT report_period_end FROM mart.fact_top10_transition \
                 UNION ALL SELECT report_period_end FROM core.fact_stock_period_price \
                 UNION ALL SELECT report_period_end FROM mart.stock_period_continuity \
                 UNION ALL SELECT report_period_end FROM mart.industry_period_metrics \
                 UNION ALL SELECT report_period_end FROM presentation.stock_quadrant \
                 UNION ALL SELECT report_period_end FROM presentation.stock_timeline \
                 UNION ALL SELECT report_period_end FROM presentation.industry_quadrant) \
             SELECT CAST(MAX(report_period_end) AS VARCHAR), \
                    COUNT(*) FILTER (WHERE report_period_end > CAST(? AS DATE)), \
                    COUNT(*) FILTER (WHERE report_period_end >= DATE '2026-04-01' \
                                      AND report_period_end < DATE '2026-07-01') \
             FROM periods",
            params![config.max_period_end],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .context("failed to inspect schema 2.1 report periods")?
    } else {
        (None, 0, 0)
    };

    let mut checks = Vec::new();
    add_check(
        &mut checks,
        "project_contract",
        config.project_name == EXPECTED_PROJECT_NAME
            && config.schema_version == EXPECTED_SCHEMA_VERSION
            && config.max_period_end == EXPECTED_MAX_PERIOD
            && config.max_period_label == EXPECTED_MAX_LABEL,
        format!(
            "project={} schema={} max_period={} label={}",
            config.project_name,
            config.schema_version,
            config.max_period_end,
            config.max_period_label
        ),
    );
    add_check(
        &mut checks,
        "duckdb_version",
        duckdb_version == EXPECTED_DUCKDB_VERSION,
        format!("expected={EXPECTED_DUCKDB_VERSION} actual={duckdb_version}"),
    );
    add_check(
        &mut checks,
        "manifest_status",
        manifest.status == "PASSED",
        format!("run_id={} status={}", manifest.run_id, manifest.status),
    );
    add_check(
        &mut checks,
        "manifest_schema",
        manifest.schema_version == config.schema_version,
        format!(
            "configured={} manifest={}",
            config.schema_version, manifest.schema_version
        ),
    );
    add_check(
        &mut checks,
        "critical_tables_present",
        critical_tables_present,
        CRITICAL_NONEMPTY_TABLES
            .iter()
            .map(|table| {
                format!(
                    "{table}={}",
                    table_presence.get(*table).copied().unwrap_or(false)
                )
            })
            .collect::<Vec<_>>()
            .join(" "),
    );
    add_check(
        &mut checks,
        "max_report_period",
        max_report_period.as_deref() == Some(config.max_period_end.as_str()),
        format!(
            "configured={} actual={}",
            config.max_period_end,
            max_report_period.as_deref().unwrap_or("NULL")
        ),
    );
    add_check(
        &mut checks,
        "no_rows_after_contract_max",
        rows_after_contract_max == 0,
        format!("rows_after_contract_max={rows_after_contract_max}"),
    );
    add_check(
        &mut checks,
        "no_2026q2_data",
        rows_in_2026_q2 == 0,
        format!("rows_in_2026_q2={rows_in_2026_q2}"),
    );
    add_check(
        &mut checks,
        "critical_tables_nonempty",
        critical_tables_present && row_counts.values().all(|count| *count > 0),
        row_counts
            .iter()
            .map(|(table, count)| format!("{table}={count}"))
            .collect::<Vec<_>>()
            .join(" "),
    );
    add_sql_count_check(
        &mut checks,
        &conn,
        &table_presence,
        "continuity_strengths_in_unit_interval",
        &[
            "mart.stock_period_continuity",
            "mart.industry_period_metrics",
        ],
        "SELECT COUNT(*) \
         FROM ( \
             SELECT breadth_strength AS value FROM mart.stock_period_continuity \
             UNION ALL SELECT amount_strength FROM mart.stock_period_continuity \
             UNION ALL SELECT migration_strength FROM mart.stock_period_continuity \
             UNION ALL SELECT breadth_strength FROM mart.industry_period_metrics \
             UNION ALL SELECT amount_strength FROM mart.industry_period_metrics \
             UNION ALL SELECT migration_strength FROM mart.industry_period_metrics \
         ) strengths \
         WHERE value IS NOT NULL AND (value < -1.0 OR value > 1.0)",
    )?;
    add_sql_count_check(
        &mut checks,
        &conn,
        &table_presence,
        "quality_grade_alias_and_domain",
        &[
            "mart.stock_period_metrics",
            "mart.industry_period_metrics",
            "presentation.stock_quadrant",
            "presentation.stock_timeline",
            "presentation.industry_quadrant",
        ],
        "SELECT COUNT(*) \
         FROM ( \
             SELECT quality_grade, holding_quality_grade, valuation_quality_grade, analysis_ready_grade \
             FROM mart.stock_period_metrics \
             UNION ALL \
             SELECT quality_grade, holding_quality_grade, valuation_quality_grade, analysis_ready_grade \
             FROM mart.industry_period_metrics \
             UNION ALL \
             SELECT quality_grade, holding_quality_grade, valuation_quality_grade, analysis_ready_grade \
             FROM presentation.stock_quadrant \
             UNION ALL \
             SELECT quality_grade, holding_quality_grade, valuation_quality_grade, analysis_ready_grade \
             FROM presentation.stock_timeline \
             UNION ALL \
             SELECT quality_grade, holding_quality_grade, valuation_quality_grade, analysis_ready_grade \
             FROM presentation.industry_quadrant \
         ) grades \
         WHERE quality_grade IS NULL \
            OR holding_quality_grade IS NULL \
            OR valuation_quality_grade IS NULL \
            OR analysis_ready_grade IS NULL \
            OR quality_grade IS DISTINCT FROM analysis_ready_grade \
            OR quality_grade NOT IN ('A', 'B', 'C', 'D', 'E') \
            OR holding_quality_grade NOT IN ('A', 'B', 'C', 'D', 'E') \
            OR valuation_quality_grade NOT IN ('A', 'B', 'C', 'D', 'E') \
            OR analysis_ready_grade NOT IN ('A', 'B', 'C', 'D', 'E')",
    )?;
    add_sql_count_check(
        &mut checks,
        &conn,
        &table_presence,
        "top10_entered_exited_no_observed_flow",
        &["mart.fact_top10_transition"],
        "SELECT COUNT(*) \
         FROM mart.fact_top10_transition \
         WHERE action IN ('entered_top10', 'exited_top10') \
           AND observed_capital_flow_qfq IS NOT NULL",
    )?;
    add_sql_count_check(
        &mut checks,
        &conn,
        &table_presence,
        "period_price_actual_trade_not_after_period_end",
        &["core.fact_stock_period_price"],
        "SELECT COUNT(*) \
         FROM core.fact_stock_period_price \
         WHERE actual_trade_date IS NOT NULL \
           AND actual_trade_date > report_period_end",
    )?;
    add_sql_count_check(
        &mut checks,
        &conn,
        &table_presence,
        "stock_continuity_delta_arithmetic",
        &["mart.stock_period_continuity", DELTA_PERIOD_PAIRS_TABLE],
        "WITH compared AS ( \
             SELECT current_metrics.*, \
                    pairs.report_period_end AS pair_period_end, \
                    previous_metrics.net_breadth_product AS previous_net_breadth_product, \
                    previous_metrics.gross_action_product AS previous_gross_action_product, \
                    previous_metrics.breadth_strength AS previous_breadth_strength, \
                    previous_metrics.net_observed_capital_flow_qfq AS previous_net_observed_capital_flow_qfq, \
                    previous_metrics.gross_observed_capital_flow_qfq AS previous_gross_observed_capital_flow_qfq, \
                    previous_metrics.amount_strength AS previous_amount_strength, \
                    previous_metrics.migration_strength AS previous_migration_strength, \
                    previous_metrics.observable_flow_coverage AS previous_observable_flow_coverage, \
                    year_ago_metrics.net_breadth_product AS year_ago_net_breadth_product, \
                    year_ago_metrics.gross_action_product AS year_ago_gross_action_product, \
                    year_ago_metrics.breadth_strength AS year_ago_breadth_strength, \
                    year_ago_metrics.net_observed_capital_flow_qfq AS year_ago_net_observed_capital_flow_qfq, \
                    year_ago_metrics.gross_observed_capital_flow_qfq AS year_ago_gross_observed_capital_flow_qfq, \
                    year_ago_metrics.amount_strength AS year_ago_amount_strength, \
                    year_ago_metrics.migration_strength AS year_ago_migration_strength, \
                    year_ago_metrics.observable_flow_coverage AS year_ago_observable_flow_coverage \
             FROM mart.stock_period_continuity current_metrics \
             LEFT JOIN staging.top10_period_pairs pairs USING (report_period_end) \
             LEFT JOIN mart.stock_period_continuity previous_metrics \
               ON previous_metrics.stock_code = current_metrics.stock_code \
              AND previous_metrics.report_period_end = pairs.previous_report_period_end \
             LEFT JOIN mart.stock_period_continuity year_ago_metrics \
               ON year_ago_metrics.stock_code = current_metrics.stock_code \
              AND year_ago_metrics.report_period_end = current_metrics.report_period_end - INTERVAL 1 YEAR \
         ), metric_values AS ( \
             SELECT compared.pair_period_end, \
                    metrics.current_value, metrics.previous_value, metrics.qoq_delta, \
                    metrics.year_ago_value, metrics.yoy_delta \
             FROM compared \
             CROSS JOIN LATERAL (VALUES \
                 (CAST(net_breadth_product AS DOUBLE), CAST(previous_net_breadth_product AS DOUBLE), \
                  CAST(net_breadth_product_qoq_delta AS DOUBLE), CAST(year_ago_net_breadth_product AS DOUBLE), \
                  CAST(net_breadth_product_yoy_delta AS DOUBLE)), \
                 (CAST(gross_action_product AS DOUBLE), CAST(previous_gross_action_product AS DOUBLE), \
                  CAST(gross_action_product_qoq_delta AS DOUBLE), CAST(year_ago_gross_action_product AS DOUBLE), \
                  CAST(gross_action_product_yoy_delta AS DOUBLE)), \
                 (CAST(breadth_strength AS DOUBLE), CAST(previous_breadth_strength AS DOUBLE), \
                  CAST(breadth_strength_qoq_delta AS DOUBLE), CAST(year_ago_breadth_strength AS DOUBLE), \
                  CAST(breadth_strength_yoy_delta AS DOUBLE)), \
                 (CAST(net_observed_capital_flow_qfq AS DOUBLE), CAST(previous_net_observed_capital_flow_qfq AS DOUBLE), \
                  CAST(net_observed_capital_flow_qfq_qoq_delta AS DOUBLE), CAST(year_ago_net_observed_capital_flow_qfq AS DOUBLE), \
                  CAST(net_observed_capital_flow_qfq_yoy_delta AS DOUBLE)), \
                 (CAST(gross_observed_capital_flow_qfq AS DOUBLE), CAST(previous_gross_observed_capital_flow_qfq AS DOUBLE), \
                  CAST(gross_observed_capital_flow_qfq_qoq_delta AS DOUBLE), CAST(year_ago_gross_observed_capital_flow_qfq AS DOUBLE), \
                  CAST(gross_observed_capital_flow_qfq_yoy_delta AS DOUBLE)), \
                 (CAST(amount_strength AS DOUBLE), CAST(previous_amount_strength AS DOUBLE), \
                  CAST(amount_strength_qoq_delta AS DOUBLE), CAST(year_ago_amount_strength AS DOUBLE), \
                  CAST(amount_strength_yoy_delta AS DOUBLE)), \
                 (CAST(migration_strength AS DOUBLE), CAST(previous_migration_strength AS DOUBLE), \
                  CAST(migration_strength_qoq_delta AS DOUBLE), CAST(year_ago_migration_strength AS DOUBLE), \
                  CAST(migration_strength_yoy_delta AS DOUBLE)), \
                 (CAST(observable_flow_coverage AS DOUBLE), CAST(previous_observable_flow_coverage AS DOUBLE), \
                  CAST(observable_flow_coverage_qoq_delta AS DOUBLE), CAST(year_ago_observable_flow_coverage AS DOUBLE), \
                  CAST(observable_flow_coverage_yoy_delta AS DOUBLE)) \
             ) AS metrics(current_value, previous_value, qoq_delta, year_ago_value, yoy_delta) \
         ) \
         SELECT COUNT(*) \
         FROM metric_values \
         WHERE pair_period_end IS NULL \
            OR ((current_value IS NULL OR previous_value IS NULL) AND qoq_delta IS NOT NULL) \
            OR (current_value IS NOT NULL AND previous_value IS NOT NULL AND \
                (qoq_delta IS NULL OR abs(qoq_delta - (current_value - previous_value)) \
                    > greatest(1e-9, abs(current_value - previous_value) * 1e-12))) \
            OR ((current_value IS NULL OR year_ago_value IS NULL) AND yoy_delta IS NOT NULL) \
            OR (current_value IS NOT NULL AND year_ago_value IS NOT NULL AND \
                (yoy_delta IS NULL OR abs(yoy_delta - (current_value - year_ago_value)) \
                    > greatest(1e-9, abs(current_value - year_ago_value) * 1e-12)))",
    )?;
    add_sql_count_check(
        &mut checks,
        &conn,
        &table_presence,
        "industry_product_period_dedup",
        &[
            INDUSTRY_PRODUCT_TRANSITION_TABLE,
            PRODUCT_TOP10_INDUSTRY_TABLE,
        ],
        "SELECT COUNT(*) \
         FROM ( \
             SELECT product_id, industry_l2_name, report_period_end \
             FROM mart.fact_product_industry_transition \
             GROUP BY 1, 2, 3 HAVING COUNT(*) <> 1 \
             UNION ALL \
             SELECT product_id, industry_l2_name, report_period_end \
             FROM staging.product_top10_industry \
             GROUP BY 1, 2, 3 HAVING COUNT(*) <> 1 \
         ) duplicate_product_industry_periods",
    )?;

    let status = if checks.iter().all(|check| check.status == "PASSED") {
        "PASSED"
    } else {
        "FAILED"
    };

    Ok(DoctorReport {
        status: status.to_owned(),
        engine_version: env!("CARGO_PKG_VERSION").to_owned(),
        database_path: config.output_db.display().to_string(),
        database_bytes: metadata.len(),
        duckdb_version,
        project_name: config.project_name.clone(),
        configured_schema_version: config.schema_version.clone(),
        contract_max_period: config.max_period_end.clone(),
        contract_max_label: config.max_period_label.clone(),
        table_count,
        schema_count,
        manifest,
        max_report_period,
        rows_after_contract_max,
        rows_in_2026_q2,
        row_counts,
        checks,
    })
}

fn relation_exists(conn: &Connection, relation: &str) -> Result<bool> {
    let (schema, table) = relation
        .split_once('.')
        .with_context(|| format!("invalid schema-qualified relation: {relation}"))?;
    conn.query_row(
        "SELECT COUNT(*) > 0 \
         FROM information_schema.tables \
         WHERE table_schema = ? AND table_name = ?",
        params![schema, table],
        |row| row.get(0),
    )
    .with_context(|| format!("failed to inspect {relation}"))
}

fn relation_row_count(conn: &Connection, relation: &str) -> Result<i64> {
    let sql = format!("SELECT COUNT(*) FROM {relation}");
    conn.query_row(&sql, [], |row| row.get(0))
        .with_context(|| format!("failed to count {relation}"))
}

fn add_sql_count_check(
    checks: &mut Vec<CheckResult>,
    conn: &Connection,
    table_presence: &BTreeMap<String, bool>,
    id: &str,
    required_tables: &[&str],
    sql: &str,
) -> Result<()> {
    let missing_tables = required_tables
        .iter()
        .copied()
        .filter(|table| !table_presence.get(*table).copied().unwrap_or(false))
        .collect::<Vec<_>>();
    if !missing_tables.is_empty() {
        add_check(
            checks,
            id,
            false,
            format!("required tables missing: {}", missing_tables.join(", ")),
        );
        return Ok(());
    }

    let violations: i64 = conn
        .query_row(sql, [], |row| row.get(0))
        .with_context(|| format!("failed to run {id}"))?;
    add_check(
        checks,
        id,
        violations == 0,
        format!("violations={violations}"),
    );
    Ok(())
}

fn add_check(checks: &mut Vec<CheckResult>, id: &str, passed: bool, detail: String) {
    checks.push(CheckResult {
        id: id.to_owned(),
        status: if passed { "PASSED" } else { "FAILED" }.to_owned(),
        detail,
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    fn create_fixture() -> Result<(TempDir, PathBuf)> {
        let temp = TempDir::new()?;
        let config_dir = temp.path().join("config");
        let data_dir = temp.path().join("data");
        fs::create_dir_all(&config_dir)?;
        fs::create_dir_all(&data_dir)?;
        let db_path = data_dir.join("fixture.duckdb");

        let conn = Connection::open(&db_path)?;
        conn.execute_batch(
            "CREATE SCHEMA meta;
             CREATE SCHEMA core;
             CREATE SCHEMA mart;
             CREATE SCHEMA presentation;
             CREATE SCHEMA staging;
             CREATE TABLE meta.run_manifest (
                 run_id VARCHAR, schema_version VARCHAR, status VARCHAR, completed_at VARCHAR
             );
             INSERT INTO meta.run_manifest VALUES ('fixture', '2.1.0', 'PASSED', '2026-07-15T00:00:00Z');
             CREATE TABLE core.fact_product_stock_disclosure (report_period_end DATE);
             INSERT INTO core.fact_product_stock_disclosure VALUES (DATE '2026-03-31');
             CREATE TABLE core.fact_share_stock_disclosure (report_period_end DATE);
             INSERT INTO core.fact_share_stock_disclosure VALUES (DATE '2026-03-31');
             CREATE TABLE core.fact_stock_period_price (
                 report_period_end DATE, actual_trade_date DATE
             );
             INSERT INTO core.fact_stock_period_price VALUES (DATE '2026-03-31', DATE '2026-03-31');
             CREATE TABLE mart.fact_top10_transition (
                 report_period_end DATE, action VARCHAR, observed_capital_flow_qfq DOUBLE
             );
             INSERT INTO mart.fact_top10_transition VALUES (DATE '2026-03-31', 'flat', 100.0);
             CREATE TABLE staging.top10_period_pairs AS
             SELECT report_period_end,
                    lag(report_period_end) OVER (ORDER BY report_period_end) AS previous_report_period_end
             FROM (VALUES
                 (DATE '2025-03-31'),
                 (DATE '2025-06-30'),
                 (DATE '2025-09-30'),
                 (DATE '2025-12-31'),
                 (DATE '2026-03-31')
             ) periods(report_period_end);
             CREATE TABLE mart.stock_period_continuity AS
             WITH periods(report_period_end, period_number) AS (
                 VALUES
                     (DATE '2025-03-31', 1),
                     (DATE '2025-06-30', 2),
                     (DATE '2025-09-30', 3),
                     (DATE '2025-12-31', 4),
                     (DATE '2026-03-31', 5)
             )
             SELECT
                 report_period_end,
                 '000001.SZ' AS stock_code,
                 period_number::DOUBLE AS net_breadth_product,
                 (period_number + 9)::DOUBLE AS gross_action_product,
                 period_number / 10.0 AS breadth_strength,
                 (period_number * 100)::DOUBLE AS net_observed_capital_flow_qfq,
                 (period_number * 1000)::DOUBLE AS gross_observed_capital_flow_qfq,
                 period_number / 10.0 AS amount_strength,
                 period_number / 10.0 AS migration_strength,
                 period_number / 10.0 AS observable_flow_coverage,
                 CASE WHEN period_number = 1 THEN NULL ELSE 1.0 END AS net_breadth_product_qoq_delta,
                 CASE WHEN period_number = 1 THEN NULL ELSE 1.0 END AS gross_action_product_qoq_delta,
                 CASE WHEN period_number = 1 THEN NULL ELSE 0.1 END AS breadth_strength_qoq_delta,
                 CASE WHEN period_number = 1 THEN NULL ELSE 100.0 END AS net_observed_capital_flow_qfq_qoq_delta,
                 CASE WHEN period_number = 1 THEN NULL ELSE 1000.0 END AS gross_observed_capital_flow_qfq_qoq_delta,
                 CASE WHEN period_number = 1 THEN NULL ELSE 0.1 END AS amount_strength_qoq_delta,
                 CASE WHEN period_number = 1 THEN NULL ELSE 0.1 END AS migration_strength_qoq_delta,
                 CASE WHEN period_number = 1 THEN NULL ELSE 0.1 END AS observable_flow_coverage_qoq_delta,
                 CASE WHEN period_number = 5 THEN 4.0 ELSE NULL END AS net_breadth_product_yoy_delta,
                 CASE WHEN period_number = 5 THEN 4.0 ELSE NULL END AS gross_action_product_yoy_delta,
                 CASE WHEN period_number = 5 THEN 0.4 ELSE NULL END AS breadth_strength_yoy_delta,
                 CASE WHEN period_number = 5 THEN 400.0 ELSE NULL END AS net_observed_capital_flow_qfq_yoy_delta,
                 CASE WHEN period_number = 5 THEN 4000.0 ELSE NULL END AS gross_observed_capital_flow_qfq_yoy_delta,
                 CASE WHEN period_number = 5 THEN 0.4 ELSE NULL END AS amount_strength_yoy_delta,
                 CASE WHEN period_number = 5 THEN 0.4 ELSE NULL END AS migration_strength_yoy_delta,
                 CASE WHEN period_number = 5 THEN 0.4 ELSE NULL END AS observable_flow_coverage_yoy_delta
             FROM periods;
             CREATE TABLE mart.industry_period_metrics AS
             SELECT DATE '2026-03-31' AS report_period_end,
                    'Industry' AS industry_l2_name,
                    0.5 AS breadth_strength,
                    0.5 AS amount_strength,
                    0.5 AS migration_strength,
                    'A' AS quality_grade,
                    'A' AS holding_quality_grade,
                    'A' AS valuation_quality_grade,
                    'A' AS analysis_ready_grade;
             CREATE TABLE mart.stock_period_metrics AS
             SELECT DATE '2026-03-31' AS report_period_end,
                    '000001.SZ' AS stock_code,
                    'A' AS quality_grade,
                    'A' AS holding_quality_grade,
                    'A' AS valuation_quality_grade,
                    'A' AS analysis_ready_grade;
             CREATE TABLE presentation.stock_quadrant AS
             SELECT DATE '2026-03-31' AS report_period_end,
                    'A' AS quality_grade,
                    'A' AS holding_quality_grade,
                    'A' AS valuation_quality_grade,
                    'A' AS analysis_ready_grade;
             CREATE TABLE presentation.stock_timeline AS
             SELECT * FROM presentation.stock_quadrant;
             CREATE TABLE presentation.industry_quadrant AS
             SELECT * FROM presentation.stock_quadrant;
             CREATE TABLE mart.fact_product_industry_transition (
                 product_id VARCHAR, industry_l2_name VARCHAR, report_period_end DATE
             );
             INSERT INTO mart.fact_product_industry_transition VALUES ('product', 'Industry', DATE '2026-03-31');
             CREATE TABLE staging.product_top10_industry (
                 product_id VARCHAR, industry_l2_name VARCHAR, report_period_end DATE
             );
             INSERT INTO staging.product_top10_industry VALUES ('product', 'Industry', DATE '2026-03-31');",
        )?;
        drop(conn);

        let config_path = config_dir.join("q1-baseline.toml");
        fs::write(
            &config_path,
            "[project]\nname = \"fund_holdings\"\nschema_version = \"2.1.0\"\n\
             [release]\nmax_period_end = \"2026-03-31\"\nmax_period_label = \"2026Q1\"\n\
             [paths]\noutput_db = \"../data/fixture.duckdb\"\n",
        )?;
        Ok((temp, config_path))
    }

    #[test]
    fn doctor_passes_for_q1_fixture() -> Result<()> {
        let (_temp, config_path) = create_fixture()?;
        let config = load_project_config(&config_path)?;
        let report = run_doctor(&config)?;

        assert!(
            report.passed(),
            "{}",
            serde_json::to_string_pretty(&report)?
        );
        assert_eq!(report.max_report_period.as_deref(), Some("2026-03-31"));
        assert_eq!(report.rows_after_contract_max, 0);
        assert_eq!(report.rows_in_2026_q2, 0);
        assert!(!report.row_counts.contains_key(OPTIONAL_F10_TABLE));
        Ok(())
    }

    #[test]
    fn doctor_rejects_rows_after_q1_contract() -> Result<()> {
        let (_temp, config_path) = create_fixture()?;
        let config = load_project_config(&config_path)?;
        let conn = Connection::open(&config.output_db)?;
        conn.execute(
            "INSERT INTO presentation.stock_quadrant \
             VALUES (DATE '2026-06-30', 'A', 'A', 'A', 'A')",
            [],
        )?;
        drop(conn);

        let report = run_doctor(&config)?;
        assert!(!report.passed());
        assert_eq!(report.max_report_period.as_deref(), Some("2026-06-30"));
        assert_eq!(report.rows_after_contract_max, 1);
        assert_eq!(
            report
                .checks
                .iter()
                .find(|check| check.id == "no_rows_after_contract_max")
                .map(|check| check.status.as_str()),
            Some("FAILED")
        );
        Ok(())
    }

    #[test]
    fn doctor_rejects_incorrect_stock_continuity_delta() -> Result<()> {
        let (_temp, config_path) = create_fixture()?;
        let config = load_project_config(&config_path)?;
        let conn = Connection::open(&config.output_db)?;
        conn.execute(
            "UPDATE mart.stock_period_continuity \
             SET net_breadth_product_qoq_delta = 2.0 \
             WHERE report_period_end = DATE '2025-06-30'",
            [],
        )?;
        drop(conn);

        let report = run_doctor(&config)?;
        assert!(!report.passed());
        assert_eq!(
            report
                .checks
                .iter()
                .find(|check| check.id == "stock_continuity_delta_arithmetic")
                .map(|check| check.status.as_str()),
            Some("FAILED")
        );
        Ok(())
    }

    #[test]
    fn parquet_feature_round_trips() -> Result<()> {
        let temp = TempDir::new()?;
        let parquet_path = temp.path().join("round_trip.parquet");
        let parquet_sql_path = parquet_path.display().to_string().replace('\'', "''");
        let conn = Connection::open_in_memory()?;
        conn.execute_batch(&format!(
            "COPY (SELECT 42 AS answer) TO '{parquet_sql_path}' (FORMAT PARQUET)"
        ))?;
        let answer: i64 = conn.query_row(
            &format!("SELECT answer FROM read_parquet('{parquet_sql_path}')"),
            [],
            |row| row.get(0),
        )?;

        assert_eq!(answer, 42);
        Ok(())
    }
}
