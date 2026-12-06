"""Mountable, read-only HTTP contract for Institution Holdings V2.2.

This module intentionally does not create an application.  The V2.1 application
can mount its router and delegate ``/export?view=institution`` to
``institution_csv_response`` without changing its existing API contract.
"""

from __future__ import annotations

import csv
import json
from datetime import date, datetime
from decimal import Decimal
from io import StringIO
from typing import Any, Callable
from urllib.parse import quote

from .institution_queries import (
    InstitutionQueryError,
    InstitutionQueryValidationError,
    export_institution_view,
    get_institution,
    get_institution_quality,
    get_institution_quadrant,
    get_institution_types,
    get_institutions,
    get_stock_institutions,
)


DEFAULT_PAGE_SIZE = 100
MAX_TEXT_LENGTH = 256


def create_institution_router(config: Any, *, prefix: str = "/api/v1") -> Any:
    """Create the additive V2.2 read-only router.

    ``config`` is deliberately captured by the router rather than read from a
    process global so a parent application can mount more than one release in
    tests without cross-request state.
    """

    try:
        from fastapi import APIRouter, Query
    except ModuleNotFoundError as exc:  # pragma: no cover - optional server boundary
        raise RuntimeError("Institution API requires the optional FastAPI dependency") from exc

    router = APIRouter(prefix=prefix, tags=["institution-v2.2"])

    @router.get("/institution-types")
    def institution_types(
        period: str | None = Query(None, max_length=32),
    ) -> Any:
        return _read_only_call(lambda: get_institution_types(config, period=period))

    @router.get("/institutions")
    def institutions(
        period: str | None = Query(None, max_length=32),
        institution_class: str | None = Query(None, alias="class", max_length=64),
        subtype: str | None = Query(None, max_length=128),
        disclosure_scope_family: str | None = Query(None, max_length=64),
        count_unit: str | None = Query(None, max_length=16),
        min_count: int = Query(0, ge=0, le=1_000_000),
        minimum_count: int | None = Query(None, ge=0, le=1_000_000),
        quality: str | None = Query(None, max_length=64),
        industry: str | None = Query(None, max_length=MAX_TEXT_LENGTH),
        concept: str | None = Query(None, max_length=MAX_TEXT_LENGTH),
        q: str | None = Query(None, max_length=128),
        query: str | None = Query(None, max_length=128),
        page: int = Query(1, ge=1),
        page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1),
    ) -> Any:
        return _read_only_call(
            lambda: _institutions_payload(
                config,
                period=period,
                institution_class=institution_class,
                subtype=subtype,
                disclosure_scope_family=disclosure_scope_family,
                count_unit=count_unit,
                min_count=min_count,
                minimum_count=minimum_count,
                quality=quality,
                industry=industry,
                concept=concept,
                q=q,
                query=query,
                page=page,
                page_size=page_size,
            )
        )

    @router.get("/institutions/{institution_id}")
    def institution(
        institution_id: str,
        period: str | None = Query(None, max_length=32),
        page: int = Query(1, ge=1),
        page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1),
    ) -> Any:
        return _read_only_call(
            lambda: get_institution(
                config,
                institution_id,
                period=period,
                page=page,
                page_size=page_size,
            )
        )

    @router.get("/stocks/{stock_code}/institutions")
    def stock_institutions(
        stock_code: str,
        period: str | None = Query(None, max_length=32),
        institution_class: str | None = Query(None, alias="class", max_length=64),
        subtype: str | None = Query(None, max_length=128),
        disclosure_scope_family: str | None = Query(None, max_length=64),
        quality: str | None = Query(None, max_length=64),
        page: int = Query(1, ge=1),
        page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1),
    ) -> Any:
        return _read_only_call(
            lambda: get_stock_institutions(
                config,
                stock_code,
                period=period,
                institution_class=institution_class,
                subtype=subtype,
                disclosure_scope_family=disclosure_scope_family,
                quality=quality,
                page=page,
                page_size=page_size,
            ).as_dict()
        )

    @router.get("/institution-quadrant")
    def institution_quadrant(
        period: str | None = Query(None, max_length=32),
        institution_class: str | None = Query(None, alias="class", max_length=64),
        disclosure_scope_family: str | None = Query(None, max_length=64),
        count_unit: str | None = Query(None, max_length=16),
        min_count: int = Query(0, ge=0, le=1_000_000),
        minimum_count: int | None = Query(None, ge=0, le=1_000_000),
        quality: str | None = Query(None, max_length=64),
        industry: str | None = Query(None, max_length=MAX_TEXT_LENGTH),
        concept: str | None = Query(None, max_length=MAX_TEXT_LENGTH),
        page: int = Query(1, ge=1),
        page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1),
    ) -> Any:
        return _read_only_call(
            lambda: _quadrant_payload(
                config,
                period=period,
                institution_class=institution_class,
                disclosure_scope_family=disclosure_scope_family,
                count_unit=count_unit,
                min_count=min_count,
                minimum_count=minimum_count,
                quality=quality,
                industry=industry,
                concept=concept,
                page=page,
                page_size=page_size,
            )
        )

    @router.get("/institution-quality")
    def institution_quality(
        queue_status: str | None = Query(None, max_length=64),
        page: int = Query(1, ge=1),
        page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1),
    ) -> Any:
        return _read_only_call(
            lambda: get_institution_quality(config, page=page, page_size=page_size, queue_status=queue_status)
        )

    return router


