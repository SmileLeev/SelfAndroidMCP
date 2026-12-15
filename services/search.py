from __future__ import annotations

import logging
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Callable
from threading import RLock

from adapters.base import BaseShoppingAdapter
from core.recovery import MANUAL_KEYWORDS, ErrorKind, classify_error
from core.state import InvalidTransition, TaskStateMachine
from models.product import Product
from models.result import (
    ExcludedItem,
    PlatformStat,
    PriceResult,
    PurchaseCoverage,
    SearchParams,
    SearchResult,
)
from models.task import TaskContext, TaskStatus
from services.collector import CollectionResult, Collector
from services.comparator import Comparator
from services.deduplicator import Deduplicator
from services.price_calculator import calculate_actual_price, compute_unit_price
from services.recommendation import (
    classify_purchase,
    collect_purchase_evidence,
    missing_title_terms,
    note_option_selection,
    offer_is_fresh,
    result_next_action,
    verification_priority,
    verified_next_action,
)
from services.task_control import TaskCancelled, TaskControl, TaskPaused
from storage.repository import (
    ProductRepository,
    TaskRepository,
    product_storage_id,
    purchase_offer_storage_id,
)

logger = logging.getLogger(__name__)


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
        allowed_packages: list[str] | None = None,
        min_action_interval: float = 0.0,
        control: TaskControl | None = None,
    ) -> None:
        self.adapters = adapters
        self.repository = repository
        self.tasks = task_repository
        self.control = control or TaskControl()
        self.task_lock = RLock()
        self._sleep = sleep
        self.page_interval = page_interval
        self.max_pages = max_pages
        self.allowed_packages = allowed_packages or []
        self.min_action_interval = min_action_interval
        self._last_action = 0.0

    def search(
        self, params: SearchParams, resume_context: TaskContext | None = None
    ) -> SearchResult:
        started = time.monotonic()
        all_products: list[Product] = []
        excluded: list[ExcludedItem] = []
        stats: list[PlatformStat] = []
        coverage: dict[str, PurchaseCoverage] = {}
        deadline = None
        if params.purchase is not None and params.purchase.timeout_seconds is not None:
            deadline = started + params.purchase.timeout_seconds

        def timed_out() -> bool:
            return deadline is not None and time.monotonic() >= deadline

        for platform in params.platforms:
            if params.purchase is not None:
                coverage[platform] = PurchaseCoverage()
                if timed_out():
                    coverage[platform].stop_reason = "time_budget"
                    stats.append(PlatformStat(platform=platform, status="skipped"))
                    continue
            adapter = self.adapters.get(platform)
            if adapter is None:
                if platform in coverage:
                    coverage[platform].stop_reason = "adapter_not_registered"
                stats.append(
                    PlatformStat(platform=platform, status="failed", error="adapter not registered")
                )
                excluded.append(
                    ExcludedItem(title=f"{platform} 未注册适配器", reason="adapter_not_registered")
                )
                continue
            active_resume = (
                resume_context
                if resume_context is not None and resume_context.platform == platform
                else None
            )
            # 续采起点页要在采集前记录：context.page 会随本轮翻页继续增长。
            resume_page = active_resume.page if active_resume is not None else 0
            products, platform_excluded, stat = self._search_platform(
                adapter, params, active_resume, coverage.get(platform), timed_out
            )
            if resume_page > 1:
                # 续采只读本轮页数，把暂停前读过的页数补进统计，进度才与覆盖信息一致。
                stat.pages += resume_page - 1
            if platform in coverage:
                # 覆盖信息要说明实际读了几页，否则「已核实最低价」像全量比价结果；
                # 续采时 stat.pages 已累计前序页数，这里直接同步。
                coverage[platform].pages = stat.pages
            all_products.extend(products)
            excluded.extend(platform_excluded)
            stats.append(stat)

        purchase = None
        if params.purchase is not None:
            products, purchase = classify_purchase(all_products, params.purchase, excluded)
            verified_by_platform = Counter(product.platform for product in products)
            evaluated_by_platform = Counter(product.platform for product in all_products)
            pending_by_platform = Counter(item.product.platform for item in purchase.pending)
            for stat in stats:
                platform = stat.platform
                stat.verified = verified_by_platform[platform]
                stat.excluded += evaluated_by_platform[platform] - (
                    stat.verified + pending_by_platform[platform]
                )
            purchase.coverage = coverage
            result_limit = max(0, params.limit)
            pending_total = len(purchase.pending)
            choices_total = len(purchase.choices)
            products = products[:result_limit]
            purchase.choices = purchase.choices[:result_limit]
            purchase.pending = purchase.pending[:max(0, result_limit - len(products))]
            purchase.pending_omitted = pending_total - len(purchase.pending)
            purchase.choices_omitted = choices_total - len(purchase.choices)
            purchase.status = "verified" if products else "pending" if purchase.pending else "empty"
            purchase.next_action = result_next_action(
                purchase.status,
                purchase.pending,
                excluded,
                purchase.pending_omitted,
                purchase.choices_omitted,
                coverage,
                request=params.purchase,
                stock_limit=purchase.stock_limit,
                budget_floor=purchase.budget_floor,
                chosen_total=(
                    purchase.choices[0].total
                    if purchase.status == "verified" and purchase.choices
                    else None
                ),
                chosen_platform=(
                    purchase.choices[0].platform
                    if purchase.status == "verified" and purchase.choices
                    else None
                ),
            )
            if purchase.status == "verified" and purchase.choices:
                # 截断后重算提示会丢掉下单动作，这里按保留的首条报价重新写回。
                purchase.next_action = verified_next_action(
                    purchase.choices,
                    products[0].specifications.get("purchase_stock"),
                    purchase.next_action,
                )
        else:
            sort_by = params.sort_by or "unit_price"
            products = Comparator().compare(all_products, sort_by, excluded=excluded).products
            products = products[: max(0, params.limit)]

        return SearchResult(
            keyword=params.keyword,
            platforms=params.platforms,
            products=products,
            purchase=purchase,
            excluded=excluded,
            stats=stats,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    def resume(self, task_id: str) -> SearchResult:
        """从已保存的分页进度继续采集，避免异常后从第一页重新检索。"""
        if self.tasks is None or self.repository is None:
            raise RuntimeError("resume requires task and product repositories")
        context = self.tasks.load(task_id)
        if context is None:
            raise ValueError(f"task not found: {task_id}")
        if context.status is TaskStatus.COMPLETED:
            raise ValueError(f"task already completed: {task_id}")
        if context.status is TaskStatus.CANCELLED:
            raise ValueError(f"task cancelled: {task_id}")
        if context.status is TaskStatus.MANUAL_REQUIRED:
            logger.info("task %s resumes after manual takeover", task_id)

        if context.params:
            params = SearchParams.model_validate(context.params)
        else:
            params = SearchParams(
                platforms=[context.platform],
                keyword=context.keyword,
                filters=context.filters,
            )
        params = params.model_copy(update={"platforms": [context.platform]})
        self.control.clear_pause(task_id)
        return self.search(params, resume_context=context)

    # ---------- 单平台流程 ----------
    def _search_platform(
        self,
        adapter: BaseShoppingAdapter,
        params: SearchParams,
        resume_context: TaskContext | None = None,
        coverage: PurchaseCoverage | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> tuple[list[Product], list[ExcludedItem], PlatformStat]:
        context = resume_context or TaskContext(
            platform=adapter.platform,
            keyword=params.keyword,
            filters=params.filters,
            params=params.model_dump(mode="json"),
        )
        if not context.params:
            context.params = params.model_dump(mode="json")
        was_manual = context.status is TaskStatus.MANUAL_REQUIRED
        machine = TaskStateMachine()
        excluded: list[ExcludedItem] = []
        excluded_products: list[Product] = []
        stat = PlatformStat(platform=adapter.platform)
        stat.task_id = context.task_id

        prior_products: list[Product] = []
        if resume_context is not None and self.repository is not None and context.collected_ids:
            prior_products = self.repository.get_many(context.collected_ids)
            logger.info(
                "%s: resume task %s from page %s with %s saved products",
                adapter.platform,
                context.task_id,
                context.page,
                len(prior_products),
            )
        purchase_prefix = f"purchase:{context.task_id}:"
        persisted_ids = {
            key for key in context.collected_ids
            if coverage is None or key.startswith(purchase_prefix)
        }

        def record_id(product: Product) -> str:
            if coverage is not None:
                return purchase_offer_storage_id(context.task_id, product)
            return product_storage_id(product)

        def persist(products: list[Product]) -> list[str]:
            ids = [record_id(product) for product in products]
            if self.repository is not None:
                for product, key in zip(products, ids, strict=True):
                    self.repository.upsert(product, record_id=key)
            return ids

        def note_verify_budget(products: list[Product]) -> None:
            if coverage is not None and any(
                product.specifications.get("verification_stage")
                in {"verify_budget", "verify_page_budget"}
                for product in products
            ):
                coverage.verify_budget_exhausted = True
        purchase_products: list[Product] = []
        prior_purchase_products: list[Product] = []

        def purchase_filtered(product: Product) -> ExcludedItem | None:
            if params.purchase is not None:
                sku_evidence = product.purchase_evidence.get("sku")
                detail_terms_proven = (
                    sku_evidence is not None and sku_evidence.status == "confirmed"
                )
                missing = (
                    [] if detail_terms_proven
                    else missing_title_terms(product, params.purchase)
                )
                if missing:
                    return ExcludedItem(
                        product_ref=product.source_ref,
                        title=product.title,
                        reason="purchase:missing_title_terms",
                        evidence_reasons={
                            "title": "标题未包含必要条件：" + "、".join(missing),
                        },
                    )
            reason = self._local_filter_reason(
                product, params.filters, defer_unverified=params.purchase is not None
            )
            if reason:
                return ExcludedItem(
                    product_ref=product.source_ref, title=product.title, reason=reason
                )
            return None

        def verified_filter_reason(product: Product) -> str | None:
            """采购模式按核价后的实际总价与已核实规格判断价格和品牌条件。"""
            if (
                params.purchase is None
                or product.actual_price is None
                or not offer_is_fresh(product, params.purchase.evidence_max_age_seconds)
            ):
                return None
            return self._local_filter_reason(product, params.filters, verified=True)

        if coverage is not None:
            coverage.verify_attempts = context.purchase_verify_attempts
            coverage.scanned = len(prior_products)
            for product in prior_products:
                if record_id(product) not in persisted_ids or not product.purchase_evidence:
                    self._clear_purchase_evidence(product)
                    # 续采不会回到已保存卡片重新核价，需说明该候选的真实缺口。
                    product.specifications["verification_stage"] = "resume_pending"
                if excluded_item := purchase_filtered(product):
                    excluded.append(excluded_item)
                elif (reason := verified_filter_reason(product)) is not None:
                    excluded.append(
                        ExcludedItem(
                            product_ref=product.source_ref, title=product.title, reason=reason
                        )
                    )
                else:
                    prior_purchase_products.append(product)

        def save_purchase_attempt(attempts: int) -> None:
            context.purchase_verify_attempts = attempts
            context.purchase_page_verify_attempts += 1
            save(TaskStatus.COLLECTING)

        def save(status: TaskStatus, error: str | None = None) -> None:
            with self.task_lock:
                if status in {
                    TaskStatus.LAUNCHING, TaskStatus.SEARCHING, TaskStatus.COLLECTING,
                    TaskStatus.VERIFYING, TaskStatus.COMPLETED,
                }:
                    self._checkpoint(context.task_id)
                context.update_status(status, error=error)
                if self.tasks is not None:
                    self.tasks.save(context)

        def finish_requested() -> tuple[list[Product], list[ExcludedItem], PlatformStat] | None:
            task_id = context.task_id
            if self.control.is_cancelled(task_id):
                target, message = TaskStatus.CANCELLED, str(TaskCancelled(task_id))
            elif self.control.is_paused(task_id):
                target, message = TaskStatus.PAUSED, str(TaskPaused(task_id))
            else:
                return None
            result = self._finish_interrupted(
                machine, context, save, stat, excluded, target, message
            )
            if coverage is not None:
                coverage.stop_reason = target.value
                if target is TaskStatus.PAUSED:
                    available = prior_purchase_products + purchase_products
                    for product in available:
                        if product.specifications.get("verification_stage") in {
                            None, "not_attempted", "opening_detail", "reading_detail",
                        }:
                            product.specifications["verification_stage"] = "interrupted"
                    note_verify_budget(available)
                    return available, excluded, stat
            return result

        def on_page(page_number: int, page_products: list[Product]) -> None:
            nonlocal purchase_products
            if page_number != context.page:
                context.purchase_page_verify_attempts = 0
            context.page = page_number
            if self.repository is not None and page_products:
                page_ids = persist(page_products)
                context.collected_ids.extend(page_ids)
                persisted_ids.update(page_ids)
            save(TaskStatus.COLLECTING)
            self._checkpoint(context.task_id)
            if coverage is not None and params.purchase is not None:
                stat.pages += 1
                coverage.scanned += len(page_products)
                candidates = []
                for product in page_products:
                    if excluded_item := purchase_filtered(product):
                        excluded.append(excluded_item)
                    else:
                        candidates.append(product)
                purchase_products.extend(candidates)
                ordered = sorted(
                    candidates, key=lambda product: verification_priority(product, params.purchase)
                )
                page_cap = params.purchase.verify_per_page
                verify_params = params
                page_capped = False
                if page_cap is not None:
                    remaining_on_page = max(0, page_cap - context.purchase_page_verify_attempts)
                    page_capped = (
                        remaining_on_page < len(ordered)
                        and coverage.verify_attempts + remaining_on_page < params.verify_limit
                    )
                    verify_params = params.model_copy(update={
                        "verify_limit": min(
                            params.verify_limit, coverage.verify_attempts + remaining_on_page
                        ),
                    })
                try:
                    self._verify(
                        adapter, ordered, verify_params, excluded, excluded_products,
                        context.task_id, coverage, should_stop, save_purchase_attempt,
                        page_capped,
                    )
                    kept: list[Product] = []
                    for product in candidates:
                        reason = verified_filter_reason(product)
                        if reason is None:
                            kept.append(product)
                            continue
                        purchase_products = [
                            offer for offer in purchase_products if offer is not product
                        ]
                        excluded.append(
                            ExcludedItem(
                                product_ref=product.source_ref,
                                title=product.title,
                                reason=reason,
                            )
                        )
                    candidates[:] = kept
                finally:
                    persist(candidates)

        try:
            self._checkpoint(context.task_id)
            profile = getattr(adapter, "profile", None)
            if (
                self.allowed_packages
                and profile is not None
                and profile.package_name not in self.allowed_packages
            ):
                raise RuntimeError(f"package {profile.package_name} is not in the allowed list")

            machine.transition(TaskStatus.LAUNCHING)
            save(TaskStatus.LAUNCHING)
            self._throttle()
            if adapter.device.is_screen_on() is False:
                raise RuntimeError("设备锁屏，任务已暂停，解锁后调用 resumeSearch 继续")
            check_results = getattr(adapter, "has_search_results", None)
            has_current_results = was_manual and check_results and check_results(params.keyword)
            if not has_current_results:
                adapter.launch()
                self._assert_no_manual(adapter)

            machine.transition(TaskStatus.SEARCHING)
            save(TaskStatus.SEARCHING)
            self._throttle()
            if not has_current_results:
                adapter.search(params.keyword)
            adapter.apply_filters(params.filters)
            self._assert_no_manual(adapter)
            self._checkpoint(context.task_id)

            machine.transition(TaskStatus.COLLECTING)
            save(TaskStatus.COLLECTING)
            deduplicator = Deduplicator(
                enabled=params.deduplicate, exact_offers=params.purchase is not None
            )
            for product in prior_products:
                deduplicator.add(product)
            collector = Collector(
                adapter,
                deduplicator=deduplicator,
                sleep=self._sleep,
                page_interval=self.page_interval,
            )
            page_limit = self.max_pages
            scan_limit = params.scan_limit if params.scan_limit is not None else params.limit
            if params.purchase is not None:
                scan_limit = params.purchase.scan_limit
                if params.purchase.max_pages is not None:
                    page_limit = min(page_limit, params.purchase.max_pages)
            remaining = max(0, scan_limit - len(prior_products))
            if remaining > 0:
                collection = collector.collect(
                    limit=remaining,
                    max_pages=page_limit,
                    start_page=max(1, context.page),
                    on_page=on_page,
                    should_stop=should_stop if coverage is not None else None,
                )
            else:
                collection = CollectionResult(stop_reason="limit")

            products: list[Product] = list(prior_products)
            for product in collection.products if coverage is None else []:
                reason = self._local_filter_reason(
                    product, params.filters, defer_unverified=params.verify_sku
                )
                if reason:
                    excluded_products.append(product)
                    excluded.append(
                        ExcludedItem(
                            product_ref=product.source_ref, title=product.title, reason=reason
                        )
                    )
                else:
                    products.append(product)

            machine.transition(TaskStatus.VERIFYING)
            save(TaskStatus.VERIFYING)
            if coverage is None:
                products = self._verify(
                    adapter, products, params, excluded, excluded_products, context.task_id
                )
            else:
                coverage.stop_reason = (
                    "time_budget" if should_stop is not None and should_stop()
                    else collection.stop_reason
                )
                products = prior_purchase_products + purchase_products
            stat.verified = sum(1 for product in products if product.price_verified)

            with self.task_lock:
                self._checkpoint(context.task_id)
                final_ids = persist(products)
                if self.repository is not None:
                    stale_ids = persisted_ids.difference(final_ids)
                    if stale_ids:
                        self.repository.delete_many(list(stale_ids))

                context.collected_ids = list(dict.fromkeys(final_ids))
                machine.transition(TaskStatus.COMPLETED)
                stat.status = "completed"
                stat.collected = len(products)
                stat.excluded = len(excluded)
                stat.pages = collection.pages_scanned
                stat.duplicates = collection.duplicates
                stat.perception = self._perception_counts(products)
                save(TaskStatus.COMPLETED)
                self.control.clear(context.task_id)
            note_verify_budget(products)
            return products, excluded, stat

        except (TaskPaused, TaskCancelled):
            with self.task_lock:
                interrupted = finish_requested()
                if interrupted is not None:
                    return interrupted
                raise
        except Exception as exc:  # noqa: BLE001 - 平台失败需记录并继续其他平台
            kind = classify_error(exc)
            logger.warning("%s search failed (%s): %s", adapter.platform, kind.value, exc)
            with self.task_lock:
                interrupted = finish_requested()
                if interrupted is not None:
                    return interrupted
            self._enter_recovery(machine, adapter, kind)
            message = str(exc)
            if kind is ErrorKind.MANUAL_REQUIRED:
                message = f"{message}；完成后调用 resumeSearch 从当前页继续"
            stat.status = (
                "manual_required"
                if machine.status is TaskStatus.MANUAL_REQUIRED
                else "paused"
                if machine.status is TaskStatus.PAUSED
                else "failed"
            )
            stat.error = message
            stat.excluded = len(excluded) + 1
            excluded.append(
                ExcludedItem(
                    title=f"{adapter.platform} 检索失败", reason=f"{kind.value}: {message}"
                )
            )
            with self.task_lock:
                interrupted = finish_requested()
                if interrupted is not None:
                    return interrupted
                save(machine.status, error=message)
            if coverage is not None:
                coverage.stop_reason = stat.status
                available = prior_purchase_products + purchase_products
                if kind is ErrorKind.MANUAL_REQUIRED:
                    for product in available:
                        if product.specifications.get("verification_stage") == "not_attempted":
                            product.specifications["verification_stage"] = "manual_required"
                note_verify_budget(available)
                stat.collected = len(available)
                return available, excluded, stat
            return [], excluded, stat

    def _verify(
        self,
        adapter: BaseShoppingAdapter,
        products: list[Product],
        params: SearchParams,
        excluded: list[ExcludedItem],
        excluded_products: list[Product],
        task_id: str | None = None,
        coverage: PurchaseCoverage | None = None,
        should_stop: Callable[[], bool] | None = None,
        on_attempt: Callable[[int], None] | None = None,
        page_capped: bool = False,
    ) -> list[Product]:
        if params.purchase is not None:
            for product in products:
                self._clear_purchase_evidence(product)
                product.specifications["verification_stage"] = (
                    "not_attempted" if params.verify_sku else "verification_disabled"
                )

        if not params.verify_sku:
            return products

        if params.purchase is not None:
            set_region = getattr(adapter, "set_purchase_region", None)
            if set_region is not None:
                set_region(params.purchase.region)
            set_sku = getattr(adapter, "set_purchase_sku", None)
            if set_sku is not None and params.purchase.sku:
                set_sku(params.purchase.sku)
        keep: list[Product] = []
        attempts = coverage.verify_attempts if coverage is not None else 0
        limit = max(0, params.verify_limit)
        for index, product in enumerate(products):
            if should_stop and should_stop():
                if params.purchase is not None:
                    for remaining in products[index:]:
                        remaining.specifications["verification_stage"] = "time_budget"
                break
            if task_id is not None:
                self._checkpoint(task_id)
            # 已核价、断点恢复后缺少节点引用或超出核价上限时，保留现有数据
            if product.price_verified or product.source_ref is None or attempts >= limit:
                if params.purchase is not None:
                    if product.source_ref is None:
                        stage = "missing_card_reference"
                    elif page_capped:
                        # 约束来自每页核价上限时，再提高 verify_limit 不会解锁这些候选。
                        stage = "verify_page_budget"
                    else:
                        stage = "verify_budget"
                    product.specifications["verification_stage"] = stage
                keep.append(product)
                continue
            attempts += 1
            if coverage is not None:
                coverage.verify_attempts = attempts
            if on_attempt is not None:
                on_attempt(attempts)
            try:
                if params.purchase is not None:
                    product.specifications["verification_stage"] = "opening_detail"
                    if not adapter.open_purchase_product(product):
                        product.specifications["verification_stage"] = "card_not_relocated"
                        keep.append(product)
                        continue
                    try:
                        product.specifications["verification_stage"] = "reading_detail"
                        read_target = getattr(adapter, "read_targeted_purchase_offer", None)
                        prefix = params.purchase.sku_option_prefix
                        if prefix and read_target:
                            detail, skus = read_target(prefix)
                        else:
                            detail, skus = adapter.read_purchase_offer()
                        listed = product.model_copy()
                        collect_purchase_evidence(
                            product, detail, skus, params.purchase, card_relocated=True,
                        )
                        note_option_selection(
                            product, params.purchase, read_target is not None
                        )
                        product.specifications["verification_stage"] = "evidence_collected"
                    except Exception as exc:
                        if classify_error(exc) is not ErrorKind.MANUAL_REQUIRED:
                            self._safe_back(adapter)
                        raise
                    self._safe_back(adapter)
                    recheck = getattr(adapter, "recheck_purchase_identity", None)
                    evidence = product.purchase_evidence
                    observed_identity = evidence.get("identity")
                    if (
                        recheck and detail.product_id
                        and (observed_identity is None or observed_identity.status == "unknown")
                        and all(key in evidence and evidence[key].status == "confirmed"
                                for key in ("link", "sku", "stock", "delivery", "total"))
                    ):
                        if identity := recheck(listed, detail.product_id):
                            evidence["identity"] = identity
                    keep.append(product)
                    continue
                price = self._verify_product(adapter, product)
            except Exception as exc:  # noqa: BLE001 - 单个商品核价失败不阻断整批
                kind = classify_error(exc)
                if params.purchase is not None and kind is not ErrorKind.MANUAL_REQUIRED:
                    product.specifications["verification_error"] = kind.value
                if kind is ErrorKind.MANUAL_REQUIRED:
                    raise
                logger.warning("verify failed for %s: %s", product.title, exc)
                if params.purchase is not None:
                    keep.append(product)
                    continue
                excluded_products.append(product)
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
                excluded_products.append(product)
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
                excluded_products.append(product)
                excluded.append(
                    ExcludedItem(
                        product_ref=product.source_ref, title=product.title, reason=reason
                    )
                )
                continue
            keep.append(product)

        if params.purchase is None:
            filtered: list[Product] = []
            for product in keep:
                reason = self._local_filter_reason(
                    product, params.filters, verified=product.price_verified
                )
                if reason:
                    excluded_products.append(product)
                    excluded.append(
                        ExcludedItem(
                            product_ref=product.source_ref, title=product.title, reason=reason
                        )
                    )
                else:
                    filtered.append(product)
            keep = filtered

        return keep

    @staticmethod
    def _clear_purchase_evidence(product: Product) -> None:
        product.purchase_evidence.clear()
        for field in (
            "observed_sku_prices", "observed_store_terms", "observed_hardware_specs",
            "observed_stock",
            "verified_delivery_region",
            "verified_sku_attributes",
            "verified_condition",
            "verification_stage",
            "verification_error",
        ):
            product.specifications.pop(field, None)
        product.purchase_price = None
        product.price_verified = False
        product.actual_price = None
        product.shipping = None
        product.unit_price = None

    def _verify_product(self, adapter: BaseShoppingAdapter, product: Product) -> PriceResult:
        if product.source_ref:
            adapter.open_product(product.source_ref)
        detail = adapter.get_product_detail()
        if detail.title:
            product.title = detail.title
        product.shop_name = detail.shop_name or product.shop_name
        product.original_price = detail.original_price or product.original_price
        product.shipping = (
            detail.shipping if detail.shipping is not None else product.shipping
        )
        product.product_url = detail.product_url or product.product_url

        skus = adapter.get_skus()
        if skus:
            sku = skus[0]
            if sku.attributes:
                product.specifications.update(sku.attributes)
            price = adapter.get_actual_price(sku, shipping=product.shipping)
        else:
            price = calculate_actual_price(
                display_price=product.display_price,
                sku_price=product.display_price,
                shipping=product.shipping,
            )

        if not product.product_url:
            try:
                product.product_url = adapter.get_product_link()
            except Exception as exc:  # noqa: BLE001 - 分享链接失败不影响核价
                logger.debug("link extraction failed for %s: %s", product.title, exc)

        product.actual_price = price.final_price
        product.price_verified = price.verified
        product.unit_price = price.unit_price or compute_unit_price(
            price.final_price, self._extract_quantity(product)
        )
        adapter.back_to_list()
        return price

    # ---------- 工具 ----------
    @staticmethod
    def _perception_counts(products: list[Product]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for product in products:
            counts[product.data_source] = counts.get(product.data_source, 0) + 1
        return dict(sorted(counts.items()))

    def _checkpoint(self, task_id: str) -> None:
        """在页边界与核价循环中响应暂停/取消请求。"""
        if self.control.is_cancelled(task_id):
            raise TaskCancelled(task_id)
        if self.control.is_paused(task_id):
            raise TaskPaused(task_id)

    @staticmethod
    def _finish_interrupted(
        machine: TaskStateMachine,
        context: TaskContext,
        save: Callable[[TaskStatus, str | None], None],
        stat: PlatformStat,
        excluded: list[ExcludedItem],
        target: TaskStatus,
        message: str,
    ) -> tuple[list[Product], list[ExcludedItem], PlatformStat]:
        try:
            machine.transition(target)
        except InvalidTransition:
            pass
        stat.status = "paused" if target is TaskStatus.PAUSED else "cancelled"
        stat.error = message
        stat.collected = len(context.collected_ids)
        save(target, error=message)
        return [], excluded, stat

    def _throttle(self) -> None:
        """限制设备操作频率，避免短时间内高频点击。"""
        if self.min_action_interval <= 0:
            return
        now = time.monotonic()
        wait = self.min_action_interval - (now - self._last_action)
        if wait > 0:
            self._sleep(wait)
        self._last_action = time.monotonic()

    def _assert_no_manual(self, adapter: BaseShoppingAdapter) -> None:
        tree = adapter.device.get_ui_tree(refresh=True)
        for node in tree.iter_nodes():
            content = f"{node.text} {node.description}"
            if any(keyword in content for keyword in MANUAL_KEYWORDS):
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
            else TaskStatus.PAUSED
            if kind is ErrorKind.DEVICE_LOCKED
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
    def _normalize_text(value: str) -> str:
        """统一全半角、大小写与空白，避免筛选受排版差异影响。"""
        return "".join(unicodedata.normalize("NFKC", value).casefold().split())

    @staticmethod
    def _local_filter_reason(
        product: Product,
        filters: dict,
        verified: bool = False,
        defer_unverified: bool = False,
    ) -> str | None:
        if not defer_unverified:
            value = (
                product.actual_price
                if verified and product.actual_price is not None
                else product.display_price
            )
            price_max = filters.get("price_max")
            price_min = filters.get("price_min")
            if price_max is not None and value is not None and value > float(price_max):
                return "price_above_max"
            if price_min is not None and value is not None and value < float(price_min):
                return "price_below_min"
            brand = filters.get("brand")
            if brand:
                evidence = SearchService._brand_evidence(product)
                if not evidence:
                    return "brand_unverified"
                expected = SearchService._normalize_text(str(brand))
                if expected and not any(expected in item for item in evidence):
                    return "brand_mismatch"
        weight = filters.get("weight")
        if weight:
            matched = SearchService._match_weight(product, str(weight))
            if matched is None:
                return "weight_unverified"
            if not matched:
                return "weight_mismatch"
        quantity_min = filters.get("quantity_min")
        if quantity_min is not None:
            quantity = SearchService._extract_product_quantity(product)
            if quantity is None:
                return "quantity_unverified"
            if quantity < float(quantity_min):
                return "quantity_below_min"
        exclude_keywords = filters.get("exclude_keywords") or []
        title = SearchService._normalize_text(product.title)
        if any(
            keyword and keyword in title
            for keyword in (
                SearchService._normalize_text(str(item)) for item in exclude_keywords
            )
        ):
            return "excluded_keyword"
        return None

    @staticmethod
    def _brand_evidence(product: Product) -> list[str]:
        evidence = []
        if product.brand:
            evidence.append(SearchService._normalize_text(product.brand))
        sources: list[dict] = [product.specifications]
        verified = product.specifications.get("verified_sku_attributes")
        if isinstance(verified, dict):
            sources.append(verified)
        for source in sources:
            for key, value in source.items():
                if (
                    isinstance(value, str)
                    and SearchService._normalize_text(str(key)) in {"品牌", "brand"}
                ):
                    evidence.append(SearchService._normalize_text(value))
        return [item for item in evidence if item]

    @staticmethod
    def _extract_quantity(product: Product) -> int | None:
        raw = product.specifications.get("数量") or product.specifications.get("quantity")
        if raw is None:
            return None
        match = re.search(r"\d+", str(raw))
        return int(match.group()) if match else None

    @staticmethod
    def _extract_product_quantity(product: Product) -> float | None:
        quantity = SearchService._extract_quantity(product)
        if quantity is not None:
            return float(quantity)
        matches = _QUANTITY_PATTERN.findall(SearchService._normalize_text(product.title))
        if not matches:
            return None
        return max(float(amount) for amount, _ in matches)

    @staticmethod
    def _match_weight(product: Product, expected: str) -> bool | None:
        expected_match = _WEIGHT_CAPTURE.match(SearchService._normalize_text(expected))
        if expected_match is None:
            return None
        expected_amount = float(expected_match.group(1))
        expected_unit = expected_match.group(2)
        texts = [product.title, *(
            value for value in product.specifications.values() if isinstance(value, str)
        )]
        observed: list[tuple[str, float]] = []
        for text in texts:
            for amount, unit in _WEIGHT_PATTERN.findall(SearchService._normalize_text(text)):
                observed.append((unit, float(amount)))
        if expected_unit is None:
            if not observed:
                return None
            return any(amount == expected_amount for _, amount in observed)
        expected_kind, expected_value = _weight_value(expected_amount, expected_unit)
        if expected_kind is None:
            return None
        comparable = [
            _weight_value(amount, unit)
            for unit, amount in observed
            if _weight_value(amount, unit)[0] == expected_kind
        ]
        if not comparable:
            return None
        return any(abs(value - expected_value) < 0.001 for _, value in comparable)


_WEIGHT_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?)(kg|千克|公斤|g|克|斤|ml|毫升|l|升)", re.IGNORECASE
)
_WEIGHT_CAPTURE = re.compile(
    r"(\d+(?:\.\d+)?)(kg|千克|公斤|g|克|斤|ml|毫升|l|升)?", re.IGNORECASE
)
_QUANTITY_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?)(张|抽|片|包|卷|个|支|只|件|袋|盒|瓶|双|条|本|台|套|枚|粒|米)"
)


def _weight_value(amount: float, unit: str) -> tuple[str | None, float]:
    if unit in {"g", "克"}:
        return "mass", amount
    if unit in {"kg", "千克", "公斤"}:
        return "mass", amount * 1000
    if unit == "斤":
        return "mass", amount * 500
    if unit in {"ml", "毫升"}:
        return "volume", amount
    if unit in {"l", "升"}:
        return "volume", amount * 1000
    return None, amount
