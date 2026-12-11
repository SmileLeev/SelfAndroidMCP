from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from models.product import Product, now_cn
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
            key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
            for key in ("delivery", "link")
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


def test_purchase_search_scans_later_pages_independent_of_result_limit() -> None:
    from models.product import ProductDetail
    from models.result import SearchParams
    from models.sku import SKU
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    class TwoPages(FakeAdapter):
        page = 1
        opened_refs: list[str | None]

        def __init__(self, xml: str) -> None:
            super().__init__(xml)
            self.opened_refs = []

        def get_product_list(self) -> list[Product]:
            candidates = [
                Product(
                    platform="taobao",
                    title="测试商品 A4",
                    product_id=str(self.page),
                    source_ref=f"offer-{self.page}",
                    shop_name=f"样本店{self.page}",
                    display_price=10,
                )
            ]
            if self.page == 1:
                candidates.insert(
                    0,
                    Product(
                        platform="taobao",
                        title="测试商品 A40",
                        product_id="distractor",
                        source_ref="distractor",
                        display_price=1,
                    ),
                )
            return candidates

        def open_product(self, product_ref: str | None) -> bool:
            self.opened_refs.append(product_ref)
            return super().open_product(product_ref)

        def scroll_next(self) -> bool:
            if self.page == 2:
                return False
            self.page += 1
            return True

        def get_product_detail(self) -> ProductDetail:
            return ProductDetail(
                platform="taobao",
                title="测试商品",
                product_id=str(self.page),
                shipping=0,
                product_url=f"https://example.com/{self.page}",
                specifications={"delivery_region": "测试地区"},
                purchase_evidence={
                    key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
                    for key in ("delivery", "link")
                },
            )

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="A4",
                    attributes={"规格": "A4"},
                    price=10,
                    price_verified=True,
                    selected=True,
                    available=self.page == 2,
                )
            ]

    adapter = TwoPages(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    case = CASES["A07"]["request"]
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="打印纸",
            limit=case["limit"],
            verify_limit=2,
            purchase=PurchaseRequirements(
                sku={"规格": "A4"},
                region="测试地区",
                max_pages=case["max_pages"],
                verify_per_page=1,
            ),
        )
    )
    (product,) = result.products
    assert product.product_id == "2"
    assert result.excluded[0].reason == "purchase:stock"
    assert adapter.opened_refs == ["offer-1", "offer-2"]
    assert result.purchase is not None
    assert result.purchase.coverage["taobao"].model_dump() == {
        "scanned": 3,
        "verify_attempts": 2,
        "stop_reason": "max_pages",
    }


def test_same_title_quotes_from_distinct_sellers_are_preserved() -> None:
    from services.deduplicator import Deduplicator

    case = CASES["A08"]
    products = [Product.model_validate(row) for row in case["observed"]]
    unique, duplicates = Deduplicator(exact_offers=True).deduplicate(products)
    assert len(unique) == case["expected"]["distinct_offers"]
    assert not duplicates


