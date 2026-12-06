import duckdb
from fund_holdings.normalization import product_identity_sql


def test_unidentified_q2_shares_are_isolated_but_known_classes_still_share_identity() -> None:
    expression = product_identity_sql("company", "name", "share_code", "period::DATE")
    with duckdb.connect() as connection:
        rows = connection.execute(f"""
            SELECT share_code, {expression} AS product_id FROM (VALUES
                ('Q2-unknown-A', NULL, '', '2026-06-30'),
                ('Q2-unknown-B', NULL, '', '2026-06-30'),
                ('known-A', 'Manager', 'Canonical Fund', '2026-06-30'),
                ('known-C', 'Manager', 'Canonical Fund', '2026-06-30'),
                ('Q1-unknown-A', NULL, '', '2026-03-31'),
                ('Q1-unknown-B', NULL, '', '2026-03-31')
            ) AS shares(share_code, company, name, period)
        """).fetchall()
    identities = dict(rows)
    assert identities['Q2-unknown-A'] != identities['Q2-unknown-B']
    assert identities['known-A'] == identities['known-C']
    assert identities['Q1-unknown-A'] == identities['Q1-unknown-B']
