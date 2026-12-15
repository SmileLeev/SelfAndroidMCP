from __future__ import annotations

from collections.abc import Callable
from threading import Lock
from urllib.parse import urlsplit

from pydantic import ValidationError

from adapters import build_adapter
from adapters.base import BaseShoppingAdapter
from adapters.douyin import resolve_douyin_product_url
from core.config import Config, SearchConfig
from core.device import DeviceController
from core.recovery import ErrorKind, classify_error
from models.product import Product
from models.recommendation import PurchaseEvidence, PurchaseRequirements
from models.result import ExcludedItem, PurchaseCoverage, PurchaseResult, SearchParams
from models.task import TaskContext, TaskStatus
from perception.ocr import OcrFallback, build_ocr_engine
from perception.pipeline import PerceptionPipeline
from services.comparator import Comparator
from services.price_calculator import calculate_actual_price
from services.product_parser import product_id_from_url
from services.recommendation import (
    classify_purchase,
    collect_purchase_evidence,
    missing_title_terms,
    note_option_selection,
    orderable_title,
    result_next_action,
)
from services.search import SearchService
from storage.database import Database
from storage.repository import ProductRepository, TaskRepository

_URL_PLATFORMS = {
    "item.jd.com": "jd",
    "item.m.jd.com": "jd",
    "mobile.yangkeduo.com": "pdd",
    "item.taobao.com": "taobao",
    "detail.tmall.com": "taobao",
    "v.douyin.com": "douyin",
    "www.iesdouyin.com": "douyin",
}


def _platform_from_url(value: str) -> str | None:
    """按商品链接域名判断平台，省去调用方重复指定 taobao/jd；未知域名返回 None。"""
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if url.scheme != "https":
        return None
    return _URL_PLATFORMS.get(url.netloc)


def build_service(config: Config, controller: DeviceController) -> SearchService:
    adapters: dict[str, BaseShoppingAdapter] = {}
    for platform in config.platforms.enabled:
        adapter = build_adapter(platform, controller)
        if config.perception.enabled:
            adapter.perception = PerceptionPipeline(
                adapter.parser,
                device=controller,
                ocr=OcrFallback(
                    build_ocr_engine(
                        config.perception.ocr_lang, config.perception.ocr_engine
                    )
                ),
            )
        adapters[platform] = adapter
    database = Database(config.storage.database)
    return SearchService(
        adapters=adapters,
        repository=ProductRepository(database),
        task_repository=TaskRepository(database),
        page_interval=config.search.page_interval,
        max_pages=config.search.max_pages,
        allowed_packages=config.safety.allowed_packages,
        min_action_interval=config.safety.min_action_interval,
    )


def _lazy_service(factory: Callable[[], SearchService]) -> Callable[[], SearchService]:
    holder: dict[str, SearchService] = {}
    lock = Lock()

    def get() -> SearchService:
        with lock:
            if "service" not in holder:
                holder["service"] = factory()
            return holder["service"]

    return get


_PURCHASE_FIELD_HINTS = {
    "sku": 'purchase.sku 需为规格键值对象，例如 {"显存": "12GB"}',
    "sku_option_prefix": "purchase.sku_option_prefix 需为至少 8 个字符的字符串",
    "required_title_terms": (
        'purchase.required_title_terms 需为字符串列表，例如 ["RTX 3060"]'
    ),
    "quantity": "purchase.quantity 需为大于 0 的整数",
    "unit": "purchase.unit 需为非空字符串，例如 张、袋、盒、克",
    "max_total": "purchase.max_total 需为不小于 0 的数字（元）",
    "region": "purchase.region 需为非空字符串，例如 上海市 浦东新区",
    "condition": 'purchase.condition 只能是 "new" 或 "used"',
    "service_tags": 'purchase.service_tags 需为字符串列表，例如 ["七天无理由"]',
    "preferred_service_tags": "purchase.preferred_service_tags 需为字符串列表",
    "scan_limit": "purchase.scan_limit 需为大于 0 的整数",
    "max_pages": "purchase.max_pages 需为大于 0 的整数",
    "verify_per_page": "purchase.verify_per_page 需为大于 0 的整数",
    "timeout_seconds": "purchase.timeout_seconds 需为大于 0 的秒数",
    "evidence_max_age_seconds": "purchase.evidence_max_age_seconds 需为大于 0 的秒数",
}


