use std::collections::{BTreeSet, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::{Context, Result, anyhow, bail};
use chrono::Local;
use clap::Parser;
use futures::stream::{self, StreamExt};
use rand::Rng;
use reqwest::header::{ACCEPT, HeaderMap, HeaderValue, REFERER, USER_AGENT};
use serde::Serialize;
use serde_json::{Map, Value, json};
use tokio::sync::Mutex;

const DATACENTER_URL: &str = "https://datacenter-web.eastmoney.com/api/data/v1/get";
const DETAIL_URL: &str = "https://data.eastmoney.com/dataapi/zlsj/detail";
const UA: &str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36";

const DETAIL_BASE_FIELDS: &[&str] = &[
    "query_stock_code",
    "query_report_date",
    "source",
    "SECUCODE",
    "SECURITY_CODE",
    "SECURITY_NAME_ABBR",
    "REPORT_DATE",
    "FUND_DERIVECODE",
    "HOLDER_CODE",
    "HOLDER_NAME",
    "PARENT_ORG_NAME",
    "ORG_TYPE_CODE",
    "ORG_TYPE",
    "TOTAL_SHARES",
    "HOLD_VALUE",
    "HOLD_MARKET_CAP",
    "TOTALSHARES_RATIO",
    "FREE_SHARES_RATIO",
    "NETVALUE_RATIO",
    "NETASSET_RATIO",
    "ORG_NAME_ABBR",
];

const SUMMARY_BASE_FIELDS: &[&str] = &[
    "query_stock_code",
    "query_report_date",
    "source",
    "SECUCODE",
    "SECURITY_CODE",
    "SECURITY_NAME_ABBR",
    "REPORT_DATE",
    "ORG_TYPE",
    "ORG_TYPE_NAME",
    "TYPE_NUM",
    "HOULD_NUM",
    "TOTAL_SHARES",
    "HOLD_VALUE",
    "FREE_MARKET_CAP",
    "FREE_SHARES",
    "TOTALSHARES_RATIO",
    "FREESHARES_RATIO",
    "HOLDCHA",
    "HOLDCHA_NUM",
    "HOLDCHA_RATIO",
    "HOLDCHA_VALUE",
    "QCHANGE_RATE",
];

#[derive(Parser, Debug, Clone)]
#[command(
    name = "f10_fetcher",
    about = "Fast Rust Eastmoney F10 fund holdings fetcher."
)]
struct Args {
    #[arg(long = "stock-code")]
    stock_code: Vec<String>,
    #[arg(long = "report-date")]
    report_date: Vec<String>,
    #[arg(long = "pair")]
    pair: Vec<String>,
    #[arg(long = "pair-file")]
    pair_file: Option<PathBuf>,
    #[arg(long = "out-dir", default_value = "report_data")]
    out_dir: PathBuf,
    #[arg(long = "page-size", default_value_t = 200)]
    page_size: usize,
    #[arg(long = "sleep-seconds", default_value_t = 0.0)]
    sleep_seconds: f64,
    #[arg(long = "max-detail-pages", default_value_t = 0)]
    max_detail_pages: usize,
    #[arg(long = "request-timeout", default_value_t = 30)]
    request_timeout: u64,
    #[arg(long = "request-retries", default_value_t = 3)]
    request_retries: usize,
    #[arg(long = "request-backoff-base", default_value_t = 0.8)]
    request_backoff_base: f64,
    #[arg(long = "request-jitter-seconds", default_value_t = 0.2)]
    request_jitter_seconds: f64,
    #[arg(long = "min-request-interval", default_value_t = 0.0)]
    min_request_interval: f64,
    #[arg(long = "detail-page-parallelism", default_value_t = 1)]
    detail_page_parallelism: usize,
    #[arg(long = "parallelism", default_value_t = 4)]
    parallelism: usize,
    #[arg(long = "summary-only", default_value_t = false)]
    summary_only: bool,
    #[arg(long = "allow-summary-only-on-detail-error", default_value_t = false)]
    allow_summary_only_on_detail_error: bool,
    #[arg(long = "no-combined", default_value_t = false)]
    no_combined: bool,
}

#[derive(Clone, Debug, Eq, PartialEq, Hash)]
struct StockCode {
    plain: String,
    exchange: String,
}

impl StockCode {
    fn secucode(&self) -> String {
        format!("{}.{}", self.plain, self.exchange)
    }

