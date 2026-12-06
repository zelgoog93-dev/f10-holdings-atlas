from __future__ import annotations

import inspect

from fund_holdings import institution_builder


def test_public_product_dimension_prevents_product_grain_many_to_many_join() -> None:
    authority_source = inspect.getsource(institution_builder._create_public_authority)
    dimension_source = inspect.getsource(institution_builder._materialize_dimensions)

    assert "CREATE TABLE staging.v21_public_product" in authority_source
    assert "staging.v21_public_source s ON p.vehicle_id = s.product_id" not in dimension_source
    assert "staging.v21_public_source s ON p.entity_id = s.product_id" not in dimension_source
    assert "staging.v21_public_product s ON p.vehicle_id = s.product_id" in dimension_source


def test_duckdb_limits_are_applied_before_attaching_the_base() -> None:
    build_source = inspect.getsource(institution_builder.build_institution_sidecar)

    assert build_source.index("_set_duckdb_limits") < build_source.index("ATTACH")
