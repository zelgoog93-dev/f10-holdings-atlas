//! Shared building blocks for the fund_holdings Rust fetchers (step 8k).
//!
//! Behaviors that were copied across crates now live here once:
//! - [`atomic_replace`] / [`write_bytes_atomic`]: MoveFileExW-backed atomic writes
//!   (plain `fs::rename` fails on Windows when the destination exists).
//! - [`normalize_stock_code`] / [`normalize_report_date`]: the fetcher-normalizer
//!   pair with its table tests.
//! - [`RateGate`]: both historical scheduling semantics behind [`RateMode`];
//!   callers sleep themselves (sync or async) with the returned delay.

use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use anyhow::{bail, Context, Result};

static TEMP_SEQUENCE: AtomicU64 = AtomicU64::new(0);

/// Replace `destination` with `source` atomically (replace-existing + write-through).
#[cfg(windows)]
pub fn atomic_replace(source: &Path, destination: &Path) -> Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::{
        MoveFileExW, MOVEFILE_REPLACE_EXISTING, MOVEFILE_WRITE_THROUGH,
    };

    let source_wide = source
        .as_os_str()
        .encode_wide()
        .chain(Some(0))
        .collect::<Vec<_>>();
    let destination_wide = destination
        .as_os_str()
        .encode_wide()
        .chain(Some(0))
        .collect::<Vec<_>>();
    let result = unsafe {
        MoveFileExW(
            source_wide.as_ptr(),
            destination_wide.as_ptr(),
            MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH,
        )
    };
    if result == 0 {
        return Err(io::Error::last_os_error()).with_context(|| {
            format!(
                "atomically replace {} with {}",
                destination.display(),
                source.display()
            )
        });
    }
    Ok(())
}

/// Replace `destination` with `source` atomically (POSIX rename).
#[cfg(not(windows))]
pub fn atomic_replace(source: &Path, destination: &Path) -> Result<()> {
    fs::rename(source, destination).with_context(|| {
        format!(
            "atomically replace {} with {}",
            destination.display(),
            source.display()
        )
    })
}

/// Write `bytes` to `path` via a fsynced temporary file and an atomic replace.
pub fn write_bytes_atomic(path: &Path, bytes: &[u8]) -> Result<()> {
    let parent = path
        .parent()
        .ok_or_else(|| anyhow::anyhow!("path has no parent: {}", path.display()))?;
    fs::create_dir_all(parent)?;
    let file_name = path
        .file_name()
        .ok_or_else(|| anyhow::anyhow!("path has no file name: {}", path.display()))?
        .to_string_lossy();
    let sequence = TEMP_SEQUENCE.fetch_add(1, Ordering::Relaxed);
    let temporary: PathBuf = parent.join(format!(
        ".{file_name}.{}.{}.tmp",
        std::process::id(),
        sequence
    ));
    let result: Result<()> = (|| {
        let mut file = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&temporary)?;
        use std::io::Write;
        file.write_all(bytes)?;
        file.sync_all()?;
        drop(file);
        atomic_replace(&temporary, path)
    })();
    if temporary.exists() {
        let _ = fs::remove_file(&temporary);
    }
    result
}

/// A normalized A-share code: six digits plus the exchange suffix.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StockCode {
    pub plain: String,
    pub exchange: String,
}

impl StockCode {
    pub fn ts_code(&self) -> String {
        format!("{}.{}", self.plain, self.exchange)
    }
}

/// Normalize SH/SZ/BJ-prefixed, dot-suffixed, or bare six-digit codes.
pub fn normalize_stock_code(value: &str) -> Result<StockCode> {
    let text = value.trim().to_ascii_uppercase();
    if text.is_empty() {
        bail!("stock code is empty");
    }
    if (text.starts_with("SH") || text.starts_with("SZ") || text.starts_with("BJ"))
        && text.len() >= 8
    {
        return Ok(StockCode {
            plain: text[2..].to_string(),
            exchange: text[..2].to_string(),
        });
    }
    if let Some((plain, exchange)) = text.split_once('.') {
        return Ok(StockCode {
            plain: plain.to_string(),
            exchange: exchange.to_string(),
        });
    }
    let exchange = if text.starts_with('6') {
        "SH"
    } else if text.starts_with('0') || text.starts_with('3') {
        "SZ"
    } else if text.starts_with('4') || text.starts_with('8') || text.starts_with('9') {
        "BJ"
    } else {
        bail!("cannot infer exchange for stock code: {value}");
    };
    Ok(StockCode {
        plain: text,
        exchange: exchange.to_string(),
    })
}