def test_purchase_deadline_preserves_observed_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    from models.result import SearchParams
    from services import search
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    clock = 0.0

    class SlowPage(FakeAdapter):
        def get_product_list(self) -> list[Product]:
            nonlocal clock
            clock = 2.0
            return super().get_product_list()

    monkeypatch.setattr(search.time, "monotonic", lambda: clock)
    adapter = SlowPage(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    result = service.search(
        SearchParams(
            platforms=["taobao", "jd"],
            keyword="打印纸",
            purchase=PurchaseRequirements(timeout_seconds=1),
        )
    )
    assert result.purchase is not None
    assert result.purchase.pending
    assert adapter.opened == 0
    assert result.purchase.coverage["taobao"].stop_reason == "time_budget"
    assert result.purchase.coverage["jd"].stop_reason == "time_budget"
    assert result.stats[1].status == "skipped"


def test_same_named_purchase_offers_survive_resume() -> None:
    from models.result import SearchParams
    from models.task import TaskContext, TaskStatus
    from storage.repository import purchase_offer_storage_id
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    service, repository, tasks = _service(adapter)
    params = SearchParams(
        platforms=["taobao"],
        keyword="打印纸",
        verify_sku=False,
        purchase=PurchaseRequirements(scan_limit=2),
    )
    task = TaskContext(
        platform="taobao",
        keyword=params.keyword,
        params=params.model_dump(mode="json"),
        status=TaskStatus.PAUSED,
        page=1,
    )
    for row in CASES["A08"]["observed"]:
        product = Product.model_validate(row)
        key = purchase_offer_storage_id(task.task_id, product)
        repository.upsert(product, record_id=key)
        task.collected_ids.append(key)
    tasks.save(task)

    result = service.resume(task.task_id)
    assert result.purchase is not None
    assert {item.product.shop_name for item in result.purchase.pending} == {"样本店甲", "样本店乙"}
    assert all(item.product.actual_price is None for item in result.purchase.pending)


def test_stale_price_or_link_requires_revalidation() -> None:
    from datetime import timedelta

    from services.recommendation import classify_purchase

    request = PurchaseRequirements(evidence_max_age_seconds=30)
    now = now_cn()
    evidence = {
        key: PurchaseEvidence(status="confirmed", checked_at=now)
        for key in ("identity", "sku", "stock", "delivery", "total", "link")
    }
    product = Product(
        platform="taobao",
        title="测试报价",
        product_url="https://example.com/item",
        actual_price=5,
        purchase_evidence=evidence,
    )
    for key in ("total", "link"):
        product.purchase_evidence[key].checked_at = now - timedelta(seconds=60)

    verified, result = classify_purchase([product], request, [])
    assert not verified
    assert result.pending[0].stale == ["link", "total"]

    product.purchase_evidence["link"] = PurchaseEvidence(status="rejected", checked_at=now)
    excluded = []
    verified, result = classify_purchase([product], request, excluded)
    assert not verified and not result.pending
    assert excluded[0].reason == "purchase:link"


def test_purchase_promotions_respect_eligibility_threshold_and_no_implicit_stacking() -> None:
    from datetime import timedelta

    from models.recommendation import PurchasePromotion
    from services.price_calculator import price_purchase_offer

    now = now_cn()
    promotions = [
        PurchasePromotion(
            label="会员价",
            kind="member_package_price",
            amount=Decimal("4"),
            eligible=None,
            checked_at=now,
        ),
        PurchasePromotion(
            label="满 15 减 4",
            kind="order_discount",
            amount=Decimal("4"),
            minimum_subtotal=Decimal("15"),
            eligible=True,
            checked_at=now,
        ),
        PurchasePromotion(
            label="满 21 减 10",
            kind="order_discount",
            amount=Decimal("10"),
            minimum_subtotal=Decimal("21"),
            eligible=True,
            checked_at=now,
        ),
        PurchasePromotion(
            label="独立券",
            kind="order_discount",
            amount=Decimal("3"),
            eligible=True,
            checked_at=now,
        ),
        PurchasePromotion(
            label="旧券",
            kind="order_discount",
            amount=Decimal("5"),
            eligible=True,
            checked_at=now - timedelta(hours=1),
        ),
    ]
    total, breakdown = price_purchase_offer(
        package_price=Decimal("10"),
        shipping=Decimal("2"),
        packages=2,
        package_quantity=500,
        request=PurchaseRequirements(unit="张"),
        promotions=promotions,
        now=now,
    )
    assert total == Decimal("18")
    assert breakdown.base_total == 22
    assert breakdown.applied_promotion == "满 15 减 4"
    assert breakdown.quantity == 1000
    assert breakdown.conditional_totals == {"会员价": 10, "旧券": 17}


def test_budget_requiring_unconfirmed_discount_stays_pending() -> None:
    from models.recommendation import PurchasePriceBreakdown
    from services.recommendation import classify_purchase

    product = Product(
        platform="taobao",
        title="优惠待确认",
        actual_price=20,
        product_url="https://example.com/item",
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
            for key in ("identity", "sku", "stock", "delivery", "link", "total")
        },
        purchase_price=PurchasePriceBreakdown(
            packages=1,
            quantity=1,
            unit=None,
            subtotal=20,
            shipping=0,
            base_total=20,
            conditional_totals={"会员价": 10},
        ),
    )
    excluded = []
    verified, result = classify_purchase([product], PurchaseRequirements(max_total=12), excluded)
    assert not verified and not excluded
    assert result.pending[0].missing == ["promotion_eligibility"]


