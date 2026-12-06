from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fund_holdings.institution_api import create_institution_router, institution_csv_response

# Reuse the published, temporary V2.2 sidecar fixture.  It is created under
# pytest's tmp_path and never touches the production DuckDB files.
from test_institution_queries import _published_sidecar, _queued_sidecar


@pytest.fixture
def institution_client(tmp_path: Path) -> tuple[TestClient, object]:
    config = _published_sidecar(tmp_path)
    app = FastAPI()
    app.include_router(create_institution_router(config))
    return TestClient(app), config


@pytest.fixture
def institution_queue_client(tmp_path: Path) -> tuple[TestClient, object]:
    config = _queued_sidecar(tmp_path)
    app = FastAPI()
    app.include_router(create_institution_router(config))
    return TestClient(app), config


def test_institution_routes_expose_dual_schema_versions_and_paginated_contract(
    institution_client: tuple[TestClient, object],
) -> None:
    client, _ = institution_client

    types = client.get("/api/v1/institution-types", params={"period": "2026Q1"})
    assert types.status_code == 200
    assert types.json()["base_schema_version"] == "2.1.0"
    assert types.json()["institution_schema_version"] == "2.2.0"

    institutions = client.get(
        "/api/v1/institutions",
        params={"period": "2026Q1", "q": "public", "page": 1, "page_size": 1},
    )
    assert institutions.status_code == 200
    payload = institutions.json()
    assert payload["page"] == 1
    assert payload["page_size"] == 1
    assert payload["total"] >= 1
    assert payload["items"][0]["institution_name"] == "Public Fund"


def test_institution_stock_route_resolves_six_digit_code_and_keeps_company_scope_semantics(
    institution_client: tuple[TestClient, object],
) -> None:
    client, _ = institution_client

    response = client.get(
        "/api/v1/stocks/600001/institutions",
        params={"period": "2026Q1", "page": 1, "page_size": 10},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["stock_header"]["stock_code"] == "600001.SH"
    assert payload["base_schema_version"] == "2.1.0"
    assert payload["institution_schema_version"] == "2.2.0"
    company_row = next(row for row in payload["items"] if row["disclosure_scope_family"] == "COMPANY_TOP10_TOTAL")
    assert company_row["lower_bound"] is True
    assert company_row["scope_comparable"] is False


def test_manager_and_vehicle_remain_distinct_and_manager_amount_is_not_allocated(
    institution_client: tuple[TestClient, object],
) -> None:
    client, _ = institution_client

    response = client.get("/api/v1/institutions", params={"period": "2026Q1", "count_unit": "manager"})
    assert response.status_code == 200
    rows = response.json()["items"]
    vehicle = next(row for row in rows if row["entity_kind"] == "VEHICLE" and row["institution_id"] == "public-1")
    manager = next(row for row in rows if row["entity_kind"] == "MANAGER" and row["institution_id"] == "MANAGER:public manager")
    assert vehicle["observed_market_value"] == 1300.0
    assert manager["observed_market_value"] is None
    assert manager["roles"] == ["MANAGER"]


def test_validation_is_safe_and_aliases_cannot_create_ambiguous_filters(
    institution_client: tuple[TestClient, object],
) -> None:
    client, _ = institution_client

    injection = client.get("/api/v1/stocks/600001.SH%3B%20DROP%20TABLE/institutions")
    assert injection.status_code == 422
    assert injection.json() == {
        "error": "invalid_institution_parameter",
        "detail": "stock_code must be six digits with optional .SH, .SZ, or .BJ",
    }

    conflict = client.get("/api/v1/institutions", params={"min_count": 1, "minimum_count": 2})
    assert conflict.status_code == 422
    assert conflict.json()["error"] == "invalid_institution_parameter"


def test_institution_csv_helper_is_additive_and_keeps_release_headers(
    institution_client: tuple[TestClient, object],
) -> None:
    _, config = institution_client

    response = institution_csv_response(config, view="institution", period="2026Q1", page_size=10)

    assert response.status_code == 200
    assert response.headers["x-base-schema-version"] == "2.1.0"
    assert response.headers["x-institution-schema-version"] == "2.2.0"
    assert response.body.startswith(b"\xef\xbb\xbf")
    assert b"institution_id" in response.body


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/institutions",
        "/api/v1/institution-quadrant",
        "/api/v1/stocks/600001/institutions",
    ],
)
@pytest.mark.parametrize("code", ["REVIEW_REQUIRED", "QUARANTINED", "UNCLASSIFIED"])
def test_authoritative_routes_reject_queue_status_quality_codes(
    institution_client: tuple[TestClient, object], path: str, code: str
) -> None:
    client, _ = institution_client

    response = client.get(path, params={"period": "2026Q1", "quality": code})

    assert response.status_code == 422
    payload = response.json()
    assert payload["error"] == "invalid_institution_parameter"
    assert "institution-quality" in payload["detail"]
    assert "queue_status" in payload["detail"]


