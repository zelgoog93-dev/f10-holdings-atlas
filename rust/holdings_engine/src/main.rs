use std::path::PathBuf;

use anyhow::{Result, bail};
use clap::{Parser, Subcommand};
use holdings_engine::reconcile::{ReconcileConfig, run_reconcile};
use holdings_engine::{load_project_config, run_doctor};

#[derive(Debug, Parser)]
#[command(
    name = "holdings_engine",
    version,
    about = "Rust compute engine for the fund-holdings warehouse"
)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
#[allow(clippy::large_enum_variant)]
enum Command {
    /// Open the configured warehouse read-only and verify its release contract.
    Doctor {
        /// Q1 baseline TOML; database paths are resolved relative to this file.
        #[arg(long)]
        config: PathBuf,
        /// Emit compact JSON instead of pretty-printed JSON.
        #[arg(long)]
        compact: bool,
    },
    /// Reconcile many F10 stock-period files with one set-based DuckDB execution.
    Reconcile {
        /// Read-only legacy DuckDB warehouse.
        #[arg(long)]
        database: PathBuf,
        /// Snapshot table inside the legacy warehouse.
        #[arg(long, default_value = "canonical.fact_fund_holding_snapshot")]
        snapshot_table: String,
        /// Directory containing per-pair F10 detail and organization-summary CSV files.
        #[arg(long)]
        f10_dir: PathBuf,
        /// CSV containing stock_code and report_date columns.
        #[arg(long)]
        pair_file: PathBuf,
        /// Directory for atomically published reconciliation outputs.
        #[arg(long)]
        out_dir: PathBuf,
        /// Stable output identifier; ASCII letters, digits, underscore, and hyphen only.
        #[arg(long)]
        run_id: String,
        #[arg(long, default_value_t = 1.0)]
        share_abs_tol: f64,
        #[arg(long, default_value_t = 0.000001)]
        share_rel_tol: f64,
        #[arg(long, default_value_t = 1.0)]
        value_abs_tol: f64,
        #[arg(long, default_value_t = 0.0001)]
        value_rel_tol: f64,
        #[arg(long, default_value_t = 8)]
        threads: usize,
        #[arg(long, default_value = "16GB")]
        memory_limit: String,
        /// Emit only compatibility CSV files, without Parquet mirrors.
        #[arg(long)]
        csv_only: bool,
        /// Replace files with the same run id only after all temp exports succeed.
        #[arg(long)]
        overwrite: bool,
        /// Emit compact JSON instead of pretty-printed JSON.
        #[arg(long)]
        compact: bool,
    },
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    match cli.command {
        Command::Doctor { config, compact } => {
            let config = load_project_config(&config)?;
            let report = run_doctor(&config)?;
            if compact {
                println!("{}", serde_json::to_string(&report)?);
            } else {
                println!("{}", serde_json::to_string_pretty(&report)?);
            }
            if !report.passed() {
                bail!("warehouse doctor checks failed");
            }
        }
        Command::Reconcile {
            database,
            snapshot_table,
            f10_dir,
            pair_file,
            out_dir,
            run_id,
            share_abs_tol,
            share_rel_tol,
            value_abs_tol,
            value_rel_tol,
            threads,
            memory_limit,
            csv_only,
            overwrite,
            compact,
        } => {
            let report = run_reconcile(&ReconcileConfig {
                database_path: database,
                snapshot_table,
                f10_dir,
                pair_file,
                output_dir: out_dir,
                run_id,
                share_abs_tol,
                share_rel_tol,
                value_abs_tol,
                value_rel_tol,
                threads,
                memory_limit,
                write_parquet: !csv_only,
                overwrite,
            })?;
            if compact {
                println!("{}", serde_json::to_string(&report)?);
            } else {
                println!("{}", serde_json::to_string_pretty(&report)?);
            }
        }
    }
    Ok(())
}
