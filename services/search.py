from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable

from adapters.base import BaseShoppingAdapter
from core.recovery import ErrorKind, classify_error
from core.state import InvalidTransition, TaskStateMachine
from models.product import Product
from models.result import ExcludedItem, PlatformStat, PriceResult, SearchParams, SearchResult
from models.task import TaskContext, TaskStatus
from services.collector import Collector
from services.comparator import Comparator
from services.deduplicator import Deduplicator
from services.price_calculator import calculate_actual_price, compute_unit_price
from storage.repository import ProductRepository, TaskRepository

logger = logging.getLogger(__name__)

_MANUAL_KEYWORDS = ("验证码", "安全验证", "滑动验证", "人机验证")


class SearchService:
    """业务编排：启动 → 搜索 → 采集 → 核价 → 筛选 → 比较，并持久化任务进度。"""

    def __init__(
        self,
        adapters: dict[str, BaseShoppingAdapter],
        repository: ProductRepository | None = None,
        task_repository: TaskRepository | None = None,
        sleep: Callable[[float], None] = time.sleep,
        page_interval: float = 1.0,
        max_pages: int = 10,
    ) -> None:
        self.adapters = adapters
        self.repository = repository
        self.tasks = task_repository
        self._sleep = sleep
        self.page_interval = page_interval
        self.max_pages = max_pages

    def search(self, params: SearchParams) -> SearchResult:
        started = time.monotonic()
        all_products: list[Product] = []
        excluded: list[ExcludedItem] = []
        stats: list[PlatformStat] = []

        for platform in params.platforms:
            adapter = self.adapters.get(platform)
            if adapter is None:
                stats.append(
                    PlatformStat(platform=platform, status="failed", error="adapter not registered")
                )
                excluded.append(
                    ExcludedItem(title=f"{platform} 未注册适配器", reason="adapter_not_registered")
                )
                continue
            products, platform_excluded, stat = self._search_platform(adapter, params)
            all_products.extend(products)
            excluded.extend(platform_excluded)
            stats.append(stat)

        sort_by = params.sort_by or "unit_price"
        comparison = Comparator().compare(all_products, sort_by, excluded=excluded)

        return SearchResult(
            keyword=params.keyword,
            platforms=params.platforms,
            products=comparison.products,
            excluded=excluded,
            stats=stats,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    # ---------- 单平台流程 ----------
    def _search_platform(
        self, adapter: BaseShoppingAdapter, params: SearchParams
    ) -> tuple[list[Product], list[ExcludedItem], PlatformStat]:
        context = TaskContext(
            platform=adapter.platform, keyword=params.keyword, filters=params.filters
        )
        machine = TaskStateMachine()
        excluded: list[ExcludedItem] = []
        stat = PlatformStat(platform=adapter.platform)

        def save(status: TaskStatus, error: str | None = None) -> None:
            context.update_status(status, error=error)
            if self.tasks is not None:
                self.tasks.save(context)

        try:
            machine.transition(TaskStatus.LAUNCHING)
            save(TaskStatus.LAUNCHING)
            adapter.launch()
            self._assert_no_manual(adapter)

            machine.transition(TaskStatus.SEARCHING)
            save(TaskStatus.SEARCHING)
            adapter.search(params.keyword)
            adapter.apply_filters(params.filters)
            self._assert_no_manual(adapter)

            machine.transition(TaskStatus.COLLECTING)
            save(TaskStatus.COLLECTING)
            collector = Collector(
                adapter,
                deduplicator=Deduplicator(enabled=params.deduplicate),
                sleep=self._sleep,
                page_interval=self.page_interval,
            )
            collection = collector.collect(limit=params.limit, max_pages=self.max_pages)
            context.page = collection.pages_scanned

            products: list[Product] = []
            for product in collection.products:
                reason = self._local_filter_reason(product, params.filters)
                if reason:
                    excluded.append(
                        ExcludedItem(
                            product_ref=product.source_ref, title=product.title, reason=reason
                        )
                    )
                else:
                    products.append(product)

            machine.transition(TaskStatus.VERIFYING)
            save(TaskStatus.VERIFYING)
            products = self._verify(adapter, products, params, excluded, stat)
            stat.verified = sum(1 for product in products if product.price_verified)

            if self.repository is not None:
                self.repository.upsert_many(products)

            machine.transition(TaskStatus.COMPLETED)
            stat.status = "completed"
            stat.collected = len(products)
            stat.excluded = len(excluded)
            save(TaskStatus.COMPLETED)
            return products, excluded, stat

        except Exception as exc:  # noqa: BLE001 - 平台失败需记录并继续其他平台
            kind = classify_error(exc)
            logger.warning("%s search failed (%s): %s", adapter.platform, kind.value, exc)
            self._enter_recovery(machine, adapter, kind)
            stat.status = (
                "manual_required" if machine.status is TaskStatus.MANUAL_REQUIRED else "failed"
            )
            stat.error = str(exc)
            stat.excluded = len(excluded) + 1
            excluded.append(
                ExcludedItem(
                    title=f"{adapter.platform} 检索失败", reason=f"{kind.value}: {exc}"
                )
            )
            save(machine.status, error=str(exc))
            return [], excluded, stat

    def _verify(
        self,
        adapter: BaseShoppingAdapter,
        products: list[Product],
        params: SearchParams,
        excluded: list[ExcludedItem],
        stat: PlatformStat,
    ) -> list[Product]:
        if not params.verify_sku:
            return products

        keep: list[Product] = []
        for index, product in enumerate(products):
            if index >= max(0, params.verify_limit):
                keep.append(product)
                continue
            try:
                price = self._verify_product(adapter, product)
            except Exception as exc:  # noqa: BLE001 - 单个商品核价失败不阻断整批
                logger.warning("verify failed for %s: %s", product.title, exc)
                excluded.append(
                    ExcludedItem(
                        product_ref=product.source_ref,
                        title=product.title,
                        reason=f"verify_failed: {exc}",
                    )
                )
                self._safe_back(adapter)
                continue

            if price.final_price is None:
                excluded.append(
                    ExcludedItem(
                        product_ref=product.source_ref,
                        title=product.title,
                        reason="price_unverified",
                    )
                )
                continue

            reason = self._local_filter_reason(product, params.filters, verified=True)
            if reason:
                excluded.append(
                    ExcludedItem(
                        product_ref=product.source_ref, title=product.title, reason=reason
                    )
                )
                continue
            keep.append(product)

        stat.excluded = len(excluded)
        return keep

    def _verify_product(self, adapter: BaseShoppingAdapter, product: Product) -> PriceResult:
        if product.source_ref:
            adapter.open_product(product.source_ref)
        detail = adapter.get_product_detail()
        if detail.title:
            product.title = detail.title
        product.shop_name = detail.shop_name or product.shop_name
        product.original_price = detail.original_price or product.original_price
        product.product_url = detail.product_url or product.product_url

        skus = adapter.get_skus()
        if skus:
            sku = skus[0]
            if sku.attributes:
                product.specifications.update(sku.attributes)
            price = adapter.get_actual_price(sku)
        else:
            price = calculate_actual_price(
                display_price=product.display_price, sku_price=product.display_price
            )

        product.actual_price = price.final_price
        product.price_verified = price.verified
        product.unit_price = price.unit_price or compute_unit_price(
            price.final_price, self._extract_quantity(product)
        )
        adapter.back_to_list()
        return price

    # ---------- 工具 ----------
    def _assert_no_manual(self, adapter: BaseShoppingAdapter) -> None:
        tree = adapter.device.get_ui_tree(refresh=True)
        for node in tree.iter_nodes():
            content = f"{node.text} {node.description}"
            if any(keyword in content for keyword in _MANUAL_KEYWORDS):
                raise RuntimeError("检测到安全验证码或安全验证，需要人工接管")

    def _enter_recovery(
        self, machine: TaskStateMachine, adapter: BaseShoppingAdapter, kind: ErrorKind
    ) -> None:
        try:
            machine.transition(TaskStatus.RECOVERING)
        except InvalidTransition:
            try:
                machine.transition(TaskStatus.FAILED)
            except InvalidTransition:
                pass
            return
        try:
            adapter.recover()
        except Exception as exc:  # noqa: BLE001 - 恢复失败按状态机终态处理
            logger.warning("recovery failed: %s", exc)
        target = (
            TaskStatus.MANUAL_REQUIRED
            if kind is ErrorKind.MANUAL_REQUIRED
            else TaskStatus.FAILED
        )
        try:
            machine.transition(target)
        except InvalidTransition:
            pass

    @staticmethod
    def _safe_back(adapter: BaseShoppingAdapter) -> None:
        try:
            adapter.back_to_list()
        except Exception:  # noqa: BLE001 - 返回列表失败时由后续页刷新兜底
            adapter.device.invalidate()

    @staticmethod
    def _local_filter_reason(
        product: Product, filters: dict, verified: bool = False
    ) -> str | None:
        value = product.actual_price if verified else product.display_price
        price_max = filters.get("price_max")
        price_min = filters.get("price_min")
        if price_max is not None and value is not None and value > float(price_max):
            return "price_above_max"
        if price_min is not None and value is not None and value < float(price_min):
            return "price_below_min"
        brand = filters.get("brand")
        if brand and product.brand and brand not in product.brand:
            return "brand_mismatch"
        exclude_keywords = filters.get("exclude_keywords") or []
        if any(keyword in product.title for keyword in exclude_keywords):
            return "excluded_keyword"
        return None

    @staticmethod
    def _extract_quantity(product: Product) -> int | None:
        raw = product.specifications.get("数量") or product.specifications.get("quantity")
        if raw is None:
            return None
        match = re.search(r"\d+", str(raw))
        return int(match.group()) if match else None