def register_institution_api(app: Any, config: Any, *, prefix: str = "/api/v1") -> Any:
    """Mount the V2.2 routes on an existing FastAPI application and return its router."""

    router = create_institution_router(config, prefix=prefix)
    app.include_router(router)
    return router


def institution_csv_response(
    config: Any,
    *,
    view: str = "institution",
    period: str | date | None = None,
    institution_class: str | None = None,
    disclosure_scope_family: str | None = None,
    count_unit: str | None = None,
    min_count: int = 0,
    quality: str | None = None,
    industry: str | None = None,
    concept: str | None = None,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> Any:
    """Return an institution CSV response for a parent ``/export`` route.

    The helper deliberately accepts only the additive Institution views.  It
    does not alter the semantics or filenames of the existing V2.1 exporter.
    """

    try:
        from fastapi.responses import Response
    except ModuleNotFoundError as exc:  # pragma: no cover - optional server boundary
        raise RuntimeError("Institution CSV export requires the optional FastAPI dependency") from exc

    try:
        result = export_institution_view(
            config,
            view=view,
            period=period,
            institution_class=institution_class,
            disclosure_scope_family=disclosure_scope_family,
            count_unit=count_unit,
            min_count=min_count,
            quality=quality,
            industry=industry,
            concept=concept,
            page=page,
            page_size=page_size,
        )
        items = list(result.items)
        current_page = page
        while len(items) < result.total:
            current_page += 1
            next_page = export_institution_view(
                config,
                view=view,
                period=period,
                institution_class=institution_class,
                disclosure_scope_family=disclosure_scope_family,
                count_unit=count_unit,
                min_count=min_count,
                quality=quality,
                industry=industry,
                concept=concept,
                page=current_page,
                page_size=page_size,
            )
            if not next_page.items:
                break
            items.extend(next_page.items)
    except InstitutionQueryError as exc:
        return _institution_error_response(exc)
    content = _csv_content(items)
    period_label = _safe_filename_token(period.isoformat() if isinstance(period, date) else period or "latest")
    filename = f"institution_{_safe_filename_token(view)}_{period_label}.csv"
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename={filename}; filename*=UTF-8''{quote(filename)}",
            "X-Total-Count": str(result.total),
            "X-Base-Schema-Version": result.base_schema_version,
            "X-Institution-Schema-Version": result.institution_schema_version,
            "X-Release-Status": result.release_status,
        },
    )


def build_institution_csv_response(config: Any, **kwargs: Any) -> Any:
    """Backward-friendly descriptive alias for the parent API integration."""

    return institution_csv_response(config, **kwargs)


