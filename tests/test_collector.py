from __future__ import annotations

from models.product import Product
from services.collector import Collector


class PagedAdapter:
    def __init__(self, pages: list[list[Product]]) -> None:
        self.pages = pages
        self.index = 0

    def get_product_list(self) -> list[Product]:
        page = self.pages[min(self.index, len(self.pages) - 1)]
        self.index += 1
        return page

    def scroll_next(self) -> bool:
        return self.index < len(self.pages)


def _product(title: str) -> Product:
    return Product(platform="taobao", title=title)


def test_collect_pages_and_deduplicate() -> None:
    page1 = [_product("A4打印纸 80g 2500张"), _product("A4打印纸 70g 500张")]
    page2 = [_product("A4打印纸 80g 2500张"), _product("A4打印纸 80g 500张")]
    collector = Collector(PagedAdapter([page1, page2]), sleep=lambda _: None)

    result = collector.collect(limit=10, max_pages=5)

    assert [product.title for product in result.products] == [
        "A4打印纸 80g 2500张",
        "A4打印纸 70g 500张",
        "A4打印纸 80g 500张",
    ]
    assert result.pages_scanned == 2
    assert result.duplicates == 1
    assert result.stop_reason == "no_more"


def test_collect_stops_at_limit() -> None:
    page = [_product(f"商品 {index}") for index in range(5)]
    collector = Collector(PagedAdapter([page]), sleep=lambda _: None)

    result = collector.collect(limit=3, max_pages=5)

    assert len(result.products) == 3
    assert result.stop_reason == "limit"
