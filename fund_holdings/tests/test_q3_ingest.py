"""Regression tests preventing Q2 dates from leaking into Q3 acquisition."""

import duckdb

from fund_holdings import ingest


def test_q3_fetch_labels_snapshot_coverage_and_requests_consistently(tmp_path, monkeypatch):
    monkeypatch.setenv('TUSHARE_TOKEN', 'unit-test-only')
    requests = []

    def call(**kwargs):
        requests.append((kwargs['api_name'], kwargs['params']))
        if kwargs['api_name'] == 'fund_basic':
            fields = list(ingest.FUND_BASIC_FIELDS)
            if kwargs['params'].get('market') != 'E':
                return fields, [], 0
            metadata = {
                'ts_code': '000001.OF', 'name': '测试混合A', 'management': '测试管理人',
                'fund_type': '混合型', 'status': 'L', 'found_date': '20200101',
                'list_date': '20200102', 'market': 'E', 'invest_type': '主动型',
            }
            return fields, [[metadata.get(field, '') for field in fields]], 0
        assert kwargs['api_name'] == 'fund_portfolio'
        assert kwargs['params']['period'] == '20260930'
        return list(ingest.PORTFOLIO_FIELDS), [
            ['000001.OF', '20261021', '20260930', '600001.SH', 1000., 100., .2, .1],
            ['000001.OF', '20260831', '20260630', '600002.SH', 2000., 200., .3, .2],
        ], 0

    monkeypatch.setattr(ingest, '_call_with_retry', call)
    result = ingest.fetch_q2(
        period='2026-09-30', raw_dir=tmp_path / 'raw', ledger_path=tmp_path / 'ledger.jsonl',
        snapshot_path=tmp_path / 'snapshot.parquet', coverage_path=tmp_path / 'coverage.parquet',
        concurrency=1, retries=0, min_interval_seconds=0, fallback_mode='none',
    )
    assert result['period'] == '2026-09-30'
    assert result['snapshot_rows'] == 1
    assert (tmp_path / 'raw/20260930').is_dir()
    assert not (tmp_path / 'raw/20260630').exists()
    with duckdb.connect(':memory:') as conn:
        assert conn.execute(
            "SELECT stock_code,CAST(report_period_end AS VARCHAR) FROM read_parquet(?)",
            [str(tmp_path / 'snapshot.parquet')],
        ).fetchall() == [('600001.SH', '2026-09-30')]
        assert conn.execute(
            "SELECT DISTINCT CAST(report_period_end AS VARCHAR) FROM read_parquet(?)",
            [str(tmp_path / 'coverage.parquet')],
        ).fetchall() == [('2026-09-30',)]


def test_q3_per_fund_pagination_uses_selected_quarter(monkeypatch):
    calls = []

    def call(**kwargs):
        calls.append(kwargs['params'])
        return list(ingest.PORTFOLIO_FIELDS), [
            ['000001.OF', '20261021', '20260930', '600001.SH', 1000., 100., .2, .1],
        ], 0

    monkeypatch.setattr(ingest, '_call_with_retry', call)
    fields, rows, _ = ingest._fetch_fund_portfolio_pages(
        token='unit-test-only', fund_id='000001.OF', period='2026-09-30',
        limiter=ingest.GlobalRateLimiter(0), retries=0, backoff_seconds=0, timeout_seconds=1,
    )
    assert len(rows) == 1
    assert calls[0]['period'] == '20260930'
    assert fields == list(ingest.PORTFOLIO_FIELDS)