def test_verified_alternatives_prefer_confirmed_service_only_at_equal_price() -> None:
    from datetime import timedelta

    from services.recommendation import classify_purchase

    now = now_cn()
    request = PurchaseRequirements(preferred_service_tags=["可退货"], evidence_max_age_seconds=30)
    required = ("identity", "sku", "stock", "delivery", "link", "total")
    offers = []
    for item_id, amount in (("a", 10), ("b", 10), ("c", 9), ("d", 11)):
        offers.append(
            Product(
                platform="taobao",
                title="测试商品",
                product_id=item_id,
                actual_price=amount,
                product_url=f"https://example.com/{item_id}",
                purchase_evidence={
                    key: PurchaseEvidence(status="confirmed", checked_at=now) for key in required
                },
            )
        )
    offers[0].purchase_evidence["preferred_service:可退货"] = PurchaseEvidence(
        status="confirmed", checked_at=now - timedelta(seconds=60)
    )
    for offer in (offers[1], offers[3]):
        offer.purchase_evidence["preferred_service:可退货"] = PurchaseEvidence(
            status="confirmed", checked_at=now
        )
    pending = Product(platform="taobao", title="待核候选", display_price=1)
    for sequence in (offers, list(reversed(offers))):
        verified, result = classify_purchase([pending, *sequence], request, [])
        assert [product.product_id for product in verified] == ["c", "b", "a", "d"]
        assert [choice.matching_preferences for choice in result.choices] == [
            [],
            ["可退货"],
            [],
            ["可退货"],
        ]
        assert result.choices[0].role == "lowest_verified_price"
        assert result.choices[1].role == "verified_alternative"
        assert "规格" in result.pending[0].checks["sku"]


def test_purchase_parser_does_not_infer_stock_or_price_from_detail() -> None:
    from adapters.taobao import TaobaoAdapter
    from core.ui_tree import parse_ui_tree
    from services.product_parser import ProductParser
    from services.sku_parser import SkuParser
    from tests.helpers import load_fixture

    profile = TaobaoAdapter.profile
    products = ProductParser(profile)
    skus = SkuParser(profile)
    xml = load_fixture("taobao_detail.xml")
    tree = parse_ui_tree(xml)
    detail = products.parse_detail(tree)
    assert detail.product_id == "123456"
    assert "link" not in detail.purchase_evidence
    assert products.extract_purchase_sku_price(tree) is None
    parsed, _ = skus.parse(tree, strict=True)
    assert parsed[0].selected is True
    assert parsed[0].available is None
    assert not parsed[0].price_verified

    tree = parse_ui_tree(xml.replace('selected="true"', 'selected="false"'))
    parsed, _ = skus.parse(tree, strict=True)
    assert not parsed


def test_purchase_parser_accepts_only_unambiguous_sku_fields() -> None:
    from adapters.taobao import TaobaoAdapter
    from core.ui_tree import parse_ui_tree
    from services.product_parser import ProductParser
    from services.sku_parser import SkuParser
    from tests.helpers import load_fixture

    profile = TaobaoAdapter.profile
    products = ProductParser(profile)
    skus = SkuParser(profile)
    xml = load_fixture("taobao_detail.xml").replace(
        "</hierarchy>",
        '<node text="缺货" resource-id="com.taobao.taobao:id/sku_stock" bounds="[0,930][10,940]" />'
        '<node text="¥18.90" resource-id="com.taobao.taobao:id/sku_price"'
        ' bounds="[0,940][10,950]" />'
        "</hierarchy>",
    )
    tree = parse_ui_tree(xml)
    parsed, _ = skus.parse(tree, price=products.extract_purchase_sku_price(tree), strict=True)
    (sku,) = parsed
    assert sku.available is False
    assert sku.price == 18.90
    assert sku.price_verified

    tree = parse_ui_tree(xml.replace('text="¥18.90"', 'text="会员价¥18.90"'))
    assert products.extract_purchase_sku_price(tree) is None
    tree = parse_ui_tree(xml.replace("item.taobao.com", "item.taobao.com.example.org"))
    assert products.parse_detail(tree).product_id is None


