from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from models.product import Product
from models.recommendation import PurchaseEvidence, PurchaseRequirements
from services.price_calculator import calculate_actual_price, calculate_purchase_total

FIXTURE = Path(__file__).parent / "fixtures" / "recommendation_quality.json"
CASES = {case["id"]: case for case in json.loads(FIXTURE.read_text())["cases"]}


@pytest.mark.parametrize("case_id", ["A04", "A06"])
def test_documented_legacy_price_baseline(case_id: str) -> None:
    case = CASES[case_id]
    fields = {key: value for key, value in case["observed"].items() if key != "member_eligible"}
    result = calculate_actual_price(**fields)
    assert result.model_dump(include=set(case["baseline"])) == case["baseline"]


def test_purchase_total_requires_shipping_and_rounds_up_packages() -> None:
    case = CASES["A02"]
    result = calculate_purchase_total(
        package_price=Decimal(case["observed"]["sku_price"]),
        shipping=Decimal(case["observed"]["shipping"]),
        requested_quantity=case["request"]["quantity"],
        package_quantity=case["observed"]["package_quantity"],
    )
    assert result == (case["expected"]["packages"], Decimal(case["expected"]["total"]))

    assert calculate_purchase_total(
        package_price=Decimal("10"), shipping=None, requested_quantity=1, package_quantity=1
    ) is None


def test_purchase_contract_preserves_legacy_products() -> None:
    product = Product(platform="taobao", title="测试商品")
    assert "purchase_evidence" not in product.model_dump()
    assert PurchaseRequirements().quantity == 1

    product.purchase_evidence["shipping"] = PurchaseEvidence(status="unknown")
    assert Product.model_validate_json(product.model_dump_json()) == product
    with pytest.raises(ValidationError):
        PurchaseRequirements(quantity=0)