def _purchase_requirements(payload: object) -> PurchaseRequirements:
    """把校验错误翻成可直接修改的字段说明，避免把原始报错抛给调用方。"""
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ValueError('purchase 需为对象，例如 {"quantity": 25, "unit": "袋"}')
    try:
        return PurchaseRequirements.model_validate(payload)
    except ValidationError as exc:
        hints: list[str] = []
        for error in exc.errors():
            field = str(error["loc"][0]) if error["loc"] else ""
            if error["type"] == "extra_forbidden":
                hint = f"purchase.{field} 不是支持的采购条件字段"
            else:
                hint = _PURCHASE_FIELD_HINTS.get(
                    field, f"purchase.{field} 取值不合法" if field else "purchase 取值不合法"
                )
            if hint not in hints:
                hints.append(hint)
        raise ValueError("；".join(hints) + "；请修正后重试") from None


def tool_specs(
    service_factory: Callable[[], SearchService],
    controller_factory: Callable[[], DeviceController],
    search_config: SearchConfig | None = None,
) -> list[dict]:
    """业务级 MCP 工具，对应 README 9.2。"""
    get_service = _lazy_service(service_factory)

    def _search_params(arguments: dict) -> SearchParams:
        provided = set(arguments)
        options = arguments.get("options")
        if isinstance(options, dict):
            provided.update(options)
        params = SearchParams.model_validate(arguments)
        # 采购模式按 purchase.scan_limit 扫描；调用方只给顶层 scan_limit 时沿用同一预算，
        # 避免一次调用悄悄扫到 purchase 的默认上限。
        raw_purchase = arguments.get("purchase")
        if (
            params.purchase is not None
            and isinstance(raw_purchase, dict)
            and "scan_limit" not in raw_purchase
            and "scan_limit" in provided
            and params.scan_limit is not None
        ):
            params = params.model_copy(update={
                "purchase": params.purchase.model_copy(
                    update={"scan_limit": params.scan_limit}
                )
            })
        if search_config is None:
            return params
        updates = {}
        if "limit" not in provided:
            updates["limit"] = search_config.limit
        if "scan_limit" not in provided and "limit" not in provided:
            updates["scan_limit"] = search_config.limit
        if "verify_sku" not in provided:
            # 采购请求必须经过核价才能一次给出可下单建议，不能被普通检索的默认开关关掉。
            updates["verify_sku"] = (
                True if params.purchase is not None else search_config.verify_sku
            )
        if "verify_limit" not in provided:
            updates["verify_limit"] = search_config.verify_limit
        return params.model_copy(update=updates)

    def search_products(arguments: dict) -> dict:
        result = get_service().search(_search_params(arguments)).model_dump(mode="json")
        if result.get("purchase") is None:
            result.pop("purchase", None)
        return result

    def collect_products(arguments: dict) -> dict:
        platform = arguments.get("platform")
        keyword = arguments.get("keyword")
        if not platform or not keyword:
            raise ValueError("platform and keyword are required")
        default_limit = search_config.limit if search_config is not None else 50
        scan_limit = arguments.get("scan_limit")
        params = SearchParams(
            platforms=[platform],
            keyword=keyword,
            filters=arguments.get("filters") or {},
            limit=int(arguments.get("limit", default_limit)),
            scan_limit=int(scan_limit) if scan_limit is not None else None,
            verify_sku=False,
            sort_by=None,
        )
        result = get_service().search(params)
        return {"products": [product.model_dump(mode="json") for product in result.products]}

    def resume_search(arguments: dict) -> dict:
        task_id = arguments.get("taskId")
        if not task_id:
            raise ValueError("taskId is required")
        result = get_service().resume(str(task_id)).model_dump(mode="json")
        if result.get("purchase") is None:
            result.pop("purchase", None)
        return result

    def _load_task(task_id: str) -> tuple[SearchService, TaskContext]:
        service = get_service()
        if service.tasks is None:
            raise RuntimeError("task repository is not configured")
        context = service.tasks.load(task_id)
        if context is None:
            raise ValueError(f"task not found: {task_id}")
        return service, context

    _TERMINAL = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
    _RESUMABLE = {
        TaskStatus.PAUSED,
        TaskStatus.MANUAL_REQUIRED,
        TaskStatus.FAILED,
        TaskStatus.RECOVERING,
    }
    _HINTS = {
        TaskStatus.MANUAL_REQUIRED: "请在设备上完成验证码或安全验证后调用 resumeSearch 续采",
        TaskStatus.PAUSED: "解除锁屏或恢复设备连接后调用 resumeSearch 续采",
        TaskStatus.FAILED: "可调用 resumeSearch 从当前页重试",
        TaskStatus.COMPLETED: "任务已完成",
        TaskStatus.CANCELLED: "任务已取消，不可续采",
    }

    def _progress_payload(context: TaskContext) -> dict:
        return {
            "taskId": context.task_id,
            "platform": context.platform,
            "keyword": context.keyword,
            "status": context.status.value,
            "page": context.page,
            "collected": len(context.collected_ids),
            "error": context.error,
            "updatedAt": context.updated_at,
            "resumable": context.status in _RESUMABLE,
            "hint": _HINTS.get(context.status, "任务运行中，可稍后再次查询进度"),
        }

    def _require_task_id(arguments: dict) -> str:
        task_id = arguments.get("taskId")
        if not task_id:
            raise ValueError("taskId is required")
        return str(task_id)

    def pause_task(arguments: dict) -> dict:
        task_id = _require_task_id(arguments)
        with get_service().task_lock:
            service, context = _load_task(task_id)
            if context.status in _TERMINAL:
                raise ValueError(f"task {task_id} is {context.status.value}, cannot pause")
            service.control.request_pause(task_id)
            if context.status is not TaskStatus.PAUSED:
                context.update_status(TaskStatus.PAUSED)
                service.tasks.save(context)
            return _progress_payload(context)

    def cancel_task(arguments: dict) -> dict:
        task_id = _require_task_id(arguments)
        with get_service().task_lock:
            service, context = _load_task(task_id)
            if context.status in _TERMINAL:
                raise ValueError(f"task {task_id} is {context.status.value}, cannot cancel")
            service.control.request_cancel(task_id)
            context.update_status(TaskStatus.CANCELLED)
            service.tasks.save(context)
            return _progress_payload(context)

    def get_task_progress(arguments: dict) -> dict:
        task_id = _require_task_id(arguments)
        _, context = _load_task(task_id)
        return _progress_payload(context)

    def list_tasks(_: dict) -> dict:
        service = get_service()
        if service.tasks is None:
            raise RuntimeError("task repository is not configured")
        return {"tasks": [_progress_payload(context) for context in service.tasks.list_all()]}

    def _adapter(platform: str) -> BaseShoppingAdapter:
        service = get_service()
        adapter = service.adapters.get(platform)
        if adapter is None:
            raise ValueError(f"platform not enabled: {platform}")
        return adapter

    def get_product_detail(arguments: dict) -> dict:
        adapter = _adapter(str(arguments.get("platform", "")))
        adapter.open_product(arguments.get("productRef"))
        return adapter.get_product_detail().model_dump(mode="json")

    def get_product_skus(arguments: dict) -> dict:
        adapter = _adapter(str(arguments.get("platform", "")))
        adapter.open_product(arguments.get("productRef"))
        skus = adapter.get_skus()
        return {"skus": [sku.model_dump(mode="json") for sku in skus]}

    def verify_price(arguments: dict) -> dict:
        platform = str(arguments.get("platform", ""))
        if "productUrl" in arguments:
            url = arguments["productUrl"]
            if not isinstance(url, str) or "productRef" in arguments:
                raise ValueError("标准商品链接和列表商品引用只能选其一")
            request = _purchase_requirements(arguments.get("purchase"))
            if not platform:
                # 只给链接时按域名推断平台，避免对合法淘宝/京东链接报平台不支持。
                platform = _platform_from_url(url) or ""
            if platform == "douyin":
                resolved = resolve_douyin_product_url(url)
                if resolved is None:
                    raise ValueError("请提供可解析为商品详情的抖音分享短链")
                launch_url, item_id = resolved
            else:
                item_id = product_id_from_url(platform, url)
                if not item_id or not item_id.isascii() or not item_id.isdigit():
                    raise ValueError(
                        "请提供受支持平台的标准商品链接"
                        "（taobao/tmall、jd、pdd、douyin），或显式传入 platform"
                    )
                launch_url = {
                    "jd": f"https://item.jd.com/{item_id}.html",
                    "taobao": f"https://item.taobao.com/item.htm?id={item_id}",
                    "pdd": f"https://mobile.yangkeduo.com/goods.html?goods_id={item_id}",
                }[platform]
            adapter = _adapter(platform)
            set_region = getattr(adapter, "set_purchase_region", None)
            if set_region is not None:
                set_region(request.region)
            set_sku = getattr(adapter, "set_purchase_sku", None)
            if set_sku is not None and request.sku:
                set_sku(request.sku)
            service = get_service()
            package = adapter.profile.package_name
            if service.allowed_packages and package not in service.allowed_packages:
                raise ValueError("商品所属 App 不在白名单")
            if adapter.device.is_screen_on() is False:
                raise ValueError("请解锁手机后继续核价")
            try:
                if not adapter.device.view_uri(package, launch_url):
                    raise ValueError("商品链接未能在目标 App 打开")
                adapter._sleep(1.2)
                adapter._assert_foreground()
                wait_for_route = getattr(adapter, "wait_for_purchase_route", None)
                if wait_for_route:
                    wait_for_route()
                read_target = getattr(adapter, "read_targeted_purchase_offer", None)
                if request.sku_option_prefix and read_target:
                    detail, skus = read_target(request.sku_option_prefix)
                else:
                    detail, skus = adapter.read_purchase_offer()
            except Exception as exc:
                if classify_error(exc) is not ErrorKind.MANUAL_REQUIRED:
                    raise
                # 直链核价没有任务可续采，说明该链接尚未核完以及验证后怎么继续。
                return {
                    "products": [],
                    "purchase": PurchaseResult(
                        status="empty",
                        next_action=(
                            "检测到平台要求人工完成验证，该链接尚未核价；"
                            "请在设备上完成验证码或安全验证后重新调用 verifyPrice 核价该链接"
                        ),
                        coverage={
                            platform: PurchaseCoverage(
                                scanned=1, pages=1, verify_attempts=1,
                                stop_reason="manual_required",
                            )
                        },
                    ).model_dump(mode="json"),
                    "excluded": [],
                }
            product = Product(
                platform=platform, product_id=item_id, product_url=launch_url,
                title=orderable_title(detail.title),
            )
            collect_purchase_evidence(product, detail, skus, request)
            note_option_selection(
                product, request, hasattr(adapter, "read_targeted_purchase_offer")
            )
            product.specifications["verification_stage"] = "evidence_collected"
            product.shop_name = detail.shop_name or product.shop_name
            identity = product.purchase_evidence.get("identity")
            if (
                identity is not None
                and identity.status == "rejected"
                and not identity.reason
                and product.product_id
                and detail.product_id
                and product.product_id != detail.product_id
            ):
                product.purchase_evidence["identity"] = identity.model_copy(update={
                    "reason": (
                        f"输入链接的商品编号「{product.product_id}」"
                        f"与详情页编号「{detail.product_id}」不同，无法确认打开的是同一商品"
                    )
                })
            url = urlsplit(product.product_url or "")
            if (
                product.product_id
                and detail.product_id == product.product_id
                and url.scheme == "https"
                and url.hostname
                and product.purchase_evidence.get(
                    "link", PurchaseEvidence()
                ).status != "rejected"
            ):
                product.purchase_evidence["link"] = PurchaseEvidence(
                    status="confirmed",
                    source=detail.data_source,
                    checked_at=detail.collected_at,
                    reason="从输入的标准商品链接打开，核验到同一商品编号",
                )
            excluded: list[ExcludedItem] = []
            selected_sku = product.purchase_evidence.get("sku")
            sku_proves_terms = (
                selected_sku is not None and selected_sku.status == "confirmed"
            )
            missing = missing_title_terms(product, request)
            if missing and not sku_proves_terms:
                excluded.append(
                    ExcludedItem(
                        product_ref=product.product_id,
                        title=product.title,
                        reason="purchase:missing_title_terms",
                        evidence_reasons={"title": "标题未包含必要条件：" + "、".join(missing)},
                    )
                )
                verified, report = [], PurchaseResult(
                    status="empty",
                    next_action=result_next_action(
                        "empty", [], excluded, request=request, direct_verify=True
                    ),
                )
            else:
                verified, report = classify_purchase(
                    [product], request, excluded, direct_verify=True
                )
            report.coverage = {
                platform: PurchaseCoverage(
                    scanned=1, pages=1, verify_attempts=1, stop_reason="completed"
                )
            }
            return {
                "products": [item.model_dump(mode="json") for item in verified],
                "purchase": report.model_dump(mode="json"),
                "excluded": [item.model_dump(mode="json") for item in excluded],
            }
        if "purchase" in arguments:
            raise ValueError("使用采购条件核价时请提供标准商品链接")
        adapter = _adapter(platform)
        adapter.open_product(arguments.get("productRef"))
        detail = adapter.get_product_detail()
        skus = adapter.get_skus()
        if skus:
            result = adapter.get_actual_price(skus[0], shipping=detail.shipping)
        else:
            result = calculate_actual_price(
                display_price=detail.display_price,
                sku_price=detail.display_price,
                shipping=detail.shipping,
            )
        return result.model_dump(mode="json")

    def compare_products(arguments: dict) -> dict:
        products = [Product.model_validate(item) for item in arguments.get("products") or []]
        result = Comparator().compare(
            products,
            sort_by=arguments.get("sortBy", "unit_price"),
            limit=arguments.get("limit"),
        )
        return result.model_dump(mode="json")

    return [
        {
            "name": "searchProducts",
            "description": (
                "按平台、关键词和筛选条件执行完整检索与核价；"
                "提供 purchase 时一次调用返回可直接下单的 choices、待确认项和下一步"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platforms": {"type": "array", "items": {"type": "string"}},
                    "keyword": {"type": "string"},
                    "filters": {"type": "object"},
                    "purchase": PurchaseRequirements.model_json_schema(),
                    "limit": {"type": "integer"},
                    "scan_limit": {"type": "integer"},
                    "verify_sku": {"type": "boolean"},
                    "verify_limit": {"type": "integer"},
                    "deduplicate": {"type": "boolean"},
                    "sort_by": {"type": "string"},
                },
                "required": ["platforms", "keyword"],
            },
            "handler": search_products,
        },
        {
            "name": "collectProducts",
            "description": "仅采集指定平台的商品列表，不做核价",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string"},
                    "keyword": {"type": "string"},
                    "filters": {"type": "object"},
                    "limit": {"type": "integer"},
                    "scan_limit": {"type": "integer"},
                },
                "required": ["platform", "keyword"],
            },
            "handler": collect_products,
        },
        {
            "name": "resumeSearch",
            "description": "按任务 ID 从上次保存的页码继续采集，已采集商品自动跳过",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "taskId": {"type": "string"},
                },
                "required": ["taskId"],
            },
            "handler": resume_search,
        },
        {
            "name": "pauseTask",
            "description": "请求暂停任务，在页边界与核价循环中生效，之后可用 resumeSearch 续采",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "taskId": {"type": "string"},
                },
                "required": ["taskId"],
            },
            "handler": pause_task,
        },
        {
            "name": "cancelTask",
            "description": "取消任务并保存为终态，取消后不可再续采",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "taskId": {"type": "string"},
                },
                "required": ["taskId"],
            },
            "handler": cancel_task,
        },
        {
            "name": "listTasks",
            "description": "列出最近 50 个任务及其任务 ID，包括尚在运行的任务",
            "inputSchema": {"type": "object", "properties": {}},
            "handler": list_tasks,
        },
        {
            "name": "getTaskProgress",
            "description": "查询任务状态、当前页码、已采集数量与最近错误",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "taskId": {"type": "string"},
                },
                "required": ["taskId"],
            },
            "handler": get_task_progress,
        },
        {
            "name": "getProductDetail",
            "description": "读取指定商品的详情数据",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string"},
                    "productRef": {"type": "string"},
                },
                "required": ["platform", "productRef"],
            },
            "handler": get_product_detail,
        },
        {
            "name": "getProductSkus",
            "description": "读取当前选中的商品规格组合",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string"},
                    "productRef": {"type": "string"},
                },
                "required": ["platform", "productRef"],
            },
            "handler": get_product_skus,
        },
        {
            "name": "verifyPrice",
            "description": (
                "通过商品引用核价，或用受支持的商品链接和采购条件复核；"
                "带 purchase 时从详情给出可下单建议，证据不全时给出缺口和下一步"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string"},
                    "productRef": {"type": "string"},
                    "productUrl": {"type": "string"},
                    "purchase": PurchaseRequirements.model_json_schema(),
                },
                "required": ["platform"],
                "oneOf": [
                    {"required": ["productRef"], "not": {"anyOf": [
                        {"required": ["productUrl"]}, {"required": ["purchase"]},
                    ]}},
                    {"required": ["productUrl", "purchase"], "not": {"required": ["productRef"]}},
                ],
            },
            "handler": verify_price,
        },
        {
            "name": "compareProducts",
            "description": "对已有商品结果进行排序与跨平台比较",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "products": {"type": "array"},
                    "sortBy": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["products"],
            },
            "handler": compare_products,
        },
    ]


def build_tools(
    config: Config, controller_factory: Callable[[], DeviceController]
) -> list[dict]:
    """组合设备级与业务级工具，保持 device 与 service 共享同一控制器。"""
    from mcp_server import device_tools

    shared: dict[str, DeviceController] = {}

    def shared_controller() -> DeviceController:
        if "controller" not in shared:
            shared["controller"] = controller_factory()
        return shared["controller"]

    def service_factory() -> SearchService:
        return build_service(config, shared_controller())

    return device_tools.tool_specs(
        shared_controller, allowed_packages=config.safety.allowed_packages
    ) + tool_specs(
        service_factory, shared_controller, search_config=config.search
    )
