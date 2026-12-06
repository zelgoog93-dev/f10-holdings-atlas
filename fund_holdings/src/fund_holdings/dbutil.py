"""Shared SQL literal and identifier quoting helpers (steps 8d/8e).

Three deliberately distinct semantics live here:

- ``sql_literal``: string/path literal with explicit backslash replacement
  (the canonical V2.1 form).
- ``sql_value_literal``: rich-typed literal (None->NULL, bool->TRUE/FALSE,
  numbers via repr, dates via isoformat) used by CSV export projections.
- ``quote_identifier`` / ``quote_qualified_identifier``: single-name quoting
  vs dotted-relation quoting; ``strict=True`` applies the V2.1 ingest
  schema.table whitelist.  Do not merge these forms.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any


def sql_literal(value: str | Path) -> str:
    return "'" + str(value).replace("\\", "/").replace("'", "''") + "'"


def sql_value_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (date, datetime)):
        value = value.isoformat()
    return "'" + str(value).replace("'", "''") + "'"


def quote_identifier(name: str) -> str:
    if name is None:
        raise ValueError("SQL identifier is required")
    return '"' + str(name).replace('"', '""') + '"'


def quote_qualified_identifier(relation: str, *, strict: bool = False) -> str:
    parts = str(relation).split(".")
    if strict and (
        len(parts) != 2 or not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", part) for part in parts)
    ):
        raise ValueError("schema_table must be a simple schema.table identifier")
    return ".".join(quote_identifier(part) for part in parts)


# --- Relation reflection (step 8f) ---
# Two existence semantics exist on purpose: relation_accessible (DESCRIBE probe)
# covers attached catalogs (e.g. "base.core.x"), table functions and temp
# relations; relation_exists (information_schema) is parameterized but only sees
# the current catalog.  Do not substitute one for the other.


def relation_accessible(connection: Any, relation: str) -> bool:
    """DESCRIBE probe: True for any relation DuckDB can describe, attached or not."""

    try:
        connection.execute(f"DESCRIBE {relation}")
    except Exception:
        return False
    return True


def relation_exists(connection: Any, relation: str) -> bool:
    """Parameterized information_schema check for current-catalog schema.table relations."""

    schema, name = relation.split(".", 1)
    return bool(
        connection.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ? LIMIT 1",
            [schema, name],
        ).fetchone()
    )


def relation_columns_catalog(connection: Any, relation: str) -> set[str]:
    """Original-case column names via information_schema; empty set when missing."""

    schema, name = relation.split(".", 1)
    rows = connection.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = ? AND table_name = ?",
        [schema, name],
    ).fetchall()
    return {str(row[0]) for row in rows}


def relation_columns(connection: Any, relation: str, *, raw: bool = False) -> dict[str, str]:
    """Return {lowercase_name: original_name} via DESCRIBE.

    raw=True accepts non-schema.table relations (attached catalog names like
    "base.core.x", read_parquet(...) table functions); otherwise the relation
    must be a simple schema.table name.  Raises duckdb.Error when unavailable —
    callers map that to their own error type.
    """

    if raw:
        target = f"SELECT * FROM {relation}" if relation.lstrip().lower().startswith("read_parquet(") else relation
    else:
        parts = relation.split(".")
        if len(parts) != 2 or not all(parts):
            raise ValueError(f"relation must be schema.table (or pass raw=True): {relation!r}")
        target = relation
    rows = connection.execute(f"DESCRIBE {target}").fetchall()
    return {str(row[0]).lower(): str(row[0]) for row in rows}
