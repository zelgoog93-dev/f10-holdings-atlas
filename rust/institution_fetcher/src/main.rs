use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::env;
use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::sync::Arc;

use std::time::{Duration, Instant};

use anyhow::{Context, Result, anyhow, bail};
use chrono::{SecondsFormat, Utc};
use clap::{Parser, ValueEnum};
use futures::stream::{self, StreamExt};
use reqwest::Client;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use tokio::sync::Mutex;

const TUSHARE_API_URL: &str = "https://api.tushare.pro";
const RANGE_START_DATE: &str = "20221231";
const RANGE_END_DATE: &str = "20260331";
const ENDPOINTS: [&str; 2] = ["top10_holders", "top10_floatholders"];
const FORMAL_PERIODS: [&str; 14] = [
    "20221231", "20230331", "20230630", "20230930", "20231231", "20240331", "20240630", "20240930",
    "20241231", "20250331", "20250630", "20250930", "20251231", "20260331",
];
const ANNOUNCEMENT_VERSION_FIELDS: [&str; 5] = [
    "ann_version",
    "announcement_version",
    "version",
    "update_date",
    "update_time",
];

#[derive(Debug, Clone, Copy, Eq, PartialEq, ValueEnum)]
enum FetchMode {
    Range,
    Period,
}

impl FetchMode {
    fn as_str(self) -> &'static str {
        match self {
            Self::Range => "range",
            Self::Period => "period",
        }
    }
}

#[derive(Parser, Debug, Clone)]
#[command(
    name = "institution_fetcher",
    about = "Restart-safe Tushare company-holder raw fetcher for Institution V2.2."
)]
struct Args {
    /// Range is the full-market default; period is for bounded recovery only.
    #[arg(long, value_enum, default_value_t = FetchMode::Range)]
    mode: FetchMode,

    /// Newline or CSV list with an explicit ts_code/stock_code column.
    #[arg(long)]
    stock_list: PathBuf,

    /// Newline or CSV list with an explicit period/report_period column.
    #[arg(long)]
    period_list: PathBuf,

    #[arg(long, default_value = "institution_holder_raw")]
    out_dir: PathBuf,

    #[arg(long, default_value = TUSHARE_API_URL)]
    api_url: String,

    /// Tushare top-ten endpoints document a 100-row response maximum.
    #[arg(long, default_value_t = 100)]
    page_size: usize,

    #[arg(long, default_value_t = 100)]
    max_pages: usize,

    #[arg(long, default_value_t = 4)]
    concurrency: usize,

    /// Global request-start interval shared by all concurrent workers.
    #[arg(long, default_value_t = 0.25)]
    min_request_interval_seconds: f64,

    #[arg(long, default_value_t = 30)]
    request_timeout_seconds: u64,

    #[arg(long, default_value_t = 4)]
    request_retries: usize,

    #[arg(long, default_value_t = 0.5)]
    retry_backoff_seconds: f64,

    /// Read TUSHARE_TOKEN from inherited stdin when the environment is unset.
    /// There is deliberately no command-line token option.
    #[arg(long, default_value_t = false)]
    token_stdin: bool,
}

#[derive(Debug, Clone, Eq, PartialEq, Ord, PartialOrd)]
struct FetchPair {
    endpoint: String,
    stock_code: String,
    requested_period: String,
}

#[derive(Debug, Clone, Eq, PartialEq, Ord, PartialOrd)]
struct RangePair {
    endpoint: String,
    stock_code: String,
}

impl RangePair {
    fn safe_stock_code(&self) -> String {
        self.stock_code.replace('.', "_")
    }

    fn ledger_path(&self, root: &Path) -> PathBuf {
        root.join("range_ledger")
            .join(&self.endpoint)
            .join(format!("{}.json", self.safe_stock_code()))
    }

    fn page_path(&self, root: &Path, page_index: usize) -> PathBuf {
        root.join("raw_range")
            .join(&self.endpoint)
            .join(self.safe_stock_code())
            .join(format!("page_{page_index:06}.json"))
    }

    fn page_relative_path(&self, page_index: usize) -> String {
        format!(
            "raw_range/{}/{}/page_{page_index:06}.json",
            self.endpoint,
            self.safe_stock_code()
        )
    }

    fn ledger_relative_path(&self) -> String {
        format!(
            "range_ledger/{}/{}.json",
            self.endpoint,
            self.safe_stock_code()
        )
    }

    fn out_of_grid_path(&self, root: &Path) -> PathBuf {
        root.join("evidence")
            .join("out_of_grid")
            .join(&self.endpoint)
            .join(format!("{}.json", self.safe_stock_code()))
    }

    fn out_of_grid_relative_path(&self) -> String {
        format!(
            "evidence/out_of_grid/{}/{}.json",
            self.endpoint,
            self.safe_stock_code()
        )
    }
}

impl FetchPair {
    fn safe_stock_code(&self) -> String {
        self.stock_code.replace('.', "_")
    }

    fn ledger_path(&self, root: &Path) -> PathBuf {
        root.join("ledger")
            .join(&self.endpoint)
            .join(&self.requested_period)
            .join(format!("{}.json", self.safe_stock_code()))
    }

    fn page_path(&self, root: &Path, page_index: usize) -> PathBuf {
        root.join("raw")
            .join(&self.endpoint)
            .join(&self.requested_period)
            .join(self.safe_stock_code())
            .join(format!("page_{page_index:06}.json"))
    }

    fn page_relative_path(&self, page_index: usize) -> String {
        format!(
            "raw/{}/{}/{}/page_{page_index:06}.json",
            self.endpoint,
            self.requested_period,
            self.safe_stock_code()
        )
    }