def _read_only_call(action: Callable[[], Any]) -> Any:
    try:
        return _normalize_scope_semantics(action())
    except InstitutionQueryError as exc:
        return _institution_error_response(exc)


def _normalize_scope_semantics(payload: Any) -> Any:
    """Make nullable scope flags explicit without altering any economic field.

    Some additive sidecar rows have no company coverage record yet.  They are
    not comparable by contract; serializing that as ``false`` prevents a JSON
    ``null`` from being interpreted as a positive comparison in a consumer.
    """

    if isinstance(payload, dict):
        normalized = {key: _normalize_scope_semantics(value) for key, value in payload.items()}
        if "scope_comparable" in normalized and normalized["scope_comparable"] is None:
            normalized["scope_comparable"] = False
        if "effective_scope_comparable" in normalized and normalized["effective_scope_comparable"] is None:
            normalized["effective_scope_comparable"] = False
        return normalized
    if isinstance(payload, list):
        return [_normalize_scope_semantics(value) for value in payload]
    if isinstance(payload, tuple):
        return [_normalize_scope_semantics(value) for value in payload]
    return payload


def _institutions_payload(
    config: Any,
    *,
    period: str | None,
    institution_class: str | None,
    subtype: str | None,
    disclosure_scope_family: str | None,
    count_unit: str | None,
    min_count: int,
    minimum_count: int | None,
    quality: str | None,
    industry: str | None,
    concept: str | None,
    q: str | None,
    query: str | None,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    return get_institutions(
        config,
        period=period,
        institution_class=institution_class,
        subtype=subtype,
        disclosure_scope_family=disclosure_scope_family,
        count_unit=count_unit,
        min_count=_coalesce_equivalent("min_count", min_count, "minimum_count", minimum_count),
        quality=quality,
        industry=industry,
        concept=concept,
        query=_coalesce_equivalent("q", q, "query", query),
        page=page,
        page_size=page_size,
    ).as_dict()


def _quadrant_payload(
    config: Any,
    *,
    period: str | None,
    institution_class: str | None,
    disclosure_scope_family: str | None,
    count_unit: str | None,
    min_count: int,
    minimum_count: int | None,
    quality: str | None,
    industry: str | None,
    concept: str | None,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    return get_institution_quadrant(
        config,
        period=period,
        institution_class=institution_class,
        disclosure_scope_family=disclosure_scope_family,
        count_unit=count_unit,
        min_count=_coalesce_equivalent("min_count", min_count, "minimum_count", minimum_count),
        quality=quality,
        industry=industry,
        concept=concept,
        page=page,
        page_size=page_size,
    ).as_dict()


def _institution_error_response(exc: InstitutionQueryError) -> Any:
    try:
        from fastapi.responses import JSONResponse
    except ModuleNotFoundError as import_error:  # pragma: no cover - optional server boundary
        raise RuntimeError("Institution API requires the optional FastAPI dependency") from import_error

    detail = str(exc) if isinstance(exc, InstitutionQueryValidationError) else "Institution published data is unavailable."
    return JSONResponse(status_code=exc.status_code, content={"error": exc.code, "detail": detail})


def _coalesce_equivalent(first_name: str, first_value: Any, second_name: str, second_value: Any) -> Any:
    """Accept one legacy spelling only when it does not create ambiguity."""

    if second_value is None:
        return first_value
    if first_value not in (None, 0, "") and first_value != second_value:
        raise InstitutionQueryValidationError(f"{first_name} and {second_name} must match when both are supplied")
    return second_value


def _csv_content(rows: list[dict[str, Any]]) -> str:
    fieldnames = list(dict.fromkeys(key for row in rows for key in row))
    stream = StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: _csv_value(row.get(key)) for key in fieldnames})
    return "\ufeff" + stream.getvalue()


def _csv_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (date, datetime, Decimal)):
        return str(value)
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))
    return str(value)


def _safe_filename_token(value: str) -> str:
    return "".join(character if character.isalnum() or character in {"-", "_"} else "_" for character in value)[:96] or "latest"
