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

    assert (
        calculate_purchase_total(
            package_price=Decimal("10"), shipping=None, requested_quantity=1, package_quantity=1
        )
        is None
    )


def test_purchase_contract_preserves_legacy_products() -> None:
    product = Product(platform="taobao", title="测试商品")
    assert "purchase_evidence" not in product.model_dump()
    assert PurchaseRequirements().quantity == 1

    product.purchase_evidence["shipping"] = PurchaseEvidence(status="unknown")
    assert Product.model_validate_json(product.model_dump_json()) == product
    with pytest.raises(ValidationError):
        PurchaseRequirements(quantity=0)


def test_purchase_search_separates_unverified_offers_from_legacy_results() -> None:
    from models.result import SearchParams
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    params = SearchParams(platforms=["taobao"], keyword="打印纸", limit=1)
    result = service.search(params)
    assert result.products[0].price_verified
    assert result.purchase is None

    result = service.search(
        params.model_copy(
            update={"purchase": PurchaseRequirements(sku={"规格": "A4"}, region="测试地区")}
        )
    )
    assert not result.products
    assert result.purchase is not None
    (candidate,) = result.purchase.pending
    assert "stock" not in candidate.missing
    assert {"identity", "delivery", "link", "total"} <= set(candidate.missing)
    assert candidate.product.actual_price is None


def test_verified_offer_and_wrong_product_use_detail_evidence() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(sku={"规格": "A4"}, region="测试地区", max_total=12)
    detail = ProductDetail(
        platform="taobao",
        title="测试商品",
        product_id="1",
        shipping=2,
        product_url="https://example.com/item/1",
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed") for key in ("delivery", "link")
        },
    )
    sku = SKU(
        sku_id="1",
        attributes={"规格": "A4"},
        selected=True,
        available=True,
        price=10,
        price_verified=True,
    )
    matching = Product(platform="taobao", title="匹配商品", product_id="1")
    mismatch = Product(platform="taobao", title="错卡商品", product_id="2")
    for product in (matching, mismatch):
        collect_purchase_evidence(product, detail, [sku], request)
    excluded = []
    verified, result = classify_purchase([mismatch, matching], request, excluded)
    assert verified == [matching]
    assert matching.actual_price == 12
    assert result.status == "verified"
    assert excluded[0].reason == "purchase:identity"
