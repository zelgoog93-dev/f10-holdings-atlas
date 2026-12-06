"""Pinyin-initials stock search (code prefix / name substring / pinyin initials).

Read-only against the published presentation.stock_quadrant.  The initials index
is built lazily per release run_id and cached in-process; no release DB is ever
modified (an initials column would violate the release seal).
"""

from __future__ import annotations

from typing import Any

from .queries import (
    QueryValidationError,
    _fetch_dicts,
    _text_filter,
    read_connection,
)

# GB2312 pinyin initials upper bounds (classic range table).
_PINYIN_BOUNDS = (
    (0xB0C5, "a"), (0xB2E1, "b"), (0xB4EE, "c"), (0xB6EA, "d"),
    (0xB7A2, "e"), (0xB8C1, "f"), (0xB9FE, "g"), (0xBBF7, "h"),
    (0xBFA6, "j"), (0xC0AC, "k"), (0xC2E8, "l"), (0xC4C3, "m"),
    (0xC5B6, "n"), (0xC5BE, "o"), (0xC6DA, "p"), (0xC8BB, "q"),
    (0xC8F6, "r"), (0xCBFA, "s"), (0xCDDA, "t"), (0xCEF4, "w"),
    (0xD1B9, "x"), (0xD4D1, "y"), (0xD7FA, "z"),
)
# Common polyphonic characters in A-share names (initials seen in the wild).
_POLYPHONE_OVERRIDES = {
    "重": "c",  # 重庆
    "厦": "x",  # 厦门
    "长": "c",  # 长沙/长春(长江取 z 的两可,取 c 覆盖率更高)
    "乐": "l",  # 乐普/乐山
    "藏": "z",  # 西藏
    "行": "h",  # 银行
}

_STOCK_SEARCH_RELATION = "presentation.stock_quadrant"
_search_index_cache: dict[str, list[tuple[str, str, str]]] = {}


def _pinyin_initial(char: str) -> str:
    if char.isascii() and char.isalnum():
        return char.lower()
    override = _POLYPHONE_OVERRIDES.get(char)
    if override:
        return override
    try:
        encoded = char.encode("gb2312")
    except UnicodeEncodeError:
        return ""
    if len(encoded) != 2:
        return ""
    value = encoded[0] * 256 + encoded[1]
    for bound, letter in _PINYIN_BOUNDS:
        if value < bound:
            return letter
    return ""


def _pinyin_initials(name: str) -> str:
    return "".join(_pinyin_initial(char) for char in name)


def _search_index(connection: Any, release: Any) -> list[tuple[str, str, str]]:
    cached = _search_index_cache.get(release.run_id)
    if cached is not None:
        return cached
    rows = _fetch_dicts(
        connection,
        f"SELECT DISTINCT stock_code, stock_name FROM {_STOCK_SEARCH_RELATION} WHERE run_id = ? AND schema_version = ?",
        [release.run_id, release.schema_version],
    )
    index = [
        (str(row["stock_code"]), str(row["stock_name"]), _pinyin_initials(str(row["stock_name"])))
        for row in rows
    ]
    _search_index_cache.clear()
    _search_index_cache[release.run_id] = index
    return index


def search_stocks(config: Any, query: str, *, limit: int = 20) -> dict[str, Any]:
    """Find stocks by code prefix, name substring, or pinyin initials prefix."""

    normalized = _text_filter("q", query, max_length=32, required=True)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise QueryValidationError("limit must be an integer between 1 and 50")
    needle = normalized.lower()
    with read_connection(config) as (connection, release):
        index = _search_index(connection, release)

    code_matches: list[dict[str, str]] = []
    name_matches: list[dict[str, str]] = []
    pinyin_matches: list[dict[str, str]] = []
    for code, name, initials in index:
        if code.lower().startswith(needle) or code.split(".")[0].startswith(needle):
            code_matches.append({"stock_code": code, "stock_name": name, "match_type": "code"})
        elif needle in name.lower():
            name_matches.append({"stock_code": code, "stock_name": name, "match_type": "name"})
        elif initials.startswith(needle):
            pinyin_matches.append({"stock_code": code, "stock_name": name, "match_type": "pinyin"})
    items = (code_matches + name_matches + pinyin_matches)[:limit]
    return {"items": items, "run_id": release.run_id}
