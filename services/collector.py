from __future__ import annotations

import time
from collections.abc import Callable

from pydantic import BaseModel, Field

from adapters.base import BaseShoppingAdapter
from models.product import Product
from services.deduplicator import Deduplicator


class CollectionResult(BaseModel):
    products: list[Product] = Field(default_factory=list)
    pages_scanned: int = 0
    duplicates: int = 0
    stop_reason: str = "limit"
    last_page: int = 0


class Collector:
    """批量采集列表页并自动翻页，遇到重复或页面无变化时停止。"""

    def __init__(
        self,
        adapter: BaseShoppingAdapter,
        deduplicator: Deduplicator | None = None,
        sleep: Callable[[float], None] = time.sleep,
        page_interval: float = 1.0,
        empty_retries: int = 2,
    ) -> None:
        self.adapter = adapter
        self.deduplicator = deduplicator or Deduplicator()
        self._sleep = sleep
        self.page_interval = page_interval
        self.empty_retries = max(0, empty_retries)

    def collect(
        self,
        limit: int = 50,
        max_pages: int = 10,
        start_page: int = 1,
        on_page: Callable[[int, list[Product]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> CollectionResult:
        products: list[Product] = []
        duplicates = 0
        pages = 0
        last_page = 0
        stop_reason = "limit"
        page = max(1, start_page)

        if page > 1:
            for _ in range(page - 1):
                if should_stop is not None and should_stop():
                    return CollectionResult(stop_reason="time_budget")
                if not self.adapter.scroll_next():
                    return CollectionResult(stop_reason="no_more")
                self._sleep(self.page_interval)

        while page <= max_pages and len(products) < limit:
            if should_stop is not None and should_stop():
                stop_reason = "time_budget"
                break
            page_products = self._read_page(should_stop)
            pages += 1
            last_page = page

            if not page_products:
                stop_reason = "time_budget" if should_stop and should_stop() else "empty"
                break

            added: list[Product] = []
            for product in page_products:
                if len(products) >= limit:
                    break
                reason = self.deduplicator.add(product)
                if reason is not None:
                    duplicates += 1
                    continue
                products.append(product)
                added.append(product)

            if on_page is not None:
                on_page(page, added)

            if len(products) >= limit:
                stop_reason = "limit"
                break
            if should_stop is not None and should_stop():
                stop_reason = "time_budget"
                break
            if page >= max_pages:
                stop_reason = "max_pages"
                break
            if not self.adapter.scroll_next():
                stop_reason = "no_more"
                break
            self._sleep(self.page_interval)
            page += 1

        return CollectionResult(
            products=products,
            pages_scanned=pages,
            duplicates=duplicates,
            stop_reason=stop_reason,
            last_page=last_page,
        )

    def _read_page(self, should_stop: Callable[[], bool] | None = None) -> list[Product]:
        """页面可能仍在加载，空结果有限次重试后再判定为无数据。"""
        for attempt in range(self.empty_retries + 1):
            if should_stop is not None and should_stop():
                break
            products = self.adapter.get_product_list()
            if products or attempt >= self.empty_retries:
                return products
            self._sleep(self.page_interval)
        return []