    fn filename_token(&self) -> String {
        format!("{}_{}", self.plain, self.exchange)
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Hash)]
struct Pair {
    stock: StockCode,
    report_date: String,
}

#[derive(Debug, Serialize)]
struct PairResult {
    stock_code: String,
    report_date: String,
    fund_detail_rows: usize,
    org_summary_rows: usize,
    summary_fund_holder_count: i64,
    detail_fetch_status: String,
    detail_fetch_error: String,
    detail_is_partial: bool,
    detail_pages_fetched: usize,
    detail_total_pages: usize,
    detail_max_pages: usize,
    detail_page_size: usize,
    detail_start_page: usize,
    detail_path: String,
    summary_path: String,
}

#[derive(Clone)]
struct RequestPolicy {
    client: reqwest::Client,
    rate_gate: Arc<Mutex<fund_holdings_common::RateGate>>,
    min_interval: Duration,
    retries: usize,
    backoff_base: f64,
    jitter: f64,
    timeout: Duration,
}

fn normalize_stock_code(value: &str) -> Result<StockCode> {
    let code = fund_holdings_common::normalize_stock_code(value)?;
    Ok(StockCode {
        plain: code.plain,
        exchange: code.exchange,
    })
}

fn normalize_report_date(value: &str) -> Result<String> {
    fund_holdings_common::normalize_report_date(value)
}

fn parse_pair_text(value: &str) -> Result<Pair> {
    let (stock, report_date) = value
        .split_once(':')
        .or_else(|| value.split_once(','))
        .ok_or_else(|| anyhow!("pair must be stock:date or stock,date: {value}"))?;
    Ok(Pair {
        stock: normalize_stock_code(stock)?,
        report_date: normalize_report_date(report_date)?,
    })
}

fn collect_pairs(args: &Args) -> Result<Vec<Pair>> {
    let mut raw_pairs: Vec<(String, String)> = Vec::new();
    for item in &args.pair {
        let pair = parse_pair_text(item)?;
        raw_pairs.push((pair.stock.secucode(), pair.report_date));
    }
    if let Some(path) = &args.pair_file {
        let mut rdr = csv::ReaderBuilder::new()
            .flexible(true)
            .from_path(path)
            .with_context(|| format!("read pair file {}", path.display()))?;
        let headers = rdr.headers()?.clone();
        let stock_idx = headers
            .iter()
            .position(|h| matches!(h, "stock_code" | "stock" | "holding_code"))
            .ok_or_else(|| anyhow!("pair file missing stock_code column"))?;
        let date_idx = headers
            .iter()
            .position(|h| matches!(h, "report_date" | "report_period_end" | "period_end_date"))
            .ok_or_else(|| anyhow!("pair file missing report_date column"))?;
        for result in rdr.records() {
            let rec = result?;
            raw_pairs.push((
                rec.get(stock_idx).unwrap_or("").to_string(),
                rec.get(date_idx).unwrap_or("").to_string(),
            ));
        }
    }
    if !args.stock_code.is_empty() && !args.report_date.is_empty() {
        for stock in &args.stock_code {
            for report_date in &args.report_date {
                raw_pairs.push((stock.clone(), report_date.clone()));
            }
        }
    }
    if raw_pairs.is_empty() {
        bail!("provide --pair, --pair-file, or both --stock-code and --report-date");
    }

    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for (stock, report_date) in raw_pairs {
        let pair = Pair {
            stock: normalize_stock_code(&stock)?,
            report_date: normalize_report_date(&report_date)?,
        };
        let key = (pair.stock.secucode(), pair.report_date.clone());
        if seen.insert(key) {
            out.push(pair);
        }
    }
    Ok(out)
}

fn headers(referer: &str) -> Result<HeaderMap> {
    let mut headers = HeaderMap::new();
    headers.insert(USER_AGENT, HeaderValue::from_static(UA));
    headers.insert(
        ACCEPT,
        HeaderValue::from_static("application/json,text/plain,*/*"),
    );
    headers.insert(REFERER, HeaderValue::from_str(referer)?);
    Ok(headers)
}

impl RequestPolicy {
    async fn wait_turn(&self) {
        if self.min_interval.is_zero() {
            return;
        }
        let delay = { self.rate_gate.lock().await.take_delay(Instant::now()) };
        if !delay.is_zero() {
            tokio::time::sleep(delay).await;
        }
    }

