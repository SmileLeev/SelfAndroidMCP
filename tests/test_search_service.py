from __future__ import annotations

from core.device import DeviceController
from models.product import ProductDetail, now_cn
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

    def get_actual_price(self, sku: SKU):
        return calculate_actual_price(display_price=sku.price, sku_price=sku.price)

    def back_to_list(self) -> None:
        return None

    def recover(self) -> None:
        return None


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
    assert products_repo.count() == 2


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
