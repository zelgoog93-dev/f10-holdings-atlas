"""Step 8f contract tests: unified relation reflection with preserved semantics."""

from __future__ import annotations

import logging

import duckdb
import pytest

from fund_holdings.dbutil import (
    relation_accessible,
    relation_columns,
    relation_columns_catalog,
    relation_exists,
)
from fund_holdings.queries import PublishedDataError, _columns, _optional_columns


@pytest.fixture()
def conn():
    connection = duckdb.connect(":memory:")
    connection.execute("CREATE SCHEMA staging")
    connection.execute("CREATE TABLE staging.Sample_Table (MixedCase VARCHAR, lower_col BIGINT)")
    yield connection
    connection.close()


def test_relation_columns_returns_lower_to_original_dict(conn) -> None:
    columns = relation_columns(conn, "staging.Sample_Table")
    assert columns == {"mixedcase": "MixedCase", "lower_col": "lower_col"}


def test_relation_columns_validation_requires_schema_table(conn) -> None:
    with pytest.raises(ValueError, match="schema.table"):
        relation_columns(conn, "base.core.dim_fund_product")
    with pytest.raises(ValueError, match="schema.table"):
        relation_columns(conn, "justaname")
    # Shape validation is intentionally weak: a dotted-but-bogus relation reaches
    # DESCRIBE and surfaces duckdb.Error for the caller to map.
    with pytest.raises(duckdb.Error):
        relation_columns(conn, "read_parquet('missing.parquet')", raw=True)


def test_relation_columns_raises_duckdb_error_on_missing(conn) -> None:
    with pytest.raises(duckdb.Error):
        relation_columns(conn, "staging.missing_table")


def test_relation_exists_and_catalog_columns(conn) -> None:
    assert relation_exists(conn, "staging.Sample_Table") is True
    assert relation_exists(conn, "staging.missing_table") is False
    assert relation_columns_catalog(conn, "staging.Sample_Table") == {"MixedCase", "lower_col"}
    assert relation_columns_catalog(conn, "staging.missing_table") == set()


def test_relation_accessible_false_on_missing(conn) -> None:
    assert relation_accessible(conn, "staging.missing_table") is False


def test_queries_columns_maps_error_to_published_data_error(conn) -> None:
    assert _columns(conn, "staging.Sample_Table") == {"mixedcase": "MixedCase", "lower_col": "lower_col"}
    with pytest.raises(PublishedDataError, match="unavailable"):
        _columns(conn, "staging.missing_table")


def test_optional_columns_falls_back_silently_but_logs(conn, caplog) -> None:
    import fund_holdings.queries as queries_module

    queries_module._OPTIONAL_MISSING_LOGGED.discard("staging.missing_table")
    with caplog.at_level(logging.INFO, logger="fund_holdings.queries"):
        result = _optional_columns(conn, "staging.missing_table")
    assert result == {}
    assert any("staging.missing_table" in record.message for record in caplog.records)


def test_institution_builder_error_contract_preserved(conn) -> None:
    from fund_holdings.institution_builder import _relation_columns as builder_relation_columns

    assert builder_relation_columns(conn, "staging.Sample_Table")["mixedcase"] == "MixedCase"
    with pytest.raises(ValueError, match="unavailable"):
        builder_relation_columns(conn, "staging.missing_table")