    async fn request_json(
        &self,
        url: &str,
        params: &[(String, String)],
        referer: &str,
    ) -> Result<Value> {
        let mut last_error: Option<anyhow::Error> = None;
        for attempt in 1..=self.retries.max(1) {
            self.wait_turn().await;
            let result = self
                .client
                .get(url)
                .headers(headers(referer)?)
                .query(params)
                .timeout(self.timeout)
                .send()
                .await
                .and_then(|resp| resp.error_for_status());
            match result {
                Ok(resp) => match resp.text().await {
                    Ok(text) => match serde_json::from_str::<Value>(&text) {
                        Ok(value) => return Ok(value),
                        Err(err) => last_error = Some(err.into()),
                    },
                    Err(err) => last_error = Some(err.into()),
                },
                Err(err) => last_error = Some(err.into()),
            }
            if attempt < self.retries {
                let jitter = if self.jitter > 0.0 {
                    rand::rng().random_range(0.0..self.jitter)
                } else {
                    0.0
                };
                tokio::time::sleep(Duration::from_secs_f64(
                    self.backoff_base * attempt as f64 + jitter,
                ))
                .await;
            }
        }
        Err(last_error.unwrap_or_else(|| anyhow!("request failed: {url}")))
    }
}

fn value_to_string(value: &Value) -> String {
    match value {
        Value::Null => String::new(),
        Value::Bool(v) => v.to_string(),
        Value::Number(v) => v.to_string(),
        Value::String(v) => v.clone(),
        _ => serde_json::to_string(value).unwrap_or_default(),
    }
}

fn object_get_string(row: &Map<String, Value>, key: &str) -> String {
    row.get(key).map(value_to_string).unwrap_or_default()
}

fn object_set_string(row: &mut Map<String, Value>, key: &str, value: impl Into<String>) {
    row.insert(key.to_string(), Value::String(value.into()));
}

fn append_metadata(
    mut row: Map<String, Value>,
    stock: &StockCode,
    report_date: &str,
    source: &str,
) -> Map<String, Value> {
    object_set_string(&mut row, "query_stock_code", stock.secucode());
    object_set_string(&mut row, "query_report_date", report_date);
    object_set_string(&mut row, "source", source);
    row
}

fn normalize_fund_detail(
    row: Map<String, Value>,
    stock: &StockCode,
    report_date: &str,
) -> Map<String, Value> {
    let mut out = append_metadata(row, stock, report_date, "eastmoney_zlsj_detail");
    let mut holder_code = object_get_string(&out, "HOLDER_CODE").trim().to_string();
    if holder_code.chars().all(|c| c.is_ascii_digit())
        && holder_code.len() < 6
        && !holder_code.is_empty()
    {
        holder_code = format!("{:0>6}", holder_code);
    }
    if !holder_code.is_empty() && !holder_code.contains('.') {
        object_set_string(&mut out, "FUND_DERIVECODE", format!("{holder_code}.OF"));
    } else if !holder_code.is_empty() {
        object_set_string(&mut out, "FUND_DERIVECODE", holder_code);
    } else if !out.contains_key("FUND_DERIVECODE") {
        object_set_string(&mut out, "FUND_DERIVECODE", "");
    }
    if object_get_string(&out, "HOLD_VALUE").is_empty() {
        let value = object_get_string(&out, "HOLD_MARKET_CAP");
        object_set_string(&mut out, "HOLD_VALUE", value);
    }
    if object_get_string(&out, "NETVALUE_RATIO").is_empty() {
        let value = object_get_string(&out, "NETASSET_RATIO");
        object_set_string(&mut out, "NETVALUE_RATIO", value);
    }
    out
}

fn json_array_objects(value: &Value) -> Vec<Map<String, Value>> {
    value
        .as_array()
        .map(|items| {
            items
                .iter()
                .filter_map(|item| item.as_object().cloned())
                .collect::<Vec<_>>()
        })
        .unwrap_or_default()
}