/// Normalize a report date to ISO `YYYY-MM-DD` (accepts compact `YYYYMMDD`).
pub fn normalize_report_date(value: &str) -> Result<String> {
    let text = value.trim();
    if text.is_empty() {
        bail!("report date is empty");
    }
    if text.len() == 8 && text.chars().all(|c| c.is_ascii_digit()) {
        return Ok(format!("{}-{}-{}", &text[..4], &text[4..6], &text[6..8]));
    }
    let date = text
        .get(..10)
        .ok_or_else(|| anyhow::anyhow!("invalid report date: {value}"))?;
    if date.len() == 10 {
        Ok(date.to_string())
    } else {
        bail!("invalid report date: {value}");
    }
}

/// The two historical rate-limit scheduling semantics.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RateMode {
    /// f10_fetcher: next request at last_request_at + min_interval.
    LastRequestPlusInterval,
    /// institution_fetcher: next request at the scheduled slot start.
    ScheduledSlotStart,
}

/// Delay-computing rate gate; callers perform the actual sleep (sync or async).
#[derive(Debug)]
pub struct RateGate {
    mode: RateMode,
    min_interval: Duration,
    last_request_at: Option<Instant>,
    next_request_start: Option<Instant>,
}

impl RateGate {
    pub fn new(mode: RateMode, min_interval: Duration) -> Self {
        Self {
            mode,
            min_interval,
            last_request_at: None,
            next_request_start: None,
        }
    }

    /// Record a request attempt and return how long to wait before it may start.
    pub fn take_delay(&mut self, now: Instant) -> Duration {
        match self.mode {
            RateMode::LastRequestPlusInterval => {
                let delay = self
                    .last_request_at
                    .map(|last| (last + self.min_interval).saturating_duration_since(now))
                    .unwrap_or(Duration::ZERO);
                self.last_request_at = Some(now + delay);
                delay
            }
            RateMode::ScheduledSlotStart => {
                let start = self
                    .next_request_start
                    .filter(|slot| *slot > now)
                    .unwrap_or(now);
                self.next_request_start = Some(start + self.min_interval);
                start.saturating_duration_since(now)
            }
        }
    }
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
    fn write_bytes_atomic_round_trips_and_replaces_existing() {
        let dir = std::env::temp_dir().join(format!("common-atomic-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let target = dir.join("out.json");
        write_bytes_atomic(&target, b"first").unwrap();
        // A second write must replace the existing file (plain fs::rename fails here on Windows).
        write_bytes_atomic(&target, b"second").unwrap();
        assert_eq!(fs::read(&target).unwrap(), b"second");
        assert!(fs::read_dir(&dir).unwrap().all(|e| {
            let name = e.unwrap().file_name().to_string_lossy().into_owned();
            !name.ends_with(".tmp")
        }));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn rate_gate_last_request_plus_interval() {
        let mut gate = RateGate::new(
            RateMode::LastRequestPlusInterval,
            Duration::from_millis(300),
        );
        let t0 = Instant::now();
        assert_eq!(gate.take_delay(t0), Duration::ZERO);
        assert_eq!(
            gate.take_delay(t0 + Duration::from_millis(100)),
            Duration::from_millis(200)
        );
        // Delayed starts schedule from the slot start, so the next slot is t0+600.
        assert_eq!(
            gate.take_delay(t0 + Duration::from_millis(500)),
            Duration::from_millis(100)
        );
    }

    #[test]
    fn rate_gate_scheduled_slot_start() {
        let mut gate = RateGate::new(RateMode::ScheduledSlotStart, Duration::from_millis(300));
        let t0 = Instant::now();
        assert_eq!(gate.take_delay(t0), Duration::ZERO);
        // Each call claims the next free slot (institution_fetcher semantics).
        assert_eq!(
            gate.take_delay(t0 + Duration::from_millis(100)),
            Duration::from_millis(200)
        );
        assert_eq!(
            gate.take_delay(t0 + Duration::from_millis(250)),
            Duration::from_millis(350)
        );
        assert_eq!(
            gate.take_delay(t0 + Duration::from_millis(900)),
            Duration::ZERO
        );
    }
}