@pytest.mark.parametrize(
    ("package_label", "target_unit", "expected"),
    [
        ("500g", "kg", "1/2"),
        ("1.5L", "毫升", "1500"),
        ("500张", "张", "500"),
        ("500张×3包", "张", None),
        ("500ml", "kg", None),
    ],
)
def test_purchase_size_converts_only_compatible_units(
    package_label: str, target_unit: str, expected: str | None
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="pack", attributes={"包装量": package_label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == (Fraction(expected) if expected is not None else None)


def test_purchase_price_reports_total_quantity_and_unit_cost_after_rounding_packs() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import collect_purchase_evidence

    request = PurchaseRequirements(quantity=2, unit="kg", region="测试地区")
    detail = ProductDetail(
        platform="taobao",
        title="测试商品",
        product_id="1",
        shipping=2,
        specifications={"delivery_region": "测试地区", "available_packages": 3},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    product = Product(platform="taobao", title="测试商品", product_id="1")
    sku = SKU(
        sku_id="pack",
        attributes={"净含量": "750g"},
        selected=True,
        available=True,
        price=10,
        price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    assert product.actual_price == 32
    assert product.purchase_price is not None
    assert product.purchase_price.packages == 3
    assert product.purchase_price.quantity == 2.25
    assert product.purchase_price.unit == "kg"
    assert product.purchase_price.unit_price == 14.2222


def test_purchase_resume_keeps_verification_budget_after_later_page_failure() -> None:
    from models.product import ProductDetail
    from models.result import SearchParams
    from models.sku import SKU
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    class InterruptedPages(FakeAdapter):
        page = 1
        fail = True

        def search(self, keyword: str) -> bool:
            self.page = 1
            return super().search(keyword)

        def get_product_list(self) -> list[Product]:
            if self.page == 2 and self.fail:
                raise RuntimeError("timeout")
            return [
                Product(
                    platform="taobao",
                    title=f"测试报价{self.page}",
                    product_id=str(self.page),
                    source_ref=f"offer-{self.page}",
                )
            ]

        def scroll_next(self) -> bool:
            if self.page == 2:
                return False
            self.page = 2
            return True

        def get_product_detail(self) -> ProductDetail:
            return ProductDetail(
                platform="taobao",
                title="测试报价1",
                product_id="1",
                shipping=0,
                product_url="https://example.com/offer/1",
                specifications={"delivery_region": "测试地区"},
                purchase_evidence={
                    key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
                    for key in ("delivery", "link")
                },
            )

        def get_skus(self) -> list[SKU]:
            return [SKU(sku_id="a4", available=True, selected=True, price=10, price_verified=True)]

    adapter = InterruptedPages(load_fixture("taobao_list.xml"))
    service, _, tasks = _service(adapter)
    first = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="打印纸",
            verify_limit=1,
            purchase=PurchaseRequirements(region="测试地区"),
        )
    )
    assert [product.product_id for product in first.products] == ["1"]
    assert first.stats[0].status == "failed"
    task_id = first.stats[0].task_id
    assert task_id is not None
    assert tasks.load(task_id).purchase_verify_attempts == 1

    adapter.fail = False
    resumed = service.resume(task_id)
    assert [product.product_id for product in resumed.products] == ["1"]
    assert resumed.purchase is not None
    assert resumed.purchase.coverage["taobao"].verify_attempts == 1
    assert [offer.product.product_id for offer in resumed.purchase.pending] == ["2"]
    assert adapter.opened == 1


@pytest.mark.parametrize(
    ("status", "fee", "expected_status", "expected_fee"),
    [
        ("可配送", "运费：¥5.00", "confirmed", 5),
        ("可配送", "包邮", "confirmed", 0),
        ("可配送", "满99元包邮", "confirmed", None),
        ("不配送", "包邮", "rejected", None),
        ("配送状态加载中", "包邮", None, None),
    ],
)
def test_purchase_delivery_requires_explicit_region_status_and_shipping(
    status: str, fee: str, expected_status: str | None, expected_fee: float | None
) -> None:
    from adapters.taobao import TaobaoAdapter
    from core.ui_tree import parse_ui_tree
    from services.product_parser import ProductParser
    from tests.helpers import load_fixture

    panel = (
        '<node resource-id="com.taobao.taobao:id/delivery_panel" bounds="[0,930][100,990]">'
        '<node resource-id="com.taobao.taobao:id/delivery_region" text="测试地区"'
        ' bounds="[0,930][90,940]" />'
        f'<node resource-id="com.taobao.taobao:id/delivery_status" text="{status}"'
        ' bounds="[0,940][90,950]" />'
        f'<node resource-id="com.taobao.taobao:id/shipping_fee" text="{fee}"'
        ' bounds="[0,950][90,960]" /></node>'
    )
    xml = load_fixture("taobao_detail.xml").replace("</hierarchy>", panel + "</hierarchy>")
    parser = ProductParser(TaobaoAdapter.profile)
    detail = parser.parse_purchase_detail(parse_ui_tree(xml))
    evidence = detail.purchase_evidence.get("delivery")
    assert (evidence.status if evidence else None) == expected_status
    assert detail.shipping == expected_fee

    # A second conflicting delivery panel makes the screen ambiguous.
    if status == "可配送":
        conflict = panel.replace("可配送", "不配送").replace(
            "[0,930][100,990]", "[0,990][100,1090]"
        )
        detail = parser.parse_purchase_detail(
            parse_ui_tree(xml.replace("</hierarchy>", conflict + "</hierarchy>"))
        )
        assert "delivery" not in detail.purchase_evidence
        assert detail.shipping is None


def test_purchase_terms_distinguish_conflicting_services_and_expired_links() -> None:
    from adapters.taobao import TaobaoAdapter
    from core.ui_tree import parse_ui_tree
    from services.product_parser import ProductParser
    from services.recommendation import classify_purchase, collect_purchase_evidence
    from tests.helpers import load_fixture

    def field(name: str, value: str) -> str:
        return (
            f'<node resource-id="com.taobao.taobao:id/{name}" text="{value}"'
            ' bounds="[0,950][90,960]" />'
        )

    markup = "".join(
        [
            field("product_condition", "二手"),
            field("service_tag", "支持退货"),
            field("service_tag", "不支持退货"),
            field("service_tag", "不支持换货"),
            field("service_tag", "支持保修"),
            field("product_status", "商品已下架"),
        ]
    )
    xml = load_fixture("taobao_detail.xml").replace("</hierarchy>", markup + "</hierarchy>")
    parser = ProductParser(TaobaoAdapter.profile)
    detail = parser.parse_purchase_detail(parse_ui_tree(xml))
    assert detail.specifications["condition"] == "used"
    assert detail.service_tags == ["保修"]
    assert "service:退货" not in detail.purchase_evidence
    assert detail.purchase_evidence["service:换货"].status == "rejected"

    request = PurchaseRequirements(condition="new", service_tags=["换货"])
    product = Product(platform="taobao", title="测试商品", product_id="123456")
    collect_purchase_evidence(product, detail, [], request)
    excluded = []
    verified, result = classify_purchase([product], request, excluded)
    assert not verified and not result.pending
    assert excluded[0].reason == "purchase:link,condition,service:换货"

    conflict = xml.replace("</hierarchy>", field("product_status", "商品在售") + "</hierarchy>")
    conflicting_detail = parser.parse_purchase_detail(parse_ui_tree(conflict))
    assert "link" not in conflicting_detail.purchase_evidence


def test_missing_required_service_is_pending_with_specific_check() -> None:
    from services.recommendation import classify_purchase

    product = Product(platform="taobao", title="测试商品")
    _, result = classify_purchase([product], PurchaseRequirements(service_tags=["退货"]), [])
    assert result.pending[0].checks["service:退货"] == "核对售后条款是否提供「退货」"


def test_purchase_open_relocates_card_and_never_clicks_an_unmatched_reference() -> None:
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from tests.helpers import FakeDriver, load_fixture

    xml = load_fixture("taobao_list.xml")
    driver = FakeDriver(xml)
    controller = DeviceController(driver)
    adapter = TaobaoAdapter(controller, sleep=lambda _: None)
    product = adapter.get_product_list()[0]
    old_tree = controller.get_ui_tree(refresh=False)
    assert product.source_ref is not None
    old_center = old_tree.get(product.source_ref).center

    driver.xml = xml.replace("[0,220][540,900]", "[0,220][540,800]")
    assert adapter.open_purchase_product(product)
    assert driver.clicks[-1] != old_center

    driver.xml = xml.replace(product.title, "另一个不同规格的商品")
    assert not adapter.open_purchase_product(product)
    assert len(driver.clicks) == 1


@pytest.mark.parametrize(("opened_id", "expected"), [("123", "confirmed"), ("456", "rejected")])
def test_taobao_purchase_link_reopens_and_compares_product_id(opened_id, expected) -> None:
    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent, parse_foreground_intent
    from core.device import DeviceController
    from tests.helpers import FakeDriver, load_fixture

    url = "https://e.tb.cn/h.TestLink?tk=test"
    activity = "com.taobao.taobao/com.taobao.android.detail.alittdetail.TTDetailActivity"
    original = parse_foreground_intent(f"""
      topResumedActivity=ActivityRecord{{old u0 {activity}}} t2}}
      * Hist #2: ActivityRecord{{other u0 {activity}}} t2}}
        Intent {{ dat=http://item.taobao.com/item.htm?id=999 }}
      * Hist #1: ActivityRecord{{old u0 {activity}}} t2}}
        Intent {{ dat=http://item.taobao.com/item.htm?id=123 }}
    """)
    assert original is not None

    class LinkDriver(FakeDriver):
        current = original

        def foreground_intent(self) -> ActivityIntent | None:
            return self.current

        def view_uri(self, package_name: str, uri: str) -> bool:
            assert (package_name, uri) == ("com.taobao.taobao", url)
            self.current = ActivityIntent(
                "reopened", package_name, activity.split("/")[1],
                f"http://item.taobao.com/item.htm?id={opened_id}",
            )
            return True

        def press_back(self) -> None:
            super().press_back()
            self.current = original

    fixture = load_fixture("taobao_detail.xml")
    fixture = fixture.replace("https://item.taobao.com/item.htm?id=123456", url)
    driver = LinkDriver(fixture)
    adapter = TaobaoAdapter(DeviceController(driver), sleep=lambda _: None)
    assert not adapter._allowed_product_url("https://e.tb.cn.example.org/h.TestLink")
    assert not adapter._allowed_product_url("https://e.tb.cn@outside.example/h.TestLink")
    detail = adapter.get_purchase_detail()
    assert detail.product_id == "123"
    assert detail.product_url == url
    assert detail.purchase_evidence["link"].status == expected
    assert driver.current == original
    assert driver.back_count == 1


def test_ocr_listing_without_id_requires_matching_title_and_verified_link() -> None:
    from models.product import ProductDetail
    from services.recommendation import collect_purchase_evidence

    product = Product(
        platform="taobao", title="：打印纸 晨光A4复印打印纸70g500张",
        data_source="ocr", source_ref="ocr:100,300",
    )
    detail = ProductDetail(platform="taobao", title="晨光A4复印打印纸70g500张办公用纸",
                           product_id="123")
    request = PurchaseRequirements()
    collect_purchase_evidence(product, detail, [], request)
    assert "identity" not in product.purchase_evidence

    detail.purchase_evidence["link"] = PurchaseEvidence(status="confirmed", checked_at=now_cn())
    collect_purchase_evidence(product, detail, [], request)
    assert product.purchase_evidence["identity"].status == "confirmed"

    detail.title = "晨光A4复印打印纸80g500张办公用纸"
    collect_purchase_evidence(product, detail, [], request)
    assert "identity" not in product.purchase_evidence