def test_export_chain_shares_authoritative_quality_validation(
    institution_client: tuple[TestClient, object],
) -> None:
    _, config = institution_client

    for view in ("institution", "quadrant"):
        for code in ("REVIEW_REQUIRED", "QUARANTINED", "UNCLASSIFIED"):
            response = institution_csv_response(config, view=view, period="2026Q1", quality=code)
            assert response.status_code == 422
            assert json.loads(response.body)["error"] == "invalid_institution_parameter"

    publishable = institution_csv_response(config, view="institution", period="2026Q1", quality="PUBLISHABLE")
    assert publishable.status_code == 200
    assert publishable.headers["x-total-count"] == "2"
    assert publishable.body.startswith(b"\xef\xbb\xbf")


def test_institution_quality_route_filters_queue_by_queue_status(
    institution_queue_client: tuple[TestClient, object],
) -> None:
    client, _ = institution_queue_client

    default = client.get("/api/v1/institution-quality")
    assert default.status_code == 200
    default_payload = default.json()
    assert default_payload["review_required_count"] == 2
    assert default_payload["classification_queue"]["total"] == 2

    review = client.get("/api/v1/institution-quality", params={"queue_status": "REVIEW_REQUIRED"})
    assert review.status_code == 200
    review_payload = review.json()
    assert review_payload["queue_status"] == "REVIEW_REQUIRED"
    # Reconciliation: the queue endpoint total must match the review count.
    assert review_payload["classification_queue"]["total"] == review_payload["review_required_count"] == 2
    assert review_payload["classification_queue"]["applied_filters"]["counted_in_holdings_statistics"] is False

    quarantined = client.get("/api/v1/institution-quality", params={"queue_status": "QUARANTINED"})
    assert quarantined.status_code == 200
    assert quarantined.json()["classification_queue"]["total"] == 1

    unclassified = client.get("/api/v1/institution-quality", params={"queue_status": "UNCLASSIFIED"})
    assert unclassified.status_code == 200
    assert unclassified.json()["classification_queue"]["total"] == 1

    invalid = client.get("/api/v1/institution-quality", params={"queue_status": "PUBLISHABLE"})
    assert invalid.status_code == 422
    assert invalid.json()["error"] == "invalid_institution_parameter"


def test_publishable_quality_route_reconciles_across_views(
    institution_client: tuple[TestClient, object],
) -> None:
    client, _ = institution_client

    institutions = client.get("/api/v1/institutions", params={"period": "2026Q1", "quality": "PUBLISHABLE"})
    assert institutions.status_code == 200
    payload = institutions.json()
    assert payload["total"] == 2
    assert payload["applied_filters"]["quality"] == "PUBLISHABLE"
    assert {item["institution_id"] for item in payload["items"]} == {"public-1", "MANAGER:public manager"}

    quadrant = client.get("/api/v1/institution-quadrant", params={"period": "2026Q1", "quality": "PUBLISHABLE"})
    assert quadrant.status_code == 200
    assert quadrant.json()["total"] == 2
    for row in quadrant.json()["items"]:
        assert row["classification_quality"] in {"HIGH", "MEDIUM"}
        assert row["is_count_eligible"] is True

    stock = client.get("/api/v1/stocks/600001/institutions", params={"period": "2026Q1", "quality": "PUBLISHABLE"})
    assert stock.status_code == 200
    assert stock.json()["total"] == 1

    quality = client.get("/api/v1/institution-quality")
    assert quality.status_code == 200
    assert quality.json()["publishable_count"] == 3


def test_institution_types_route_lists_authoritative_qualities(
    institution_client: tuple[TestClient, object],
) -> None:
    client, _ = institution_client

    response = client.get("/api/v1/institution-types", params={"period": "2026Q1"})

    assert response.status_code == 200
    codes = [item["code"] for item in response.json()["meta"]["qualities"]]
    assert codes == ["PUBLISHABLE"]