async fn fetch_org_summary(
    policy: &RequestPolicy,
    stock: &StockCode,
    report_date: &str,
) -> Result<Vec<Map<String, Value>>> {
    let filter = format!(
        "(SECURITY_CODE=\"{}\")(REPORT_DATE='{}')",
        stock.plain, report_date
    );
    let params = vec![
        ("reportName".to_string(), "RPT_MAIN_ORGHOLD".to_string()),
        ("columns".to_string(), "ALL".to_string()),
        ("quoteColumns".to_string(), "".to_string()),
        ("filter".to_string(), filter),
        ("pageNumber".to_string(), "1".to_string()),
        ("pageSize".to_string(), "100".to_string()),
        ("sortTypes".to_string(), "".to_string()),
        ("sortColumns".to_string(), "".to_string()),
        ("source".to_string(), "WEB".to_string()),
        ("client".to_string(), "WEB".to_string()),
    ];
    let referer = format!(
        "https://data.eastmoney.com/zlsj/detail/{}-1-{}.html",
        report_date, stock.plain
    );
    let payload = policy
        .request_json(DATACENTER_URL, &params, &referer)
        .await?;
    let rows = payload
        .get("result")
        .and_then(|v| v.get("data"))
        .map(json_array_objects)
        .unwrap_or_default()
        .into_iter()
        .map(|row| append_metadata(row, stock, report_date, "eastmoney_datacenter_org_summary"))
        .collect();
    Ok(rows)
}

async fn fetch_detail_page(
    policy: &RequestPolicy,
    stock: &StockCode,
    report_date: &str,
    page_num: usize,
    page_size: usize,
) -> Result<(usize, Vec<Map<String, Value>>, usize, bool)> {
    let params = vec![
        ("SHType".to_string(), "1".to_string()),
        ("SHCode".to_string(), "".to_string()),
        ("SCode".to_string(), stock.plain.clone()),
        ("ReportDate".to_string(), report_date.to_string()),
        ("sortField".to_string(), "TOTAL_SHARES".to_string()),
        ("sortDirec".to_string(), "1".to_string()),
        ("pageNum".to_string(), page_num.to_string()),
        ("pageSize".to_string(), page_size.to_string()),
    ];
    let referer = format!(
        "https://data.eastmoney.com/zlsj/detail/{}-1-{}.html",
        report_date, stock.plain
    );
    let payload = policy.request_json(DETAIL_URL, &params, &referer).await?;
    if payload.is_array() {
        return Ok((page_num, json_array_objects(&payload), 0, true));
    }
    if payload.get("success").and_then(Value::as_bool) == Some(false) {
        bail!(
            "eastmoney detail request failed for {} {}: {}",
            stock.secucode(),
            report_date,
            payload
        );
    }
    let rows = payload
        .get("data")
        .map(json_array_objects)
        .unwrap_or_default();
    let pages = payload.get("pages").and_then(Value::as_u64).unwrap_or(0) as usize;
    Ok((page_num, rows, pages, false))
}

fn normalize_detail_page(
    page_num: usize,
    page_rows: Vec<Map<String, Value>>,
    stock: &StockCode,
    report_date: &str,
    page_size: usize,
) -> Vec<Map<String, Value>> {
    page_rows
        .into_iter()
        .map(|row| {
            let mut item = normalize_fund_detail(row, stock, report_date);
            object_set_string(&mut item, "query_detail_page_num", page_num.to_string());
            object_set_string(&mut item, "query_detail_page_size", page_size.to_string());
            item
        })
        .collect()
}

