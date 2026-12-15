from __future__ import annotations

import pytest

from core.device import DeviceController
from models.product import Product, ProductDetail, now_cn
from models.result import SearchParams
from models.sku import SKU
from services.price_calculator import calculate_actual_price
from services.product_parser import PlatformProfile, ProductParser
from services.search import SearchService
from storage.database import Database
from storage.repository import ProductRepository, TaskRepository
from tests.helpers import FakeDriver, load_fixture

PROFILE = PlatformProfile(platform="taobao", package_name="com.taobao.taobao")

MANUAL_XML = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node class="android.widget.TextView" text="请输入验证码" bounds="[0,0][500,100]" />
</hierarchy>"""


class FakeAdapter:
    platform = "taobao"
    profile = PROFILE

    def __init__(self, xml: str) -> None:
        self.driver = FakeDriver(xml)
        self.device = DeviceController(self.driver)
        self.parser = ProductParser(PROFILE)
        self.launched = False
        self.opened = 0
        self.keyword = None

    def launch(self) -> bool:
        self.launched = True
        return True

    def search(self, keyword: str) -> bool:
        self.keyword = keyword
        return True

    def apply_filters(self, filters: dict) -> None:
        return None

    def get_product_list(self) -> list:
        return self.parser.parse_list(self.device.get_ui_tree())[0]

    def scroll_next(self) -> bool:
        return False

    def open_product(self, product_ref: str | None) -> bool:
        self.opened += 1
        return True

    def get_product_detail(self) -> ProductDetail:
        return ProductDetail(
            platform="taobao",
            title=f"A4打印纸 80g 2500张 整箱办公用纸 #{self.opened}",
            display_price=79.9,
            original_price=99.9,
            shop_name="示例旗舰店",
            product_url="https://item.taobao.com/item.htm?id=1",
            confidence=0.9,
            collected_at=now_cn(),
        )

    def get_skus(self) -> list[SKU]:
        return [
            SKU(
                sku_id="sku1",
                attributes={"规格": "A4", "数量": "2500张"},
                price=79.9,
                available=True,
                selected=True,
            )
        ]

    def open_purchase_product(self, product: Product) -> bool:
        return self.open_product(product.source_ref)

    def get_purchase_detail(self) -> ProductDetail:
        return self.get_product_detail()

    def get_purchase_skus(self) -> list[SKU]:
        return self.get_skus()

    def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
        return self.get_purchase_detail(), self.get_purchase_skus()

    def get_actual_price(self, sku: SKU, shipping: float | None = None):
        return calculate_actual_price(
            display_price=sku.price, sku_price=sku.price, shipping=shipping
        )

    def back_to_list(self) -> None:
        return None

    def recover(self) -> None:
        return None


class ResumableAdapter(FakeAdapter):
    """首次运行在第二页失败，用于验证断点续采。"""

    def __init__(self) -> None:
        super().__init__(load_fixture("taobao_list.xml"))
        self.calls = 0
        self.failing = True

    def get_product_list(self) -> list:
        self.calls += 1
        if self.failing and self.calls >= 2:
            raise RuntimeError("timeout")
        return super().get_product_list()

    def scroll_next(self) -> bool:
        return self.failing


def _service(adapter: FakeAdapter) -> tuple[SearchService, ProductRepository, TaskRepository]:
    database = Database(":memory:")
    products = ProductRepository(database)
    tasks = TaskRepository(database)
    service = SearchService(
        adapters={"taobao": adapter},  # type: ignore[dict-item]
        repository=products,
        task_repository=tasks,
        sleep=lambda _: None,
    )
    return service, products, tasks


def test_search_verifies_and_persists() -> None:
    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    service, products_repo, _ = _service(adapter)

    result = service.search(
        SearchParams(platforms=["taobao"], keyword="A4打印纸", limit=10, verify_limit=10)
    )

    assert adapter.launched is True
    assert adapter.keyword == "A4打印纸"
    assert len(result.products) == 2
    assert all(product.price_verified for product in result.products)
    assert result.products[0].actual_price == 79.9
    assert result.stats[0].status == "completed"
    assert result.stats[0].perception == {"accessibility": 2}
    assert products_repo.count() == 2


class ManualVerifyAdapter(FakeAdapter):
    def get_product_detail(self) -> ProductDetail:
        raise RuntimeError("检测到验证码")


def test_manual_verification_aborts_platform() -> None:
    adapter = ManualVerifyAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)

    result = service.search(
        SearchParams(platforms=["taobao"], keyword="A4打印纸", limit=10, verify_limit=10)
    )

    assert result.stats[0].status == "manual_required"
    assert result.products == []


class ManualThenOkAdapter(FakeAdapter):
    """首次核价触发验证码，人工处理后再次运行可续采完成。"""

    def __init__(self) -> None:
        super().__init__(load_fixture("taobao_list.xml"))
        self.captcha = True

    def get_product_detail(self) -> ProductDetail:
        if self.captcha:
            raise RuntimeError("检测到验证码")
        return super().get_product_detail()


def test_manual_takeover_can_resume_after_user_action() -> None:
    adapter = ManualThenOkAdapter()
    service, _, tasks = _service(adapter)

    failed = service.search(
        SearchParams(platforms=["taobao"], keyword="A4打印纸", limit=10, verify_limit=10)
    )
    assert failed.stats[0].status == "manual_required"
    assert "resumeSearch" in (failed.stats[0].error or "")

    context = tasks.list_all()[0]
    assert context.status.value == "manual_required"

    adapter.captcha = False
    resumed = service.resume(context.task_id)

    assert resumed.stats[0].status == "completed"
    assert len(resumed.products) == 2


def test_purchase_manual_takeover_labels_remaining_candidates() -> None:
    from models.recommendation import PurchaseRequirements

    class CaptchaOnDetail(FakeAdapter):
        def read_purchase_offer(self):
            raise RuntimeError("检测到验证码")

    service, _, _ = _service(CaptchaOnDetail(load_fixture("taobao_list.xml")))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            limit=2,
            verify_limit=2,
            purchase=PurchaseRequirements(region="测试地区"),
        )
    )

    assert result.stats[0].status == "manual_required"
    assert result.purchase is not None
    stages = sorted(item.verification_stage or "" for item in result.purchase.pending)
    assert stages == ["manual_required", "reading_detail"]
    (remaining,) = [
        item for item in result.purchase.pending
        if item.verification_stage == "manual_required"
    ]
    assert "resumeSearch" in (remaining.next_action or "")
    # 列表卡片没有可回验链接时，候选级兜底只能是重新检索，不能指向 verifyPrice。
    assert "重新检索" in (remaining.next_action or "")
    assert "verifyPrice" not in (remaining.next_action or "")
    assert "本轮未进入核价" not in (remaining.next_action or "")
    assert "人工完成平台验证" in (result.purchase.next_action or "")


def test_purchase_manual_takeover_points_at_resume_instead_of_retry() -> None:
    from models.recommendation import PurchaseRequirements

    class CaptchaOnDetail(FakeAdapter):
        def read_purchase_offer(self):
            raise RuntimeError("检测到验证码")

    service, _, _ = _service(CaptchaOnDetail(load_fixture("taobao_list.xml")))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            limit=1,
            verify_limit=1,
            purchase=PurchaseRequirements(region="测试地区"),
        )
    )

    assert result.stats[0].status == "manual_required"
    assert result.purchase is not None
    (pending,) = result.purchase.pending
    assert pending.verification_stage == "reading_detail"
    assert "resumeSearch" in (pending.next_action or "")
    assert "验证码" in (pending.next_action or "")
    assert "重新检索" in (pending.next_action or "")
    assert "verifyPrice" not in (pending.next_action or "")
    assert "resumeSearch" in (result.purchase.next_action or "")


def test_manual_resume_preserves_a_verified_current_results_page() -> None:
    class Adapter(ManualThenOkAdapter):
        search_calls = 0

        def search(self, keyword):
            self.search_calls += 1
            return super().search(keyword)

        def has_search_results(self, keyword):
            return not self.captcha and keyword == "A4打印纸"

    adapter = Adapter()
    service, _, tasks = _service(adapter)
    service.search(SearchParams(platforms=["taobao"], keyword="A4打印纸"))
    task = tasks.list_all()[0]
    assert task.status.value == "manual_required"
    adapter.captcha = False

    result = service.resume(task.task_id)
    assert result.stats[0].status == "completed"
    assert adapter.search_calls == 1


@pytest.mark.parametrize(("status", "option_prefix", "matched"), [
    ("confirmed", None, True),
    ("rejected", None, True),
    ("confirmed", "多品牌RTX3060 12G随机发货", True),
    ("confirmed", "多品牌RTX3060 12G随机发货", False),
])
def test_purchase_identity_recheck_receives_original_list_card(status, option_prefix, matched):
    from models.recommendation import PurchaseEvidence, PurchaseRequirements

    class Adapter(FakeAdapter):
        returned = False

        def get_product_list(self):
            return [Product(platform="taobao", title="二手RTX3060 12G随机发货",
                            display_price=2080, source_ref="ocr:90,100", data_source="ocr")]

        def read_purchase_offer(self):
            when = now_cn()
            detail = ProductDetail(
                platform="taobao", title="多型号显卡商品详情", product_id="123",
                product_url="https://item.taobao.com/item.htm?id=123", shipping=0,
                specifications={"delivery_region": "上海市浦东新区"},
                purchase_evidence={
                    key: PurchaseEvidence(status="confirmed", checked_at=when)
                    for key in ("link", "delivery")
                },
            )
            sku = SKU(
                sku_id="3060-12g", attributes={"型号": "RTX 3060", "显存": "12GB"},
                selected=True, available=True, price=2080, price_verified=True,
            )
            return detail, [sku]

        def read_targeted_purchase_offer(self, prefix):
            assert prefix == option_prefix
            detail, skus = self.read_purchase_offer()
            skus[0].sku_id = (
                "多品牌 RTX3060 12G 随机发货 ¥2080" if matched else
                "七彩虹RTX3060 12G双风扇"
            )
            return detail, skus

        def back_to_list(self):
            self.returned = True

        def recheck_purchase_identity(self, listed, expected):
            assert self.returned and listed.product_url is None and expected == "123"
            assert listed.source_ref == "ocr:90,100"
            return PurchaseEvidence(status=status, checked_at=now_cn())

    service, _, _ = _service(Adapter("<hierarchy />"))
    result = service.search(SearchParams(
        platforms=["taobao"], keyword="RTX3060",
        purchase=PurchaseRequirements(
            sku={"型号": "RTX 3060", "显存": "12GB"}, region="上海市浦东新区",
            sku_option_prefix=option_prefix,
        ),
    ))
    if not matched:
        assert not result.products and result.purchase.pending[0].product.actual_price is None
        assert "sku" in result.purchase.pending[0].missing
        assert option_prefix in result.purchase.pending[0].checks["sku"]
    elif status == "confirmed":
        assert len(result.products) == 1 and result.products[0].actual_price == 2080
        assert result.products[0].price_verified
        assert result.purchase is not None
        assert result.purchase.choices[0].product_id == "123"
        assert result.products[0].specifications["verified_sku_attributes"] == {
            "型号": "RTX 3060", "显存": "12GB",
        }
        assert result.stats[0].verified == 1 and result.stats[0].excluded == 0
    else:
        assert not result.products
        assert result.stats[0].verified == 0 and result.stats[0].excluded == 1


def test_search_applies_price_filter_locally() -> None:
    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)

    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            filters={"price_max": 50},
            limit=10,
        )
    )

    assert result.products == []
    assert len(result.excluded) == 2
    assert all(item.reason == "price_above_max" for item in result.excluded)


class VerifiedPriceAdapter(FakeAdapter):
    """列表展示价与核价后的实际价方向相反，用于验证筛选时机。"""

    def __init__(self) -> None:
        super().__init__(load_fixture("taobao_list.xml"))
        self.current_ref: str | None = None

    def get_product_list(self) -> list[Product]:
        return [
            Product(
                platform="taobao",
                title="A4打印纸 80g 券后低价",
                display_price=120,
                source_ref="coupon",
            ),
            Product(
                platform="taobao",
                title="A4打印纸 80g 展示低价",
                display_price=80,
                source_ref="display",
            ),
        ]

    def open_product(self, product_ref: str | None) -> bool:
        self.current_ref = product_ref
        return super().open_product(product_ref)

    def get_product_detail(self) -> ProductDetail:
        price = 80 if self.current_ref == "coupon" else 120
        return ProductDetail(
            platform="taobao",
            title=f"A4打印纸 80g #{self.current_ref}",
            display_price=price,
            shop_name="示例旗舰店",
            product_url=f"https://item.taobao.com/item.htm?id={self.current_ref}",
            confidence=0.9,
            collected_at=now_cn(),
        )

    def get_skus(self) -> list[SKU]:
        price = 80 if self.current_ref == "coupon" else 120
        return [
            SKU(
                sku_id="sku1",
                attributes={"规格": "A4", "数量": "2500张"},
                price=price,
                available=True,
                selected=True,
            )
        ]


def test_price_filter_uses_verified_price() -> None:
    adapter = VerifiedPriceAdapter()
    service, _, _ = _service(adapter)

    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            filters={"price_max": 100},
            limit=10,
            verify_limit=10,
        )
    )

    assert [product.actual_price for product in result.products] == [80]
    assert [item.reason for item in result.excluded] == ["price_above_max"]


def _verified_offer_adapter(offers):
    """列表展示价或品牌与详情核价结果方向相反的采购适配器。"""

    class Adapter(FakeAdapter):
        current_ref: str | None = None

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    platform="taobao",
                    title=title,
                    display_price=display,
                    product_id=product_id,
                    source_ref=product_id,
                )
                for product_id, title, display, _, _ in offers
            ]

        def open_product(self, product_ref: str | None) -> bool:
            self.current_ref = product_ref
            return super().open_product(product_ref)

        def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
            from models.recommendation import PurchaseEvidence

            product_id, title, _, price, brand = next(
                offer for offer in offers if offer[0] == self.current_ref
            )
            when = now_cn()
            detail = ProductDetail(
                platform="taobao",
                title=title,
                product_id=product_id,
                product_url=f"https://item.taobao.com/item.htm?id={product_id}",
                shipping=0,
                specifications={"delivery_region": "测试地区"},
                purchase_evidence={
                    "delivery": PurchaseEvidence(status="confirmed", checked_at=when),
                    "link": PurchaseEvidence(status="confirmed", checked_at=when),
                },
            )
            attributes = {"规格": "A4"} if brand is None else {"规格": "A4", "品牌": brand}
            sku = SKU(
                sku_id=f"sku-{product_id}",
                attributes=attributes,
                price=price,
                available=True,
                selected=True,
                price_verified=True,
            )
            return detail, [sku]

    return Adapter("<hierarchy />")


def test_purchase_price_filter_uses_the_verified_offer_total() -> None:
    from models.recommendation import PurchaseRequirements

    service, _, _ = _service(_verified_offer_adapter([
        ("1199", "A4打印纸 80g 券后价", 120, 80, None),
        ("1201", "A4打印纸 80g 展示价", 80, 120, None),
    ]))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            filters={"price_max": 100},
            verify_limit=10,
            purchase=PurchaseRequirements(sku={"规格": "A4"}, region="测试地区"),
        )
    )

    assert [product.actual_price for product in result.products] == [80]
    assert [item.reason for item in result.excluded] == ["price_above_max"]


def test_verified_purchase_keeps_the_other_platform_block_reason() -> None:
    """一个平台已核出可下单报价时，下一步仍要说明另一个平台没检索完。"""
    from models.recommendation import PurchaseRequirements

    class JdAdapter(FakeAdapter):
        platform = "jd"

        def get_product_list(self) -> list:
            raise RuntimeError("京东要求完成安全验证")

    database = Database(":memory:")
    service = SearchService(
        adapters={
            "taobao": _verified_offer_adapter([("1199", "A4打印纸 80g", 80, 80, None)]),
            "jd": JdAdapter(load_fixture("taobao_list.xml")),
        },
        repository=ProductRepository(database),
        task_repository=TaskRepository(database),
        sleep=lambda _: None,
    )
    result = service.search(
        SearchParams(
            platforms=["taobao", "jd"],
            keyword="A4打印纸",
            verify_limit=10,
            purchase=PurchaseRequirements(sku={"规格": "A4"}, region="测试地区"),
        )
    )

    purchase = result.purchase
    assert purchase.status == "verified"
    assert purchase.coverage["jd"].stop_reason == "manual_required"
    action = purchase.next_action
    assert action.startswith("按已核实报价下单")
    assert "京东：需人工完成平台验证，完成后调用 resumeSearch 续采" in action


def test_empty_purchase_result_names_the_budget_that_would_buy() -> None:
    """全部超预算时直接给出已核实最低总价，省掉一轮猜预算的试算。"""
    from models.recommendation import PurchaseRequirements

    service, _, _ = _service(_verified_offer_adapter([
        ("1199", "A4打印纸 80g 甲店", 120, 120, None),
        ("1201", "A4打印纸 80g 乙店", 150, 150, None),
    ]))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            verify_limit=10,
            purchase=PurchaseRequirements(
                sku={"规格": "A4"}, region="测试地区", max_total=100,
            ),
        )
    )

    purchase = result.purchase
    assert purchase.status == "empty"
    assert purchase.budget_floor == 120
    assert "已核实最低总价 ¥120.00" in purchase.next_action
    assert "purchase.max_total" in purchase.next_action
    assert purchase.model_dump(mode="json")["budget_floor"] == 120


def test_verified_purchase_keeps_the_one_shot_order_instruction() -> None:
    """采购检索已核实后同样要给一次执行就够用的下单动作，而不是只留下报价。"""
    from models.recommendation import PurchaseRequirements

    service, _, _ = _service(_verified_offer_adapter([
        ("1199", "A4打印纸 80g", 80, 80, None),
    ]))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            verify_limit=10,
            purchase=PurchaseRequirements(
                sku={"规格": "A4"}, region="测试地区", quantity=1, unit="包",
            ),
        )
    )

    purchase = result.purchase
    assert purchase.status == "verified"
    assert purchase.next_action is not None
    assert purchase.next_action.startswith("按已核实报价下单")
    for needle in ("选择「A4」", "购买 1 件", "总价 ¥80.00", "包邮"):
        assert needle in purchase.next_action


def test_verified_purchase_instruction_keeps_the_limit_note() -> None:
    """截断只藏起其余报价时，提示仍先给出可照做的下单动作。"""
    from models.recommendation import PurchaseRequirements

    service, _, _ = _service(_verified_offer_adapter([
        ("1199", "A4打印纸 80g 甲店", 80, 80, None),
        ("1201", "A4打印纸 80g 乙店", 90, 90, None),
    ]))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            limit=1,
            verify_limit=10,
            purchase=PurchaseRequirements(sku={"规格": "A4"}, region="测试地区"),
        )
    )

    purchase = result.purchase
    assert purchase.status == "verified"
    assert purchase.choices_omitted == 1
    assert purchase.next_action.startswith("按已核实报价下单")
    assert "因 limit 未展示" in purchase.next_action


def test_verified_result_reports_pending_items_hidden_by_limit() -> None:
    from models.recommendation import PurchaseEvidence, PurchaseRequirements

    class MixedAdapter(FakeAdapter):
        current_ref: str | None = None

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    platform="taobao", title=title, product_id=product_id,
                    source_ref=product_id,
                )
                for product_id, title in (
                    ("9101", "A4打印纸 80g 可下单"),
                    ("9102", "A4打印纸 80g 缺库存"),
                )
            ]

        def open_product(self, product_ref: str | None) -> bool:
            self.current_ref = product_ref
            return super().open_product(product_ref)

        def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
            when = now_cn()
            detail = ProductDetail(
                platform="taobao",
                title="A4打印纸 80g 整箱",
                product_id=self.current_ref,
                product_url=f"https://item.taobao.com/item.htm?id={self.current_ref}",
                shipping=0,
                specifications={"delivery_region": "测试地区"},
                purchase_evidence={
                    "delivery": PurchaseEvidence(status="confirmed", checked_at=when),
                    "link": PurchaseEvidence(status="confirmed", checked_at=when),
                },
            )
            sku = SKU(
                sku_id=f"sku-{self.current_ref}",
                attributes={"规格": "A4"},
                price=10,
                available=None if self.current_ref == "9102" else True,
                selected=True,
                price_verified=True,
            )
            return detail, [sku]

    service, _, _ = _service(MixedAdapter("<hierarchy />"))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            limit=1,
            verify_limit=10,
            purchase=PurchaseRequirements(sku={"规格": "A4"}, region="测试地区"),
        )
    )

    assert result.purchase is not None
    assert [product.product_id for product in result.products] == ["9101"]
    assert result.purchase.status == "verified"
    assert result.purchase.pending_omitted == 1
    assert "另有 1 个待确认项因 limit 未展示" in result.purchase.next_action


def test_pending_items_hidden_by_limit_keep_the_cheapest_candidate() -> None:
    """待确认项被 limit 截断时，先保留页面价更低的候选，避免只剩更贵的选择。"""
    from models.recommendation import PurchaseRequirements

    class PendingAdapter(FakeAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡",
                    product_id="111", source_ref="111", display_price=3000,
                ),
                Product(
                    platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡",
                    product_id="999", source_ref="999", display_price=2500,
                ),
            ]

    service, _, _ = _service(PendingAdapter("<hierarchy />"))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="RTX 3060 12G",
            limit=1,
            verify_limit=0,
            purchase=PurchaseRequirements(sku={"型号": "RTX 3060"}, region="测试地区"),
        )
    )

    purchase = result.purchase
    assert purchase is not None
    assert purchase.status == "pending"
    # 两条都没进入核价，价格只来自列表卡片，仍要按页面价从低到高保留。
    assert [item.product.product_id for item in purchase.pending] == ["999"]
    assert purchase.pending_omitted == 1


def test_purchase_search_names_the_purchasable_quantity_of_a_short_stock() -> None:
    """检索把库存不足的候选全部排除时，空结果直接给出能一次下单的采购量。"""
    from models.recommendation import PurchaseEvidence, PurchaseRequirements

    class ShortStockAdapter(FakeAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    platform="taobao", title="A4打印纸 80g 整箱",
                    product_id="9201", source_ref="9201",
                )
            ]

        def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
            when = now_cn()
            detail = ProductDetail(
                platform="taobao", title="A4打印纸 80g 整箱", product_id="9201",
                product_url="https://item.taobao.com/item.htm?id=9201", shipping=0,
                specifications={"delivery_region": "测试地区"},
                purchase_evidence={
                    "delivery": PurchaseEvidence(status="confirmed", checked_at=when),
                    "link": PurchaseEvidence(status="confirmed", checked_at=when),
                },
            )
            sku = SKU(
                sku_id="sku-9201", attributes={"规格": "A4"}, price=80,
                available=True, stock_count=2, selected=True, price_verified=True,
            )
            return detail, [sku]

    service, _, _ = _service(ShortStockAdapter("<hierarchy />"))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            verify_limit=10,
            purchase=PurchaseRequirements(
                sku={"规格": "A4"}, region="测试地区", quantity=3, unit="张",
            ),
        )
    )

    purchase = result.purchase
    assert purchase.status == "empty"
    assert [item.reason for item in result.excluded] == ["purchase:stock"]
    assert "最多可购 2 张" in purchase.next_action
    assert "可将 purchase.quantity 调整为 2 张" in purchase.next_action
    assert purchase.model_dump(mode="json")["stock_limit"] == 2


def test_purchase_search_converts_the_purchasable_packages_to_request_units() -> None:
    """页面按「袋」给可购数时，建议要换算成 purchase.unit，不能把 1 袋当成 1 克。"""
    from models.recommendation import PurchaseEvidence, PurchaseRequirements

    class BagStockAdapter(FakeAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    platform="taobao", title="A4打印纸 80g 500g/袋",
                    product_id="9301", source_ref="9301",
                )
            ]

        def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
            when = now_cn()
            detail = ProductDetail(
                platform="taobao", title="A4打印纸 80g 500g/袋", product_id="9301",
                product_url="https://item.taobao.com/item.htm?id=9301", shipping=0,
                specifications={"delivery_region": "测试地区", "available_packages": 1},
                purchase_evidence={
                    "delivery": PurchaseEvidence(status="confirmed", checked_at=when),
                    "link": PurchaseEvidence(status="confirmed", checked_at=when),
                },
            )
            sku = SKU(
                sku_id="sku-9301", attributes={"规格": "500g/袋"}, price=30,
                available=True, stock_count=1, selected=True, price_verified=True,
            )
            return detail, [sku]

    service, _, _ = _service(BagStockAdapter("<hierarchy />"))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            verify_limit=10,
            purchase=PurchaseRequirements(
                sku={"规格": "500g/袋"}, region="测试地区", quantity=1000, unit="克",
            ),
        )
    )

    purchase = result.purchase
    assert purchase.status == "empty"
    assert [item.reason for item in result.excluded] == ["purchase:stock"]
    # 一袋 500 克，页面只有 1 袋：可购数量是 500 克而不是 1 克。
    assert "最多可购 500 克" in purchase.next_action
    assert "可将 purchase.quantity 调整为 500 克" in purchase.next_action
    assert "1 克" not in purchase.next_action
    assert purchase.model_dump(mode="json")["stock_limit"] == 500


def test_purchase_search_keeps_a_short_stock_offer_actionable_while_pending() -> None:
    """只有待确认项时，库存不足的报价同样要给出可直接重试的采购量。"""
    from models.recommendation import PurchaseEvidence, PurchaseRequirements

    class MixedAdapter(FakeAdapter):
        current_ref: str | None = None

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    platform="taobao", title="A4打印纸 80g 整箱甲",
                    product_id="9401", source_ref="9401",
                ),
                Product(
                    platform="taobao", title="A4打印纸 80g 整箱乙",
                    product_id="9402", source_ref="9402",
                ),
            ]

        def open_product(self, product_ref: str | None) -> bool:
            self.current_ref = product_ref
            return super().open_product(product_ref)

        def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
            when = now_cn()
            product_id = self.current_ref
            title = f"A4打印纸 80g 整箱{'甲' if product_id == '9401' else '乙'}"
            # 乙的配送地区与请求不一致，只能留作待确认；甲库存不足但可成交数量明确。
            region = "测试地区" if product_id == "9401" else "其他地区"
            detail = ProductDetail(
                platform="taobao", title=title, product_id=product_id,
                product_url=f"https://item.taobao.com/item.htm?id={product_id}",
                shipping=0,
                specifications={"delivery_region": region},
                purchase_evidence={
                    "delivery": PurchaseEvidence(status="confirmed", checked_at=when),
                    "link": PurchaseEvidence(status="confirmed", checked_at=when),
                },
            )
            sku = SKU(
                sku_id=f"sku-{product_id}", attributes={"规格": "A4"},
                price=80 if product_id == "9401" else 70,
                available=True,
                stock_count=2 if product_id == "9401" else 8,
                selected=True,
                price_verified=True,
            )
            return detail, [sku]

    service, _, _ = _service(MixedAdapter("<hierarchy />"))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            verify_limit=10,
            purchase=PurchaseRequirements(
                sku={"规格": "A4"}, region="测试地区", quantity=3, unit="张",
            ),
        )
    )

    purchase = result.purchase
    assert purchase.status == "pending"
    assert purchase.model_dump(mode="json")["stock_limit"] == 2
    action = purchase.next_action
    assert action.startswith("1 个候选均待确认")
    assert "另有候选页面最多可购 2 张" in action
    assert "可将 purchase.quantity 调整为 2 张后重试" in action


def test_purchase_search_names_the_budget_floor_while_the_result_is_pending() -> None:
    """待确认结果里，只差预算的已核实总价也要给出可调整到的数值。"""
    from models.recommendation import PurchaseEvidence, PurchaseRequirements

    class BudgetAdapter(FakeAdapter):
        current_ref: str | None = None

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    platform="taobao", title="A4打印纸 80g 整箱甲",
                    product_id="9501", source_ref="9501",
                ),
                Product(
                    platform="taobao", title="A4打印纸 80g 整箱乙",
                    product_id="9502", source_ref="9502",
                ),
            ]

        def open_product(self, product_ref: str | None) -> bool:
            self.current_ref = product_ref
            return super().open_product(product_ref)

        def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
            when = now_cn()
            product_id = self.current_ref
            # 甲的总价已核实但超出预算；乙配送地区不一致，只能留作待确认。
            region = "测试地区" if product_id == "9501" else "其他地区"
            detail = ProductDetail(
                platform="taobao",
                title=f"A4打印纸 80g 整箱{'甲' if product_id == '9501' else '乙'}",
                product_id=product_id,
                product_url=f"https://item.taobao.com/item.htm?id={product_id}",
                shipping=0,
                specifications={"delivery_region": region},
                purchase_evidence={
                    "delivery": PurchaseEvidence(status="confirmed", checked_at=when),
                    "link": PurchaseEvidence(status="confirmed", checked_at=when),
                },
            )
            sku = SKU(
                sku_id=f"sku-{product_id}", attributes={"规格": "A4"},
                price=90 if product_id == "9501" else 70,
                available=True, stock_count=8, selected=True, price_verified=True,
            )
            return detail, [sku]

    service, _, _ = _service(BudgetAdapter("<hierarchy />"))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            verify_limit=10,
            purchase=PurchaseRequirements(
                sku={"规格": "A4"}, region="测试地区", quantity=3, unit="张",
                max_total=250,
            ),
        )
    )

    purchase = result.purchase
    assert purchase.status == "pending"
    # 甲按 3 张核出的总价是 90×3=270，超出预算 250。
    assert purchase.model_dump(mode="json")["budget_floor"] == 270
    action = purchase.next_action
    assert "另有已核实总价 ¥270.00 的候选超出预算" in action
    assert "可将 purchase.max_total 调整为 270.00 或以上后重试" in action


def test_purchase_search_returns_a_complete_one_shot_order_for_the_rtx3060() -> None:
    """一次 searchProducts 就要给出可直接照做的 3060 下单动作，而不是只给价格。"""
    from models.recommendation import PurchaseEvidence, PurchaseRequirements

    class Rtx3060Adapter(FakeAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    platform="taobao",
                    title="映众RTX3060 12G 黑金至尊 显卡 台式机独立显卡",
                    product_id="123",
                    source_ref="123",
                    display_price=2639,
                )
            ]

        def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
            when = now_cn()
            detail = ProductDetail(
                platform="taobao",
                title="映众RTX3060 12G 黑金至尊 显卡 台式机独立显卡",
                shop_name="映众官方旗舰店",
                product_id="123",
                product_url="https://item.taobao.com/item.htm?id=123",
                shipping=0,
                specifications={"delivery_region": "浙江 杭州"},
                purchase_evidence={
                    "delivery": PurchaseEvidence(status="confirmed", checked_at=when),
                    "link": PurchaseEvidence(status="confirmed", checked_at=when),
                },
            )
            sku = SKU(
                sku_id="rtx3060-12g",
                attributes={"型号": "RTX 3060", "显存": "12G"},
                price=2639,
                available=True,
                stock_count=5,
                selected=True,
                price_verified=True,
            )
            return detail, [sku]

    service, _, _ = _service(Rtx3060Adapter("<hierarchy />"))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="RTX 3060 12G",
            verify_limit=10,
            purchase=PurchaseRequirements(
                sku={"型号": "RTX 3060"}, quantity=1, unit="张",
                region="浙江 杭州", max_total=3000,
            ),
        )
    )

    purchase = result.purchase
    assert purchase.status == "verified"
    # 覆盖情况随同一次调用返回，调用方不必再跑一轮才知道扫到哪、核价了几次。
    assert purchase.coverage["taobao"].model_dump() == {
        "scanned": 1, "pages": 1, "verify_attempts": 1, "stop_reason": "no_more",
        "verify_budget_exhausted": False,
    }
    assert [(stat.collected, stat.verified, stat.pages) for stat in result.stats] == [(1, 1, 1)]
    action = purchase.next_action
    for needle in (
        "按已核实报价下单（淘宝·映众官方旗舰店）",
        "页面未写明新旧状态，下单前请在详情页确认",
        # 未读到面板文案时按已确认规格回显，仍能照着选项文字下单。
        "选择「RTX 3060」、「12G」",
        "购买 1 件（共 1 张）",
        "页面显示可购 5 件",
        "总价 ¥2639.00（包邮，配送至 浙江 杭州）",
        "约合 ¥2639.00/张",
        "商品链接 https://item.taobao.com/item.htm?id=123",
    ):
        assert needle in action
    assert "重新核价" not in action


def test_purchase_search_flags_an_order_found_before_the_scan_cap() -> None:
    """扫到 scan_limit 上限就给出下单动作时，还要说明可能仍有没扫到的更便宜候选。"""
    from models.recommendation import PurchaseRequirements

    service, _, _ = _service(_verified_offer_adapter([
        ("1199", "A4打印纸 80g 商品甲", 80, 80, None),
        ("1201", "A4打印纸 80g 商品乙", 80, 80, None),
    ]))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            verify_limit=10,
            purchase=PurchaseRequirements(
                sku={"规格": "A4"}, region="测试地区", scan_limit=1,
            ),
        )
    )

    purchase = result.purchase
    assert purchase.status == "verified"
    assert purchase.coverage["taobao"].stop_reason == "limit"
    action = purchase.next_action
    assert action.startswith("按已核实报价下单")
    assert "淘宝：检索已按 scan_limit 商品数量上限结束" in action
    assert "purchase.scan_limit" in action


def test_purchase_search_names_the_page_verify_cap_not_the_total_budget() -> None:
    """每页核价上限用尽时，下一步要指向 purchase.verify_per_page，而不是 verify_limit。"""
    from models.recommendation import PurchaseEvidence, PurchaseRequirements

    class PagedAdapter(FakeAdapter):
        page = 1
        current_ref: str | None = None

        def get_product_list(self) -> list[Product]:
            if self.page == 1:
                return [
                    Product(
                        platform="taobao", title=f"RTX3060 12G 显卡 第{index}件",
                        product_id=str(100 + index), source_ref=str(100 + index),
                    )
                    for index in (1, 2, 3)
                ]
            return [
                Product(
                    platform="taobao", title="映众RTX3060 12G 显卡 好价",
                    product_id="200", source_ref="200",
                )
            ]

        def scroll_next(self) -> bool:
            if self.page == 1:
                self.page = 2
                return True
            return False

        def open_product(self, product_ref: str | None) -> bool:
            self.current_ref = product_ref
            return super().open_product(product_ref)

        def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
            when = now_cn()
            product_id = self.current_ref or ""
            detail = ProductDetail(
                platform="taobao", title=f"RTX3060 12G 显卡 {product_id}", shop_name="示例店",
                product_id=product_id,
                product_url=f"https://item.taobao.com/item.htm?id={product_id}",
                shipping=0,
                specifications={"delivery_region": "测试地区"},
                purchase_evidence={
                    "delivery": PurchaseEvidence(status="confirmed", checked_at=when),
                    "link": PurchaseEvidence(status="confirmed", checked_at=when),
                },
            )
            sku = SKU(
                sku_id=f"sku-{product_id}", attributes={"型号": "RTX 3060", "显存": "12G"},
                price=2600 if product_id == "200" else 2700,
                available=True, stock_count=5, selected=True, price_verified=True,
            )
            return detail, [sku]

    service, _, _ = _service(PagedAdapter("<hierarchy />"))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="RTX 3060 12G",
            verify_limit=10,
            purchase=PurchaseRequirements(
                sku={"型号": "RTX 3060"}, quantity=1, unit="张",
                region="测试地区", verify_per_page=1, max_pages=2,
            ),
        )
    )

    purchase = result.purchase
    assert purchase.status == "verified"
    assert purchase.coverage["taobao"].verify_budget_exhausted is True
    # 首条第 2 页才核到，第 1 页剩下的候选因「每页核价上限」未核价。
    assert [item.verification_stage for item in purchase.pending] == [
        "verify_page_budget", "verify_page_budget",
    ]
    assert all(
        "purchase.verify_per_page" in (item.next_action or "")
        for item in purchase.pending
    )
    action = purchase.next_action
    assert action.startswith("按已核实报价下单")
    assert (
        "另有候选因核价次数用完未核价，提高 purchase.verify_per_page 或 verify_limit 后重试"
        in action
    )


def test_purchase_brand_filter_uses_the_verified_sku_attributes() -> None:
    from models.recommendation import PurchaseRequirements

    service, _, _ = _service(_verified_offer_adapter([
        ("2101", "A4打印纸 80g 商品甲", 10, 10, "索泰"),
        ("2102", "A4打印纸 80g 商品乙", 10, 10, "铭瑄"),
    ]))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            filters={"brand": "索泰"},
            verify_limit=10,
            purchase=PurchaseRequirements(sku={"规格": "A4"}, region="测试地区"),
        )
    )

    assert [product.product_id for product in result.products] == ["2101"]
    assert [item.reason for item in result.excluded] == ["brand_mismatch"]


def test_purchase_price_filter_keeps_offers_with_expired_evidence_pending() -> None:
    from datetime import timedelta

    from models.recommendation import PurchaseRequirements

    adapter = _verified_offer_adapter([("3101", "A4打印纸 80g 商品甲", 120, 120, None)])
    stale = now_cn() - timedelta(seconds=60)
    original = adapter.read_purchase_offer

    def aged():
        detail, skus = original()
        for evidence in detail.purchase_evidence.values():
            evidence.checked_at = stale
        return detail, skus

    adapter.read_purchase_offer = aged
    service, _, _ = _service(adapter)
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            filters={"price_max": 100},
            verify_limit=10,
            purchase=PurchaseRequirements(
                sku={"规格": "A4"}, region="测试地区", evidence_max_age_seconds=30,
            ),
        )
    )

    assert not result.products
    assert [item.reason for item in result.excluded] == []
    (candidate,) = result.purchase.pending
    assert candidate.verification_stage == "evidence_stale"


def test_weight_and_quantity_filters_are_enforced() -> None:
    class Adapter(FakeAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(platform="taobao", title="A4打印纸 80g 2500张", display_price=10),
                Product(platform="taobao", title="A4打印纸 70g 2500张", display_price=9),
                Product(platform="taobao", title="A4打印纸 2500张", display_price=8),
                Product(platform="taobao", title="A4打印纸 80g 500张", display_price=7),
            ]

    adapter = Adapter("<hierarchy />")
    service, _, _ = _service(adapter)

    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            filters={"weight": "80g", "quantity_min": 2500},
            limit=10,
            verify_sku=False,
        )
    )

    assert [product.title for product in result.products] == ["A4打印纸 80g 2500张"]
    assert [item.reason for item in result.excluded] == [
        "weight_mismatch",
        "weight_unverified",
        "quantity_below_min",
    ]


def test_filter_keywords_are_normalized() -> None:
    class Adapter(FakeAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(platform="taobao", title="Ａ４打印纸 ＲＴＸ ３０６０", display_price=10),
                Product(platform="taobao", title="A4打印纸 80g", display_price=9),
            ]

    adapter = Adapter("<hierarchy />")
    service, _, _ = _service(adapter)

    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            filters={"exclude_keywords": ["rtx3060"]},
            limit=10,
            verify_sku=False,
        )
    )

    assert [product.title for product in result.products] == ["A4打印纸 80g"]
    assert [item.reason for item in result.excluded] == ["excluded_keyword"]


def test_brand_filter_requires_evidence() -> None:
    class Adapter(FakeAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(platform="taobao", title="显卡甲", display_price=10),
                Product(platform="taobao", title="显卡乙", brand="技嘉", display_price=9),
                Product(platform="taobao", title="显卡丙", brand="华硕", display_price=8),
                Product(
                    platform="taobao",
                    title="显卡丁",
                    specifications={"品牌": "华硕"},
                    display_price=7,
                ),
            ]

    adapter = Adapter("<hierarchy />")
    service, _, _ = _service(adapter)

    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="显卡",
            filters={"brand": "华硕"},
            limit=10,
            verify_sku=False,
        )
    )

    assert {product.title for product in result.products} == {"显卡丙", "显卡丁"}
    assert [item.reason for item in result.excluded] == ["brand_unverified", "brand_mismatch"]


def test_scan_limit_backfills_filtered_candidates() -> None:
    class Adapter(FakeAdapter):
        page = 1

        def get_product_list(self) -> list[Product]:
            if self.page == 1:
                return [
                    Product(
                        platform="taobao",
                        title="A4打印纸 80g 超预算",
                        display_price=120,
                        source_ref="page1",
                    )
                ]
            if self.page == 2:
                return [
                    Product(
                        platform="taobao",
                        title="A4打印纸 80g 合格",
                        display_price=80,
                        source_ref="page2",
                    )
                ]
            return []

        def scroll_next(self) -> bool:
            if self.page >= 2:
                return False
            self.page += 1
            return True

    service, _, _ = _service(Adapter("<hierarchy />"))

    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            filters={"price_max": 100},
            limit=1,
            scan_limit=2,
            verify_sku=False,
        )
    )

    assert [product.title for product in result.products] == ["A4打印纸 80g 合格"]
    assert [item.reason for item in result.excluded] == ["price_above_max"]


def test_scan_limit_defaults_to_limit() -> None:
    params = SearchParams(platforms=["taobao"], keyword="A4打印纸", limit=3)

    assert params.scan_limit == 3
    assert (
        SearchParams(
            platforms=["taobao"], keyword="A4打印纸", limit=3, scan_limit=5
        ).scan_limit
        == 5
    )


def test_search_enters_manual_state_on_captcha() -> None:
    adapter = FakeAdapter(MANUAL_XML)
    service, _, _ = _service(adapter)

    result = service.search(SearchParams(platforms=["taobao"], keyword="A4打印纸"))

    assert result.products == []
    assert result.stats[0].status == "manual_required"
    assert result.stats[0].error is not None


def test_unknown_platform_is_reported() -> None:
    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)

    result = service.search(SearchParams(platforms=["jd"], keyword="A4打印纸"))

    assert result.products == []
    assert result.stats[0].status == "failed"


def test_search_params_accept_nested_options() -> None:
    params = SearchParams.model_validate(
        {
            "platforms": ["taobao"],
            "keyword": "A4打印纸",
            "options": {"limit": 5, "verify_sku": False, "sort_by": "sales"},
        }
    )

    assert params.limit == 5
    assert params.verify_sku is False
    assert params.sort_by == "sales"


def test_resume_continues_from_saved_page() -> None:
    adapter = ResumableAdapter()
    service, products_repo, tasks = _service(adapter)

    failed = service.search(
        SearchParams(platforms=["taobao"], keyword="A4打印纸", limit=10, verify_limit=10)
    )
    assert failed.products == []
    assert failed.stats[0].status == "failed"

    context = tasks.list_all()[0]
    assert context.page == 1
    assert len(context.collected_ids) == 2
    assert products_repo.count() == 2

    adapter.failing = False
    adapter.calls = 0
    resumed = service.resume(context.task_id)

    assert resumed.stats[0].status == "completed"
    assert len(resumed.products) == 2
    assert products_repo.count() == 2
    assert adapter.opened == 0
    assert tasks.load(context.task_id).status.value == "completed"


def test_resume_rejects_completed_task() -> None:
    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    service, _, tasks = _service(adapter)

    service.search(SearchParams(platforms=["taobao"], keyword="A4打印纸", limit=1))
    task_id = tasks.list_all()[0].task_id

    with pytest.raises(ValueError):
        service.resume(task_id)


def test_locked_device_pauses_and_resumes() -> None:
    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    adapter.device.is_screen_on = lambda: False  # type: ignore[method-assign]
    service, _, tasks = _service(adapter)

    paused = service.search(SearchParams(platforms=["taobao"], keyword="A4打印纸", limit=2))

    assert paused.stats[0].status == "paused"
    assert adapter.launched is False
    context = tasks.list_all()[0]
    assert context.status.value == "paused"

    adapter.device.is_screen_on = lambda: True  # type: ignore[method-assign]
    resumed = service.resume(context.task_id)

    assert resumed.stats[0].status == "completed"
    assert len(resumed.products) == 2


def test_disallowed_package_is_rejected() -> None:
    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    database = Database(":memory:")
    service = SearchService(
        adapters={"taobao": adapter},  # type: ignore[dict-item]
        repository=ProductRepository(database),
        task_repository=TaskRepository(database),
        sleep=lambda _: None,
        allowed_packages=["com.jingdong.app.mall"],
    )

    result = service.search(SearchParams(platforms=["taobao"], keyword="A4打印纸"))

    assert result.stats[0].status == "failed"
    assert "allowed list" in (result.stats[0].error or "")
    assert adapter.launched is False
