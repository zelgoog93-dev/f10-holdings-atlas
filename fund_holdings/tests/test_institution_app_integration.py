from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from fund_holdings.api import create_app

from test_institution_queries import _published_sidecar


def _base_app_config(tmp_path: Path) -> object:
    return SimpleNamespace(
        bind_host="127.0.0.1",
        dashboard_dist_path=tmp_path / "missing-dashboard",
    )


def test_parent_app_mounts_additive_institution_routes(tmp_path: Path) -> None:
    institution_config = _published_sidecar(tmp_path)
    client = TestClient(
        create_app(_base_app_config(tmp_path), institution_config=institution_config)
    )

    response = client.get("/api/v1/institution-types", params={"period": "2026Q1"})

    assert response.status_code == 200
    assert response.json()["institution_schema_version"] == "2.2.0"


def test_parent_export_dispatches_institution_csv_without_changing_base_route(tmp_path: Path) -> None:
    institution_config = _published_sidecar(tmp_path)
    client = TestClient(
        create_app(_base_app_config(tmp_path), institution_config=institution_config)
    )

    response = client.get(
        "/api/v1/export",
        params={"view": "institution", "period": "2026Q1", "count_unit": "vehicle"},
    )

    assert response.status_code == 200
    assert response.headers["x-institution-schema-version"] == "2.2.0"
    assert response.content.startswith(b"\xef\xbb\xbf")


def test_parent_export_fails_closed_when_institution_sidecar_is_not_mounted(tmp_path: Path) -> None:
    client = TestClient(create_app(_base_app_config(tmp_path)))

    response = client.get("/api/v1/export", params={"view": "institution"})

    assert response.status_code == 404
    assert response.json()["error"] == "institution_view_unavailable"