async fn fetch_fund_detail(
    policy: &RequestPolicy,
    stock: &StockCode,
    report_date: &str,
    args: &Args,
) -> Result<(Vec<Map<String, Value>>, Value)> {
    let start_page = 1usize;
    let (first_page, first_rows, first_total_pages, first_is_list) =
        fetch_detail_page(policy, stock, report_date, start_page, args.page_size).await?;
    let first_len = first_rows.len();
    let mut rows =
        normalize_detail_page(first_page, first_rows, stock, report_date, args.page_size);
    let mut total_pages = first_total_pages;
    let mut pages_fetched = 1usize;
    let mut detail_is_partial = false;

    if first_len == 0
        || (total_pages > 0 && first_page >= total_pages)
        || first_len < args.page_size
    {
        // complete on first page
    } else if !first_is_list && total_pages > 0 && args.detail_page_parallelism > 1 {
        let mut last_page = total_pages;
        if args.max_detail_pages > 0 {
            last_page = total_pages.min(start_page + args.max_detail_pages - 1);
            detail_is_partial = last_page < total_pages;
        }
        let pages: Vec<usize> = ((start_page + 1)..=last_page).collect();
        let fetched = stream::iter(pages)
            .map(|page| {
                let policy = policy.clone();
                let stock = stock.clone();
                let report_date = report_date.to_string();
                async move {
                    fetch_detail_page(&policy, &stock, &report_date, page, args.page_size).await
                }
            })
            .buffer_unordered(args.detail_page_parallelism.max(1))
            .collect::<Vec<_>>()
            .await;
        let mut pages_rows = Vec::new();
        for result in fetched {
            let (page, page_rows, _pages, _is_list) = result?;
            pages_rows.push((page, page_rows));
        }
        pages_rows.sort_by_key(|item| item.0);
        for (page, page_rows) in pages_rows {
            pages_fetched += 1;
            rows.extend(normalize_detail_page(
                page,
                page_rows,
                stock,
                report_date,
                args.page_size,
            ));
        }
    } else {
        let mut page_num = start_page;
        loop {
            if args.max_detail_pages > 0 && pages_fetched >= args.max_detail_pages {
                detail_is_partial = true;
                break;
            }
            page_num += 1;
            if args.sleep_seconds > 0.0 {
                tokio::time::sleep(Duration::from_secs_f64(args.sleep_seconds)).await;
            }
            let (page, page_rows, pages, _is_list) =
                fetch_detail_page(policy, stock, report_date, page_num, args.page_size).await?;
            total_pages = if pages > 0 { pages } else { total_pages };
            let page_len = page_rows.len();
            pages_fetched += 1;
            rows.extend(normalize_detail_page(
                page,
                page_rows,
                stock,
                report_date,
                args.page_size,
            ));
            if page_len == 0 || (pages > 0 && page >= pages) || page_len < args.page_size {
                break;
            }
        }
    }

    if detail_is_partial {
        for row in &mut rows {
            object_set_string(row, "query_detail_is_partial", "true");
            object_set_string(row, "query_detail_pages_fetched", pages_fetched.to_string());
            object_set_string(row, "query_detail_total_pages", total_pages.to_string());
            object_set_string(
                row,
                "query_detail_max_pages",
                args.max_detail_pages.to_string(),
            );
        }
    }
    Ok((
        rows,
        json!({
            "detail_is_partial": detail_is_partial,
            "detail_pages_fetched": pages_fetched,
            "detail_total_pages": total_pages,
            "detail_max_pages": args.max_detail_pages,
            "detail_page_size": args.page_size,
            "detail_start_page": 1,
        }),
    ))
}

fn date_token(report_date: &str) -> String {
    report_date.replace('-', "")
}

fn collect_fields(rows: &[Map<String, Value>], preferred: &[&str]) -> Vec<String> {
    let mut fields: Vec<String> = preferred.iter().map(|v| (*v).to_string()).collect();
    let mut seen: BTreeSet<String> = fields.iter().cloned().collect();
    for row in rows {
        for key in row.keys() {
            if seen.insert(key.clone()) {
                fields.push(key.clone());
            }
        }
    }
    fields
}

fn write_csv(path: &Path, rows: &[Map<String, Value>], preferred: &[&str]) -> Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let fields = collect_fields(rows, preferred);
    let mut buffer: Vec<u8> = b"\xEF\xBB\xBF".to_vec();
    {
        let mut writer = csv::Writer::from_writer(&mut buffer);
        writer.write_record(&fields)?;
        for row in rows {
            let record = fields
                .iter()
                .map(|field| row.get(field).map(value_to_string).unwrap_or_default());
            writer.write_record(record)?;
        }
        writer.flush()?;
    }
    // MoveFileExW-backed atomic replace; plain fs::rename fails on Windows
    // when the destination already exists.
    fund_holdings_common::write_bytes_atomic(path, &buffer)?;
    Ok(())
}

fn summary_fund_holder_count(rows: &[Map<String, Value>]) -> i64 {
    for row in rows {
        let org_type = object_get_string(row, "ORG_TYPE");
        let org_name = object_get_string(row, "ORG_TYPE_NAME");
        if format!("{:0>2}", org_type.trim()) == "01"
            || org_name.trim() == "基金"
            || org_name.trim() == "鍩洪噾"
        {
            let raw = object_get_string(row, "HOULD_NUM").replace(',', "");
            return raw.parse::<f64>().map(|v| v as i64).unwrap_or(0);
        }
    }
    0
}

