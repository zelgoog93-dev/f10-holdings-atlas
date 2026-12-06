"""Shared low-level DDL/SQL helpers and builder constants (step 8i)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
import duckdb
from .normalization import (
    config_value,
    sql_literal,
)

DATA_LAYER_SCHEMA_VERSION = "2.1.0"



SCHEMA_VERSION = DATA_LAYER_SCHEMA_VERSION



BUILDER_VERSION = "fund_holdings_v2_1_20260716_continuity_prices"



_STOCK_REFERENCE_FIELDS = (
    "stock_name",
    "industry_l1_name",
    "industry_l2_name",
    "industry_l3_name",
    "industry_source",
    "concept_tags",
    "concept_source",
)



_FUND_REFERENCE_FIELDS = ("fund_name", "fund_company", "fund_type")



_CONFIRMED_COVERAGE_STATUSES = (
    "CONFIRMED",
    "DISCLOSED",
    "DISCLOSED_A_SHARE",
    "DISCLOSED_NO_A_SHARE",
    "DISCLOSED_WITH_A_SHARE_ROWS",
    "DISCLOSED_NO_A_SHARE_ROWS",
    "INTERIM_COMPLETE",
    "QUARTERLY_COMPLETE",
)



_COMPANY_EVIDENCE_RELATIONS = {
    "top10_holders": "reference.company_top10_holders",
    "top10_floatholders": "reference.company_top10_floatholders",
    "stk_holdernumber": "reference.company_holdernumber",
    "stk_holdertrade": "reference.company_holdertrade",
}



def _create_table(conn: duckdb.DuckDBPyConnection, qualified_table: str, query: str) -> None:
    conn.execute(f"DROP TABLE IF EXISTS {qualified_table}")
    conn.execute(f"CREATE TABLE {qualified_table} AS {query}")



def _create_schemas(conn: duckdb.DuckDBPyConnection) -> None:
    for schema in ("meta", "audit", "core", "mart", "presentation", "reference", "staging"):
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")



def _relation_schema(conn: duckdb.DuckDBPyConnection, relation: str) -> tuple[tuple[str, str], ...]:
    return tuple((str(row[0]), str(row[1])) for row in conn.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall())



def _release_exclusion_reason(max_period_label: str) -> str:
    normalized_label = re.sub(r"[^0-9a-z]+", "_", max_period_label.lower()).strip("_")
    if not normalized_label:
        raise ValueError("max_period_label must contain an ASCII letter or digit")
    return f"excluded_after_{normalized_label}"



def _period_values(periods: tuple[str, ...]) -> str:
    return ", ".join(f"(DATE {sql_literal(period)})" for period in periods)



def _source_rank_sql() -> str:
    return """
        CASE lower(trim(coalesce(source_rank, '')))
            WHEN 'paid' THEN 0
            WHEN 'premium' THEN 1
            WHEN 'licensed' THEN 2
            WHEN 'official' THEN 3
            WHEN 'public' THEN 4
            ELSE 99
        END
    """



def _set_duckdb_limits(conn: duckdb.DuckDBPyConnection, config: Any, temp_db_path: Path) -> None:
    memory_limit = str(config_value(config, "duckdb_memory_limit", "memory_limit", default="2GB"))
    if not re.fullmatch(r"[1-9][0-9]*(?:MB|GB|TB)", memory_limit, flags=re.IGNORECASE):
        raise ValueError("duckdb_memory_limit must look like '2GB' or '512MB'")
    thread_count = int(config_value(config, "duckdb_threads", "threads", default=1))
    if thread_count < 1:
        raise ValueError("duckdb_threads must be a positive integer")
    temp_directory = Path(
        config_value(config, "duckdb_temp_directory", "temp_directory", default=temp_db_path.parent)
    ).expanduser().resolve()
    temp_directory.mkdir(parents=True, exist_ok=True)
    conn.execute(f"SET memory_limit = {sql_literal(memory_limit)}")
    conn.execute(f"SET temp_directory = {sql_literal(temp_directory)}")
    conn.execute(f"SET threads = {thread_count}")
    conn.execute("SET preserve_insertion_order = false")
