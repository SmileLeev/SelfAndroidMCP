from __future__ import annotations

from collections.abc import Callable

from adapters import build_adapter
from adapters.base import BaseShoppingAdapter
from core.config import Config, SearchConfig
from core.device import DeviceController
from models.product import Product
from models.result import SearchParams
from perception.ocr import OcrFallback, build_ocr_engine
from perception.pipeline import PerceptionPipeline
from services.comparator import Comparator
from services.price_calculator import calculate_actual_price
from services.search import SearchService
from storage.database import Database
from storage.repository import ProductRepository, TaskRepository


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

    def get() -> SearchService:
        if "service" not in holder:
            holder["service"] = factory()
        return holder["service"]

    return get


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
        if search_config is None:
            return params
        updates = {}
        if "limit" not in provided:
            updates["limit"] = search_config.limit
        if "verify_sku" not in provided:
            updates["verify_sku"] = search_config.verify_sku
        if "verify_limit" not in provided:
            updates["verify_limit"] = search_config.verify_limit
        return params.model_copy(update=updates)

    def search_products(arguments: dict) -> dict:
        return get_service().search(_search_params(arguments)).model_dump(mode="json")

    def collect_products(arguments: dict) -> dict:
        platform = arguments.get("platform")
        keyword = arguments.get("keyword")
        if not platform or not keyword:
            raise ValueError("platform and keyword are required")
        default_limit = search_config.limit if search_config is not None else 50
        params = SearchParams(
            platforms=[platform],
            keyword=keyword,
            filters=arguments.get("filters") or {},
            limit=int(arguments.get("limit", default_limit)),
            verify_sku=False,
            sort_by=None,
        )
        result = get_service().search(params)
        return {"products": [product.model_dump(mode="json") for product in result.products]}

    def resume_search(arguments: dict) -> dict:
        task_id = arguments.get("taskId")
        if not task_id:
            raise ValueError("taskId is required")
        return get_service().resume(str(task_id)).model_dump(mode="json")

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
        adapter = _adapter(str(arguments.get("platform", "")))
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
            "description": "按平台、关键词和筛选条件执行完整检索与核价",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platforms": {"type": "array", "items": {"type": "string"}},
                    "keyword": {"type": "string"},
                    "filters": {"type": "object"},
                    "limit": {"type": "integer"},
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
            "description": "按指定 SKU 验证实际到手价",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string"},
                    "productRef": {"type": "string"},
                },
                "required": ["platform", "productRef"],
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