async fn fetch_pair(policy: RequestPolicy, pair: Pair, args: Args) -> PairResult {
    let base = format!(
        "f10_eastmoney_{}_{}",
        pair.stock.filename_token(),
        date_token(&pair.report_date)
    );
    let detail_path = args.out_dir.join(format!("{base}_fund_detail.csv"));
    let summary_path = args.out_dir.join(format!("{base}_org_summary.csv"));
    let summaries = match fetch_org_summary(&policy, &pair.stock, &pair.report_date).await {
        Ok(rows) => rows,
        Err(err) => {
            return PairResult {
                stock_code: pair.stock.secucode(),
                report_date: pair.report_date,
                fund_detail_rows: 0,
                org_summary_rows: 0,
                summary_fund_holder_count: 0,
                detail_fetch_status: "error_summary_only".to_string(),
                detail_fetch_error: format!("summary request failed: {err}"),
                detail_is_partial: false,
                detail_pages_fetched: 0,
                detail_total_pages: 0,
                detail_max_pages: args.max_detail_pages,
                detail_page_size: args.page_size,
                detail_start_page: 1,
                detail_path: detail_path.display().to_string(),
                summary_path: summary_path.display().to_string(),
            };
        }
    };
    let mut details = Vec::new();
    let mut meta = json!({
        "detail_fetch_status": if args.summary_only { "summary_only" } else { "pending" },
        "detail_fetch_error": "",
        "detail_is_partial": false,
        "detail_pages_fetched": 0,
        "detail_total_pages": 0,
        "detail_max_pages": args.max_detail_pages,
        "detail_page_size": args.page_size,
        "detail_start_page": 1,
    });
    if !args.summary_only {
        match fetch_fund_detail(&policy, &pair.stock, &pair.report_date, &args).await {
            Ok((rows, detail_meta)) => {
                details = rows;
                meta = detail_meta;
                meta["detail_fetch_status"] = Value::String("fetched".to_string());
                meta["detail_fetch_error"] = Value::String(String::new());
            }
            Err(err) => {
                // Both branches intentionally identical today; the flag is kept as a
                // behavioral escape hatch. Allow the lint instead of deleting the branch.
                #[allow(clippy::if_same_then_else)]
                if !args.allow_summary_only_on_detail_error {
                    meta["detail_fetch_status"] = Value::String("error_summary_only".to_string());
                    meta["detail_fetch_error"] = Value::String(format!("{err}"));
                } else {
                    meta["detail_fetch_status"] = Value::String("error_summary_only".to_string());
                    meta["detail_fetch_error"] = Value::String(format!("{err}"));
                }
            }
        }
    }
    let fund_count = summary_fund_holder_count(&summaries);
    if !args.summary_only
        && meta.get("detail_fetch_status").and_then(Value::as_str) == Some("fetched")
        && details.is_empty()
        && fund_count > 0
    {
        meta["detail_fetch_status"] = Value::String("empty_detail_summary_only".to_string());
        meta["detail_fetch_error"] = Value::String(
            "Fund detail endpoint returned 0 rows while F10 summary reports fund holders."
                .to_string(),
        );
    }
    if let Err(err) = write_csv(&detail_path, &details, DETAIL_BASE_FIELDS) {
        meta["detail_fetch_status"] = Value::String("error_summary_only".to_string());
        meta["detail_fetch_error"] = Value::String(format!("write detail failed: {err}"));
    }
    if let Err(err) = write_csv(&summary_path, &summaries, SUMMARY_BASE_FIELDS) {
        meta["detail_fetch_status"] = Value::String("error_summary_only".to_string());
        meta["detail_fetch_error"] = Value::String(format!("write summary failed: {err}"));
    }

    PairResult {
        stock_code: pair.stock.secucode(),
        report_date: pair.report_date,
        fund_detail_rows: details.len(),
        org_summary_rows: summaries.len(),
        summary_fund_holder_count: fund_count,
        detail_fetch_status: meta
            .get("detail_fetch_status")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string(),
        detail_fetch_error: meta
            .get("detail_fetch_error")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string(),
        detail_is_partial: meta
            .get("detail_is_partial")
            .and_then(Value::as_bool)
            .unwrap_or(false),
        detail_pages_fetched: meta
            .get("detail_pages_fetched")
            .and_then(Value::as_u64)
            .unwrap_or(0) as usize,
        detail_total_pages: meta
            .get("detail_total_pages")
            .and_then(Value::as_u64)
            .unwrap_or(0) as usize,
        detail_max_pages: args.max_detail_pages,
        detail_page_size: args.page_size,
        detail_start_page: 1,
        detail_path: detail_path.display().to_string(),
        summary_path: summary_path.display().to_string(),
    }
}