    fn ledger_relative_path(&self) -> String {
        format!(
            "ledger/{}/{}/{}.json",
            self.endpoint,
            self.requested_period,
            self.safe_stock_code()
        )
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct LedgerPage {
    page_index: usize,
    offset: usize,
    limit: usize,
    row_count: usize,
    terminal: bool,
    raw_path: String,
    raw_file_sha256: String,
    response_sha256: String,
    fields_sha256: String,
    provider_returned_periods: Vec<String>,
    provider_announcement_dates: Vec<String>,
    provider_announcement_version_fields: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct FetchFailure {
    error_type: String,
    message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct FetchLedger {
    schema_version: String,
    kind: String,
    endpoint: String,
    stock_code: String,
    requested_period: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    acquisition_mode: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    source_range_ledger_path: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    source_range_ledger_sha256: Option<String>,
    status: String,
    evidence_status: String,
    absence_interpretation: Option<String>,
    page_size: usize,
    pagination_complete: bool,
    page_count: usize,
    raw_row_count: usize,
    provider_returned_periods: Vec<String>,
    provider_announcement_dates: Vec<String>,
    provider_announcement_version_fields: Vec<String>,
    pages: Vec<LedgerPage>,
    failure: Option<FetchFailure>,
    updated_at_utc: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct RangeFetchLedger {
    schema_version: String,
    kind: String,
    endpoint: String,
    stock_code: String,
    requested_start_date: String,
    requested_end_date: String,
    status: String,
    evidence_status: String,
    absence_interpretation: Option<String>,
    page_size: usize,
    pagination_complete: bool,
    page_count: usize,
    raw_row_count: usize,
    provider_returned_periods: Vec<String>,
    provider_announcement_dates: Vec<String>,
    provider_announcement_version_fields: Vec<String>,
    pages: Vec<LedgerPage>,
    failure: Option<FetchFailure>,
    updated_at_utc: String,
}

#[derive(Debug, Clone, Serialize)]
struct ManifestResult {
    endpoint: String,
    stock_code: String,
    requested_period: String,
    ledger_path: String,
    status: String,
    evidence_status: String,
    pagination_complete: bool,
    page_count: usize,
    raw_row_count: usize,
    provider_returned_periods: Vec<String>,
    provider_announcement_version_fields: Vec<String>,
    response_hashes: Vec<String>,
}

#[derive(Debug, Clone, Serialize)]
struct RangeAcquisitionResult {
    endpoint: String,
    stock_code: String,
    requested_start_date: String,
    requested_end_date: String,
    range_ledger_path: String,
    status: String,
    pagination_complete: bool,
    page_count: usize,
    raw_row_count: usize,
    provider_returned_periods: Vec<String>,
    response_hashes: Vec<String>,
    out_of_grid_path: Option<String>,
    out_of_grid_sha256: Option<String>,
    out_of_grid_row_count: usize,
}

#[derive(Debug, Clone)]
struct RangeRunResult {
    acquisition: RangeAcquisitionResult,
    period_results: Vec<ManifestResult>,
}

enum RequestQuery<'a> {
    Period(&'a str),
    Range {
        start_date: &'a str,
        end_date: &'a str,
    },
}

impl RequestQuery<'_> {
    fn params(&self, stock_code: &str, offset: usize, limit: usize) -> Value {
        match self {
            Self::Period(period) => json!({
                "ts_code": stock_code,
                "period": period,
                "offset": offset,
                "limit": limit,
            }),
            Self::Range {
                start_date,
                end_date,
            } => json!({
                "ts_code": stock_code,
                "start_date": start_date,
                "end_date": end_date,
                "offset": offset,
                "limit": limit,
            }),
        }
    }
}

#[derive(Clone)]
struct RequestPolicy {
    client: Client,
    rate_gate: Arc<Mutex<fund_holdings_common::RateGate>>,
    min_interval: Duration,
    retries: usize,
    retry_backoff: f64,
    timeout: Duration,
    api_url: String,
}

impl RequestPolicy {
    async fn wait_for_global_slot(&self) {
        if self.min_interval.is_zero() {
            return;
        }
        let delay = { self.rate_gate.lock().await.take_delay(Instant::now()) };
        if !delay.is_zero() {
            tokio::time::sleep(delay).await;
        }
    }

    async fn request_page(
        &self,
        endpoint: &str,
        stock_code: &str,
        query: &RequestQuery<'_>,
        offset: usize,
        limit: usize,
        token: &str,
    ) -> Result<Value> {
        let mut last_error: Option<anyhow::Error> = None;
        for attempt in 1..=self.retries.max(1) {
            self.wait_for_global_slot().await;
            let payload = json!({
                "api_name": endpoint,
                "token": token,
                "params": query.params(stock_code, offset, limit),
            });
            let result = self
                .client
                .post(&self.api_url)
                .json(&payload)
                .timeout(self.timeout)
                .send()
                .await
                .and_then(|response| response.error_for_status());
            match result {
                Ok(response) => match response.json::<Value>().await {
                    Ok(mut value) => {
                        redact_token(&mut value, token);
                        match value.get("code").and_then(Value::as_i64) {
                            Some(0) => return Ok(value),
                            Some(code) => {
                                last_error = Some(anyhow!(
                                    "{endpoint} provider code {code}: {}",
                                    value.get("msg").and_then(Value::as_str).unwrap_or("")
                                ));
                            }
                            None => {
                                last_error = Some(anyhow!(
                                    "{endpoint} provider response omitted numeric code"
                                ));
                            }
                        }
                    }
                    Err(error) => last_error = Some(error.into()),
                },
                Err(error) => last_error = Some(error.into()),
            }
            if attempt < self.retries.max(1) {
                let multiplier = 2_f64.powi((attempt - 1) as i32);
                let delay = self.retry_backoff.max(0.0) * multiplier;
                if delay > 0.0 {
                    tokio::time::sleep(Duration::from_secs_f64(delay)).await;
                }
            }
        }
        Err(last_error.unwrap_or_else(|| anyhow!("{endpoint} request failed")))
    }
}

fn validate_args(args: &Args) -> Result<()> {
    if !(1..=100).contains(&args.page_size) {
        bail!("page-size must be between 1 and 100 for Tushare top-ten endpoints");
    }
    if args.max_pages == 0 {
        bail!("max-pages must be positive");
    }
    if args.concurrency == 0 {
        bail!("concurrency must be positive");
    }
    if args.min_request_interval_seconds < 0.0 {
        bail!("min-request-interval-seconds must be non-negative");
    }
    if args.request_timeout_seconds == 0 {
        bail!("request-timeout-seconds must be positive");
    }
    if args.request_retries == 0 {
        bail!("request-retries must be positive");
    }
    if args.retry_backoff_seconds < 0.0 {
        bail!("retry-backoff-seconds must be non-negative");
    }
    Ok(())
}

fn token_from_environment_or_stdin(token_stdin: bool) -> Result<String> {
    if let Ok(value) = env::var("TUSHARE_TOKEN")
        && !value.trim().is_empty()
    {
        return Ok(value.trim().to_string());
    }
    if token_stdin {
        let mut value = String::new();
        io::stdin()
            .read_to_string(&mut value)
            .context("read TUSHARE_TOKEN from inherited stdin")?;
        if !value.trim().is_empty() {
            return Ok(value.trim().to_string());
        }
    }
    bail!("TUSHARE_TOKEN is not set; set it in the process environment or use --token-stdin")
}

fn read_explicit_list(path: &Path, kind: &str) -> Result<Vec<String>> {
    let text =
        fs::read_to_string(path).with_context(|| format!("read {kind} list {}", path.display()))?;
    let mut values = Vec::new();
    for (line_number, raw_line) in text.lines().enumerate() {
        let first_column = raw_line
            .trim_start_matches('\u{feff}')
            .split(',')
            .next()
            .unwrap_or_default()
            .trim()
            .trim_matches('"')
            .trim();
        if first_column.is_empty() || first_column.starts_with('#') {
            continue;
        }
        let lower = first_column.to_ascii_lowercase();
        let is_header = match kind {
            "stock" => matches!(lower.as_str(), "ts_code" | "stock_code" | "stock" | "code"),
            "period" => matches!(
                lower.as_str(),
                "period" | "report_period" | "end_date" | "date"
            ),
            _ => false,
        };
        if line_number == 0 && is_header {
            continue;
        }
        values.push(first_column.to_string());
    }
    if values.is_empty() {
        bail!("{kind} list {} has no values", path.display());
    }
    Ok(values)
}

fn normalize_stock_code(value: &str) -> Result<String> {
    let normalized = value.trim().to_ascii_uppercase();
    let Some((code, exchange)) = normalized.split_once('.') else {
        bail!("stock code must be six digits with .SH, .SZ, or .BJ: {value}");
    };
    if code.len() != 6
        || !code.chars().all(|character| character.is_ascii_digit())
        || !matches!(exchange, "SH" | "SZ" | "BJ")
    {
        bail!("invalid A-share stock code: {value}");
    }
    Ok(format!("{code}.{exchange}"))
}

fn normalize_period(value: &str) -> Result<String> {
    let normalized = value.trim().to_ascii_uppercase().replace('-', "");
    let normalized = match normalized.as_str() {
        "2022Q4" => "20221231".to_string(),
        "2023Q1" => "20230331".to_string(),
        "2023Q2" => "20230630".to_string(),
        "2023Q3" => "20230930".to_string(),
        "2023Q4" => "20231231".to_string(),
        "2024Q1" => "20240331".to_string(),
        "2024Q2" => "20240630".to_string(),
        "2024Q3" => "20240930".to_string(),
        "2024Q4" => "20241231".to_string(),
        "2025Q1" => "20250331".to_string(),
        "2025Q2" => "20250630".to_string(),
        "2025Q3" => "20250930".to_string(),
        "2025Q4" => "20251231".to_string(),
        "2026Q1" => "20260331".to_string(),
        _ => normalized,
    };
    if FORMAL_PERIODS.contains(&normalized.as_str()) {
        Ok(normalized)
    } else {
        bail!("period must be in the formal 2022Q4-2026Q1 range: {value}");
    }
}

fn collect_pairs(args: &Args) -> Result<(Vec<String>, Vec<String>, Vec<FetchPair>)> {
    let stocks = read_explicit_list(&args.stock_list, "stock")?
        .into_iter()
        .map(|value| normalize_stock_code(&value))
        .collect::<Result<BTreeSet<_>>>()?
        .into_iter()
        .collect::<Vec<_>>();
    let periods = read_explicit_list(&args.period_list, "period")?
        .into_iter()
        .map(|value| normalize_period(&value))
        .collect::<Result<BTreeSet<_>>>()?
        .into_iter()
        .collect::<Vec<_>>();
    if args.mode == FetchMode::Range
        && periods.iter().map(String::as_str).collect::<Vec<_>>() != FORMAL_PERIODS
    {
        bail!(
            "range mode requires the exact 14-period 2022Q4-2026Q1 grid; use --mode period for bounded recovery"
        );
    }
    let mut pairs = Vec::new();
    if args.mode == FetchMode::Period {
        for endpoint in ENDPOINTS {
            for stock_code in &stocks {
                for requested_period in &periods {
                    pairs.push(FetchPair {
                        endpoint: endpoint.to_string(),
                        stock_code: stock_code.clone(),
                        requested_period: requested_period.clone(),
                    });
                }
            }
        }
    }
    Ok((stocks, periods, pairs))
}

fn collect_range_pairs(stocks: &[String]) -> Vec<RangePair> {
    let mut pairs = Vec::with_capacity(stocks.len() * ENDPOINTS.len());
    for endpoint in ENDPOINTS {
        for stock_code in stocks {
            pairs.push(RangePair {
                endpoint: endpoint.to_string(),
                stock_code: stock_code.clone(),
            });
        }
    }
    pairs
}

fn value_text(value: &Value) -> Option<String> {
    match value {
        Value::Null => None,
        Value::String(text) if text.trim().is_empty() => None,
        Value::String(text) => Some(text.clone()),
        Value::Bool(value) => Some(value.to_string()),
        Value::Number(value) => Some(value.to_string()),
        _ => Some(value.to_string()),
    }
}

fn row_object(fields: &[String], item: &Value) -> Result<Map<String, Value>> {
    match item {
        Value::Object(object) => Ok(object.clone()),
        Value::Array(values) if values.len() == fields.len() => {
            Ok(fields.iter().cloned().zip(values.iter().cloned()).collect())
        }
        _ => bail!("provider item does not match declared fields"),
    }
}

fn page_metadata(response: &Value, limit: usize) -> Result<PageMetadata> {
    if response.get("code").and_then(Value::as_i64) != Some(0) {
        bail!("provider response code is missing or nonzero");
    }
    let data = response
        .get("data")
        .and_then(Value::as_object)
        .ok_or_else(|| anyhow!("provider response data is not an object"))?;
    let fields = data
        .get("fields")
        .and_then(Value::as_array)
        .ok_or_else(|| anyhow!("provider response fields is not an array"))?
        .iter()
        .map(|value| {
            value
                .as_str()
                .map(str::to_string)
                .ok_or_else(|| anyhow!("provider response has a non-string field"))
        })
        .collect::<Result<Vec<_>>>()?;
    let items = data
        .get("items")
        .and_then(Value::as_array)
        .ok_or_else(|| anyhow!("provider response items is not an array"))?;
    if (fields.is_empty() && !items.is_empty())
        || (!fields.is_empty() && fields.iter().collect::<HashSet<_>>().len() != fields.len())
    {
        bail!("provider response fields are inconsistent or duplicated");
    }
    if items.len() > limit {
        bail!("provider returned {} rows for limit {limit}", items.len());
    }

    let mut provider_returned_periods = BTreeSet::new();
    let mut provider_announcement_dates = BTreeSet::new();
    for item in items {
        let row = row_object(&fields, item)?;
        if let Some(value) = row.get("end_date").and_then(value_text) {
            provider_returned_periods.insert(value);
        }
        if let Some(value) = row.get("ann_date").and_then(value_text) {
            provider_announcement_dates.insert(value);
        }
    }
    let provider_announcement_version_fields = ANNOUNCEMENT_VERSION_FIELDS
        .iter()
        .filter(|field| fields.iter().any(|candidate| candidate == **field))
        .map(|field| (*field).to_string())
        .collect::<Vec<_>>();
    Ok(PageMetadata {
        fields_sha256: sha256_json(&json!(fields)),
        row_count: items.len(),
        terminal: items.len() < limit,
        provider_returned_periods: provider_returned_periods.into_iter().collect(),
        provider_announcement_dates: provider_announcement_dates.into_iter().collect(),
        provider_announcement_version_fields,
    })
}

#[derive(Debug, Clone)]
struct PageMetadata {
    fields_sha256: String,
    row_count: usize,
    terminal: bool,
    provider_returned_periods: Vec<String>,
    provider_announcement_dates: Vec<String>,
    provider_announcement_version_fields: Vec<String>,
}

fn sha256_bytes(bytes: &[u8]) -> String {
    let mut digest = Sha256::new();
    digest.update(bytes);
    format!("{:x}", digest.finalize())
}

fn sha256_json(value: &Value) -> String {
    sha256_bytes(&serde_json::to_vec(value).expect("serialize JSON for hashing"))
}

fn redact_token(value: &mut Value, token: &str) {
    match value {
        Value::Object(object) => {
            for (key, nested) in object {
                if key.eq_ignore_ascii_case("token") {
                    *nested = Value::String("[REDACTED]".to_string());
                } else {
                    redact_token(nested, token);
                }
            }
        }
        Value::Array(items) => {
            for item in items {
                redact_token(item, token);
            }
        }
        Value::String(text) => {
            if !token.is_empty() && text.contains(token) {
                *text = text.replace(token, "[REDACTED]");
            }
        }
        Value::Null | Value::Bool(_) | Value::Number(_) => {}
    }
}

fn sha256_file(path: &Path) -> Result<String> {
    Ok(sha256_bytes(&fs::read(path).with_context(|| {
        format!("read {} for hashing", path.display())
    })?))
}

fn now_utc() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Secs, true)
}

fn write_json_atomic(path: &Path, value: &Value) -> Result<()> {
    let parent = path
        .parent()
        .ok_or_else(|| anyhow!("path has no parent: {}", path.display()))?;
    fs::create_dir_all(parent)?;
    let bytes = serde_json::to_vec_pretty(value)?;
    if path.is_file() && fs::read(path)? == bytes {
        return Ok(());
    }
    fund_holdings_common::write_bytes_atomic(path, &bytes)
}

fn aggregate_strings(pages: &[LedgerPage], selector: fn(&LedgerPage) -> &[String]) -> Vec<String> {
    pages
        .iter()
        .flat_map(|page| selector(page).iter().cloned())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect()
}

fn complete_ledger(pair: &FetchPair, page_size: usize, pages: Vec<LedgerPage>) -> FetchLedger {
    let raw_row_count = pages.iter().map(|page| page.row_count).sum::<usize>();
    let is_empty = raw_row_count == 0;
    FetchLedger {
        schema_version: "1.0.0".to_string(),
        kind: "institution_holder_tushare_fetch_ledger".to_string(),
        endpoint: pair.endpoint.clone(),
        stock_code: pair.stock_code.clone(),
        requested_period: pair.requested_period.clone(),
        acquisition_mode: Some("period".to_string()),
        source_range_ledger_path: None,
        source_range_ledger_sha256: None,
        status: if is_empty {
            "EMPTY_PROVIDER_RESPONSE".to_string()
        } else {
            "COMPLETE".to_string()
        },
        evidence_status: if is_empty {
            "INDETERMINATE_EMPTY_PROVIDER_RESPONSE".to_string()
        } else {
            "OBSERVED".to_string()
        },
        absence_interpretation: is_empty
            .then_some("empty_provider_response_not_evidence_of_no_holding_or_exit".to_string()),
        page_size,
        pagination_complete: true,
        page_count: pages.len(),
        raw_row_count,
        provider_returned_periods: aggregate_strings(&pages, |page| {
            &page.provider_returned_periods
        }),
        provider_announcement_dates: aggregate_strings(&pages, |page| {
            &page.provider_announcement_dates
        }),
        provider_announcement_version_fields: aggregate_strings(&pages, |page| {
            &page.provider_announcement_version_fields
        }),
        pages,
        failure: None,
        updated_at_utc: now_utc(),
    }
}

fn failed_ledger(
    pair: &FetchPair,
    page_size: usize,
    pages: Vec<LedgerPage>,
    error: &anyhow::Error,
) -> FetchLedger {
    let raw_row_count = pages.iter().map(|page| page.row_count).sum::<usize>();
    FetchLedger {
        schema_version: "1.0.0".to_string(),
        kind: "institution_holder_tushare_fetch_ledger".to_string(),
        endpoint: pair.endpoint.clone(),
        stock_code: pair.stock_code.clone(),
        requested_period: pair.requested_period.clone(),
        acquisition_mode: Some("period".to_string()),
        source_range_ledger_path: None,
        source_range_ledger_sha256: None,
        status: "FAILED".to_string(),
        evidence_status: "UNAVAILABLE_OR_PARTIAL".to_string(),
        absence_interpretation: Some(
            "failed_or_partial_fetch_not_evidence_of_no_holding_or_exit".to_string(),
        ),
        page_size,
        pagination_complete: false,
        page_count: pages.len(),
        raw_row_count,
        provider_returned_periods: aggregate_strings(&pages, |page| {
            &page.provider_returned_periods
        }),
        provider_announcement_dates: aggregate_strings(&pages, |page| {
            &page.provider_announcement_dates
        }),
        provider_announcement_version_fields: aggregate_strings(&pages, |page| {
            &page.provider_announcement_version_fields
        }),
        pages,
        failure: Some(FetchFailure {
            error_type: "fetch_error".to_string(),
            message: format!("{error:#}").chars().take(1000).collect(),
        }),
        updated_at_utc: now_utc(),
    }
}

fn write_ledger(root: &Path, pair: &FetchPair, ledger: &FetchLedger) -> Result<()> {
    write_json_atomic(&pair.ledger_path(root), &serde_json::to_value(ledger)?)
}

fn parse_page_file(
    root: &Path,
    pair: &FetchPair,
    page_index: usize,
    page_size: usize,
) -> Result<Option<LedgerPage>> {
    let path = pair.page_path(root, page_index);
    if !path.is_file() {
        return Ok(None);
    }
    let raw: Value = serde_json::from_slice(
        &fs::read(&path).with_context(|| format!("read raw page {}", path.display()))?,
    )?;
    if raw.get("schema_version").and_then(Value::as_str) != Some("1.0.0")
        || raw.get("kind").and_then(Value::as_str) != Some("institution_holder_tushare_raw_page")
        || raw.get("endpoint").and_then(Value::as_str) != Some(pair.endpoint.as_str())
        || raw.get("requested_stock_code").and_then(Value::as_str) != Some(pair.stock_code.as_str())
        || raw.get("requested_period").and_then(Value::as_str)
            != Some(pair.requested_period.as_str())
    {
        return Ok(None);
    }
    let request = raw
        .get("request")
        .and_then(Value::as_object)
        .ok_or_else(|| anyhow!("raw page request metadata is invalid"))?;
    let offset = request
        .get("offset")
        .and_then(Value::as_u64)
        .unwrap_or(u64::MAX) as usize;
    let limit = request
        .get("limit")
        .and_then(Value::as_u64)
        .unwrap_or(u64::MAX) as usize;
    if offset != page_index.saturating_mul(page_size) || limit != page_size {
        return Ok(None);
    }
    let response = raw
        .get("provider_response")
        .ok_or_else(|| anyhow!("raw page missing provider_response"))?;
    let response_sha256 = sha256_json(response);
    if raw.get("response_sha256").and_then(Value::as_str) != Some(response_sha256.as_str()) {
        return Ok(None);
    }
    let metadata = page_metadata(response, page_size)?;
    let terminal = raw
        .get("pagination")
        .and_then(Value::as_object)
        .and_then(|pagination| pagination.get("terminal"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    if raw
        .get("pagination")
        .and_then(Value::as_object)
        .and_then(|pagination| pagination.get("page_complete"))
        .and_then(Value::as_bool)
        != Some(true)
        || terminal != metadata.terminal
    {
        return Ok(None);
    }
    Ok(Some(LedgerPage {
        page_index,
        offset,
        limit,
        row_count: metadata.row_count,
        terminal,
        raw_path: pair.page_relative_path(page_index),
        raw_file_sha256: sha256_file(&path)?,
        response_sha256,
        fields_sha256: metadata.fields_sha256,
        provider_returned_periods: metadata.provider_returned_periods,
        provider_announcement_dates: metadata.provider_announcement_dates,
        provider_announcement_version_fields: metadata.provider_announcement_version_fields,
    }))
}

fn reusable_pages(root: &Path, pair: &FetchPair, page_size: usize) -> Result<Vec<LedgerPage>> {
    let mut pages = Vec::new();
    for page_index in 0.. {
        let Some(page) = parse_page_file(root, pair, page_index, page_size)? else {
            break;
        };
        let is_terminal = page.terminal;
        pages.push(page);
        if is_terminal {
            break;
        }
    }
    Ok(pages)
}

fn verified_complete_ledger(root: &Path, pair: &FetchPair) -> Result<Option<FetchLedger>> {
    let path = pair.ledger_path(root);
    if !path.is_file() {
        return Ok(None);
    }
    let ledger: FetchLedger = match serde_json::from_slice(&fs::read(&path)?) {
        Ok(value) => value,
        Err(_) => return Ok(None),
    };
    if ledger.schema_version != "1.0.0"
        || ledger.kind != "institution_holder_tushare_fetch_ledger"
        || ledger.endpoint != pair.endpoint
        || ledger.stock_code != pair.stock_code
        || ledger.requested_period != pair.requested_period
        || !ledger.pagination_complete
        || !matches!(
            ledger.status.as_str(),
            "COMPLETE" | "EMPTY_PROVIDER_RESPONSE"
        )
    {
        return Ok(None);
    }
    let pages = reusable_pages(root, pair, ledger.page_size)?;
    if pages.len() != ledger.pages.len()
        || pages.last().map(|page| page.terminal) != Some(true)
        || pages.iter().map(|page| page.row_count).sum::<usize>() != ledger.raw_row_count
        || aggregate_strings(&pages, |page| &page.provider_returned_periods)
            != ledger.provider_returned_periods
        || aggregate_strings(&pages, |page| &page.provider_announcement_dates)
            != ledger.provider_announcement_dates
        || aggregate_strings(&pages, |page| &page.provider_announcement_version_fields)
            != ledger.provider_announcement_version_fields
        || pages.iter().zip(&ledger.pages).any(|(actual, expected)| {
            actual.raw_file_sha256 != expected.raw_file_sha256
                || actual.response_sha256 != expected.response_sha256
                || actual.fields_sha256 != expected.fields_sha256
        })
    {
        return Ok(None);
    }
    Ok(Some(ledger))
}

fn manifest_result(pair: &FetchPair, ledger: &FetchLedger) -> ManifestResult {
    ManifestResult {
        endpoint: pair.endpoint.clone(),
        stock_code: pair.stock_code.clone(),
        requested_period: pair.requested_period.clone(),
        ledger_path: pair.ledger_relative_path(),
        status: ledger.status.clone(),
        evidence_status: ledger.evidence_status.clone(),
        pagination_complete: ledger.pagination_complete,
        page_count: ledger.page_count,
        raw_row_count: ledger.raw_row_count,
        provider_returned_periods: ledger.provider_returned_periods.clone(),
        provider_announcement_version_fields: ledger.provider_announcement_version_fields.clone(),
        response_hashes: ledger
            .pages
            .iter()
            .map(|page| page.response_sha256.clone())
            .collect(),
    }
}

async fn fetch_pair(
    root: &Path,
    pair: FetchPair,
    args: &Args,
    policy: &RequestPolicy,
    token: &str,
) -> ManifestResult {
    if let Ok(Some(ledger)) = verified_complete_ledger(root, &pair) {
        return manifest_result(&pair, &ledger);
    }

    let result: Result<FetchLedger> = async {
        let mut pages = reusable_pages(root, &pair, args.page_size)?;
        if pages.last().map(|page| page.terminal) == Some(true) {
            let ledger = complete_ledger(&pair, args.page_size, pages);
            write_ledger(root, &pair, &ledger)?;
            return Ok(ledger);
        }
        let mut response_hashes = pages
            .iter()
            .map(|page| page.response_sha256.clone())
            .collect::<HashSet<_>>();
        let mut expected_fields = pages.first().map(|page| page.fields_sha256.clone());
        for page_index in pages.len()..args.max_pages {
            let offset = page_index
                .checked_mul(args.page_size)
                .ok_or_else(|| anyhow!("offset overflow"))?;
            let response = policy
                .request_page(
                    &pair.endpoint,
                    &pair.stock_code,
                    &RequestQuery::Period(&pair.requested_period),
                    offset,
                    args.page_size,
                    token,
                )
                .await?;
            let response_sha256 = sha256_json(&response);
            if !response_hashes.insert(response_sha256.clone()) {
                bail!("{} repeated a response page at offset={offset}", pair.endpoint);
            }
            let metadata = page_metadata(&response, args.page_size)?;
            if let Some(fields_sha256) = &expected_fields {
                if fields_sha256 != &metadata.fields_sha256 {
                    bail!("{} response fields changed at offset={offset}", pair.endpoint);
                }
            } else {
                expected_fields = Some(metadata.fields_sha256.clone());
            }
            let payload = json!({
                "schema_version": "1.0.0",
                "kind": "institution_holder_tushare_raw_page",
                "endpoint": pair.endpoint,
                "requested_stock_code": pair.stock_code,
                "requested_period": pair.requested_period,
                "request": {
                    "ts_code": pair.stock_code,
                    "period": pair.requested_period,
                    "offset": offset,
                    "limit": args.page_size,
                },
                "pagination": {
                    "page_index": page_index,
                    "offset": offset,
                    "limit": args.page_size,
                    "page_complete": true,
                    "terminal": metadata.terminal,
                },
                "fetched_at_utc": now_utc(),
                "response_sha256": response_sha256,
                "provider_returned_periods": metadata.provider_returned_periods,
                "provider_announcement_dates": metadata.provider_announcement_dates,
                "provider_announcement_version_fields": metadata.provider_announcement_version_fields,
                "provider_response": response,
            });
            let page_path = pair.page_path(root, page_index);
            write_json_atomic(&page_path, &payload)?;
            let page = parse_page_file(root, &pair, page_index, args.page_size)?
                .ok_or_else(|| anyhow!("atomic page validation failed at offset={offset}"))?;
            let is_terminal = page.terminal;
            pages.push(page);
            if is_terminal {
                let ledger = complete_ledger(&pair, args.page_size, pages);
                write_ledger(root, &pair, &ledger)?;
                return Ok(ledger);
            }
        }
        bail!(
            "{} reached max-pages={} without a short terminal page",
            pair.endpoint,
            args.max_pages
        )
    }
    .await;

    match result {
        Ok(ledger) => manifest_result(&pair, &ledger),
        Err(error) => {
            let pages = reusable_pages(root, &pair, args.page_size).unwrap_or_default();
            let ledger = failed_ledger(&pair, args.page_size, pages, &error);
            let _ = write_ledger(root, &pair, &ledger);
            manifest_result(&pair, &ledger)
        }
    }
}

fn complete_range_ledger(
    pair: &RangePair,
    page_size: usize,
    pages: Vec<LedgerPage>,
) -> RangeFetchLedger {
    let raw_row_count = pages.iter().map(|page| page.row_count).sum::<usize>();
    let is_empty = raw_row_count == 0;
    RangeFetchLedger {
        schema_version: "1.0.0".to_string(),
        kind: "institution_holder_tushare_range_fetch_ledger".to_string(),
        endpoint: pair.endpoint.clone(),
        stock_code: pair.stock_code.clone(),
        requested_start_date: RANGE_START_DATE.to_string(),
        requested_end_date: RANGE_END_DATE.to_string(),
        status: if is_empty {
            "EMPTY_PROVIDER_RESPONSE".to_string()
        } else {
            "COMPLETE".to_string()
        },
        evidence_status: if is_empty {
            "INDETERMINATE_EMPTY_PROVIDER_RESPONSE".to_string()
        } else {
            "OBSERVED_RANGE".to_string()
        },
        absence_interpretation: is_empty
            .then_some("empty_range_response_not_evidence_of_no_holding_or_exit".to_string()),
        page_size,
        pagination_complete: true,
        page_count: pages.len(),
        raw_row_count,
        provider_returned_periods: aggregate_strings(&pages, |page| {
            &page.provider_returned_periods
        }),
        provider_announcement_dates: aggregate_strings(&pages, |page| {
            &page.provider_announcement_dates
        }),
        provider_announcement_version_fields: aggregate_strings(&pages, |page| {
            &page.provider_announcement_version_fields
        }),
        pages,
        failure: None,
        updated_at_utc: now_utc(),
    }
}

fn failed_range_ledger(
    pair: &RangePair,
    page_size: usize,
    pages: Vec<LedgerPage>,
    error: &anyhow::Error,
) -> RangeFetchLedger {
    let raw_row_count = pages.iter().map(|page| page.row_count).sum::<usize>();
    RangeFetchLedger {
        schema_version: "1.0.0".to_string(),
        kind: "institution_holder_tushare_range_fetch_ledger".to_string(),
        endpoint: pair.endpoint.clone(),
        stock_code: pair.stock_code.clone(),
        requested_start_date: RANGE_START_DATE.to_string(),
        requested_end_date: RANGE_END_DATE.to_string(),
        status: "FAILED".to_string(),
        evidence_status: "UNAVAILABLE_OR_PARTIAL_RANGE".to_string(),
        absence_interpretation: Some(
            "failed_or_partial_range_fetch_not_evidence_of_no_holding_or_exit".to_string(),
        ),
        page_size,
        pagination_complete: false,
        page_count: pages.len(),
        raw_row_count,
        provider_returned_periods: aggregate_strings(&pages, |page| {
            &page.provider_returned_periods
        }),
        provider_announcement_dates: aggregate_strings(&pages, |page| {
            &page.provider_announcement_dates
        }),
        provider_announcement_version_fields: aggregate_strings(&pages, |page| {
            &page.provider_announcement_version_fields
        }),
        pages,
        failure: Some(FetchFailure {
            error_type: "range_fetch_error".to_string(),
            message: format!("{error:#}").chars().take(1000).collect(),
        }),
        updated_at_utc: now_utc(),
    }
}

fn write_range_ledger(root: &Path, pair: &RangePair, ledger: &RangeFetchLedger) -> Result<()> {
    write_json_atomic(&pair.ledger_path(root), &serde_json::to_value(ledger)?)
}

fn parse_range_page_file(
    root: &Path,
    pair: &RangePair,
    page_index: usize,
    page_size: usize,
) -> Result<Option<LedgerPage>> {
    let path = pair.page_path(root, page_index);
    if !path.is_file() {
        return Ok(None);
    }
    let raw: Value = serde_json::from_slice(
        &fs::read(&path).with_context(|| format!("read raw range page {}", path.display()))?,
    )?;
    if raw.get("schema_version").and_then(Value::as_str) != Some("1.0.0")
        || raw.get("kind").and_then(Value::as_str)
            != Some("institution_holder_tushare_range_raw_page")
        || raw.get("endpoint").and_then(Value::as_str) != Some(pair.endpoint.as_str())
        || raw.get("requested_stock_code").and_then(Value::as_str) != Some(pair.stock_code.as_str())
        || raw.get("requested_start_date").and_then(Value::as_str) != Some(RANGE_START_DATE)
        || raw.get("requested_end_date").and_then(Value::as_str) != Some(RANGE_END_DATE)
    {
        return Ok(None);
    }
    let request = raw
        .get("request")
        .and_then(Value::as_object)
        .ok_or_else(|| anyhow!("raw range page request metadata is invalid"))?;
    let offset = request
        .get("offset")
        .and_then(Value::as_u64)
        .unwrap_or(u64::MAX) as usize;
    let limit = request
        .get("limit")
        .and_then(Value::as_u64)
        .unwrap_or(u64::MAX) as usize;
    if request.get("start_date").and_then(Value::as_str) != Some(RANGE_START_DATE)
        || request.get("end_date").and_then(Value::as_str) != Some(RANGE_END_DATE)
        || offset != page_index.saturating_mul(page_size)
        || limit != page_size
    {
        return Ok(None);
    }
    let response = raw
        .get("provider_response")
        .ok_or_else(|| anyhow!("raw range page missing provider_response"))?;
    let response_sha256 = sha256_json(response);
    if raw.get("response_sha256").and_then(Value::as_str) != Some(response_sha256.as_str()) {
        return Ok(None);
    }
    let metadata = page_metadata(response, page_size)?;
    let terminal = raw
        .get("pagination")
        .and_then(Value::as_object)
        .and_then(|pagination| pagination.get("terminal"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    if raw
        .get("pagination")
        .and_then(Value::as_object)
        .and_then(|pagination| pagination.get("page_complete"))
        .and_then(Value::as_bool)
        != Some(true)
        || terminal != metadata.terminal
    {
        return Ok(None);
    }
    Ok(Some(LedgerPage {
        page_index,
        offset,
        limit,
        row_count: metadata.row_count,
        terminal,
        raw_path: pair.page_relative_path(page_index),
        raw_file_sha256: sha256_file(&path)?,
        response_sha256,
        fields_sha256: metadata.fields_sha256,
        provider_returned_periods: metadata.provider_returned_periods,
        provider_announcement_dates: metadata.provider_announcement_dates,
        provider_announcement_version_fields: metadata.provider_announcement_version_fields,
    }))
}

fn reusable_range_pages(
    root: &Path,
    pair: &RangePair,
    page_size: usize,
) -> Result<Vec<LedgerPage>> {
    let mut pages = Vec::new();
    for page_index in 0.. {
        let Some(page) = parse_range_page_file(root, pair, page_index, page_size)? else {
            break;
        };
        let is_terminal = page.terminal;
        pages.push(page);
        if is_terminal {
            break;
        }
    }
    Ok(pages)
}

fn verified_complete_range_ledger(
    root: &Path,
    pair: &RangePair,
) -> Result<Option<RangeFetchLedger>> {
    let path = pair.ledger_path(root);
    if !path.is_file() {
        return Ok(None);
    }
    let ledger: RangeFetchLedger = match serde_json::from_slice(&fs::read(&path)?) {
        Ok(value) => value,
        Err(_) => return Ok(None),
    };
    if ledger.schema_version != "1.0.0"
        || ledger.kind != "institution_holder_tushare_range_fetch_ledger"
        || ledger.endpoint != pair.endpoint
        || ledger.stock_code != pair.stock_code
        || ledger.requested_start_date != RANGE_START_DATE
        || ledger.requested_end_date != RANGE_END_DATE
        || !ledger.pagination_complete
        || !matches!(
            ledger.status.as_str(),
            "COMPLETE" | "EMPTY_PROVIDER_RESPONSE"
        )
    {
        return Ok(None);
    }
    let pages = reusable_range_pages(root, pair, ledger.page_size)?;
    if pages.len() != ledger.pages.len()
        || pages.last().map(|page| page.terminal) != Some(true)
        || pages.iter().map(|page| page.row_count).sum::<usize>() != ledger.raw_row_count
        || aggregate_strings(&pages, |page| &page.provider_returned_periods)
            != ledger.provider_returned_periods
        || aggregate_strings(&pages, |page| &page.provider_announcement_dates)
            != ledger.provider_announcement_dates
        || aggregate_strings(&pages, |page| &page.provider_announcement_version_fields)
            != ledger.provider_announcement_version_fields
        || pages.iter().zip(&ledger.pages).any(|(actual, expected)| {
            actual.raw_file_sha256 != expected.raw_file_sha256
                || actual.response_sha256 != expected.response_sha256
                || actual.fields_sha256 != expected.fields_sha256
        })
    {
        return Ok(None);
    }
    Ok(Some(ledger))
}

async fn fetch_range_acquisition(
    root: &Path,
    pair: &RangePair,
    args: &Args,
    policy: &RequestPolicy,
    token: &str,
) -> RangeFetchLedger {
    if let Ok(Some(ledger)) = verified_complete_range_ledger(root, pair) {
        return ledger;
    }
    let result: Result<RangeFetchLedger> = async {
        let mut pages = reusable_range_pages(root, pair, args.page_size)?;
        if pages.last().map(|page| page.terminal) == Some(true) {
            let ledger = complete_range_ledger(pair, args.page_size, pages);
            write_range_ledger(root, pair, &ledger)?;
            return Ok(ledger);
        }
        let mut response_hashes = pages
            .iter()
            .map(|page| page.response_sha256.clone())
            .collect::<HashSet<_>>();
        let mut expected_fields = pages.first().map(|page| page.fields_sha256.clone());
        for page_index in pages.len()..args.max_pages {
            let offset = page_index
                .checked_mul(args.page_size)
                .ok_or_else(|| anyhow!("offset overflow"))?;
            let response = policy
                .request_page(
                    &pair.endpoint,
                    &pair.stock_code,
                    &RequestQuery::Range {
                        start_date: RANGE_START_DATE,
                        end_date: RANGE_END_DATE,
                    },
                    offset,
                    args.page_size,
                    token,
                )
                .await?;
            let response_sha256 = sha256_json(&response);
            if !response_hashes.insert(response_sha256.clone()) {
                bail!(
                    "{} repeated a range response page at offset={offset}",
                    pair.endpoint
                );
            }
            let metadata = page_metadata(&response, args.page_size)?;
            if let Some(fields_sha256) = &expected_fields {
                if fields_sha256 != &metadata.fields_sha256 {
                    bail!("{} range response fields changed at offset={offset}", pair.endpoint);
                }
            } else {
                expected_fields = Some(metadata.fields_sha256.clone());
            }
            let payload = json!({
                "schema_version": "1.0.0",
                "kind": "institution_holder_tushare_range_raw_page",
                "acquisition_mode": "range",
                "endpoint": pair.endpoint,
                "requested_stock_code": pair.stock_code,
                "requested_start_date": RANGE_START_DATE,
                "requested_end_date": RANGE_END_DATE,
                "request": {
                    "ts_code": pair.stock_code,
                    "start_date": RANGE_START_DATE,
                    "end_date": RANGE_END_DATE,
                    "offset": offset,
                    "limit": args.page_size,
                },
                "pagination": {
                    "page_index": page_index,
                    "offset": offset,
                    "limit": args.page_size,
                    "page_complete": true,
                    "terminal": metadata.terminal,
                },
                "fetched_at_utc": now_utc(),
                "response_sha256": response_sha256,
                "provider_returned_periods": metadata.provider_returned_periods,
                "provider_announcement_dates": metadata.provider_announcement_dates,
                "provider_announcement_version_fields": metadata.provider_announcement_version_fields,
                "provider_response": response,
            });
            write_json_atomic(&pair.page_path(root, page_index), &payload)?;
            let page = parse_range_page_file(root, pair, page_index, args.page_size)?
                .ok_or_else(|| anyhow!("atomic range page validation failed at offset={offset}"))?;
            let is_terminal = page.terminal;
            pages.push(page);
            if is_terminal {
                let ledger = complete_range_ledger(pair, args.page_size, pages);
                write_range_ledger(root, pair, &ledger)?;
                return Ok(ledger);
            }
        }
        bail!(
            "{} reached max-pages={} without a short terminal range page",
            pair.endpoint,
            args.max_pages
        )
    }
    .await;

    match result {
        Ok(ledger) => ledger,
        Err(error) => {
            let pages = reusable_range_pages(root, pair, args.page_size).unwrap_or_default();
            let ledger = failed_range_ledger(pair, args.page_size, pages, &error);
            let _ = write_range_ledger(root, pair, &ledger);
            ledger
        }
    }
}

#[derive(Debug, Clone)]
struct SourcedRangeRow {
    provider_row: Map<String, Value>,
    source_range_page_path: String,
    source_range_response_sha256: String,
    source_row_index: usize,
}

fn provider_period(row: &Map<String, Value>) -> Option<String> {
    let value = row.get("end_date").and_then(value_text)?;
    let normalized = value.replace('-', "");
    (normalized.len() == 8
        && normalized
            .chars()
            .all(|character| character.is_ascii_digit()))
    .then_some(normalized)
}

fn read_verified_range_rows(
    root: &Path,
    ledger: &RangeFetchLedger,
) -> Result<(Vec<String>, Vec<SourcedRangeRow>)> {
    let mut expected_fields: Option<Vec<String>> = None;
    let mut rows = Vec::new();
    for page in &ledger.pages {
        let path = root.join(&page.raw_path);
        let raw: Value = serde_json::from_slice(&fs::read(&path)?)?;
        let response = raw
            .get("provider_response")
            .ok_or_else(|| anyhow!("range page missing provider_response: {}", path.display()))?;
        if sha256_json(response) != page.response_sha256 {
            bail!("range page response hash changed: {}", path.display());
        }
        let data = response
            .get("data")
            .and_then(Value::as_object)
            .ok_or_else(|| anyhow!("range page data is invalid: {}", path.display()))?;
        let fields = data
            .get("fields")
            .and_then(Value::as_array)
            .ok_or_else(|| anyhow!("range page fields are invalid: {}", path.display()))?
            .iter()
            .map(|value| {
                value
                    .as_str()
                    .map(str::to_string)
                    .ok_or_else(|| anyhow!("range page field is not text"))
            })
            .collect::<Result<Vec<_>>>()?;
        if let Some(expected) = &expected_fields {
            if expected != &fields {
                bail!("range page fields changed: {}", path.display());
            }
        } else {
            expected_fields = Some(fields.clone());
        }
        let items = data
            .get("items")
            .and_then(Value::as_array)
            .ok_or_else(|| anyhow!("range page items are invalid: {}", path.display()))?;
        for (source_row_index, item) in items.iter().enumerate() {
            rows.push(SourcedRangeRow {
                provider_row: row_object(&fields, item)?,
                source_range_page_path: page.raw_path.clone(),
                source_range_response_sha256: page.response_sha256.clone(),
                source_row_index,
            });
        }
    }
    Ok((expected_fields.unwrap_or_default(), rows))
}

fn write_out_of_grid_evidence(
    root: &Path,
    pair: &RangePair,
    ledger: &RangeFetchLedger,
    rows: &[SourcedRangeRow],
) -> Result<(String, String)> {
    let evidence_rows = rows
        .iter()
        .map(|row| {
            json!({
                "source_range_page_path": row.source_range_page_path,
                "source_range_response_sha256": row.source_range_response_sha256,
                "source_row_index": row.source_row_index,
                "provider_row": row.provider_row,
            })
        })
        .collect::<Vec<_>>();
    let payload = json!({
        "schema_version": "1.0.0",
        "kind": "institution_holder_tushare_out_of_grid_evidence",
        "endpoint": pair.endpoint,
        "stock_code": pair.stock_code,
        "requested_period_grid": FORMAL_PERIODS,
        "requested_start_date": RANGE_START_DATE,
        "requested_end_date": RANGE_END_DATE,
        "updated_at_utc": ledger.updated_at_utc,
        "row_count": evidence_rows.len(),
        "rows": evidence_rows,
    });
    let path = pair.out_of_grid_path(root);
    write_json_atomic(&path, &payload)?;
    Ok((pair.out_of_grid_relative_path(), sha256_file(&path)?))
}

#[allow(clippy::too_many_arguments)]
fn write_period_partition_pages(
    root: &Path,
    pair: &FetchPair,
    fields: &[String],
    rows: &[SourcedRangeRow],
    page_size: usize,
    range_pair: &RangePair,
    range_ledger: &RangeFetchLedger,
    range_ledger_sha256: &str,
) -> Result<Vec<LedgerPage>> {
    let page_count = if rows.is_empty() {
        1
    } else {
        rows.len().div_ceil(page_size) + usize::from(rows.len().is_multiple_of(page_size))
    };
    let mut pages = Vec::with_capacity(page_count);
    for page_index in 0..page_count {
        let start = page_index * page_size;
        let end = (start + page_size).min(rows.len());
        let chunk = if start < rows.len() {
            &rows[start..end]
        } else {
            &[]
        };
        let items = chunk
            .iter()
            .map(|row| Value::Object(row.provider_row.clone()))
            .collect::<Vec<_>>();
        let provenance = chunk
            .iter()
            .map(|row| {
                json!({
                    "source_range_page_path": row.source_range_page_path,
                    "source_range_response_sha256": row.source_range_response_sha256,
                    "source_row_index": row.source_row_index,
                })
            })
            .collect::<Vec<_>>();
        let response = json!({
            "code": 0,
            "data": {
                "fields": fields,
                "items": items,
            },
        });
        let metadata = page_metadata(&response, page_size)?;
        let response_sha256 = sha256_json(&response);
        let offset = page_index * page_size;
        let payload = json!({
            "schema_version": "1.0.0",
            "kind": "institution_holder_tushare_raw_page",
            "acquisition_mode": "range_partition",
            "endpoint": pair.endpoint,
            "requested_stock_code": pair.stock_code,
            "requested_period": pair.requested_period,
            "request": {
                "ts_code": pair.stock_code,
                "period": pair.requested_period,
                "offset": offset,
                "limit": page_size,
                "derived_from_range": {
                    "start_date": RANGE_START_DATE,
                    "end_date": RANGE_END_DATE,
                    "range_ledger_path": range_pair.ledger_relative_path(),
                    "range_ledger_sha256": range_ledger_sha256,
                },
            },
            "pagination": {
                "page_index": page_index,
                "offset": offset,
                "limit": page_size,
                "page_complete": true,
                "terminal": metadata.terminal,
            },
            "fetched_at_utc": range_ledger.updated_at_utc,
            "response_sha256": response_sha256,
            "provider_returned_periods": metadata.provider_returned_periods,
            "provider_announcement_dates": metadata.provider_announcement_dates,
            "provider_announcement_version_fields": metadata.provider_announcement_version_fields,
            "source_range_rows": provenance,
            "provider_response": response,
        });
        write_json_atomic(&pair.page_path(root, page_index), &payload)?;
        pages.push(
            parse_page_file(root, pair, page_index, page_size)?
                .ok_or_else(|| anyhow!("range partition page failed verification"))?,
        );
    }
    Ok(pages)
}

fn partition_range_ledger(
    root: &Path,
    range_pair: &RangePair,
    range_ledger: &RangeFetchLedger,
    periods: &[String],
    page_size: usize,
) -> Result<(Vec<ManifestResult>, String, String, usize)> {
    let range_ledger_path = range_pair.ledger_path(root);
    let range_ledger_sha256 = sha256_file(&range_ledger_path)?;
    let (fields, source_rows) = read_verified_range_rows(root, range_ledger)?;
    let requested = periods.iter().cloned().collect::<BTreeSet<_>>();
    let mut buckets = periods
        .iter()
        .cloned()
        .map(|period| (period, Vec::new()))
        .collect::<BTreeMap<_, Vec<SourcedRangeRow>>>();
    let mut out_of_grid = Vec::new();
    for row in source_rows {
        match provider_period(&row.provider_row) {
            Some(period)
                if requested.contains(&period) && FORMAL_PERIODS.contains(&period.as_str()) =>
            {
                buckets
                    .get_mut(&period)
                    .expect("initialized period bucket")
                    .push(row);
            }
            _ => out_of_grid.push(row),
        }
    }
    let (out_of_grid_path, out_of_grid_sha256) =
        write_out_of_grid_evidence(root, range_pair, range_ledger, &out_of_grid)?;

    let mut results = Vec::with_capacity(periods.len());
    for period in periods {
        let pair = FetchPair {
            endpoint: range_pair.endpoint.clone(),
            stock_code: range_pair.stock_code.clone(),
            requested_period: period.clone(),
        };
        let rows = buckets.get(period).expect("initialized period bucket");
        let pages = write_period_partition_pages(
            root,
            &pair,
            &fields,
            rows,
            page_size,
            range_pair,
            range_ledger,
            &range_ledger_sha256,
        )?;
        let mut ledger = complete_ledger(&pair, page_size, pages);
        ledger.acquisition_mode = Some("range_partition".to_string());
        ledger.source_range_ledger_path = Some(range_pair.ledger_relative_path());
        ledger.source_range_ledger_sha256 = Some(range_ledger_sha256.clone());
        ledger.updated_at_utc = range_ledger.updated_at_utc.clone();
        if rows.is_empty() && range_ledger.raw_row_count > 0 {
            ledger.status = "PERIOD_NOT_RETURNED".to_string();
            ledger.evidence_status = "INDETERMINATE_PERIOD_NOT_RETURNED".to_string();
            ledger.absence_interpretation = Some(
                "period_not_returned_by_range_response_not_evidence_of_no_holding_or_exit"
                    .to_string(),
            );
        }
        write_ledger(root, &pair, &ledger)?;
        results.push(manifest_result(&pair, &ledger));
    }
    Ok((
        results,
        out_of_grid_path,
        out_of_grid_sha256,
        out_of_grid.len(),
    ))
}

fn failed_range_period_results(
    root: &Path,
    range_pair: &RangePair,
    range_ledger: &RangeFetchLedger,
    periods: &[String],
    page_size: usize,
    message: &str,
) -> Vec<ManifestResult> {
    let error = anyhow!(message.to_string());
    let range_sha256 = sha256_file(&range_pair.ledger_path(root)).ok();
    periods
        .iter()
        .map(|period| {
            let pair = FetchPair {
                endpoint: range_pair.endpoint.clone(),
                stock_code: range_pair.stock_code.clone(),
                requested_period: period.clone(),
            };
            let mut ledger = failed_ledger(&pair, page_size, Vec::new(), &error);
            ledger.acquisition_mode = Some("range_partition".to_string());
            ledger.source_range_ledger_path = Some(range_pair.ledger_relative_path());
            ledger.source_range_ledger_sha256 = range_sha256.clone();
            ledger.updated_at_utc = range_ledger.updated_at_utc.clone();
            let _ = write_ledger(root, &pair, &ledger);
            manifest_result(&pair, &ledger)
        })
        .collect()
}

async fn fetch_range_pair(
    root: &Path,
    pair: RangePair,
    periods: &[String],
    args: &Args,
    policy: &RequestPolicy,
    token: &str,
) -> RangeRunResult {
    let ledger = fetch_range_acquisition(root, &pair, args, policy, token).await;
    let mut acquisition = RangeAcquisitionResult {
        endpoint: pair.endpoint.clone(),
        stock_code: pair.stock_code.clone(),
        requested_start_date: RANGE_START_DATE.to_string(),
        requested_end_date: RANGE_END_DATE.to_string(),
        range_ledger_path: pair.ledger_relative_path(),
        status: ledger.status.clone(),
        pagination_complete: ledger.pagination_complete,
        page_count: ledger.page_count,
        raw_row_count: ledger.raw_row_count,
        provider_returned_periods: ledger.provider_returned_periods.clone(),
        response_hashes: ledger
            .pages
            .iter()
            .map(|page| page.response_sha256.clone())
            .collect(),
        out_of_grid_path: None,
        out_of_grid_sha256: None,
        out_of_grid_row_count: 0,
    };
    let period_results = if ledger.pagination_complete
        && matches!(
            ledger.status.as_str(),
            "COMPLETE" | "EMPTY_PROVIDER_RESPONSE"
        ) {
        match partition_range_ledger(root, &pair, &ledger, periods, args.page_size) {
            Ok((results, path, sha256, row_count)) => {
                acquisition.out_of_grid_path = Some(path);
                acquisition.out_of_grid_sha256 = Some(sha256);
                acquisition.out_of_grid_row_count = row_count;
                results
            }
            Err(error) => {
                acquisition.status = "PARTITION_FAILED".to_string();
                failed_range_period_results(
                    root,
                    &pair,
                    &ledger,
                    periods,
                    args.page_size,
                    &format!("range partition failed: {error:#}"),
                )
            }
        }
    } else {
        failed_range_period_results(
            root,
            &pair,
            &ledger,
            periods,
            args.page_size,
            "range acquisition failed or remained partial",
        )
    };
    RangeRunResult {
        acquisition,
        period_results,
    }
}

fn list_hash(items: &[String]) -> String {
    sha256_bytes(items.join("\n").as_bytes())
}

#[tokio::main]
async fn main() -> Result<()> {
    let args = Args::parse();
    validate_args(&args)?;
    let (stocks, periods, period_pairs) = collect_pairs(&args)?;
    let token = token_from_environment_or_stdin(args.token_stdin)?;
    fs::create_dir_all(&args.out_dir)?;
    let client = Client::builder()
        .user_agent("f10-holdings-atlas-institution-fetcher/0.1")
        .build()
        .context("build HTTP client")?;
    let policy = RequestPolicy {
        client,
        rate_gate: Arc::new(Mutex::new(fund_holdings_common::RateGate::new(
            fund_holdings_common::RateMode::ScheduledSlotStart,
            Duration::from_secs_f64(args.min_request_interval_seconds),
        ))),
        min_interval: Duration::from_secs_f64(args.min_request_interval_seconds),
        retries: args.request_retries,
        retry_backoff: args.retry_backoff_seconds,
        timeout: Duration::from_secs(args.request_timeout_seconds),
        api_url: args.api_url.clone(),
    };
    let root = Arc::new(args.out_dir.clone());
    let (mut results, mut range_acquisitions, network_pair_count) = match args.mode {
        FetchMode::Period => {
            let count = period_pairs.len();
            let results = stream::iter(period_pairs)
                .map(|pair| {
                    let root = Arc::clone(&root);
                    let args = args.clone();
                    let policy = policy.clone();
                    let token = token.clone();
                    async move { fetch_pair(root.as_ref(), pair, &args, &policy, &token).await }
                })
                .buffer_unordered(args.concurrency)
                .collect::<Vec<_>>()
                .await;
            (results, Vec::new(), count)
        }
        FetchMode::Range => {
            let range_pairs = collect_range_pairs(&stocks);
            let count = range_pairs.len();
            let runs = stream::iter(range_pairs)
                .map(|pair| {
                    let root = Arc::clone(&root);
                    let periods = periods.clone();
                    let args = args.clone();
                    let policy = policy.clone();
                    let token = token.clone();
                    async move {
                        fetch_range_pair(root.as_ref(), pair, &periods, &args, &policy, &token)
                            .await
                    }
                })
                .buffer_unordered(args.concurrency)
                .collect::<Vec<_>>()
                .await;
            let acquisitions = runs
                .iter()
                .map(|run| run.acquisition.clone())
                .collect::<Vec<_>>();
            let results = runs
                .into_iter()
                .flat_map(|run| run.period_results)
                .collect::<Vec<_>>();
            (results, acquisitions, count)
        }
    };
    results.sort_by(|left, right| {
        (&left.endpoint, &left.stock_code, &left.requested_period).cmp(&(
            &right.endpoint,
            &right.stock_code,
            &right.requested_period,
        ))
    });
    range_acquisitions.sort_by(|left, right| {
        (&left.endpoint, &left.stock_code).cmp(&(&right.endpoint, &right.stock_code))
    });
    let failed = results
        .iter()
        .filter(|result| result.status == "FAILED")
        .count();
    let empty = results
        .iter()
        .filter(|result| {
            matches!(
                result.status.as_str(),
                "EMPTY_PROVIDER_RESPONSE" | "PERIOD_NOT_RETURNED"
            )
        })
        .count();
    let status = if failed > 0 {
        "FAILED"
    } else if empty > 0 {
        "INDETERMINATE_EMPTY_PROVIDER_RESPONSES"
    } else {
        "PASSED"
    };
    let manifest = json!({
        "schema_version": "1.0.0",
        "kind": "institution_holder_tushare_fetch_manifest",
        "status": status,
        "input": {
            "stock_codes": stocks,
            "stock_codes_sha256": list_hash(&stocks),
            "periods": periods,
            "periods_sha256": list_hash(&periods),
        },
        "request_contract": {
            "mode": args.mode.as_str(),
            "endpoints": ENDPOINTS,
            "range_start_date": (args.mode == FetchMode::Range).then_some(RANGE_START_DATE),
            "range_end_date": (args.mode == FetchMode::Range).then_some(RANGE_END_DATE),
            "page_size": args.page_size,
            "max_pages": args.max_pages,
            "concurrency": args.concurrency,
            "min_request_interval_seconds": args.min_request_interval_seconds,
            "request_timeout_seconds": args.request_timeout_seconds,
            "request_retries": args.request_retries,
            "retry_backoff_seconds": args.retry_backoff_seconds,
            "api_url": args.api_url,
        },
        "summary": {
            "requested_pair_count": results.len(),
            "network_pair_count": network_pair_count,
            "first_page_request_count_before_resume": network_pair_count,
            "failed_pair_count": failed,
            "indeterminate_empty_or_unreturned_pair_count": empty,
        },
        "range_acquisitions": range_acquisitions,
        "results": results,
    });
    let manifest_path = root.join("institution_holder_fetch_manifest.json");
    write_json_atomic(&manifest_path, &manifest)?;
    println!("manifest={}", manifest_path.display());
    if failed > 0 {
        bail!(
            "{failed} institution-holder endpoint pairs failed; inspect the ledger before retrying"
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_only_formal_periods() {
        assert_eq!(normalize_period("2022Q4").unwrap(), "20221231");
        assert_eq!(normalize_period("2026-03-31").unwrap(), "20260331");
        assert!(normalize_period("20260630").is_err());
    }

    #[test]
    fn provider_metadata_preserves_returned_period_and_version_fields() {
        let response = json!({
            "code": 0,
            "data": {
                "fields": ["ts_code", "ann_date", "end_date", "holder_name", "ann_version"],
                "items": [["600000.SH", "20230428", "20230331", "holder", "2"]]
            }
        });
        let metadata = page_metadata(&response, 100).unwrap();
        assert_eq!(
            sha256_json(&response),
            "1b5865d30ee93eeeee119fa4fb789c81bc14e6aec3d2270fc0dd80a269d345c3"
        );
        assert_eq!(metadata.row_count, 1);
        assert!(metadata.terminal);
        assert_eq!(metadata.provider_returned_periods, vec!["20230331"]);
        assert_eq!(metadata.provider_announcement_dates, vec!["20230428"]);
        assert_eq!(
            metadata.provider_announcement_version_fields,
            vec!["ann_version"]
        );
    }

    #[test]
    fn explicit_stock_list_is_sorted_deduplicated_and_header_aware() {
        let path = env::temp_dir().join(format!(
            "institution_fetcher_stock_list_{}_{}.csv",
            std::process::id(),
            Utc::now().timestamp_nanos_opt().unwrap_or_default()
        ));
        fs::write(&path, "ts_code\n600000.SH\n000001.SZ\n600000.SH\n").unwrap();
        let values = read_explicit_list(&path, "stock")
            .unwrap()
            .into_iter()
            .map(|value| normalize_stock_code(&value))
            .collect::<Result<BTreeSet<_>>>()
            .unwrap()
            .into_iter()
            .collect::<Vec<_>>();
        fs::remove_file(&path).unwrap();
        assert_eq!(values, vec!["000001.SZ", "600000.SH"]);
    }

    #[test]
    fn redacts_a_token_before_raw_response_persistence() {
        let mut value = json!({"token": "secret", "data": {"message": "secret seen"}});
        redact_token(&mut value, "secret");
        assert_eq!(value["token"], "[REDACTED]");
        assert_eq!(value["data"]["message"], "[REDACTED] seen");
        assert!(!value.to_string().contains("secret"));
    }

    #[test]
    fn range_is_the_cli_default_and_period_mode_is_explicit() {
        let default = Args::try_parse_from([
            "institution_fetcher",
            "--stock-list",
            "stocks.csv",
            "--period-list",
            "periods.csv",
        ])
        .unwrap();
        assert_eq!(default.mode, FetchMode::Range);

        let recovery = Args::try_parse_from([
            "institution_fetcher",
            "--mode",
            "period",
            "--stock-list",
            "stocks.csv",
            "--period-list",
            "periods.csv",
        ])
        .unwrap();
        assert_eq!(recovery.mode, FetchMode::Period);
    }

    #[test]
    fn failed_range_preserves_a_failed_ledger_for_every_requested_period() {
        let root = env::temp_dir().join(format!(
            "institution_fetcher_failed_range_fixture_{}_{}",
            std::process::id(),
            Utc::now().timestamp_nanos_opt().unwrap_or_default()
        ));
        let pair = RangePair {
            endpoint: "top10_floatholders".to_string(),
            stock_code: "600000.SH".to_string(),
        };
        let range_error = anyhow!("fixture range failure");
        let range_ledger = failed_range_ledger(&pair, 100, Vec::new(), &range_error);
        write_range_ledger(&root, &pair, &range_ledger).unwrap();
        let periods = vec!["20230331".to_string(), "20230630".to_string()];

        let results = failed_range_period_results(
            &root,
            &pair,
            &range_ledger,
            &periods,
            100,
            "fixture partition unavailable",
        );

        assert_eq!(results.len(), periods.len());
        assert!(results.iter().all(|result| {
            result.status == "FAILED" && !result.pagination_complete && result.raw_row_count == 0
        }));
        for period in periods {
            let ledger_path = root
                .join("ledger")
                .join("top10_floatholders")
                .join(period)
                .join("600000_SH.json");
            let ledger: Value = serde_json::from_slice(&fs::read(ledger_path).unwrap()).unwrap();
            assert_eq!(ledger["status"], "FAILED");
            assert_eq!(ledger["acquisition_mode"], "range_partition");
            assert_eq!(ledger["pagination_complete"], false);
        }
        fs::remove_dir_all(root).unwrap();
    }

    #[tokio::test]
    async fn fetch_pair_uses_a_fixture_response_and_resumes_from_verified_raw_pages() {
        use std::io::{Read, Write};
        use std::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let body = json!({
            "code": 0,
            "data": {
                "fields": ["ts_code", "ann_date", "end_date", "holder_name", "hold_amount", "hold_ratio", "hold_float_ratio", "hold_change", "holder_type"],
                "items": [["600000.SH", "20230428", "20230331", "Fixture holder", 1000, 1.0, 1.1, 0, "C"]]
            }
        })
        .to_string();
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut request = [0_u8; 4096];
            let _ = stream.read(&mut request).unwrap();
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            stream.write_all(response.as_bytes()).unwrap();
        });
        let root = env::temp_dir().join(format!(
            "institution_fetcher_fixture_{}_{}",
            std::process::id(),
            Utc::now().timestamp_nanos_opt().unwrap_or_default()
        ));
        let args = Args {
            mode: FetchMode::Period,
            stock_list: PathBuf::new(),
            period_list: PathBuf::new(),
            out_dir: root.clone(),
            api_url: format!("http://{address}"),
            page_size: 100,
            max_pages: 2,
            concurrency: 1,
            min_request_interval_seconds: 0.0,
            request_timeout_seconds: 5,
            request_retries: 1,
            retry_backoff_seconds: 0.0,
            token_stdin: false,
        };
        let policy = RequestPolicy {
            client: Client::builder().build().unwrap(),
            rate_gate: Arc::new(Mutex::new(fund_holdings_common::RateGate::new(
                fund_holdings_common::RateMode::ScheduledSlotStart,
                Duration::ZERO,
            ))),
            min_interval: Duration::ZERO,
            retries: 1,
            retry_backoff: 0.0,
            timeout: Duration::from_secs(5),
            api_url: args.api_url.clone(),
        };
        let pair = FetchPair {
            endpoint: "top10_holders".to_string(),
            stock_code: "600000.SH".to_string(),
            requested_period: "20230331".to_string(),
        };
        let first = fetch_pair(&root, pair.clone(), &args, &policy, "fixture-token").await;
        server.join().unwrap();
        assert_eq!(first.status, "COMPLETE");
        assert!(first.pagination_complete);
        let raw_page = pair.page_path(&root, 0);
        assert!(
            !fs::read_to_string(&raw_page)
                .unwrap()
                .contains("fixture-token")
        );

        let resumed = fetch_pair(&root, pair, &args, &policy, "fixture-token").await;
        assert_eq!(resumed.status, "COMPLETE");
        assert_eq!(resumed.response_hashes, first.response_hashes);
        fs::remove_dir_all(root).unwrap();
    }

    #[tokio::test]
    async fn range_fetch_uses_one_request_then_partitions_all_formal_ledgers() {
        use std::io::{Read, Write};
        use std::net::TcpListener;
        use std::sync::mpsc;

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let body = json!({
            "code": 0,
            "data": {
                "fields": ["ts_code", "ann_date", "end_date", "holder_name", "hold_amount", "hold_ratio", "hold_float_ratio", "hold_change", "holder_type", "ann_version"],
                "items": [
                    ["600000.SH", "20230428", "20230331", "Formal holder", 1000, 1.0, 1.1, 0, "C", "2"],
                    ["600000.SH", "20230429", "20230401", "Out of grid holder", 900, 0.9, 1.0, 0, "C", "1"]
                ]
            }
        })
        .to_string();
        let (request_sender, request_receiver) = mpsc::channel();
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut request = [0_u8; 16384];
            let count = stream.read(&mut request).unwrap();
            request_sender
                .send(String::from_utf8_lossy(&request[..count]).to_string())
                .unwrap();
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            stream.write_all(response.as_bytes()).unwrap();
        });
        let root = env::temp_dir().join(format!(
            "institution_fetcher_range_fixture_{}_{}",
            std::process::id(),
            Utc::now().timestamp_nanos_opt().unwrap_or_default()
        ));
        let args = Args {
            mode: FetchMode::Range,
            stock_list: PathBuf::new(),
            period_list: PathBuf::new(),
            out_dir: root.clone(),
            api_url: format!("http://{address}"),
            page_size: 100,
            max_pages: 2,
            concurrency: 1,
            min_request_interval_seconds: 0.0,
            request_timeout_seconds: 5,
            request_retries: 1,
            retry_backoff_seconds: 0.0,
            token_stdin: false,
        };
        let policy = RequestPolicy {
            client: Client::builder().build().unwrap(),
            rate_gate: Arc::new(Mutex::new(fund_holdings_common::RateGate::new(
                fund_holdings_common::RateMode::ScheduledSlotStart,
                Duration::ZERO,
            ))),
            min_interval: Duration::ZERO,
            retries: 1,
            retry_backoff: 0.0,
            timeout: Duration::from_secs(5),
            api_url: args.api_url.clone(),
        };
        let pair = RangePair {
            endpoint: "top10_holders".to_string(),
            stock_code: "600000.SH".to_string(),
        };
        let periods = FORMAL_PERIODS
            .iter()
            .map(|period| (*period).to_string())
            .collect::<Vec<_>>();

        let first = fetch_range_pair(
            &root,
            pair.clone(),
            &periods,
            &args,
            &policy,
            "fixture-token",
        )
        .await;
        server.join().unwrap();
        let request_text = request_receiver.recv().unwrap();
        let request_body = request_text.split("\r\n\r\n").nth(1).unwrap();
        let request_json: Value = serde_json::from_str(request_body).unwrap();
        assert_eq!(request_json["params"]["start_date"], RANGE_START_DATE);
        assert_eq!(request_json["params"]["end_date"], RANGE_END_DATE);
        assert!(request_json["params"].get("period").is_none());
        assert_eq!(first.acquisition.status, "COMPLETE");
        assert_eq!(first.acquisition.out_of_grid_row_count, 1);
        assert_eq!(first.period_results.len(), FORMAL_PERIODS.len());
        assert_eq!(
            first
                .period_results
                .iter()
                .filter(|result| result.status == "COMPLETE")
                .count(),
            1
        );
        assert_eq!(
            first
                .period_results
                .iter()
                .filter(|result| result.status == "PERIOD_NOT_RETURNED")
                .count(),
            FORMAL_PERIODS.len() - 1
        );
        let formal_ledger: Value = serde_json::from_slice(
            &fs::read(
                root.join("ledger")
                    .join("top10_holders")
                    .join("20230331")
                    .join("600000_SH.json"),
            )
            .unwrap(),
        )
        .unwrap();
        assert_eq!(formal_ledger["acquisition_mode"], "range_partition");
        assert_eq!(formal_ledger["status"], "COMPLETE");
        let out_of_grid: Value =
            serde_json::from_slice(&fs::read(pair.out_of_grid_path(&root)).unwrap()).unwrap();
        assert_eq!(out_of_grid["row_count"], 1);
        assert_eq!(
            out_of_grid["rows"][0]["provider_row"]["end_date"],
            "20230401"
        );
        assert!(
            !fs::read_to_string(pair.page_path(&root, 0))
                .unwrap()
                .contains("fixture-token")
        );

        let resumed =
            fetch_range_pair(&root, pair, &periods, &args, &policy, "fixture-token").await;
        assert_eq!(
            resumed.acquisition.response_hashes,
            first.acquisition.response_hashes
        );
        assert_eq!(
            resumed
                .period_results
                .iter()
                .map(|result| (
                    &result.requested_period,
                    &result.status,
                    &result.response_hashes
                ))
                .collect::<Vec<_>>(),
            first
                .period_results
                .iter()
                .map(|result| (
                    &result.requested_period,
                    &result.status,
                    &result.response_hashes
                ))
                .collect::<Vec<_>>()
        );
        fs::remove_dir_all(root).unwrap();
    }
}
