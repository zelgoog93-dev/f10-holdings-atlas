"""Read-only FastAPI application for the published fund-holdings V2 data."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

from .export import export_filtered
from .f10q2_queries import get_f10_q2_overview, get_f10_q2_stock
from .queries import (
    DEFAULT_PAGE_SIZE,
    QueryError,
    get_filter_facets,
    get_fund,
    get_industry,
    get_meta,
    get_quality,
    get_quadrant,
    get_stock,
)
from .stock_search import search_stocks


LOCAL_ORIGIN_REGEX = r"^https?://(127\.0\.0\.1|localhost)(?::\d+)?$"

def create_app(config: Any, *, institution_config: Any | None = None) -> Any:
    """Create the API app from the already-validated CLI configuration.

    FastAPI is imported here rather than at module import time, so non-server
    commands can use the query and CSV helpers without the optional dependency.
    """

    if getattr(config, "bind_host", "127.0.0.1") != "127.0.0.1":
        raise ValueError("fund_holdings API may bind only to 127.0.0.1")
    try:
        from fastapi import APIRouter, FastAPI, Query, Response
        from fastapi.middleware.cors import CORSMiddleware
        from fastapi.responses import JSONResponse
        from fastapi.staticfiles import StaticFiles
    except ModuleNotFoundError as exc:  # pragma: no cover - optional dependency boundary
        raise RuntimeError("serve requires the optional FastAPI dependency") from exc

    app = FastAPI(
        title="A股基金与机构持仓 Q1" if institution_config is not None else "基金持仓 Q1",
        version="2.2.0" if institution_config is not None else "2.1.0",
        docs_url=None,
        redoc_url=None,
    )
    app.state.fund_holdings_config = config
    app.state.institution_config = institution_config
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=LOCAL_ORIGIN_REGEX,
        allow_credentials=False,
        allow_methods=["GET"],
        allow_headers=["Accept", "Content-Type"],
    )

    @app.exception_handler(QueryError)
    async def query_error_handler(_: Any, exc: QueryError) -> Any:
        return JSONResponse(status_code=exc.status_code, content={"error": exc.code, "detail": str(exc)})

    router = APIRouter(prefix="/api/v1")

    @router.get("/meta")
    def meta() -> dict[str, Any]:
        return get_meta(config)

    @router.get("/stock-search")
    def stock_search(q: str, limit: int = 20) -> dict[str, Any]:
        return search_stocks(config, q, limit=limit)

    @router.get("/f10/q2/overview")
    def f10_q2_overview() -> dict[str, Any]:
        return get_f10_q2_overview(config)

    @router.get("/f10/q2/stocks/{stock_code}")
    def f10_q2_stock(stock_code: str, holder_limit: int = 50) -> dict[str, Any]:
        return get_f10_q2_stock(config, stock_code, holder_limit=holder_limit)

    @router.get("/facets")
    def facets(
        period: str | None = None,
        industry: str | None = None,
        concept: str | None = None,
    ) -> dict[str, Any]:
        return get_filter_facets(config, period=period, industry=industry, concept=concept)

    @router.get("/quadrant")
    def quadrant(
        period: str | None = None,
        entity: str = Query("stock"),
        count_unit: str = Query("product"),
        industry: str | None = None,
        concept: str | None = None,
        quality: str | None = None,
        min_fund_count: int | None = None,
        watch_pool: bool | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        order: str = "x_desc",
    ) -> dict[str, Any]:
        return get_quadrant(
            config,
            period=period,
            entity=entity,
            count_unit=count_unit,
            industry=industry,
            concept=concept,
            quality=quality,
            min_fund_count=min_fund_count,
            watch_pool=watch_pool,
            page=page,
            page_size=page_size,
            order=order,
        ).as_dict()

    @router.get("/stocks/{stock_code}")
    def stock(
        stock_code: str,
        period: str | None = None,
        count_unit: str = "product",
        quality: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        order: str = "period_desc",
    ) -> dict[str, Any]:
        return get_stock(
            config,
            stock_code,
            period=period,
            count_unit=count_unit,
            quality=quality,
            page=page,
            page_size=page_size,
            order=order,
        )

    @router.get("/industries/{industry_name}")
    def industry(
        industry_name: str,
        period: str | None = None,
        count_unit: str = "product",
        concept: str | None = None,
        quality: str | None = None,
        min_fund_count: int | None = None,
        watch_pool: bool | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        order: str = "period_desc",
    ) -> dict[str, Any]:
        return get_industry(
            config,
            industry_name,
            period=period,
            count_unit=count_unit,
            concept=concept,
            quality=quality,
            min_fund_count=min_fund_count,
            watch_pool=watch_pool,
            page=page,
            page_size=page_size,
            order=order,
        )

    @router.get("/funds/{product_id}")
    def fund(
        product_id: str,
        period: str | None = None,
        count_unit: str = "product",
        quality: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        order: str = "period_desc",
    ) -> dict[str, Any]:
        return get_fund(
            config,
            product_id,
            period=period,
            count_unit=count_unit,
            quality=quality,
            page=page,
            page_size=page_size,
            order=order,
        )

    @router.get("/quality")
    def quality_summary(
        period: str | None = None,
        quality: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        order: str = "period_desc",
    ) -> dict[str, Any]:
        return get_quality(
            config,
            period=period,
            quality=quality,
            page=page,
            page_size=page_size,
            order=order,
        )

    @router.get("/export")
    def export(
        view: str | None = None,
        period: str | None = None,
        entity: str = "stock",
        count_unit: str | None = None,
        industry: str | None = None,
        concept: str | None = None,
        quality: str | None = None,
        min_fund_count: int | None = None,
        min_count: int | None = None,
        institution_class: str | None = Query(None, alias="class"),
        disclosure_scope_family: str | None = None,
        watch_pool: bool | None = None,
        order: str = "x_desc",
    ) -> Any:
        if view in {"institution", "quadrant"}:
            if institution_config is None:
                return JSONResponse(
                    status_code=404,
                    content={"error": "institution_view_unavailable", "detail": "Institution V2.2 is not mounted."},
                )
            from .institution_api import institution_csv_response

            return institution_csv_response(
                institution_config,
                view=view,
                period=period,
                institution_class=institution_class,
                disclosure_scope_family=disclosure_scope_family,
                count_unit=count_unit,
                min_count=min_count if min_count is not None else (min_fund_count or 0),
                quality=quality,
                industry=industry,
                concept=concept,
            )
        if view is not None:
            return JSONResponse(
                status_code=422,
                content={"error": "invalid_export_view", "detail": "view must be institution or quadrant"},
            )
        result = export_filtered(
            config,
            period=period,
            entity=entity,
            count_unit=count_unit or "product",
            industry=industry,
            concept=concept,
            quality=quality,
            min_fund_count=min_fund_count,
            watch_pool=watch_pool,
            order=order,
        )
        release_meta = get_meta(config)
        return Response(
            content=result.content,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": (
                    "attachment; filename=fund_holdings_export.csv; "
                    f"filename*=UTF-8''{quote(result.filename)}"
                ),
                "X-Total-Count": str(result.total),
                "X-Release-Status": str(release_meta.get("release_status") or ""),
                "X-Is-Provisional": str(bool(release_meta.get("is_provisional"))).lower(),
            },
        )

    app.include_router(router)
    if institution_config is not None:
        from .institution_api import register_institution_api

        register_institution_api(app, institution_config)
    dashboard_path = getattr(config, "dashboard_dist_path", None)
    if dashboard_path is not None:
        dashboard_dir = Path(dashboard_path)
        if (dashboard_dir / "index.html").is_file():
            app.mount("/", StaticFiles(directory=str(dashboard_dir), html=True), name="dashboard")
    return app
