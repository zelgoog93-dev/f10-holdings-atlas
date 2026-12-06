from fund_holdings.normalization import (
    NORMALIZATION_CONTRACT_CASES,
    normalized_product_name,
    share_class,
)


def test_share_class_contract_cases() -> None:
    for raw_name, expected_name, expected_class in NORMALIZATION_CONTRACT_CASES:
        assert normalized_product_name(raw_name) == expected_name
        assert share_class(raw_name) == expected_class


def test_only_a_to_e_can_be_removed() -> None:
    assert normalized_product_name("示例产品F") == "示例产品F"
    assert normalized_product_name("示例产品Z") == "示例产品Z"
    assert normalized_product_name("示例产品 A类") == "示例产品"