fn write_json(path: &Path, payload: &Value) -> Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let tmp = path.with_file_name(format!(
        "{}.tmp",
        path.file_name().unwrap().to_string_lossy()
    ));
    fs::write(&tmp, serde_json::to_vec_pretty(payload)?)?;
    fs::rename(tmp, path)?;
    Ok(())
}

#[tokio::main]
async fn main() -> Result<()> {
    let args = Args::parse();
    fs::create_dir_all(&args.out_dir)?;
    let pairs = collect_pairs(&args)?;
    let client = reqwest::Client::builder()
        .user_agent(UA)
        .build()
        .context("build reqwest client")?;
    let min_interval = Duration::from_secs_f64(args.min_request_interval.max(0.0));
    let policy = RequestPolicy {
        client,
        rate_gate: Arc::new(Mutex::new(fund_holdings_common::RateGate::new(
            fund_holdings_common::RateMode::LastRequestPlusInterval,
            min_interval,
        ))),
        min_interval,
        retries: args.request_retries.max(1),
        backoff_base: args.request_backoff_base.max(0.0),
        jitter: args.request_jitter_seconds.max(0.0),
        timeout: Duration::from_secs(args.request_timeout),
    };
    let started = Local::now().format("%Y-%m-%dT%H:%M:%S").to_string();
    let results = stream::iter(pairs)
        .map(|pair| fetch_pair(policy.clone(), pair, args.clone()))
        .buffer_unordered(args.parallelism.max(1))
        .collect::<Vec<_>>()
        .await;
    let run_id = Local::now().format("%Y%m%d_%H%M%S_%3f").to_string();
    let combined_detail_path = "";
    let combined_summary_path = "";
    let manifest_path = args
        .out_dir
        .join(format!("f10_eastmoney_fetch_manifest_{run_id}.json"));
    let total_detail: usize = results.iter().map(|item| item.fund_detail_rows).sum();
    let total_summary: usize = results.iter().map(|item| item.org_summary_rows).sum();
    let manifest = json!({
        "script": "rust/f10_fetcher",
        "mode": "rust",
        "started": started,
        "finished": Local::now().format("%Y-%m-%dT%H:%M:%S").to_string(),
        "pair_count": results.len(),
        "total_fund_detail_rows": total_detail,
        "total_org_summary_rows": total_summary,
        "combined_detail_path": combined_detail_path,
        "combined_summary_path": combined_summary_path,
        "pairs": results,
    });
    write_json(&manifest_path, &manifest)?;
    println!("manifest={}", manifest_path.display());
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalize_stock_code_table() {
        let cases = [
            ("600000.SH", "600000", "SH"),
            ("sh600000", "600000", "SH"),
            ("sz300750", "300750", "SZ"),
            ("600000", "600000", "SH"),
            ("000001", "000001", "SZ"),
            ("300750", "300750", "SZ"),
            ("430047", "430047", "BJ"),
            ("830799", "830799", "BJ"),
            ("920001", "920001", "BJ"),
            ("bj830799", "830799", "BJ"),
        ];
        for (input, plain, exchange) in cases {
            let code = normalize_stock_code(input).unwrap();
            assert_eq!(code.plain, plain, "plain for input {input}");
            assert_eq!(code.exchange, exchange, "exchange for input {input}");
        }
        assert!(normalize_stock_code("").is_err());
        assert!(normalize_stock_code("   ").is_err());
        assert!(normalize_stock_code("ABC").is_err());
    }

    #[test]
    fn normalize_report_date_table() {
        assert_eq!(normalize_report_date("20260331").unwrap(), "2026-03-31");
        assert_eq!(normalize_report_date(" 2026-03-31 ").unwrap(), "2026-03-31");
        assert_eq!(normalize_report_date("2025-12-31").unwrap(), "2025-12-31");
        assert!(normalize_report_date("").is_err());
        assert!(normalize_report_date("2026-3").is_err());
    }

    #[test]
    fn write_csv_replaces_existing_file_atomically() {
        let dir = std::env::temp_dir().join(format!("f10-writecsv-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let target = dir.join("out.csv");
        let rows: Vec<Map<String, Value>> = Vec::new();
        write_csv(&target, &rows, &["a", "b"]).unwrap();
        // A second write must replace the existing file (plain fs::rename fails on Windows).
        write_csv(&target, &rows, &["a", "b"]).unwrap();
        let content = std::fs::read_to_string(&target).unwrap();
        assert!(content.contains("a,b"));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
