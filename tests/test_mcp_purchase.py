from __future__ import annotations

import io
import json

import pytest

from mcp_server.server import McpServer
from mcp_server.shopping_tools import tool_specs
from models.product import Product, ProductDetail, now_cn
from models.recommendation import PurchaseEvidence
from models.sku import SKU
from tests.helpers import load_fixture
from tests.test_search_service import FakeAdapter, _service


@pytest.mark.parametrize("url", [
    "https://item.taobao.com.example.com/item.htm?id=123",
    "https://item.jd.com/123.html",
    "https://e.tb.cn/h.TestLink",
])
def test_verify_price_url_rejects_unsupported_links_before_device_navigation(url):
    def unexpected():
        pytest.fail("无效链接不能初始化服务或访问手机")

    verify = next(spec["handler"] for spec in tool_specs(unexpected, unexpected)
                  if spec["name"] == "verifyPrice")
    with pytest.raises(ValueError, match="标准商品链接"):
        verify({"platform": "taobao", "productUrl": url, "purchase": {}})


@pytest.mark.parametrize(("purchase", "needles"), [
    ({"quantity": 0}, ("purchase.quantity", "大于 0 的整数")),
    ({"quantity": "abc"}, ("purchase.quantity", "大于 0 的整数")),
    ({"max_total": -1}, ("purchase.max_total", "不小于 0")),
    ({"region": ""}, ("purchase.region", "非空字符串")),
    ({"unit": ""}, ("purchase.unit", "非空字符串")),
    ({"service_tags": "七天无理由"}, ("purchase.service_tags", "字符串列表")),
    ({"condition": "refurbished"}, ("purchase.condition", '"new"')),
    ({"unknown_field": 1}, ("purchase.unknown_field", "不是支持的采购条件字段")),
    ({"sku": ["a"], "quantity": -2}, ("purchase.sku", "purchase.quantity")),
    ("not-a-dict", ("purchase 需为对象",)),
])
def test_verify_price_translates_invalid_purchase_terms(purchase, needles):
    """非法采购条件要直接指出改哪个字段，且不初始化服务或访问手机。"""

    def unexpected():
        pytest.fail("非法采购条件不能初始化服务或访问手机")

    verify = next(spec["handler"] for spec in tool_specs(unexpected, unexpected)
                  if spec["name"] == "verifyPrice")
    with pytest.raises(ValueError) as error:
        verify({
            "platform": "taobao",
            "productUrl": "https://item.taobao.com/item.htm?id=123",
            "purchase": purchase,
        })
    message = str(error.value)
    for needle in needles:
        assert needle in message
    assert "validation error" not in message


def test_verify_price_douyin_rejects_non_short_link_before_network_or_device(monkeypatch):
    from adapters import douyin

    def unexpected(*args):
        pytest.fail("不符合约束的抖音链接不能发出网络请求或访问手机")

    monkeypatch.setattr(douyin, "build_opener", unexpected)
    verify = next(spec["handler"] for spec in tool_specs(unexpected, unexpected)
                  if spec["name"] == "verifyPrice")
    with pytest.raises(ValueError, match="抖音分享短链"):
        verify({
            "platform": "douyin",
            "productUrl": "https://v.douyin.com.example.com/redirect/",
            "purchase": {},
        })


def test_verify_price_infers_the_platform_from_a_standard_product_link(monkeypatch):
    """只给商品链接时按域名推断平台，不必再让调用方重复指定 taobao/jd。"""
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    opened = []
    monkeypatch.setattr(
        device, "view_uri", lambda package, url: opened.append((package, url)) or True
    )
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (
        ProductDetail(
            platform="taobao", title="二手 多品牌 RTX3060 12G 随机发货",
            product_id="123", product_url="https://item.taobao.com/item.htm?id=123",
        ),
        [],
    ))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {},
    })

    assert opened == [("com.taobao.taobao", "https://item.taobao.com/item.htm?id=123")]
    (pending,) = result["purchase"]["pending"]
    assert "identity" not in pending["missing"]


def test_verify_price_rejects_an_unknown_host_without_a_platform(monkeypatch):
    def unexpected(*args):
        pytest.fail("无法从链接推断平台时不能访问手机")

    verify = next(spec["handler"] for spec in tool_specs(unexpected, unexpected)
                  if spec["name"] == "verifyPrice")
    with pytest.raises(ValueError, match="标准商品链接"):
        verify({"productUrl": "https://example.com/item/123", "purchase": {}})


def test_purchase_search_keeps_verification_on_even_if_the_config_disables_it() -> None:
    """采购请求要一次给出可下单建议，不能被普通检索的 verify_sku 默认值关掉核价。"""
    from core.config import SearchConfig
    from models.result import SearchResult

    captured = {}

    class Service:
        def search(self, params):
            captured["params"] = params
            return SearchResult(keyword=params.keyword, platforms=params.platforms)

    search = next(
        spec["handler"]
        for spec in tool_specs(
            lambda: Service(),
            lambda: None,
            SearchConfig(limit=5, verify_sku=False, verify_limit=3),
        )
        if spec["name"] == "searchProducts"
    )
    search({
        "platforms": ["taobao"],
        "keyword": "RTX 3060 12G",
        "purchase": {"region": "杭州市西湖区"},
    })
    assert captured["params"].verify_sku is True
    assert captured["params"].verify_limit == 3
    # 普通检索仍按配置关闭核价，不受采购模式的调整影响。
    search({"platforms": ["taobao"], "keyword": "RTX 3060 12G"})
    assert captured["params"].verify_sku is False


def test_purchase_search_honours_the_top_level_scan_limit() -> None:
    """采购模式下顶层 scan_limit 也要生效，不能只按 purchase 的默认上限扫描。"""
    from models.result import SearchResult

    captured = {}

    class Service:
        def search(self, params):
            captured["params"] = params
            return SearchResult(keyword=params.keyword, platforms=params.platforms)

    search = next(
        spec["handler"]
        for spec in tool_specs(lambda: Service(), lambda: None)
        if spec["name"] == "searchProducts"
    )
    base = {"platforms": ["taobao"], "keyword": "RTX 3060 12G", "scan_limit": 8}
    search({**base, "purchase": {"region": "杭州市西湖区"}})
    assert captured["params"].purchase.scan_limit == 8
    # purchase 内显式给出的扫描上限优先。
    search({**base, "purchase": {"region": "杭州市西湖区", "scan_limit": 20}})
    assert captured["params"].purchase.scan_limit == 20


def test_search_products_purchase_returns_the_one_shot_order_payload() -> None:
    """工具层一次 searchProducts 就要带出可直接转述的下单动作与覆盖信息。"""

    class Rtx3060SearchAdapter(FakeAdapter):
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

        def read_purchase_offer(self):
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

    service, _, _ = _service(Rtx3060SearchAdapter("<hierarchy />"))
    search = next(
        spec["handler"]
        for spec in tool_specs(lambda: service, lambda: None)
        if spec["name"] == "searchProducts"
    )
    result = search({
        "platforms": ["taobao"],
        "keyword": "RTX 3060 12G",
        "purchase": {
            "sku": {"型号": "RTX 3060"}, "unit": "张",
            "region": "浙江 杭州", "max_total": 3000,
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    assert purchase["next_action"].startswith("按已核实报价下单（淘宝·映众官方旗舰店）")
    assert "商品链接 https://item.taobao.com/item.htm?id=123" in purchase["next_action"]
    (choice,) = purchase["choices"]
    assert (choice["total"], choice["packages"], choice["quantity"], choice["unit"]) == (
        2639, 1, 1, "张",
    )
    assert purchase["coverage"]["taobao"]["scanned"] == 1
    assert purchase["coverage"]["taobao"]["verify_attempts"] == 1
    assert result["stats"][0]["status"] == "completed"


def test_verify_price_reports_the_scanned_page_in_coverage():
    """一次直链核价也要在覆盖信息里说明读了几页，别让结果看起来像全量比价。"""
    adapter, device = _taobao_rtx3060_page("杭州市 西湖区", "文三路测试街道88号")

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    coverage = result["purchase"]["coverage"]["taobao"]
    assert (coverage["pages"], coverage["scanned"]) == (1, 1)
    assert coverage["stop_reason"] == "completed"


@pytest.mark.parametrize(("url", "platform"), [
    ("https://item.jd.com/123.html", "jd"),
    ("https://item.m.jd.com/product/123.html", "jd"),
    ("https://mobile.yangkeduo.com/goods.html?goods_id=123", "pdd"),
    ("https://item.taobao.com/item.htm?id=123", "taobao"),
    ("https://detail.tmall.com/item.htm?id=123", "taobao"),
    ("https://v.douyin.com/abc123/", "douyin"),
    ("https://example.com/item/123", None),
])
def test_platform_from_url_covers_supported_marketplaces(url, platform):
    from mcp_server.shopping_tools import _platform_from_url

    assert _platform_from_url(url) == platform


def test_verify_price_url_rejects_a_different_native_item(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    opened = []

    def view_uri(package, url):
        opened.append((package, url))
        return True

    monkeypatch.setattr(device, "view_uri", view_uri)
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (
        ProductDetail(platform="taobao", title="错误商品", product_id="456"),
        [],
    ))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123&tracking=ignore",
        "purchase": {},
    })
    assert opened == [("com.taobao.taobao", "https://item.taobao.com/item.htm?id=123")]
    assert not result["products"] and not result["purchase"]["pending"]
    (excluded,) = result["excluded"]
    assert excluded["reason"] == "purchase:identity"
    assert excluded["evidence_reasons"] == {
        "identity": "输入链接的商品编号「123」与详情页编号「456」不同，无法确认打开的是同一商品"
    }
    # verifyPrice 已经拿到链接，不能再让调用方重新检索卡片或用 verifyPrice 复核自己。
    action = result["purchase"]["next_action"]
    assert "核对链接" in action
    assert "重新检索" not in action
    assert "verifyPrice" not in action


def test_verify_price_returns_one_shot_verified_offer(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="A4打印纸 500张",
        shop_name="示例旗舰店",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="a4",
            attributes={"规格": "A4", "数量": "500张"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"sku": {"规格": "A4"}, "region": "测试地区", "unit": "张"},
    })

    assert [product["product_id"] for product in result["products"]] == ["123"]
    assert not result["purchase"]["pending"]
    assert result["purchase"]["coverage"]["taobao"] == {
        "scanned": 1, "pages": 1, "verify_attempts": 1, "stop_reason": "completed",
        "verify_budget_exhausted": False,
    }
    (choice,) = result["purchase"]["choices"]
    assert choice["shop_name"] == "示例旗舰店"
    assert choice["delivery_region"] == "测试地区"
    assert choice["sku"] == {"规格": "A4", "数量": "500张"}
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (1, 500, "张")
    assert (choice["unit_price"], choice["total"]) == (0.02, 10)
    # 只请求 1 张而整包为 500 张时，建议直接写明请求量与超出量。
    assert (choice["requested_quantity"], choice["over_supply"]) == (1, 499)
    action = result["purchase"]["next_action"]
    assert action.startswith("按已核实报价下单")
    for needle in (
        "（淘宝·示例旗舰店）", "「A4」", "购买 1 件", "共 500 张", "超出需求 499 张",
        "¥10.00", "配送至 测试地区", "约合 ¥0.02/张",
    ):
        assert needle in action


@pytest.mark.parametrize(
    ("label", "unit", "price", "quantity", "unit_price"), [
        ("75%酒精500ml*24瓶", "ml", 30, 12000, 0.0025),
        ("一百二十抽×6包", "抽", 72, 720, 0.1),
    ]
)
def test_verify_price_returns_one_shot_offer_for_prefixed_and_chinese_labels(
    monkeypatch, label: str, unit: str, price: int, quantity: int, unit_price: float
) -> None:
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="消毒湿巾 抽纸 清洁用品",
        shop_name="示例旗舰店",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="pack",
            attributes={"规格": label},
            selected=True,
            available=True,
            price=price,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"region": "测试地区", "unit": unit},
    })

    assert not result["purchase"]["pending"]
    (choice,) = result["purchase"]["choices"]
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (1, quantity, unit)
    assert (choice["unit_price"], choice["total"]) == (unit_price, price)


@pytest.mark.parametrize(
    ("attributes", "unit", "price", "quantity", "unit_price"), [
        ({"规格": "0.25g×24粒/盒", "装箱": "10盒/箱"}, "粒", 12, 240, 0.05),
        ({"规格": "0.25g×24粒/盒", "装箱": "10盒/箱"}, "盒", 12, 10, 1.2),
        ({"规格": "0.25g×24粒/盒", "装箱": "10盒/箱"}, "g", 12, 60, 0.2),
        ({"规格": "100只/卷", "包装": "10卷/提", "装箱": "6提"}, "卷", 30, 60, 0.5),
        ({"规格": "100只/卷", "包装": "10卷/提", "装箱": "6提"}, "只", 30, 6000, 0.005),
        ({"规格": "100只/卷", "包装": "10卷/提", "装箱": "6提"}, "箱", 30, 1, 30),
        ({"规格": "100只/包×6包/提×4提/箱"}, "只", 30, 2400, 0.0125),
        ({"规格": "100只/包×6包/提×4提/箱"}, "包", 30, 24, 1.25),
        ({"规格": "3箱 500g/袋 2袋/盒 12盒/箱"}, "袋", 360, 72, 5),
        ({"规格": "共72袋 500g/袋 2袋/盒 12盒/箱"}, "盒", 360, 36, 10),
        ({"规格": "共36盒 500g/袋 2袋/盒 12盒/箱"}, "盒", 360, 36, 10),
        ({"规格": "每片0.25g 每板12片 每盒5板 每箱4盒 共40板"}, "板", 120, 40, 3),
        ({"规格": "1.2g×100片/盒", "净含量": "1.2g", "装箱": "10盒"}, "片", 20, 1000, 0.02),
        ({"规格": "1.2g×100片/盒", "净含量": "1.2g", "装箱": "10盒"}, "箱", 20, 1, 20),
        ({"规格": "0.25g×24粒", "装箱": "10盒"}, "粒", 12, 240, 0.05),
        ({"规格": "0.25g×24粒", "装箱": "10盒"}, "盒", 12, 10, 1.2),
        # 括号补每盒内容量、毛重括号、容器后缀与整箱件数复核同样可一次下单。
        ({"规格": "12盒/箱（每盒500g）"}, "g", 60, 6000, 0.01),
        ({"规格": "净重10kg（毛重11kg）"}, "kg", 100, 10, 10),
        ({"规格": "900g", "包装": "罐装"}, "罐", 30, 1, 30),
        ({"规格": "500ml×6瓶", "包装": "整箱装6瓶"}, "箱", 60, 1, 60),
        # 整箱写出总箱数后再补箱内分排，分排与容量都不改变成交件数。
        ({"规格": "整箱24瓶 共2箱 4排/箱"}, "瓶", 60, 48, 1.25),
        ({"规格": "整箱24瓶 共2箱 4排/箱"}, "箱", 60, 2, 30),
        ({"规格": "整箱24瓶 共2箱 4排/箱 500ml"}, "毫升", 60, 24000, 0.0025),
        # 总箱数写在分排后面、或容量写在最前面时，同样一次给出正确件数。
        ({"规格": "整箱24瓶 4排/箱 2箱"}, "瓶", 60, 48, 1.25),
        ({"规格": "500ml 整箱24瓶 共2箱 4排/箱"}, "毫升", 60, 24000, 0.0025),
        # 药品整条、每瓶片数、逐层每、数量合计与同量词赠品同样可一次下单。
        ({"规格": "0.25g*24粒/盒*5盒/条"}, "条", 12, 1, 12),
        ({"规格": "0.25g*24粒/盒*5盒/条"}, "粒", 12, 120, 0.1),
        ({"规格": "每袋20g 每盒10袋"}, "盒", 20, 1, 20),
        ({"规格": "每袋20g 每盒10袋"}, "克", 20, 200, 0.1),
        ({"规格": "每片0.25g 24片 5盒"}, "盒", 30, 5, 6),
        ({"规格": "每片0.25g 每板12片 每盒5板 每箱4盒"}, "盒", 60, 4, 15),
        (
            {"净含量": "0.25g", "包装": "12片/板", "规格": "5板/盒", "装箱": "4盒/箱"},
            "板", 60, 20, 3,
        ),
        ({"规格": "1.2g×100片×3瓶"}, "瓶", 30, 3, 10),
        ({"规格": "净含量500g+500g"}, "克", 10, 1000, 0.01),
        ({"规格": "1kg 500g/袋 2袋"}, "袋", 20, 2, 10),
        ({"规格": "2袋 500g/袋 1kg"}, "袋", 20, 2, 10),
        ({"规格": "500g*2袋 送1袋"}, "袋", 10, 2, 5),
        ({"规格": "500ml×6瓶【赠2瓶】"}, "瓶", 30, 6, 5),
        ({"规格": "500ml×6瓶【2箱】"}, "瓶", 30, 12, 2.5),
        ({"规格": "500ml（2024新款）"}, "ml", 10, 500, 0.02),
    ],
)
def test_verify_price_returns_one_shot_offer_for_drug_and_layered_panels(
    monkeypatch, attributes: dict[str, str], unit: str, price: int,
    quantity: int, unit_price: float,
) -> None:
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="示例商品 整箱装",
        shop_name="示例旗舰店",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="panel",
            attributes=attributes,
            selected=True,
            available=True,
            price=price,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"region": "测试地区", "unit": unit},
    })

    assert not result["purchase"]["pending"]
    (choice,) = result["purchase"]["choices"]
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (1, quantity, unit)
    assert (choice["unit_price"], choice["total"]) == (unit_price, price)


@pytest.mark.parametrize(
    ("label", "unit", "detail_unit", "detail_quantity", "expected_quantity", "reason_text"),
    [
        ("500ml×6瓶【12瓶】", "瓶", "瓶", 12, None, "6瓶"),
        ("500g×2袋+赠品200g", "袋", "袋", 2, None, "赠品"),
        ("500ml 6瓶/箱 12瓶", "瓶", "瓶", 12, None, "6瓶/箱"),
        ("2.5kg 4斤", "g", "g", 2500, None, "两种计量"),
        ("500ml×6瓶 每瓶250ml", "瓶", "瓶", 6, None, "每件复核"),
        ("共5斤 500g×2袋", "袋", "袋", 2, None, "总量"),
        ("6瓶/箱 500ml×12", "瓶", "瓶", 6, None, "箱内件数"),
        ("6瓶/箱 500ml×6", "瓶", "瓶", 6, 6, ""),
        ("12盒×2盒×500g/箱", "盒", "盒", 24, None, "包装层级"),
        (
            "每片0.25g 每板12片 每盒5板 每箱4板",
            "片", "片", 240, None, "每件复核",
        ),
        (
            "每片0.25g 每板12片 每盒5板 每箱4盒",
            "板", "板", 20, 20, "",
        ),
        ("500g 3片", "g", "g", 500, None, "合计计量"),
        ("共1kg 500g 3片", "片", "片", 3, None, "合计计量"),
        ("共1500g 每片500g 3片", "片", "片", 3, 3, ""),
        ("500g 3片 共2盒", "片", "片", 3, None, "合计计量"),
        ("共2盒 每片500g 3片", "片", "片", 6, 6, ""),
        ("每片500g 共3片 共2盒", "片", "片", 6, 6, ""),
        ("共2盒 每片500g 共3片", "片", "片", 6, 6, ""),
        ("每片500g，共3片，共2盒", "片", "片", 6, 6, ""),
        ("总2盒 每片500g 总3片", "片", "片", 6, 6, ""),
        ("每片500g，共2片，共3片", "片", "片", 3, None, "总件数"),
        ("共2盒 每盒3片 每片500g", "片", "片", 6, 6, ""),
        ("每片500g 共2盒 每盒3片", "片", "片", 6, 6, ""),
        ("共2片 每片500g 每盒3片", "片", "片", 2, None, "总件数"),
        ("每盒3片 共2片 每片500g", "片", "片", 2, None, "总件数"),
        ("共3000g 每盒3片 每片500g", "片", "片", 6, 6, ""),
        ("每片500g 共3000g 每盒3片", "片", "片", 6, 6, ""),
        ("共2500g 每片500g 每盒3片", "片", "片", 5, None, "总量"),
        ("500g/袋 2袋/盒 12盒/箱 3箱 共144袋", "袋", "袋", 72, None, "总件数"),
        ("500g/袋 2袋/盒 12盒/箱 3箱 共72kg", "克", "克", 36000, None, "总量"),
        ("每袋500g 每盒12袋 每箱3盒 2箱 共12盒", "盒", "盒", 6, None, "总件数"),
        ("每片0.25g 每板12片 每盒5板 每箱4盒 2箱 共40板", "板", "板", 40, 40, ""),
        ("每片0.25g 每板12片 每盒5板 每箱4盒 2箱 共80板", "板", "板", 40, None, "总件数"),
        ("每片0.25g 每板12片 每盒5板", "板", "板", 5, 5, ""),
        ("每板12片 每片0.25g 每盒5板", "板", "板", 5, 5, ""),
        ("每片0.25g 每板12片 每盒5板 共2盒", "板", "板", 10, 10, ""),
        ("每片0.25g 每板12片 每盒5板 共100片", "片", "片", 100, None, "总件数"),
        ("每箱4盒 每盒5板 每板12片 每片0.25g", "板", "板", 20, 20, ""),
        ("每片500g 3片 共2片", "片", "片", 2, None, "总件数"),
        ("共3片 每片500g 3片", "片", "片", 3, 3, ""),
        ("鸡蛋 30枚 1.5kg", "g", "g", 1500, None, "合计计量"),
        ("50ml+15ml+0.5g", "ml", "ml", 65, None, "不同计量"),
        ("50ml+15ml+10ml", "ml", "ml", 75, 75, ""),
        ("500g×3片", "片", "片", 3, 3, ""),
        ("500ml 6瓶/箱 2箱", "瓶", "箱", 2, 12, ""),
    ],
)
def test_verify_price_detail_quantity_respects_spec_panel(
    monkeypatch,
    label: str,
    unit: str,
    detail_unit: str,
    detail_quantity: int,
    expected_quantity: int | None,
    reason_text: str,
) -> None:
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="示例商品",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区", "quantity_unit": detail_unit},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    sku = SKU(
        sku_id="detail-quantity",
        attributes={"规格": label},
        selected=True,
        available=True,
        price=30,
        price_verified=True,
        quantity=detail_quantity,
    )
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, [sku]))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"region": "测试地区", "unit": unit},
    })

    if expected_quantity is None:
        assert not result["products"] and not result["excluded"]
        assert result["purchase"]["status"] == "pending"
        assert not result["purchase"]["choices"]
        (pending,) = result["purchase"]["pending"]
        assert "quantity" in pending["missing"]
        assert reason_text in pending["checks"]["quantity"]
        assert "确认" in pending["checks"]["quantity"]
    else:
        assert not result["purchase"]["pending"] and not result["excluded"]
        (choice,) = result["purchase"]["choices"]
        assert (choice["packages"], choice["quantity"], choice["unit"]) == (
            1, expected_quantity, unit,
        )
        assert (choice["unit_price"], choice["total"]) == (30 / expected_quantity, 30)


def test_verify_price_url_enforces_required_title_terms(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="RTX3060 8G 显卡",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="8g",
            attributes={"型号": "RTX 3060", "显存": "8GB"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"required_title_terms": ["12GB"], "region": "测试地区"},
    })

    assert not result["products"]
    assert result["purchase"]["status"] == "empty"
    assert not result["purchase"]["pending"]
    (excluded,) = result["excluded"]
    assert excluded["reason"] == "purchase:missing_title_terms"
    assert excluded["evidence_reasons"] == {"title": "标题未包含必要条件：12GB"}
    assert result["purchase"]["coverage"]["taobao"]["verify_attempts"] == 1
    assert "purchase.required_title_terms" in result["purchase"]["next_action"]


def test_verify_price_url_reports_a_page_label_title_instead_of_excluding(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="商品详情",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="black",
            attributes={"颜色": "黑色"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"required_title_terms": ["12GB"], "region": "测试地区"},
    })

    assert not result["products"]
    assert not result["excluded"]
    assert result["purchase"]["status"] == "pending"
    (pending,) = result["purchase"]["pending"]
    assert pending["missing"] == ["sku", "stock", "total"]
    assert "「商品详情」不是商品标题" in pending["checks"]["sku"]
    assert "12GB" in pending["checks"]["sku"]


def test_verify_price_url_does_not_present_a_page_label_as_the_pending_title(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="商品详情",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="black",
            attributes={"颜色": "黑色"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"required_title_terms": ["12GB"], "region": "测试地区"},
    })

    (pending,) = result["purchase"]["pending"]
    assert pending["product"]["title"] == ""
    assert pending["product"]["product_id"] == "123"


def test_verify_price_url_orders_when_detail_title_is_only_a_page_label(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="商品详情",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="black",
            attributes={"颜色": "黑色"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"region": "测试地区"},
    })

    assert result["purchase"]["status"] == "verified"
    (choice,) = result["purchase"]["choices"]
    assert choice["title"] is None
    assert choice["sku"] == {"颜色": "黑色"}
    assert choice["total"] == 10
    assert not result["purchase"]["pending"] and not result["excluded"]


def test_verify_price_url_keeps_the_offer_when_the_selected_sku_proves_the_terms(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="万丽 RTX3060 显卡",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="12g",
            attributes={"型号": "RTX 3060", "显存": "12GB"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"required_title_terms": ["12GB"], "region": "测试地区"},
    })

    (choice,) = result["purchase"]["choices"]
    assert choice["sku"] == {"型号": "RTX 3060", "显存": "12GB"}
    assert not result["purchase"]["pending"] and not result["excluded"]


def test_verify_price_url_keeps_an_unread_title_as_pending(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="8g",
            attributes={"显存": "8GB"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"required_title_terms": ["12GB"], "region": "测试地区"},
    })

    assert not result["products"]
    assert not result["excluded"]
    assert result["purchase"]["status"] == "pending"
    (pending,) = result["purchase"]["pending"]
    assert {"sku", "stock", "total"} <= set(pending["missing"])
    assert "未读到商品标题" in pending["checks"]["sku"]


def test_verify_price_choice_explains_the_applied_promotion(monkeypatch):
    from decimal import Decimal

    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from models.recommendation import PurchasePromotion
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="A4打印纸 500张",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="a4",
            attributes={"规格": "A4"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
            purchase_promotions=[
                PurchasePromotion(
                    label="会员价",
                    kind="order_discount",
                    amount=Decimal("2"),
                    eligible=True,
                    checked_at=now_cn(),
                ),
                PurchasePromotion(
                    label="新人价",
                    kind="order_discount",
                    amount=Decimal("3"),
                ),
            ],
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"region": "测试地区"},
    })

    (choice,) = result["purchase"]["choices"]
    assert (choice["base_total"], choice["total"]) == (10, 8)
    assert choice["applied_promotion"] == "会员价"
    assert choice["applied_discount"] == 2
    assert choice["conditional_totals"] == {"新人价": 7}
    # 下单动作要说明总价用了哪张优惠、减了多少，用户才能核对成本构成。
    assert "已用优惠「会员价」减 ¥2.00" in result["purchase"]["next_action"]


def test_verified_rtx3060_advice_names_the_cheaper_price_that_needs_eligibility(monkeypatch):
    """已核实显卡报价还带需确认资格的新人价时，下单建议直接写出该价格与条件。"""
    from decimal import Decimal

    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from models.recommendation import PurchasePromotion
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="映众RTX3060 12G 黑金至尊 显卡 台式机独立显卡",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "杭州市 西湖区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    skus = [
        SKU(
            sku_id="映众RTX3060 12G 黑金至尊随机发货",
            attributes={"型号": "RTX 3060", "显存": "12GB"},
            selected=True,
            available=True,
            price=2639.0,
            price_verified=True,
            purchase_promotions=[
                PurchasePromotion(
                    label="新人价", kind="order_discount", amount=Decimal("40"),
                ),
            ],
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase["next_action"]
    (choice,) = purchase["choices"]
    assert (choice["total"], choice["conditional_totals"]) == (2639.0, {"新人价": 2599.0})
    action = purchase["next_action"]
    assert "总价 ¥2639.00" in action
    assert "若「新人价」资格可用则总价 ¥2599.00，需先确认资格" in action
    # 条件价之后仍是已核实的商品链接，用户可以直接打开同一商品。
    assert action.endswith(f"商品链接 {choice['product_url']}")



def test_conditional_totals_only_lists_amounts_below_the_verified_total(monkeypatch):
    """条件价高于已核实到手价时不算「更低总额」，不能写进 conditional_totals。"""
    from decimal import Decimal

    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from models.recommendation import PurchasePromotion
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="A4打印纸 500张",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="a4",
            attributes={"规格": "A4"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
            purchase_promotions=[
                PurchasePromotion(
                    label="会员价", kind="order_discount", amount=Decimal("2"),
                    eligible=True, checked_at=now_cn(),
                ),
                PurchasePromotion(
                    label="新人价", kind="order_discount", amount=Decimal("1"),
                ),
            ],
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"region": "测试地区"},
    })

    (choice,) = result["purchase"]["choices"]
    assert (choice["total"], choice["applied_promotion"]) == (8, "会员价")
    assert choice["conditional_totals"] == {}


def test_verify_price_choice_reports_the_verified_condition(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="二手 A4打印纸 500张",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区", "condition": "used"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "condition": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    skus = [
        SKU(
            sku_id="a4",
            attributes={"规格": "A4"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"region": "测试地区", "condition": "used"},
    })

    (choice,) = result["purchase"]["choices"]
    assert choice["condition"] == "used"
    assert not result["purchase"]["pending"]


def test_verify_price_url_keeps_a_rejected_link_evidence(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="A4打印纸 500张",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(
                status="rejected", checked_at=now_cn(), reason="回跳后的商品编号不同",
            ),
        },
    )
    skus = [
        SKU(
            sku_id="a4",
            attributes={"规格": "A4"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"region": "测试地区"},
    })

    assert not result["products"]
    (excluded,) = result["excluded"]
    assert excluded["reason"] == "purchase:link"
    assert excluded["evidence_reasons"] == {"link": "回跳后的商品编号不同"}


def test_verify_price_url_without_detail_id_reports_the_missing_identity(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="A4打印纸 500张",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    skus = [
        SKU(
            sku_id="a4",
            attributes={"规格": "A4"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"region": "测试地区"},
    })

    assert not result["products"] and not result["excluded"]
    (pending,) = result["purchase"]["pending"]
    assert "identity" in pending["missing"]
    assert "详情页未读到商品编号" in pending["checks"]["identity"]
    assert "换用能显示商品编号的商品链接" in pending["checks"]["identity"]
    assert "已从输入链接打开详情" in pending["checks"]["link"]
    # 已经用链接核过价，下一步只能是换链接后重新核价，不能再调一次 verifyPrice。
    action = pending["next_action"]
    assert "换用能显示商品编号的标准商品链接" in action
    assert "verifyPrice" not in action


def test_verify_price_url_reports_a_manual_verification_wall(monkeypatch):
    """直链核价遇到验证码时返回结构化缺口，而不是只留一个错误字符串。"""
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)

    def wall():
        raise RuntimeError("检测到验证码或安全验证，需要人工接管")

    monkeypatch.setattr(adapter, "read_purchase_offer", wall)
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"sku": {"显存": "12GB"}, "region": "上海市浦东新区"},
    })

    assert not result["products"] and not result["excluded"]
    purchase = result["purchase"]
    assert purchase["status"] == "empty"
    assert purchase["coverage"]["taobao"]["stop_reason"] == "manual_required"
    action = purchase["next_action"]
    assert "完成验证" in action
    assert "verifyPrice" in action
    # 直链核价没有可续采的任务，不能再指向 resumeSearch。
    assert "resumeSearch" not in action


def test_verify_price_url_keeps_other_read_errors_visible(monkeypatch):
    """非人工验证的读取失败仍按错误返回，不被包装成空结果。"""
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)

    def broken():
        raise RuntimeError("详情页尚未加载，无法读取报价证据")

    monkeypatch.setattr(adapter, "read_purchase_offer", broken)
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    with pytest.raises(RuntimeError, match="尚未加载"):
        verify({
            "platform": "taobao",
            "productUrl": "https://item.taobao.com/item.htm?id=123",
            "purchase": {"region": "上海市浦东新区"},
        })


def test_verify_price_url_keeps_the_input_link_when_the_detail_omits_it(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="A4打印纸 500张",
        product_id="123",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="a4",
            attributes={"规格": "A4"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"sku": {"规格": "A4"}, "region": "测试地区"},
    })

    assert [product["product_id"] for product in result["products"]] == ["123"]
    (choice,) = result["purchase"]["choices"]
    assert choice["product_url"] == "https://item.taobao.com/item.htm?id=123"
    assert choice["total"] == 10
    assert not result["purchase"]["pending"]


def test_verify_price_url_pending_offer_reports_the_next_step(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="A4打印纸 500张",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    skus = [
        SKU(
            sku_id="a4",
            attributes={"规格": "A4"},
            selected=True,
            available=True,
            price=10,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {"region": "测试地区"},
    })

    assert not result["products"]
    (pending,) = result["purchase"]["pending"]
    assert pending["verification_stage"] == "evidence_collected"
    assert "checks" in pending["next_action"]
    assert result["purchase"]["coverage"]["taobao"] == {
        "scanned": 1, "pages": 1, "verify_attempts": 1, "stop_reason": "completed",
        "verify_budget_exhausted": False,
    }


class PurchaseAdapter(FakeAdapter):
    def get_product_list(self) -> list[Product]:
        return [
            Product(
                title=f"报价{product_id}",
                platform="taobao",
                product_id=product_id,
                source_ref=product_id,
            )
            for product_id in ("verified", "pending")
        ]

    def open_product(self, product_ref: str | None) -> bool:
        self.current_id = product_ref
        return super().open_product(product_ref)

    def get_product_detail(self) -> ProductDetail:
        evidence = {"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())}
        if self.current_id == "verified":
            evidence["link"] = PurchaseEvidence(status="confirmed", checked_at=now_cn())
        return ProductDetail(
            title=f"报价{self.current_id}",
            platform="taobao",
            product_id=self.current_id,
            product_url="https://example.com/item/" + str(self.current_id),
            shipping=2,
            specifications={"delivery_region": "测试地区"},
            purchase_evidence=evidence,
        )

    def get_skus(self) -> list[SKU]:
        return [
            SKU(
                sku_id="a4",
                attributes={"规格": "A4"},
                selected=True,
                available=True,
                price=10,
                price_verified=True,
            )
        ]


def test_stdio_purchase_contract_keeps_pending_offers_out_of_verified_ranking() -> None:
    adapter = PurchaseAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    server = McpServer(tool_specs(lambda: service, lambda: adapter.device))
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "searchProducts",
                "arguments": {
                    "platforms": ["taobao", "jd"],
                    "keyword": "打印纸",
                    "purchase": {"sku": {"规格": "A4"}, "region": "测试地区"},
                },
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "searchProducts",
                "arguments": {"platforms": ["taobao"], "keyword": "打印纸"},
            },
        },
    ]
    stdout = io.StringIO()
    server.serve(io.StringIO("\n".join(map(json.dumps, messages)) + "\n"), stdout)
    listing, result, legacy = map(json.loads, stdout.getvalue().splitlines())
    tool = next(tool for tool in listing["result"]["tools"] if tool["name"] == "searchProducts")
    assert "purchase" in tool["inputSchema"]["properties"]

    assert not result["result"]["isError"]
    purchase_result = json.loads(result["result"]["content"][0]["text"])
    assert [offer["product_id"] for offer in purchase_result["products"]] == ["verified"]
    (choice,) = purchase_result["purchase"]["choices"]
    assert (choice["rank"], choice["role"], choice["total"]) == (1, "lowest_verified_price", 12)
    (pending,) = purchase_result["purchase"]["pending"]
    assert pending["product"]["product_id"] == "pending"
    assert pending["missing"] == ["link"]
    assert "链接" in pending["checks"]["link"]
    assert purchase_result["purchase"]["coverage"]["jd"]["stop_reason"] == "adapter_not_registered"

    assert not legacy["result"]["isError"]
    assert "purchase" not in json.loads(legacy["result"]["content"][0]["text"])


def test_stdio_purchase_returns_one_shot_offer_for_a_two_layer_spec() -> None:
    class LayeredAdapter(PurchaseAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="抽纸整箱装",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="layered",
                    attributes={"规格": "12盒×2袋×500g/箱"},
                    selected=True,
                    available=True,
                    price=10,
                    price_verified=True,
                )
            ]

    adapter = LayeredAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    server = McpServer(tool_specs(lambda: service, lambda: adapter.device))
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "searchProducts",
            "arguments": {
                "platforms": ["taobao"],
                "keyword": "抽纸",
                "purchase": {"region": "测试地区", "unit": "袋"},
            },
        },
    }
    stdout = io.StringIO()
    server.serve(io.StringIO(json.dumps(message) + "\n"), stdout)
    response = json.loads(stdout.getvalue())["result"]
    assert not response["isError"]
    purchase = json.loads(response["content"][0]["text"])["purchase"]

    assert purchase["status"] == "verified"
    assert not purchase["pending"]
    (choice,) = purchase["choices"]
    # 一箱 12 盒、每盒 2 袋，按袋采购一次即给出 24 袋与总价。
    assert choice["sku"] == {"规格": "12盒×2袋×500g/箱"}
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (1, 24, "袋")
    assert (choice["unit_price"], choice["total"]) == (0.5, 12)


def test_stdio_purchase_returns_one_shot_offer_for_whole_packages_without_a_unit() -> None:
    class WholePackageAdapter(PurchaseAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="抽纸整箱装",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="whole",
                    attributes={"规格": "500g×2袋"},
                    selected=True,
                    available=True,
                    price=10,
                    price_verified=True,
                )
            ]

    adapter = WholePackageAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    server = McpServer(tool_specs(lambda: service, lambda: adapter.device))
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "searchProducts",
            "arguments": {
                "platforms": ["taobao"],
                "keyword": "抽纸",
                "purchase": {"region": "测试地区", "quantity": 2},
            },
        },
    }
    stdout = io.StringIO()
    server.serve(io.StringIO(json.dumps(message) + "\n"), stdout)
    response = json.loads(stdout.getvalue())["result"]
    assert not response["isError"]
    purchase = json.loads(response["content"][0]["text"])["purchase"]

    assert purchase["status"] == "verified"
    assert not purchase["pending"]
    (choice,) = purchase["choices"]
    # 省略 purchase.unit 时按整份规格购买两份，单位价留给按计量单位比价的请求。
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (2, 2, None)
    assert choice["unit_price"] is None
    assert choice["total"] == 22


@pytest.mark.parametrize(
    ("attributes", "unit", "request_quantity", "price", "packages", "quantity"),
    [
        ({"规格": "0.25g×24粒/盒", "装箱": "10盒/箱"}, "粒", 1, 12, 1, 240),
        ({"规格": "100只/卷", "包装": "10卷/提", "装箱": "6提"}, "卷", 100, 30, 2, 120),
        ({"净含量": "100g", "包装": "10袋/盒×4盒/箱"}, "盒", 10, 80, 3, 12),
        ({"净含量": "330ml", "装箱": "6罐/中包×4中包/箱"}, "中包", 5, 40, 2, 8),
        # 内层件数带约数时仍按前面的精确包装量给出一次下单报价。
        ({"规格": "500g 约20小包"}, "g", 1, 10, 1, 500),
        # 同格两种等价计量按前一种换算后同样能一次下单。
        ({"规格": "2.5kg 5斤"}, "斤", 6, 20, 2, 10),
        # 两级件数一致时一份规格就是一整箱。
        ({"规格": "200抽×3盒 3盒/箱"}, "盒", 4, 30, 2, 6),
        # 规格前缀里的奶粉段数不挡住包装量，按克一次即可下单。
        ({"规格": "1段 400g×2"}, "g", 1000, 20, 2, 1600),
        # 快递毛重与商品净重同时出现时按净重换算。
        ({"净含量": "1.5kg", "规格": "毛重2kg"}, "kg", 2, 20, 2, 3),
        # 括号里补每容器内容量时按盒、箱或克一次下单。
        ({"规格": "12盒/箱（每盒500g）"}, "g", 2000, 20, 1, 6000),
        # 整箱件数与包装件数一致时可按箱一次下单。
        ({"规格": "500ml×6瓶", "包装": "整箱装6瓶"}, "瓶", 10, 30, 2, 12),
        # 箱内件数与容量乘数各写一遍且一致时可按箱一次下单。
        ({"规格": "6瓶/箱 500ml×6"}, "箱", 2, 20, 2, 2),
        # 先写总量、再写每件规格，或先写规格再用整箱总量复核时同样一次下单。
        ({"规格": "共5斤 500g/袋"}, "袋", 5, 10, 1, 5),
        ({"规格": "500g*5袋 2.5kg/箱"}, "袋", 12, 10, 3, 15),
        ({"规格": "6卷/提 共30卷"}, "卷", 40, 10, 2, 60),
        # 型号前缀（A4、M6×20）与电气参数（12V）不影响一次下单的件数。
        ({"规格": "A4 500张/包 5包/箱"}, "包", 6, 10, 2, 10),
        ({"规格": "M6×20 100个/盒"}, "个", 250, 10, 3, 300),
        ({"规格": "5米/卷 12V"}, "米", 12, 10, 3, 15),
        # 箱内件数与每瓶容量分开写时同样一次给出总价。
        ({"规格": "12瓶/箱 每瓶500ml"}, "ml", 12000, 30, 2, 12000),
        # 套装件数是套装内容，一次执行按整份规格下单。
        ({"包装量": "200×230cm 4件套"}, "件", 2, 199, 2, 2),
        # 每包张数与每袋包数、每箱袋数分三段写时一次给出整箱件数。
        ({"规格": "100只/包 10包/袋 5袋/箱"}, "只", 5000, 100, 1, 5000),
        # 每袋容量、袋数、总重写在同一格且互相一致时一次下单。
        ({"规格": "500g 2袋 1kg"}, "g", 1000, 30, 1, 1000),
        ({"规格": "500g×2袋 1kg"}, "g", 1000, 30, 1, 1000),
        # 赠品说明不改变成交件数，一次下单按成交容量给包数。
        ({"规格": "正装50ml 赠小样10ml×3"}, "毫升", 100, 30, 2, 100),
        ({"规格": "500ml 赠100ml×2"}, "毫升", 1000, 30, 2, 1000),
        # 变体字段写明的包装件数同样一次给出包数。
        ({"尺码": "XL 2件装"}, "件", 4, 50, 2, 4),
        # 套装内容件数与套数分开写时按套数一次下单。
        ({"规格": "3件套 两套"}, "套", 2, 100, 1, 2),
        # 汉语外层件数同样参与一次下单的包数换算。
        ({"规格": "500g×2袋 两提"}, "袋", 4, 30, 1, 4),
        ({"规格": "500g 两袋"}, "g", 1500, 30, 2, 2000),
        # 每张长度与重复标注的每袋含量同样一次给出包数、数量和总价。
        ({"规格": "2.4m 3张"}, "米", 29, 30, 5, 36),
        ({"规格": "500g×2袋 500g/袋"}, "g", 1500, 30, 2, 2000),
        # 商品名紧跟「副」时仍按标出的副数给出一次下单建议。
        ({"规格": "2副手套"}, "副", 3, 20, 2, 4),
        # 显式长度组合与相加组合的总量、总件数同样进入一次报价。
        ({"规格": "2.4m×3张"}, "米", 29, 30, 5, 36),
        ({"规格": "50ml×1支+15ml×2支"}, "支", 4, 30, 2, 6),
    ],
)
def test_stdio_purchase_returns_one_shot_offer_for_latest_pack_panels(
    attributes: dict[str, str], unit: str, request_quantity: int, price: int,
    packages: int, quantity: int,
) -> None:
    class PackPanelAdapter(PurchaseAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="示例商品整箱装",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="panel",
                    attributes=attributes,
                    selected=True,
                    available=True,
                    price=price,
                    price_verified=True,
                )
            ]

    adapter = PackPanelAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    server = McpServer(tool_specs(lambda: service, lambda: adapter.device))
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "searchProducts",
            "arguments": {
                "platforms": ["taobao"],
                "keyword": "示例商品",
                "purchase": {
                    "region": "测试地区", "unit": unit, "quantity": request_quantity,
                },
            },
        },
    }
    stdout = io.StringIO()
    server.serve(io.StringIO(json.dumps(message) + "\n"), stdout)
    response = json.loads(stdout.getvalue())["result"]
    assert not response["isError"]
    purchase = json.loads(response["content"][0]["text"])["purchase"]

    assert purchase["status"] == "verified"
    assert not purchase["pending"]
    (choice,) = purchase["choices"]
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (
        packages, quantity, unit,
    )
    # 夹具配送费为 2 元，一次下单的总价按份数累计。
    assert choice["total"] == price * packages + 2
    # 检索路径同样要给出可照做的动作，不能只留报价。
    action = purchase["next_action"]
    assert action.startswith("按已核实报价下单")
    assert f"购买 {packages} 件" in action
    assert f"总价 ¥{price * packages + 2:.2f}" in action


def test_stdio_purchase_does_not_guess_a_prefixed_total_and_piece_count() -> None:
    class AmbiguousPieceAdapter(PurchaseAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="冻干宠物零食",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="ambiguous-pieces",
                    attributes={"规格": "冻干 500g 3片"},
                    selected=True,
                    available=True,
                    price=30,
                    price_verified=True,
                )
            ]

    adapter = AmbiguousPieceAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    server = McpServer(tool_specs(lambda: service, lambda: adapter.device))
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "searchProducts",
            "arguments": {
                "platforms": ["taobao"],
                "keyword": "冻干",
                "purchase": {"region": "测试地区", "unit": "片", "quantity": 3},
            },
        },
    }
    stdout = io.StringIO()
    server.serve(io.StringIO(json.dumps(message) + "\n"), stdout)
    response = json.loads(stdout.getvalue())["result"]
    assert not response["isError"]
    purchase = json.loads(response["content"][0]["text"])["purchase"]

    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert "quantity" in pending["missing"]
    assert "500g" in pending["checks"]["quantity"]
    assert "3片" in pending["checks"]["quantity"]
    assert "合计计量" in pending["checks"]["quantity"]
    assert "确认" in pending["checks"]["quantity"]


def test_stdio_purchase_explains_an_approximate_piece_count_of_the_requested_unit() -> None:
    class ApproximatePieceAdapter(PurchaseAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="苹果 净重2.5kg",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="piece",
                    attributes={"净含量": "2.5kg", "规格": "12个左右"},
                    selected=True,
                    available=True,
                    price=30,
                    price_verified=True,
                )
            ]

    adapter = ApproximatePieceAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    server = McpServer(tool_specs(lambda: service, lambda: adapter.device))
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "searchProducts",
            "arguments": {
                "platforms": ["taobao"],
                "keyword": "苹果",
                "purchase": {"region": "测试地区", "unit": "个", "quantity": 12},
            },
        },
    }
    stdout = io.StringIO()
    server.serve(io.StringIO(json.dumps(message) + "\n"), stdout)
    response = json.loads(stdout.getvalue())["result"]
    assert not response["isError"]
    purchase = json.loads(response["content"][0]["text"])["purchase"]

    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert "quantity" in pending["missing"]
    # 一件规格到底是几个读不准时，引用原标注并说明要在规格面板确认。
    assert "12个左右" in pending["checks"]["quantity"]
    assert "约数" in pending["checks"]["quantity"]
    assert "确认" in pending["checks"]["quantity"]
    assert "规格面板确认单件数量" in pending["next_action"]
    assert "规格面板确认单件数量" in purchase["next_action"]


def test_stdio_purchase_explains_a_mismatched_per_container_note() -> None:
    class MismatchedContainerAdapter(PurchaseAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="矿泉水 整箱装",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="each-mismatch",
                    attributes={"规格": "500ml×12瓶/箱（每瓶250ml）"},
                    selected=True,
                    available=True,
                    price=30,
                    price_verified=True,
                )
            ]

    adapter = MismatchedContainerAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    server = McpServer(tool_specs(lambda: service, lambda: adapter.device))
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "searchProducts",
            "arguments": {
                "platforms": ["taobao"],
                "keyword": "矿泉水",
                "purchase": {"region": "测试地区", "unit": "ml", "quantity": 6000},
            },
        },
    }
    stdout = io.StringIO()
    server.serve(io.StringIO(json.dumps(message) + "\n"), stdout)
    response = json.loads(stdout.getvalue())["result"]
    assert not response["isError"]
    purchase = json.loads(response["content"][0]["text"])["purchase"]

    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert "quantity" in pending["missing"]
    # 每瓶容量与标注对不上时保留待确认并引用原标注。
    assert "500ml×12瓶/箱（每瓶250ml）" in pending["checks"]["quantity"]
    assert "读不出单件数量" in pending["checks"]["quantity"]


def test_offline_quality_comparison_uses_actual_stdio_results() -> None:
    from decimal import Decimal

    from scripts.recommendation_metrics import (
        Budget,
        Comparison,
        OfferLabel,
        Prediction,
        Run,
        Sample,
        score,
    )

    class LayeredAdapter(PurchaseAdapter):
        """按袋采购整箱抽纸时回放真实 stdio 结果。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="抽纸整箱装",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="layered",
                    attributes={"规格": "12盒×2袋×500g/箱"},
                    selected=True,
                    available=True,
                    price=10,
                    price_verified=True,
                )
            ]

    class MiddleBoxAdapter(PurchaseAdapter):
        """按盒采购拆分字段的多层整箱零食时回放真实 stdio 结果。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="坚果整箱装",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="middle-box",
                    attributes={"净含量": "100g", "包装": "10袋/盒×4盒/箱"},
                    selected=True,
                    available=True,
                    price=80,
                    price_verified=True,
                )
            ]

    class ApproximateAdapter(PurchaseAdapter):
        """按克采购内层件数带约数的杂粮面板时回放真实 stdio 结果。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="杂粮 500g 约20小包",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="approximate",
                    attributes={"规格": "500g 约20小包"},
                    selected=True,
                    available=True,
                    price=10,
                    price_verified=True,
                )
            ]

    class PrefixedStageAdapter(PurchaseAdapter):
        """按克采购带奶粉段数前缀的规格时回放真实 stdio 结果。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="婴儿奶粉 1段",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="prefixed-stage",
                    attributes={"规格": "1段 400g×2"},
                    selected=True,
                    available=True,
                    price=20,
                    price_verified=True,
                )
            ]

    class ContainerSuffixAdapter(PurchaseAdapter):
        """按千克采购只写容器后缀的洗衣液面板时回放真实 stdio 结果。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="洗衣液 3kg 桶装",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="container-suffix",
                    attributes={"规格": "3kg", "包装": "桶装"},
                    selected=True,
                    available=True,
                    price=30,
                    price_verified=True,
                )
            ]

    class SandpaperMeshAdapter(PurchaseAdapter):
        """按张采购带目数前缀的砂纸时回放真实 stdio 结果。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="砂纸 120目",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="sandpaper-mesh",
                    attributes={"规格": "120目 10张/包"},
                    selected=True,
                    available=True,
                    price=10,
                    price_verified=True,
                )
            ]

    class CountFirstAdapter(PurchaseAdapter):
        """按瓶采购先写箱内件数、再补每瓶容量的苏打水时回放真实 stdio 结果。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="苏打水 整箱装",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="count-first",
                    attributes={"包装量": "每箱12瓶 每瓶500ml"},
                    selected=True,
                    available=True,
                    price=60,
                    price_verified=True,
                )
            ]

    class TrailingModelAdapter(PurchaseAdapter):
        """按张采购末尾写型号的复印纸时回放真实 stdio 结果。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="复印纸 A4",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="trailing-model",
                    attributes={"规格": "500张/包 5包/箱 A4纸"},
                    selected=True,
                    available=True,
                    price=100,
                    price_verified=True,
                )
            ]

    class SplitTileAdapter(PurchaseAdapter):
        """按片采购把片数与每箱面积拆成多个字段的瓷砖时回放真实 stdio 结果。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="瓷砖 600×600mm",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="split-tile",
                    attributes={"尺寸": "600×600mm", "规格": "4片", "包装": "1.44㎡/箱"},
                    selected=True,
                    available=True,
                    price=30,
                    price_verified=True,
                )
            ]

    class CoffeeStickAdapter(PurchaseAdapter):
        """按条采购盒装咖啡条时回放真实 stdio 结果。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="速溶咖啡 30条/盒",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="coffee-stick",
                    attributes={"规格": "30条/盒 2盒"},
                    selected=True,
                    available=True,
                    price=40,
                    price_verified=True,
                )
            ]

    class ContentChainAdapter(PurchaseAdapter):
        """按包采购先写每包只数的劳保手套时回放真实 stdio 结果。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="一次性手套 100只",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="content-chain",
                    attributes={"规格": "100只 3包/提 2提"},
                    selected=True,
                    available=True,
                    price=10,
                    price_verified=True,
                )
            ]

    class ContentPackAdapter(PurchaseAdapter):
        """按包采购只写每包只数的劳保手套时回放真实 stdio 结果。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    title="一次性手套 100只 5包",
                    platform="taobao",
                    product_id="verified",
                    source_ref="verified",
                )
            ]

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="content-pack",
                    attributes={"规格": "100只 5包"},
                    selected=True,
                    available=True,
                    price=10,
                    price_verified=True,
                )
            ]

    class Rtx3060Adapter(PurchaseAdapter):
        """RTX 3060 12G 标准商品：一次检索直接给出可下单报价。"""

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    platform="taobao",
                    title="映众RTX3060 12G 黑金至尊 显卡 台式机独立显卡",
                    product_id="rtx3060",
                    source_ref="rtx3060",
                    display_price=2639,
                )
            ]

        def get_product_detail(self) -> ProductDetail:
            when = now_cn()
            return ProductDetail(
                platform="taobao",
                title="映众RTX3060 12G 黑金至尊 显卡 台式机独立显卡",
                shop_name="映众官方旗舰店",
                product_id="rtx3060",
                product_url="https://item.taobao.com/item.htm?id=rtx3060",
                shipping=0,
                specifications={"delivery_region": "测试地区"},
                purchase_evidence={
                    "delivery": PurchaseEvidence(status="confirmed", checked_at=when),
                    "link": PurchaseEvidence(status="confirmed", checked_at=when),
                },
            )

        def get_skus(self) -> list[SKU]:
            return [
                SKU(
                    sku_id="rtx3060-12g",
                    attributes={"型号": "RTX 3060", "显存": "12G"},
                    selected=True,
                    available=True,
                    stock_count=5,
                    price=2639,
                    price_verified=True,
                )
            ]

    def run(request: dict, adapter_type: type[FakeAdapter] = PurchaseAdapter) -> Run:
        adapter = adapter_type(load_fixture("taobao_list.xml"))
        service, _, _ = _service(adapter)
        server = McpServer(tool_specs(lambda: service, lambda: adapter.device))
        message = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "searchProducts", "arguments": request},
        }
        output = io.StringIO()
        server.serve(io.StringIO(json.dumps(message) + "\n"), output)
        response = json.loads(output.getvalue())["result"]
        assert not response["isError"]
        payload = json.loads(response["content"][0]["text"], parse_float=Decimal)
        return Run(
            recommendations=[
                Prediction(offer_id=product["product_id"], total=product["actual_price"])
                for product in payload["products"]
            ],
            duration_ms=payload["duration_ms"],
        )

    request = {"platforms": ["taobao"], "keyword": "打印纸", "limit": 2, "verify_limit": 2}
    baseline = run(request)
    candidate = run(
        {
            **request,
            "purchase": {"sku": {"规格": "A4"}, "region": "测试地区", "scan_limit": 2},
        }
    )
    layered_request = {"platforms": ["taobao"], "keyword": "抽纸"}
    layered_baseline = run(layered_request, LayeredAdapter)
    layered_candidate = run(
        {
            **layered_request,
            "purchase": {"region": "测试地区", "unit": "袋", "quantity": 48},
        },
        LayeredAdapter,
    )
    box_request = {"platforms": ["taobao"], "keyword": "坚果"}
    box_baseline = run(box_request, MiddleBoxAdapter)
    box_candidate = run(
        {
            **box_request,
            "purchase": {"region": "测试地区", "unit": "盒", "quantity": 10},
        },
        MiddleBoxAdapter,
    )
    approximate_request = {"platforms": ["taobao"], "keyword": "杂粮"}
    approximate_baseline = run(approximate_request, ApproximateAdapter)
    approximate_candidate = run(
        {
            **approximate_request,
            "purchase": {"region": "测试地区", "unit": "g", "quantity": 1000},
        },
        ApproximateAdapter,
    )
    stage_request = {"platforms": ["taobao"], "keyword": "奶粉"}
    stage_baseline = run(stage_request, PrefixedStageAdapter)
    stage_candidate = run(
        {
            **stage_request,
            "purchase": {"region": "测试地区", "unit": "g", "quantity": 1000},
        },
        PrefixedStageAdapter,
    )
    container_request = {"platforms": ["taobao"], "keyword": "洗衣液"}
    container_baseline = run(container_request, ContainerSuffixAdapter)
    container_candidate = run(
        {
            **container_request,
            "purchase": {"region": "测试地区", "unit": "kg", "quantity": 4},
        },
        ContainerSuffixAdapter,
    )
    count_first_request = {"platforms": ["taobao"], "keyword": "苏打水"}
    count_first_baseline = run(count_first_request, CountFirstAdapter)
    count_first_candidate = run(
        {
            **count_first_request,
            "purchase": {"region": "测试地区", "unit": "瓶", "quantity": 24},
        },
        CountFirstAdapter,
    )
    sandpaper_request = {"platforms": ["taobao"], "keyword": "砂纸"}
    sandpaper_baseline = run(sandpaper_request, SandpaperMeshAdapter)
    sandpaper_candidate = run(
        {
            **sandpaper_request,
            "purchase": {"region": "测试地区", "unit": "张", "quantity": 25},
        },
        SandpaperMeshAdapter,
    )
    trailing_model_request = {"platforms": ["taobao"], "keyword": "复印纸"}
    trailing_model_baseline = run(trailing_model_request, TrailingModelAdapter)
    trailing_model_candidate = run(
        {
            **trailing_model_request,
            "purchase": {"region": "测试地区", "unit": "张", "quantity": 6000},
        },
        TrailingModelAdapter,
    )
    tile_request = {"platforms": ["taobao"], "keyword": "瓷砖"}
    tile_baseline = run(tile_request, SplitTileAdapter)
    tile_candidate = run(
        {
            **tile_request,
            "purchase": {"region": "测试地区", "unit": "片", "quantity": 8},
        },
        SplitTileAdapter,
    )
    coffee_request = {"platforms": ["taobao"], "keyword": "咖啡"}
    coffee_baseline = run(coffee_request, CoffeeStickAdapter)
    coffee_candidate = run(
        {
            **coffee_request,
            "purchase": {"region": "测试地区", "unit": "条", "quantity": 50},
        },
        CoffeeStickAdapter,
    )
    content_chain_request = {"platforms": ["taobao"], "keyword": "手套"}
    content_chain_baseline = run(content_chain_request, ContentChainAdapter)
    content_chain_candidate = run(
        {
            **content_chain_request,
            "purchase": {"region": "测试地区", "unit": "包", "quantity": 12},
        },
        ContentChainAdapter,
    )
    content_pack_request = {"platforms": ["taobao"], "keyword": "手套"}
    content_pack_baseline = run(content_pack_request, ContentPackAdapter)
    content_pack_candidate = run(
        {
            **content_pack_request,
            "purchase": {"region": "测试地区", "unit": "包", "quantity": 5},
        },
        ContentPackAdapter,
    )
    rtx_request = {"platforms": ["taobao"], "keyword": "RTX 3060 12G"}
    rtx_baseline = run(rtx_request, Rtx3060Adapter)
    rtx_candidate = run(
        {
            **rtx_request,
            "purchase": {
                "sku": {"型号": "RTX 3060", "显存": "12G"},
                "region": "测试地区",
                "unit": "张",
            },
        },
        Rtx3060Adapter,
    )
    comparison = Comparison(
        budget=Budget(
            platforms={"taobao"},
            max_pages_per_platform=3,
            verify_attempts_per_platform=2,
            timeout_seconds=30,
        ),
        samples={
            "链接无法核实": Sample(
                offers={
                    "verified": OfferLabel(status="purchasable", total=Decimal("12")),
                    "pending": OfferLabel(status="unknown"),
                },
                baseline=baseline,
                candidate=candidate,
            ),
            # 按袋采购两层规格时，首条建议就是 48 袋的可下单报价。
            "整箱抽纸按袋采购": Sample(
                offers={"verified": OfferLabel(status="purchasable", total=Decimal("22"))},
                baseline=layered_baseline,
                candidate=layered_candidate,
            ),
            # 按盒采购拆分字段的三层规格时，首条建议就是 12 盒的可下单报价。
            "整箱零食按盒采购": Sample(
                offers={"verified": OfferLabel(status="purchasable", total=Decimal("242"))},
                baseline=box_baseline,
                candidate=box_candidate,
            ),
            # 内层件数带约数时按克采购，首条建议就是 1000 克的可下单报价。
            "带约数件数的杂粮按克采购": Sample(
                offers={"verified": OfferLabel(status="purchasable", total=Decimal("22"))},
                baseline=approximate_baseline,
                candidate=approximate_candidate,
            ),
            # 带段数前缀的奶粉按克采购，首条建议就是 1000 克的可下单报价。
            "带段数前缀的奶粉按克采购": Sample(
                offers={"verified": OfferLabel(status="purchasable", total=Decimal("42"))},
                baseline=stage_baseline,
                candidate=stage_candidate,
            ),
            # 只写容器后缀的洗衣液按千克采购，首条建议就是 4 千克的可下单报价。
            "只写容器后缀的洗衣液按千克采购": Sample(
                offers={"verified": OfferLabel(status="purchasable", total=Decimal("62"))},
                baseline=container_baseline,
                candidate=container_candidate,
            ),
            # 先写箱内件数再补每瓶容量时，按瓶采购的首条建议就是 24 瓶加运费的可下单报价。
            "先写箱内件数的苏打水按瓶采购": Sample(
                offers={"verified": OfferLabel(status="purchasable", total=Decimal("122"))},
                baseline=count_first_baseline,
                candidate=count_first_candidate,
            ),
            # 带目数前缀的砂纸按张采购时，首条建议就是 30 张加运费的可下单报价。
            "带目数前缀的砂纸按张采购": Sample(
                offers={"verified": OfferLabel(status="purchasable", total=Decimal("32"))},
                baseline=sandpaper_baseline,
                candidate=sandpaper_candidate,
            ),
            # 型号写在规格末尾的复印纸按张采购时，首条建议就是三整箱的成交价。
            "末尾写型号的复印纸按张采购": Sample(
                offers={"verified": OfferLabel(status="purchasable", total=Decimal("302"))},
                baseline=trailing_model_baseline,
                candidate=trailing_model_candidate,
            ),
            # 片数与每箱面积拆成多个字段的瓷砖按片采购时，首条建议就是两箱的成交价。
            "拆分字段的瓷砖按片采购": Sample(
                offers={"verified": OfferLabel(status="purchasable", total=Decimal("62"))},
                baseline=tile_baseline,
                candidate=tile_candidate,
            ),
            # 盒装咖啡条按条采购时，首条建议就是一盒 60 条加运费的可下单报价。
            "盒装咖啡条按条采购": Sample(
                offers={"verified": OfferLabel(status="purchasable", total=Decimal("42"))},
                baseline=coffee_baseline,
                candidate=coffee_candidate,
            ),
            # 先写每包只数的劳保手套按包采购时，首条建议就是两提 12 包的可下单报价。
            "隐式每包只数的劳保手套按包采购": Sample(
                offers={"verified": OfferLabel(status="purchasable", total=Decimal("22"))},
                baseline=content_chain_baseline,
                candidate=content_chain_candidate,
            ),
            # 只写每包只数与包数的手套按包采购时，首条建议就是一提 5 包的可下单报价。
            "空格分隔每包只数的劳保手套按包采购": Sample(
                offers={"verified": OfferLabel(status="purchasable", total=Decimal("12"))},
                baseline=content_pack_baseline,
                candidate=content_pack_candidate,
            ),
            # 对齐标准商品的 RTX 3060 12G：一次检索的首条建议就是可下单报价。
            "RTX 3060 12G 显卡": Sample(
                offers={"rtx3060": OfferLabel(status="purchasable", total=Decimal("2639"))},
                baseline=rtx_baseline,
                candidate=rtx_candidate,
            ),
        },
    )
    old, new = score(comparison, "baseline"), score(comparison, "candidate")
    assert old["unverified_recommendations"]["numerator"] == 1
    assert new["unverified_recommendations"]["numerator"] == 0
    assert old["top3_purchasable_hits"] == new["top3_purchasable_hits"]
    # 首条建议在十四条任务上都是可购买报价，含对齐标准商品 RTX 3060 12G。
    assert new["top1_purchasable_hits"] == {"numerator": 14, "denominator": 14, "rate": 1.0}
    # 各面板换算后的成交总价与人工标注一致，简化检索的原价不算命中最低价。
    assert new["confirmed_price_accuracy"]["numerator"] == 14
    # 简化检索只在整份规格恰好够用的一盒咖啡、一提手套、样例报价与 RTX 3060 上命中。
    assert old["confirmed_price_accuracy"]["numerator"] == 4
    assert new["lowest_verified_price_hits"]["numerator"] == 14
    assert old["lowest_verified_price_hits"]["numerator"] == 4
    assert [(item.offer_id, item.total) for item in rtx_candidate.recommendations] == [
        ("rtx3060", Decimal("2639")),
    ]


def _taobao_rtx3060_list_page(product_id: str) -> str:
    """淘宝搜索列表页：一张 RTX 3060 12G 卡片，卡片的 resource-id 带商品编号。"""
    return f"""<hierarchy rotation="0">
      <node class="android.widget.FrameLayout" package="com.taobao.taobao"
        bounds="[0,0][1080,2400]">
        <node class="android.widget.FrameLayout" clickable="true"
          resource-id="com.taobao.taobao:id/searchResultCard_{product_id}"
          bounds="[0,220][540,900]">
          <node text="映众RTX3060 12G 黑金至尊 显卡 台式机独立显卡"
            resource-id="com.taobao.taobao:id/tv_title" class="android.widget.TextView"
            bounds="[10,240][530,340]" />
          <node text="¥2639" resource-id="com.taobao.taobao:id/tv_price"
            class="android.widget.TextView" bounds="[10,600][200,660]" />
          <node text="映众官方旗舰店" resource-id="com.taobao.taobao:id/tv_shop"
            class="android.widget.TextView" bounds="[10,680][300,740]" />
        </node>
      </node>
    </hierarchy>"""


def test_search_products_gives_one_shot_taobao_3060_order_from_the_list():
    """一次 searchProducts 从列表卡片进入详情，就给出 RTX 3060 12G 的可下单建议。"""
    from core.adb import ActivityIntent
    from services.search import SearchService

    product_id = "680012345678"
    adapter, device = _taobao_rtx3060_page("杭州市 西湖区", "文三路测试街道88号")
    # 走真实的详情读取与链接回验：卡片点开后在详情页，回验链接时前台切到新记录。
    del adapter.get_purchase_detail
    device.driver.xml = _taobao_rtx3060_list_page(product_id)
    adapter.get_product_list = lambda: adapter.parser.parse_list(
        device.get_ui_tree(refresh=True)
    )[0]
    screen = {"name": "list"}
    record = {"name": "origin"}

    def intent():
        listing = screen["name"] == "list"
        return ActivityIntent(
            record["name"],
            "com.taobao.taobao",
            "com.taobao.search.sf.MainSearchResultActivity" if listing
            else "com.taobao.taobao.TTDetailActivity",
            f"http://item.taobao.com/item.htm?id={product_id}",
        )

    def click(x, y):
        screen["name"] = "detail"

    original_back = device.driver.press_back

    def press_back():
        original_back()
        record["name"] = "origin"

    device.driver.click = click
    device.driver.press_back = press_back
    device.foreground_intent = intent
    device.view_uri = lambda *_: record.__setitem__("name", "reopened") or True
    adapter.launch = lambda: True
    adapter.search = lambda keyword: True
    adapter.apply_filters = lambda filters: None
    service = SearchService({"taobao": adapter})
    search = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "searchProducts")
    result = search({
        "platforms": ["taobao"],
        "keyword": "RTX 3060 12G",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["product_id"] == product_id
    assert choice["sku"] == {"型号": "RTX 3060", "显存": "12GB"}
    assert choice["sku_option"] == "映众RTX3060 12G 黑金至尊随机发货"
    assert (choice["total"], choice["shipping"]) == (2639.0, 0.0)
    action = purchase["next_action"] or ""
    for needle in (
        "按已核实报价下单（淘宝",
        "购买 1 件",
        "¥2639.00",
        "包邮，配送至 杭州市 西湖区",
        f"商品链接 https://item.taobao.com/item.htm?id={product_id}",
    ):
        assert needle in action
    assert purchase["coverage"]["taobao"]["scanned"] == 1
    assert purchase["coverage"]["taobao"]["verify_attempts"] == 1


def _jd_rtx3060_list_page(product_id: str) -> str:
    """京东搜索列表页：一张 RTX 3060 12G 卡片，卡片容器带商品编号与商品链接。"""
    return f"""<hierarchy rotation="0">
      <node class="android.widget.FrameLayout" package="com.jingdong.app.mall"
        bounds="[0,0][1080,2400]">
        <node text="RTX 3060 12G" class="android.widget.TextView"
          bounds="[0,80][1080,160]" />
        <node class="android.widget.FrameLayout" clickable="true"
          resource-id="com.jingdong.app.mall:id/product_card_{product_id}"
          bounds="[0,200][1080,900]">
          <node text="技嘉RTX3060 WINDFORCE OC 12G 风魔 台式电脑显卡"
            resource-id="com.jingdong.app.mall:id/tv_title"
            class="android.widget.TextView" bounds="[20,220][1060,380]" />
          <node text="¥2699" resource-id="com.jingdong.app.mall:id/tv_price"
            class="android.widget.TextView" bounds="[20,600][240,680]" />
          <node text="京东自营" class="android.widget.TextView"
            bounds="[20,700][240,760]" />
          <node text="https://item.jd.com/{product_id}.html"
            resource-id="com.jingdong.app.mall:id/tv_link"
            class="android.widget.TextView" bounds="[20,800][900,860]" />
        </node>
      </node>
    </hierarchy>"""


def _jd_rtx3060_detail_page(product_id: str) -> str:
    """京东商品详情页：已选中 RTX3060 12G、京东价、可配送地区与包邮。"""
    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "cj": "技嘉RTX3060 WINDFORCE OC 12G 风魔 台式电脑显卡",
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": "浙江省杭州市西湖区 文三路88号，有货，包邮",
        "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        f' text="https://item.jd.com/{product_id}.html" bounds="[0,0][10,10]" />'
    )
    return f"<hierarchy>{nodes}</hierarchy>"


def test_search_products_gives_one_shot_jd_3060_order_from_the_list():
    """一次 searchProducts 从京东列表卡片进入详情，就给出 RTX 3060 12G 的可下单建议。"""
    from adapters.jd import JDAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    product_id = "100012043978"
    list_xml = _jd_rtx3060_list_page(product_id)
    detail_xml = _jd_rtx3060_detail_page(product_id)
    device = DeviceController(FakeDriver(list_xml))
    adapter = JDAdapter(device, sleep=lambda _: None)
    screen = {"name": "list"}
    record = {"name": "search"}

    def intent():
        detail = screen["name"] == "detail"
        return ActivityIntent(
            record["name"],
            "com.jingdong.app.mall",
            "com.jd.lib.productdetail.ProductDetailActivity" if detail
            else "com.jd.lib.search.view.Activity.ProductListActivity",
            f"http://item.jd.com/{product_id}.html",
        )

    def click(x, y):
        screen["name"] = "detail"
        record["name"] = "detail"
        device.driver.xml = detail_xml

    def press_back():
        if record["name"] == "reopened":
            record["name"] = "detail"
        elif screen["name"] == "detail":
            screen["name"] = "list"
            device.driver.xml = list_xml
        else:
            record["name"] = "search"

    def view_uri(package, url):
        record["name"] = "reopened"
        return True

    device.driver.click = click
    device.driver.press_back = press_back
    device.foreground_intent = intent
    device.view_uri = view_uri
    # 分享复制链接在分享面板里完成，这里直接替换为剪贴板读到的同一条链接。
    adapter._copy_offer_link = lambda: f"https://item.jd.com/{product_id}.html"
    adapter.launch = lambda: True
    adapter.search = lambda keyword: True
    adapter.apply_filters = lambda filters: None
    service = SearchService({"jd": adapter})
    search = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "searchProducts")
    result = search({
        "platforms": ["jd"],
        "keyword": "RTX 3060 12G",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["product_id"] == product_id
    assert choice["sku"] == {"型号": "RTX 3060", "显存": "12GB"}
    assert choice["sku_option"] == "RTX3060 12G"
    assert choice["delivery_region"] == "浙江省杭州市西湖区"
    assert (choice["total"], choice["shipping"], choice["unit_price"]) == (2699.0, 0.0, 2699.0)
    action = purchase["next_action"] or ""
    for needle in (
        "按已核实报价下单（京东",
        "选择「RTX3060 12G」",
        "购买 1 件",
        "¥2699.00",
        "包邮，配送至 浙江省杭州市西湖区",
        f"商品链接 https://item.jd.com/{product_id}.html",
    ):
        assert needle in action
    assert purchase["coverage"]["jd"]["scanned"] == 1
    assert purchase["coverage"]["jd"]["verify_attempts"] == 1


def _jd_3060_card_without_ids_page() -> str:
    """京东搜索列表：卡片不带商品编号和商品链接，身份只能靠唯一定位与完整标题。"""
    return """<hierarchy rotation="0">
      <node class="android.widget.FrameLayout" package="com.jingdong.app.mall"
        bounds="[0,0][1080,2400]">
        <node text="RTX 3060 12G" class="android.widget.TextView"
          bounds="[0,80][1080,160]" />
        <node class="android.widget.FrameLayout" clickable="true"
          resource-id="com.jingdong.app.mall:id/product_card" bounds="[0,200][1080,900]">
          <node text="技嘉RTX3060 WINDFORCE OC 12G 风魔 台式电脑显卡"
            resource-id="com.jingdong.app.mall:id/tv_title"
            class="android.widget.TextView" bounds="[20,220][1060,380]" />
          <node text="¥2699" resource-id="com.jingdong.app.mall:id/tv_price"
            class="android.widget.TextView" bounds="[20,600][240,680]" />
          <node text="京东自营" class="android.widget.TextView"
            bounds="[20,700][240,760]" />
        </node>
      </node>
    </hierarchy>"""


def _jd_3060_detail_with_share_page() -> str:
    """京东详情页不显示商品链接，只能点分享后复制：已选中 RTX3060 12G 与京东价。"""
    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "cj": "技嘉RTX3060 WINDFORCE OC 12G 风魔 台式电脑显卡",
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": "浙江省杭州市西湖区 文三路88号，有货，包邮",
        "b60": "有货",
        "bgy": "分享",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
        if key != "bgy"
    )
    # 顶栏分享入口：真实控件把状态栏也算进 bounds，复制动作只能点下半部分。
    nodes += (
        f'<node resource-id="{prefix}bgy" content-desc="分享" '
        'class="android.widget.ImageView" bounds="[980,380][1060,460]" />'
    )
    return f"<hierarchy>{nodes}</hierarchy>"


_JD_SHARE_PANEL = """<hierarchy rotation="0">
  <node class="android.widget.FrameLayout" package="com.jingdong.app.mall"
    bounds="[0,1200][1080,2400]">
    <node resource-id="com.jingdong.app.mall:id/dx" text="复制链接"
      class="android.widget.TextView" bounds="[60,2000][1020,2100]" />
  </node>
</hierarchy>"""


def test_search_products_copies_the_jd_share_link_and_orders_from_a_card_without_ids():
    """一次 searchProducts 靠分享面板复制链接完成京东回验，卡片无编号也能下单。"""
    from adapters.jd import JDAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    product_id = "100012043978"
    list_xml = _jd_3060_card_without_ids_page()
    detail_xml = _jd_3060_detail_with_share_page()
    share_xml = _JD_SHARE_PANEL
    share_text = (
        "【京东】技嘉RTX3060 WINDFORCE OC 12G 风魔 台式电脑显卡 "
        f"https://item.jd.com/{product_id}.html?utm_source=share"
    )

    class Driver(FakeDriver):
        def __init__(self) -> None:
            super().__init__(list_xml)
            self.screen = "list"
            self.record = "search"
            self.clipboard = "上一条剪贴板"

        def foreground_intent(self):
            detail = self.screen == "detail"
            return ActivityIntent(
                self.record, "com.jingdong.app.mall",
                "com.jd.lib.productdetail.ProductDetailActivity" if detail
                else "com.jd.lib.search.view.Activity.ProductListActivity",
                f"http://item.jd.com/{product_id}.html",
            )

        def view_uri(self, package_name, uri):
            assert (package_name, uri) == (
                "com.jingdong.app.mall", f"https://item.jd.com/{product_id}.html"
            )
            self.record = "reopened"
            return True

        def press_back(self) -> None:
            if self.record == "reopened":
                self.record = "detail"
            elif self.screen == "detail":
                self.screen, self.record = "list", "list"
                self.xml = list_xml
            else:
                self.record = "search"

        def current_package(self):
            return "com.jingdong.app.mall"

        def clipboard_text(self):
            return self.clipboard

        def set_clipboard_text(self, text):
            self.clipboard = text
            return True

        def click(self, x, y) -> None:
            super().click(x, y)
            if self.xml == list_xml:
                self.screen, self.record = "detail", "detail"
                self.xml = detail_xml
            elif self.xml == detail_xml:
                self.xml = share_xml
            elif self.xml == share_xml:
                self.clipboard = share_text
                self.xml = detail_xml

    driver = Driver()
    device = DeviceController(driver)
    adapter = JDAdapter(device, sleep=lambda _: None)
    adapter.launch = lambda: True
    adapter.search = lambda keyword: True
    adapter.apply_filters = lambda filters: None
    service = SearchService({"jd": adapter})
    search = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "searchProducts")
    result = search({
        "platforms": ["jd"],
        "keyword": "RTX 3060 12G",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["product_id"] == product_id
    assert choice["sku_option"] == "RTX3060 12G"
    assert choice["delivery_region"] == "浙江省杭州市西湖区"
    assert (choice["total"], choice["shipping"]) == (2699.0, 0.0)
    # 分享入口按顶栏下半部分点击，复制面板点“复制链接”后才读到链接。
    assert (1020, 433) in driver.clicks
    assert (540, 2050) in driver.clicks
    # 复制期间写入的探针与读到的分享文案都要还原成原剪贴板内容。
    assert driver.clipboard == "上一条剪贴板"
    action = purchase["next_action"] or ""
    for needle in (
        "按已核实报价下单（京东",
        "选择「RTX3060 12G」",
        f"商品链接 https://item.jd.com/{product_id}.html",
    ):
        assert needle in action


def _taobao_rtx3060_page(
    region: str, street: str, option: str = "映众RTX3060 12G 黑金至尊随机发货",
    header: str | None = None,
    title: str = "映众RTX3060 12G 黑金至尊 显卡 台式机独立显卡",
    price: str = "¥2639",
    *, split_price: bool = False, price_label: str = "", label_split: bool = False,
    coupon_price: str | None = None,
    reference_price: str | None = None, reference_label: bool = False,
    reference_label_text: str = "优惠前",
    reference_struck: bool = True, stock: str = "有货", stock_hint: str | None = None,
    row_price: str | None = None,
    shipping_text: str = "包邮",
):
    """真实形态的淘宝 RTX 3060 12G 规格面板、配送摘要与地址弹层。"""
    from PIL import Image, ImageDraw

    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from perception.ocr import OcrText
    from tests.helpers import FakeDriver

    image = Image.new("RGB", (1080, 2400), "white")
    draw = ImageDraw.Draw(image)
    if reference_price:
        # 面板右上方一行灰色参考价；真实页面用删除线或「优惠前」标签标明它不是成交价。
        if reference_label:
            draw.text((450, 720), reference_label_text, fill=(150, 150, 150))
        draw.text((590, 720), reference_price, fill=(150, 150, 150))
        if reference_struck:
            draw.line((580, 740, 780, 740), fill=(150, 150, 150), width=4)
    row = row_price or price
    if split_price:
        # 型号与价格是两段 OCR 行时，选中行只剩上下两条橙色描边。
        image.paste((234, 90, 10), (30, 990, 820, 1000))
        image.paste((234, 90, 10), (30, 1080, 820, 1090))
        rows = [
            (option, [30, 1000, 620, 1080]),
            (row, [660, 1000, 820, 1080]),
            ("微星RTX3060Ti 8G", [30, 1120, 620, 1200]),
            (row, [660, 1120, 820, 1200]),
        ]
    else:
        # 选中行的高亮底色，用来证明面板上被选中的是 12G 而不是 Ti 8G。
        image.paste((234, 90, 10), (30, 1000, 260, 1080))
        rows = [
            (f"{option} {row}", [30, 1000, 780, 1080]),
            (f"微星RTX3060Ti 8G {row}", [30, 1120, 780, 1200]),
        ]
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    png = buffer.getvalue()

    def lines(items):
        return [OcrText(text=text, confidence=0.99, bounds=bounds) for text, bounds in items]

    panel = lines([
        (header or option, [40, 560, 700, 640]),
        *(
            [(price_label, [120, 700, 420, 760]), (price, [440, 700, 600, 760])]
            if label_split
            else [(f"{price_label}{price}", [120, 700, 420, 780])]
        ),
        *([(f"券后{coupon_price}", [120, 740, 420, 800])] if coupon_price else []),
        *(
            [(reference_label_text, [440, 700, 560, 780])]
            if reference_price and reference_label else []
        ),
        *([(reference_price, [580, 700, 780, 780])] if reference_price else []),
        (stock, [60, 800, 300, 860]),
        *([(stock_hint, [340, 800, 640, 860])] if stock_hint else []),
        ("商品规格（29）", [20, 900, 400, 960]),
        *rows,
        (f"{street} ⋯1 {shipping_text} 预计5小时内发货", [760, 400, 1070, 470]),
        ("立即购买", [400, 2250, 700, 2320]),
    ])
    address = lines([
        ("收货地址", [430, 570, 650, 631]),
        (region, [44, 830, 450, 873]),
        (street, [44, 893, 730, 942]),
    ])

    class Driver(FakeDriver):
        def screenshot(self, path: str | None = None) -> bytes:
            return png

    class Ocr:
        def __init__(self) -> None:
            self.script = [panel, address, panel]
            self.calls = 0

        def extract(self, image):
            result = self.script[min(self.calls, 2)]
            self.calls += 1
            return result, None

    class Perception:
        def __init__(self) -> None:
            self.ocr = Ocr()

    driver = Driver("<hierarchy />")
    device = DeviceController(driver)
    adapter = TaobaoAdapter(device, sleep=lambda _: None, perception=Perception())
    adapter._open_sku_panel = lambda: True
    adapter.back_to_list = lambda: None
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao",
        title=title,
        shop_name="映众官方旗舰店",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    return adapter, device


def _verify_rtx3060(
    adapter, device, region: str, quantity: int = 1,
    sku: dict[str, str] | None = None, condition: str | None = None,
) -> dict:
    from core.adb import ActivityIntent
    from services.search import SearchService

    device.foreground_intent = lambda: ActivityIntent(
        "detail", "com.taobao.taobao", "com.taobao.taobao.TTDetailActivity",
        "http://item.taobao.com/item.htm?id=123",
    )
    device.view_uri = lambda *_: True
    service = SearchService({"taobao": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    purchase = {
        "sku": sku or {"型号": "RTX 3060", "显存": "12GB"},
        "region": region,
        "unit": "张",
        "quantity": quantity,
    }
    if condition is not None:
        purchase["condition"] = condition
    return verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": purchase,
    })


def test_verify_price_gives_one_shot_rtx3060_order_with_the_verified_option():
    """一次核价就给出 RTX 3060 12G 的可下单建议，并写明页面上真实的规格文案。"""
    adapter, device = _taobao_rtx3060_page("杭州市 西湖区", "文三路测试街道88号")
    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    assert [product["product_id"] for product in result["products"]] == ["123"]
    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["sku"] == {"型号": "RTX 3060", "显存": "12GB"}
    # 页面上有多品牌与 3060 Ti 8G 行，只回显已核实的那一行原始文案。
    assert choice["sku_option"] == "映众RTX3060 12G 黑金至尊随机发货"
    assert choice["delivery_region"] == "杭州市 西湖区"
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (1, 1.0, "张")
    assert (choice["unit_price"], choice["total"], choice["shipping"]) == (2639.0, 2639.0, 0.0)
    action = purchase["next_action"]
    for needle in (
        "按已核实报价下单（淘宝·映众官方旗舰店）",
        "选择「映众RTX3060 12G 黑金至尊随机发货」",
        "购买 1 件",
        "共 1 张",
        "¥2639.00",
        "包邮",
        "配送至 杭州市 西湖区",
        "约合 ¥2639.00/张",
    ):
        assert needle in action


@pytest.mark.parametrize("region", ["杭州", "浙江省杭州市", "浙江 杭州"])
def test_verify_price_accepts_a_region_with_or_without_the_province(region):
    """请求写省名或只写城市名时，页面同城的收货地区仍能一次核出可下单报价。"""
    adapter, device = _taobao_rtx3060_page("杭州市 西湖区", "文三路测试街道88号")

    result = _verify_rtx3060(adapter, device, region)

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    (choice,) = purchase["choices"]
    assert choice["delivery_region"] == "杭州市 西湖区"
    assert "包邮，配送至 杭州市 西湖区" in purchase["next_action"]


def test_verify_price_keeps_a_region_in_another_city_pending():
    """同省不同市不能因为省名相同就当作可配送，仍要给出改地区的复核说明。"""
    adapter, device = _taobao_rtx3060_page("杭州市 西湖区", "文三路测试街道88号")

    result = _verify_rtx3060(adapter, device, "浙江省宁波市")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    checks = purchase["pending"][0]["checks"]
    # 配送地区不一致时，总价核对项不重复同一句地区说明，只说明要等配送确定后重算。
    assert checks["total"] == "配送信息确定后才能核算总价；先按 delivery 的说明处理后重新核价"
    assert checks["total"] != checks["delivery"]
    assert purchase["next_action"].endswith(
        "详情页配送地区为「杭州市 西湖区」，与请求的「浙江省宁波市」不一致；"
        "可将 purchase.region 设为「杭州市 西湖区」重新核价"
    )


@pytest.mark.parametrize(("price_label", "stock"), [
    ("", "有货"),
    ("", "仅剩3件"),
    ("平台加补后", "有货"),
])
def test_verify_price_3060_every_panel_state_ends_in_an_action(price_label, stock):
    """3060 面板的每种真实状态都要么给出完整下单动作，要么给出可执行的复核项。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号",
        title="二手 多品牌 RTX3060 12G 随机发货 显卡",
        price_label=price_label, stock=stock,
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    action = purchase["next_action"] or ""
    if purchase["status"] == "verified":
        (choice,) = purchase["choices"]
        assert action.startswith("按已核实报价下单")
        for key in ("title", "shop_name", "total", "delivery_region", "product_url"):
            assert choice[key], key
        assert choice["condition"] == "used"
        assert "商品为二手" in action
        return
    assert purchase["status"] == "pending", purchase
    (item,) = purchase["pending"]
    assert item["next_action"] and action.strip()
    assert not set(item["missing"]) - set(item["checks"])
    # 面板只写「仅剩3件」或只有加补价时，复核项必须说明缺的是库存还是普通售价。
    assert set(item["missing"]) <= {"stock", "total"}


def test_verify_price_empty_stock_hint_drops_the_impossible_quantity_step():
    """一次核价遇到无货时，提示不再建议把 1 件减得更少。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", stock="无货",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    assert result["purchase"]["status"] == "empty"
    (item,) = result["excluded"]
    assert item["reason"] == "purchase:stock"
    action = result["purchase"]["next_action"]
    assert "目标规格无货" in action
    assert "减少 purchase.quantity" not in action


def test_verify_price_hint_covering_the_order_does_not_ask_to_reduce_quantity():
    """面板提示「仅剩3件」已够买 2 张时，下一步不再建议减少采购量。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", stock="仅剩3件",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区", quantity=2)

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    (item,) = purchase["pending"]
    assert item["missing"] == ["stock", "total"]
    assert item["checks"]["stock"] == (
        "详情页提示「仅剩3件」，按提示数量可覆盖一次购买所需 2 件；"
        "需在规格面板确认所选规格有货"
    )
    action = purchase["next_action"]
    assert "减少 purchase.quantity" not in action
    assert "可覆盖一次购买所需 2 件" in action


def test_verify_price_quotes_the_panel_price_when_the_stock_state_is_unlabelled():
    """面板只写「仅剩3件」时，总价复核直接引用页面金额，不必重新找价。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", stock="仅剩3件",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    (item,) = purchase["pending"]
    assert item["checks"]["total"] == (
        "页面显示 ¥2639（淘宝规格面板展示价），需确认该价格适用于所选规格"
    )


def test_verified_purchase_names_the_pending_offers_in_the_next_step():
    """已核出可下单报价时，下一步仍要说明还有待确认的候选可比。"""
    from models.recommendation import PurchaseRequirements
    from models.result import SearchParams

    service, _, _ = _service(PurchaseAdapter(load_fixture("taobao_list.xml")))
    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="打印纸",
            verify_limit=10,
            purchase=PurchaseRequirements(sku={"规格": "A4"}, region="测试地区"),
        )
    )

    purchase = result.purchase
    assert purchase.status == "verified"
    assert len(purchase.pending) == 1
    action = purchase.next_action
    assert action.startswith("按已核实报价下单")
    assert "另有 1 个候选待确认，可按 pending 的 checks 复核后再比较" in action


def test_verify_price_reports_the_used_state_of_the_3060_in_the_order_advice():
    """没传采购条件时，标题写明的「二手」也要出现在可下单建议里。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号",
        title="二手 多品牌 RTX3060 12G 随机发货 显卡",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase["next_action"]
    (choice,) = purchase["choices"]
    assert choice["condition"] == "used"
    assert "商品为二手" in purchase["next_action"]
    assert choice["total"] == 2639.0


def test_verify_price_orders_the_used_3060_stated_in_the_detail_title():
    """标准商品是二手时，详情标题写着「二手」也能一次给出可下单建议。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号",
        title="二手 多品牌 RTX3060 12G 随机发货 显卡",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区", condition="used")

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase["next_action"]
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["condition"] == "used"
    assert (choice["total"], choice["shipping"]) == (2639.0, 0.0)
    assert purchase["next_action"].startswith("按已核实报价下单")


def test_verify_price_excludes_a_used_3060_when_new_was_requested():
    """标题写着「二手」的报价按采购条件「全新」直接排除，而不是留在待确认。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号",
        title="二手 多品牌 RTX3060 12G 随机发货 显卡",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区", condition="new")

    assert result["purchase"]["status"] == "empty"
    assert not result["purchase"]["pending"]
    (item,) = result["excluded"]
    assert item["reason"] == "purchase:condition"
    assert item["evidence_reasons"]["condition"] == "详情页标注商品为二手，与采购条件「全新」不符"


def test_stdio_verify_price_returns_the_one_shot_3060_order():
    """经 stdio 调 verifyPrice 时，同一份 3060 面板要一次返回可下单建议与完整价格构成。"""
    from core.adb import ActivityIntent
    from services.search import SearchService

    adapter, device = _taobao_rtx3060_page("杭州市 西湖区", "文三路测试街道88号")
    device.foreground_intent = lambda: ActivityIntent(
        "detail", "com.taobao.taobao", "com.taobao.taobao.TTDetailActivity",
        "http://item.taobao.com/item.htm?id=123",
    )
    device.view_uri = lambda *_: True
    service = SearchService({"taobao": adapter})
    server = McpServer(tool_specs(lambda: service, lambda: device))
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "verifyPrice",
            "arguments": {
                "platform": "taobao",
                "productUrl": "https://item.taobao.com/item.htm?id=123",
                "purchase": {
                    "sku": {"型号": "RTX 3060", "显存": "12GB"},
                    "region": "杭州市西湖区",
                    "unit": "张",
                    "quantity": 1,
                },
            },
        },
    }
    stdout = io.StringIO()
    server.serve(io.StringIO(json.dumps(message) + "\n"), stdout)
    response = json.loads(stdout.getvalue())["result"]
    assert not response["isError"]
    payload = json.loads(response["content"][0]["text"])

    purchase = payload["purchase"]
    assert purchase["status"] == "verified"
    assert not purchase["pending"] and not payload["excluded"]
    assert purchase["coverage"]["taobao"] == {
        "scanned": 1, "pages": 1, "verify_attempts": 1, "stop_reason": "completed",
        "verify_budget_exhausted": False,
    }
    (choice,) = purchase["choices"]
    assert (choice["platform"], choice["product_id"]) == ("taobao", "123")
    assert choice["product_url"] == "https://item.taobao.com/item.htm?id=123"
    assert choice["sku"] == {"型号": "RTX 3060", "显存": "12GB"}
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (1, 1.0, "张")
    assert (choice["unit_price"], choice["total"], choice["shipping"]) == (
        2639.0, 2639.0, 0.0,
    )
    assert choice["delivery_region"] == "杭州市 西湖区"
    assert purchase["next_action"].startswith("按已核实报价下单")
    assert "¥2639.00" in purchase["next_action"]


def test_taobao_purchase_offer_waits_for_the_detail_page_before_reading():
    """打开卡片后前台还在搜索页时，先等进入详情再读，避免把列表页读成报价证据。"""
    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    package = "com.taobao.taobao"
    activities = [
        "com.taobao.search.sf.MainSearchResultActivity",
        "com.taobao.tao.welcome.Welcome",
        "com.taobao.taobao.TTDetailActivity",
    ]
    device = DeviceController(FakeDriver("<hierarchy />"))
    polls: list[int] = []

    def foreground_intent():
        polls.append(len(polls))
        return ActivityIntent(
            "record", package, activities[min(len(polls), len(activities)) - 1]
        )

    device.foreground_intent = foreground_intent
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    adapter._open_sku_panel = lambda: False
    order: list[str] = []

    def purchase_detail():
        order.append("detail")
        return ProductDetail(platform="taobao", title="映众RTX3060 12G", product_id="123")

    adapter.get_purchase_detail = purchase_detail
    adapter.read_purchase_offer()

    # 前两次前台仍是搜索页与欢迎页，第三次进入详情后才开始读证据。
    assert len(polls) == 3
    assert order == ["detail"]


def test_taobao_purchase_offer_reports_a_detail_page_that_never_opens():
    """页面始终没进原生详情时直接说明，不把当前页面上的内容读成该商品的报价。"""
    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController, DeviceError
    from tests.helpers import FakeDriver

    package = "com.taobao.taobao"
    device = DeviceController(FakeDriver("<hierarchy />"))
    device.foreground_intent = lambda: ActivityIntent(
        "record", package, "com.taobao.search.sf.MainSearchResultActivity",
    )
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    adapter._open_sku_panel = lambda: False
    adapter.get_purchase_detail = lambda: pytest.fail("未进入详情时不能读取报价证据")

    with pytest.raises(DeviceError, match="淘宝商品详情尚未加载"):
        adapter.read_purchase_offer()


def test_taobao_opens_the_sku_panel_under_a_detail_popup():
    """详情页弹窗盖住「共N款」入口时，关掉明确可关的弹窗后仍能打开规格面板。"""
    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    package = "com.taobao.taobao"
    popup = (
        '<hierarchy><node text="关闭" clickable="true" bounds="[500,280][580,320]" />'
        "</hierarchy>"
    )
    entry = (
        '<hierarchy><node content-desc="共29款" clickable="true" '
        'bounds="[700,1000][1000,1080]" /></hierarchy>'
    )

    class Driver(FakeDriver):
        def click(self, x: int, y: int) -> None:
            super().click(x, y)
            if (x, y) == (540, 300):
                self.xml = entry
            elif (x, y) == (850, 1040):
                self.xml = "<hierarchy />"

    driver = Driver(popup)
    driver.foreground_intent = lambda: ActivityIntent(
        "record", package, "com.taobao.taobao.TTDetailActivity",
    )
    adapter = TaobaoAdapter(DeviceController(driver, sleep=lambda _: None), sleep=lambda _: None)

    assert adapter._open_sku_panel() is True
    # 先关弹窗，再点规格入口；面板打开后入口消失，说明确实进了面板。
    assert driver.clicks == [(540, 300), (850, 1040)]


def test_taobao_does_not_close_unrelated_pages_when_the_panel_is_missing():
    """前台不是详情页时不按「关闭」处理，避免把搜索结果页或网页容器整页关掉。"""
    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    package = "com.taobao.taobao"
    driver = FakeDriver(
        '<hierarchy><node text="关闭" clickable="true" bounds="[500,280][580,320]" />'
        "</hierarchy>"
    )
    driver.foreground_intent = lambda: ActivityIntent(
        "record", package, "com.taobao.search.sf.MainSearchResultActivity",
    )
    adapter = TaobaoAdapter(DeviceController(driver, sleep=lambda _: None), sleep=lambda _: None)

    assert adapter._open_sku_panel() is False
    assert driver.clicks == []


def test_verify_price_orders_the_3060_after_a_slow_route_and_a_popup():
    """冷启动打开链接：先停在搜索页、详情页又弹窗时，一次调用仍给出可下单建议。"""
    from core.adb import ActivityIntent
    from services.search import SearchService

    adapter, device = _taobao_rtx3060_page("杭州市 西湖区", "文三路测试街道88号")
    # 用适配器真实的规格面板打开逻辑，覆盖详情页弹窗挡入口的情形。
    del adapter._open_sku_panel
    device._sleep = lambda _: None
    package = "com.taobao.taobao"
    popup = (
        '<hierarchy><node text="关闭" clickable="true" bounds="[500,280][580,320]" />'
        "</hierarchy>"
    )
    entry = (
        '<hierarchy><node content-desc="共29款" clickable="true" '
        'bounds="[700,1000][1000,1080]" /></hierarchy>'
    )
    state = {"polls": 0, "detail": False, "panel": False}
    driver = device.driver
    driver.xml = popup

    def click(x: int, y: int) -> None:
        driver.clicks.append((x, y))
        if (x, y) == (540, 300):
            driver.xml = entry
        elif (x, y) == (850, 1040):
            driver.xml = "<hierarchy />"
            state["panel"] = True

    driver.click = click
    device.view_uri = lambda *_: True

    def foreground_intent():
        state["polls"] += 1
        state["detail"] = state["polls"] >= 3
        activity = (
            "com.taobao.taobao.TTDetailActivity" if state["detail"]
            else "com.taobao.search.sf.MainSearchResultActivity"
        )
        return ActivityIntent(
            "record", package, activity, "http://item.taobao.com/item.htm?id=123"
        )

    device.foreground_intent = foreground_intent
    detail_page = adapter.get_purchase_detail
    adapter.get_purchase_detail = lambda: (
        detail_page() if state["detail"] else ProductDetail(platform="taobao", title="淘宝")
    )
    panel_ocr = adapter.perception.ocr
    read_panel = panel_ocr.extract
    panel_ocr.extract = lambda image: read_panel(image) if state["panel"] else ([], None)

    service = SearchService({"taobao": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase["next_action"]
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["sku_option"] == "映众RTX3060 12G 黑金至尊随机发货"
    assert (choice["total"], choice["shipping"]) == (2639.0, 0.0)
    assert choice["delivery_region"] == "杭州市 西湖区"
    # 先等进入详情（第 3 次前台），关弹窗后再点规格入口，最后才读面板与配送。
    assert state["polls"] >= 3
    assert driver.clicks[:2] == [(540, 300), (850, 1040)]


def test_verify_price_waits_for_the_taobao_detail_before_reading_the_panel():
    """直链打开后前台还在搜索页时，进入详情再读，一次调用仍给出 3060 的可下单建议。"""
    from core.adb import ActivityIntent
    from services.search import SearchService

    adapter, device = _taobao_rtx3060_page("杭州市 西湖区", "文三路测试街道88号")
    package = "com.taobao.taobao"
    state = {"polls": 0, "detail": False}

    def foreground_intent():
        state["polls"] += 1
        state["detail"] = state["polls"] >= 3
        activity = (
            "com.taobao.taobao.TTDetailActivity" if state["detail"]
            else "com.taobao.search.sf.MainSearchResultActivity"
        )
        return ActivityIntent(
            "record", package, activity, "http://item.taobao.com/item.htm?id=123"
        )

    device.foreground_intent = foreground_intent
    device.view_uri = lambda *_: True
    listed = adapter.get_purchase_detail

    def purchase_detail():
        # 没进详情页时读到的是列表页，只有进入详情后的读取才带规格面板证据。
        return listed() if state["detail"] else ProductDetail(platform="taobao", title="淘宝")

    adapter.get_purchase_detail = purchase_detail
    panel = adapter.perception.ocr
    read_panel = panel.extract
    panel.extract = lambda image: read_panel(image) if state["detail"] else ([], None)

    service = SearchService({"taobao": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase["next_action"]
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert (choice["sku_option"], choice["delivery_region"]) == (
        "映众RTX3060 12G 黑金至尊随机发货", "杭州市 西湖区",
    )
    assert (choice["total"], choice["shipping"]) == (2639.0, 0.0)
    assert purchase["next_action"].startswith("按已核实报价下单")


def test_verify_price_orders_the_vendor_code_option_of_a_3060_panel():
    """规格行写成「华硕 DUAL RTX3060 O12G V2」时，仍按同一 12G 报价给出可下单建议。"""
    option = "华硕 DUAL RTX3060 O12G V2"
    adapter, device = _taobao_rtx3060_page("杭州市 西湖区", "文三路测试街道88号", option)

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["sku"] == {"型号": "RTX 3060", "显存": "12GB", "品牌": "华硕"}
    assert choice["sku_option"] == option
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (1, 1.0, "张")
    assert (choice["unit_price"], choice["total"]) == (2639.0, 2639.0)
    assert f"选择「{option}」" in purchase["next_action"]


def test_verify_price_orders_the_3060_option_of_a_multi_model_page():
    """详情同时卖 3060/3070/4060 时，按高亮选中的 12G 行仍一次给出可下单建议。"""
    option = "七彩虹RTX3060 12G 战斧"
    listed = "七彩虹RTX3060 3070 4060 多型号可选 显卡"
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", option, header=listed, title=listed,
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["sku"] == {"型号": "RTX 3060", "显存": "12GB", "品牌": "七彩虹"}
    assert choice["sku_option"] == option
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (1, 1.0, "张")
    assert (choice["unit_price"], choice["total"]) == (2639.0, 2639.0)
    assert "多型号可选" in (choice["title"] or "")
    assert f"选择「{option}」" in purchase["next_action"]


def test_verify_price_orders_a_panel_whose_price_is_a_separate_line():
    """型号与价格是两段 OCR 行时，仍按描边选中行、有货与普通立即购买核出可下单建议。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", split_price=True,
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["sku"] == {"型号": "RTX 3060", "显存": "12GB"}
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (1, 1.0, "张")
    assert (choice["unit_price"], choice["total"]) == (2639.0, 2639.0)


def test_verify_price_keeps_a_subsidy_only_panel_pending():
    """面板只写「平台加补后」价时，不能把加补价当成普通售价核出可下单建议。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", split_price=True, price_label="平台加补后",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert "total" in pending["missing"]


def test_verify_price_quotes_a_coupon_only_panel_and_asks_for_coupon_eligibility():
    """面板只写「券后」价时，保留页面观测金额，并说明需确认券后价是否可用。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", split_price=True, price_label="券后",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert pending["missing"] == ["total"]
    assert "券后" in pending["checks"]["total"]
    prices = pending["product"]["specifications"]["observed_sku_prices"]
    assert prices["price_label"] == "券后"
    assert prices["prominent_price"] == "¥2639"


def test_verify_price_never_uses_a_coupon_price_as_the_total():
    """面板同时写普通价与券后价时，券后价不能当成普通成交价。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", coupon_price="¥2099",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert pending["product"]["actual_price"] is None


def test_verify_price_labels_a_subsidy_panel_written_as_two_lines():
    """「平台加补后」标签与金额分成两段 OCR 行时，报价标签仍写明这是加补价。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号",
        split_price=True, price_label="平台加补后", label_split=True,
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    (pending,) = purchase["pending"]
    assert "平台加补后" in pending["checks"]["total"]
    prices = pending["product"]["specifications"]["observed_sku_prices"]
    assert prices["price_label"] == "平台加补后"


def test_verify_price_names_the_platform_subsidy_eligibility_as_the_next_step():
    """面板只写「平台补贴后」价时，唯一下一步点名补贴资格，不再要求重核已核实的件数与运费。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号",
        split_price=True, price_label="平台补贴后",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert pending["missing"] == ["total"]
    prices = pending["product"]["specifications"]["observed_sku_prices"]
    assert prices["price_label"] == "平台补贴后"
    assert prices["prominent_price"] == "¥2639"
    action = "核实当前账号能否使用「平台补贴后」，或读取普通售价"
    assert pending["checks"]["total"] == action
    assert pending["next_action"] == (
        f"详情已打开但证据不完整，请按 checks 补齐后重新核价：{action}"
    )
    # 汇总的下一步同样点名补贴资格；件数与配送已经核实，不再要求重新核对。
    assert action in purchase["next_action"]
    assert "核对所需件数" not in purchase["next_action"]


def test_verify_price_orders_the_thousands_separator_price_of_a_3060_panel():
    """面板把价格写成「¥2,639」时，仍按同一个 2639 元核出可下单建议。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", price="¥2,639",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    (choice,) = purchase["choices"]
    assert (choice["unit_price"], choice["total"]) == (2639.0, 2639.0)
    assert "¥2639.00" in purchase["next_action"]


def test_verify_price_orders_the_3060_panel_with_a_struck_reference_price():
    """面板另有一行划掉的 ¥4,789 原价时，仍按 ¥2,639 普通售价一次给出可下单建议。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", reference_price="¥4789",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["sku"] == {"型号": "RTX 3060", "显存": "12GB"}
    assert (choice["unit_price"], choice["total"]) == (2639.0, 2639.0)
    assert "¥2639.00" in purchase["next_action"]


def test_verify_price_orders_the_3060_panel_with_a_split_reference_label():
    """「优惠前」标签与金额分成两段 OCR 行时，右侧金额是参考价，成交价仍是 ¥2,639。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号",
        reference_price="¥4789", reference_label=True,
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    (choice,) = purchase["choices"]
    assert (choice["unit_price"], choice["total"]) == (2639.0, 2639.0)
    prices = result["products"][0]["specifications"]["observed_sku_prices"]
    assert prices["reference_price"] == "¥4789"
    assert prices["reference_price_label"] == "优惠前"


def test_verify_price_records_the_page_reference_label_for_the_3060_panel():
    """参考价标签写「原价」时按页面原文记录，并仍按 ¥2,639 普通售价给出可下单建议。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号",
        reference_price="¥4789", reference_label=True, reference_label_text="原价",
        reference_struck=False,
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    (choice,) = purchase["choices"]
    assert (choice["unit_price"], choice["total"]) == (2639.0, 2639.0)
    prices = result["products"][0]["specifications"]["observed_sku_prices"]
    assert prices["reference_price"] == "¥4789"
    assert prices["reference_price_label"] == "原价"


def test_verify_price_keeps_a_subsidy_panel_with_a_struck_reference_pending():
    """加补价与划线原价同时出现时，只识别所选规格并保持待确认，不把任一金额当成普通售价。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号",
        price_label="平台加补后", reference_price="¥4789",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert pending["missing"] == ["total"]
    assert "平台加补后" in pending["checks"]["total"]
    prices = pending["product"]["specifications"]["observed_sku_prices"]
    assert prices["selected_sku"] == "映众RTX3060 12G 黑金至尊随机发货 ¥2639"
    assert prices["price_label"] == "平台加补后"


def test_verify_price_keeps_a_panel_with_two_untagged_prices_pending():
    """两行金额都没有删除线或参考价标签时不猜哪个是成交价，保持待确认。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号",
        reference_price="¥4789", reference_struck=False,
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert "sku" in pending["missing"] and "total" in pending["missing"]


def test_purchase_search_keeps_the_list_when_the_detail_never_opens():
    """详情没打开时仍停在搜索结果页，返回一次会退出列表，后续候选再无法定位。"""
    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController, DeviceError
    from models.recommendation import PurchaseRequirements
    from models.result import SearchParams
    from services.recommendation import classify_purchase
    from services.search import SearchService
    from tests.helpers import FakeDriver

    class Driver(FakeDriver):
        def __init__(self) -> None:
            super().__init__("<hierarchy />")
            self.left_list = False

        def press_back(self) -> None:
            super().press_back()
            self.left_list = True

    driver = Driver()
    device = DeviceController(driver)
    device.foreground_intent = lambda: ActivityIntent(
        "list", "com.taobao.taobao",
        "com.taobao.search.sf.MainSearchResultActivity", None,
    )
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    purchase = PurchaseRequirements(
        sku={"型号": "RTX 3060", "显存": "12GB"}, region="杭州市西湖区",
        unit="张", quantity=1,
    )
    detail = ProductDetail(
        platform="taobao",
        title="映众RTX3060 12G 黑金至尊 显卡 台式机独立显卡",
        shop_name="映众官方旗舰店",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "杭州市 西湖区"},
        purchase_evidence={
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    skus = [
        SKU(
            sku_id="映众RTX3060 12G 黑金至尊随机发货 ¥2639",
            attributes={"型号": "RTX 3060", "显存": "12GB"},
            selected=True,
            available=True,
            price=2639.0,
            price_verified=True,
        )
    ]
    reads = 0

    def read_purchase_offer():
        nonlocal reads
        reads += 1
        if reads == 1:
            raise DeviceError("淘宝商品详情尚未加载，无法读取报价证据")
        return detail, skus

    adapter.open_purchase_product = lambda product: not driver.left_list
    adapter.read_purchase_offer = read_purchase_offer
    products = [
        Product(
            platform="taobao", title=f"映众RTX3060 12G 显卡 {index}",
            source_ref=f"ocr:{index}", data_source="ocr", product_id="123",
        )
        for index in (1, 2)
    ]
    service = SearchService({"taobao": adapter}, sleep=lambda _: None)
    params = SearchParams(
        platforms=["taobao"], keyword="RTX 3060 12G", purchase=purchase,
        verify_sku=True, verify_limit=5,
    )

    kept = service._verify(adapter, products, params, [], [])

    assert driver.back_count == 0
    assert len(kept) == 2
    verified, report = classify_purchase(kept, purchase, [])
    assert report.status == "verified"
    (choice,) = report.choices
    assert choice.product_id == "123"
    assert (choice.total, choice.delivery_region) == (2639.0, "杭州市 西湖区")


def test_panel_quote_needs_a_single_unlabelled_price():
    """面板同时出现两个不带标签的金额时无法确定成交价，不能随便取一个。"""
    from decimal import Decimal

    from PIL import Image

    from adapters.taobao import _panel_quote
    from perception.ocr import OcrText

    image = Image.new("RGB", (1080, 600), "white")

    def header(*items):
        return [
            OcrText(text=text, confidence=0.99, bounds=[40, 40 + 80 * index, 400, 110 + 80 * index])
            for index, text in enumerate(items)
        ]

    assert _panel_quote(image, header("¥2699", "¥2799")) is None
    assert _panel_quote(image, header("¥2699", "优惠前 ¥2799")) == (Decimal("2699"), True)


def test_struck_price_needs_a_line_through_the_digits():
    """只有横线贯穿数字才算划线价；浅灰底与正常售价数字都不会被误判。"""
    from PIL import Image, ImageDraw

    from adapters.taobao import _struck_through

    gray = Image.new("RGB", (300, 80), (225, 225, 225))
    assert not _struck_through(gray, (0, 0, 300, 80))
    ImageDraw.Draw(gray).line((10, 40, 290, 40), fill=(150, 150, 150), width=3)
    assert _struck_through(gray, (0, 0, 300, 80))

    plain = Image.new("RGB", (300, 80), "white")
    ImageDraw.Draw(plain).text((20, 20), "¥2639", fill=(255, 80, 0))
    assert not _struck_through(plain, (0, 0, 300, 80))


def test_verify_price_orders_the_3060_panel_labelled_in_stock():
    """面板把库存写成「现货」「现货速发」时，同样按有货核出可下单建议。"""
    for stock in ("现货", "现货速发"):
        adapter, device = _taobao_rtx3060_page(
            "杭州市 西湖区", "文三路测试街道88号", stock=stock,
        )

        result = _verify_rtx3060(adapter, device, "杭州市西湖区")

        purchase = result["purchase"]
        assert purchase["status"] == "verified", stock
        (choice,) = purchase["choices"]
        assert (choice["unit_price"], choice["total"]) == (2639.0, 2639.0)


def test_verify_price_orders_the_3060_panel_with_a_stock_count():
    """面板写「库存5件」时，按下单动作直接带上页面可购件数。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", stock="库存5件",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    assert "页面显示可购 5 件" in purchase["next_action"]


@pytest.mark.parametrize("stock", ["库存：5件", "库存: 5 件"])
def test_verify_price_orders_the_3060_panel_whose_stock_count_has_a_colon(stock):
    """「库存：5件」带冒号或空格时，仍是已读到的库存件数，一次给出可下单建议。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", stock=stock,
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified", stock
    (choice,) = purchase["choices"]
    assert (choice["unit_price"], choice["total"]) == (2639.0, 2639.0)
    assert "页面显示可购 5 件" in purchase["next_action"]


@pytest.mark.parametrize("stock", ["已售完", "售完", "暂时缺货"])
def test_verify_price_excludes_the_3060_panel_labelled_sold_out(stock):
    """面板写「已售完」「暂时缺货」时按无货排除，而不是停在库存未读到。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", stock=stock,
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "empty", stock
    assert not purchase["choices"] and not purchase["pending"]
    (excluded,) = result["excluded"]
    assert excluded["reason"] == "purchase:stock"
    assert excluded["evidence_reasons"]["stock"] == "目标规格在详情页显示无货"
    # 直链核价不能再建议换关键词重搜，只能改规格或数量后重新核价该链接。
    action = purchase["next_action"] or ""
    assert "更换关键词" not in action
    assert "重新核价" in action


def test_verify_price_excludes_stock_count_below_the_requested_quantity():
    """面板写「库存1件」而采购 2 张时，不能给出可下单建议，要说明库存少于所需件数。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", stock="库存1件",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区", quantity=2)

    purchase = result["purchase"]
    assert not purchase["choices"]
    assert purchase["status"] == "empty"
    (excluded,) = result["excluded"]
    assert excluded["reason"] == "purchase:stock"
    assert "库存 1 件" in excluded["evidence_reasons"]["stock"]
    assert "2 件" in excluded["evidence_reasons"]["stock"]
    # 页面写明只能买 1 件时，空结果直接给出能一次下单的采购量。
    action = purchase["next_action"]
    assert "最多可购 1 张" in action
    assert "可将 purchase.quantity 调整为 1 张" in action


def test_verify_price_names_the_purchasable_count_when_the_stock_hint_falls_short():
    """面板只写「仅剩3件」而采购 4 张时，复核项直接说明一次最多能买几件。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", stock="仅剩3件",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区", quantity=4)

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    (pending,) = purchase["pending"]
    assert "一次最多可购 3 件" in pending["checks"]["stock"]
    assert "可将 purchase.quantity 调整为 3 张" in pending["checks"]["stock"]
    assert "可将 purchase.quantity 调整为 3 张" in pending["next_action"]
    assert pending["product"]["specifications"]["observed_stock"] == 3


def test_verify_price_excludes_a_short_stock_count_before_the_total_evidence():
    """页面写明库存不足时，即使配送地区对不上也先按库存排除，而不是停在待确认。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", stock="库存1件",
    )

    result = _verify_rtx3060(adapter, device, "上海市浦东新区", quantity=2)

    purchase = result["purchase"]
    assert purchase["status"] == "empty"
    assert not purchase["pending"]
    (excluded,) = result["excluded"]
    assert excluded["reason"] == "purchase:stock"
    assert "库存 1 件" in excluded["evidence_reasons"]["stock"]


def test_verify_price_orders_the_3060_panel_whose_price_is_a_starting_price():
    """多规格面板写「¥2639起」时，所选行自己也写同一金额，仍按该行核出可下单建议。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", price="¥2639起",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    (choice,) = purchase["choices"]
    assert (choice["unit_price"], choice["total"]) == (2639.0, 2639.0)
    assert choice["sku_option"].endswith("¥2639起")


def test_verify_price_keeps_a_starting_price_without_a_matching_row_pending():
    """起价与所选行的金额不同时，起价不是该规格成交价，保持待确认。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号",
        price="¥2639起", row_price="¥2999",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert "sku" in pending["missing"]


def _taobao_rtx3060_panel_with_another_default():
    """面板默认选中 3060 Ti 8G，目标 12G 需要按品牌点击那一行后才能核价。"""
    from PIL import Image

    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from perception.ocr import OcrText
    from tests.helpers import FakeDriver

    def png(highlight: tuple[int, int, int, int]) -> bytes:
        image = Image.new("RGB", (1080, 2400), "white")
        image.paste((234, 90, 10), highlight)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    default_row = (30, 1000, 260, 1080)
    target_row = (30, 1120, 260, 1200)
    rows = [
        ("微星RTX3060Ti 8G ¥2419", [30, 1000, 780, 1080]),
        ("映众RTX3060 12G 黑金至尊 ¥2639", [30, 1120, 780, 1200]),
    ]

    def lines(items):
        return [OcrText(text=text, confidence=0.99, bounds=bounds) for text, bounds in items]

    def panel(items):
        return lines([
            ("映众RTX3060 12G 黑金至尊 显卡", [40, 560, 700, 640]),
            ("¥2639", [120, 700, 420, 780]),
            ("有货", [60, 800, 200, 860]),
            ("商品规格（29）", [20, 900, 400, 960]),
            *items,
            ("文三路测试街道88号 ⋯1 包邮 预计5小时内发货", [760, 400, 1070, 470]),
            ("立即购买", [400, 2250, 700, 2320]),
        ])

    before, after = panel(rows), panel(rows)
    address = lines([
        ("收货地址", [430, 570, 650, 631]),
        ("杭州市 西湖区", [44, 830, 450, 873]),
        ("文三路测试街道88号", [44, 893, 730, 942]),
    ])
    shots = {"png": png(default_row)}

    class Driver(FakeDriver):
        def click(self, x: int, y: int) -> None:
            super().click(x, y)
            shots["png"] = png(target_row)

        def screenshot(self, path=None) -> bytes:
            return shots["png"]

    class Ocr:
        def __init__(self) -> None:
            self.script = [before, after, address, after]
            self.calls = 0

        def extract(self, image):
            result = self.script[min(self.calls, 3)]
            self.calls += 1
            return result, None

    class Perception:
        def __init__(self) -> None:
            self.ocr = Ocr()

    device = DeviceController(Driver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None, perception=Perception())
    adapter._open_sku_panel = lambda: True
    adapter.back_to_list = lambda: None
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao",
        title="映众RTX3060 12G 黑金至尊 显卡",
        shop_name="映众官方旗舰店",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    return adapter, device


def test_verify_price_selects_the_requested_brand_option_before_quoting():
    """页面默认选中 3060 Ti 8G 时，按 purchase.sku.品牌 点中 12G 的映众行后一次给出可下单建议。"""
    adapter, device = _taobao_rtx3060_panel_with_another_default()

    result = _verify_rtx3060(adapter, device, "杭州市西湖区", sku={
        "型号": "RTX 3060", "显存": "12GB", "品牌": "映众",
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["sku"] == {"型号": "RTX 3060", "显存": "12GB", "品牌": "映众"}
    assert choice["sku_option"] == "映众RTX3060 12G 黑金至尊"
    assert (choice["unit_price"], choice["total"]) == (2639.0, 2639.0)
    # 第一次点击是 12G 目标行中心，不是默认选中的 Ti 行；随后才点配送摘要核对地区。
    assert device.driver.clicks[0] == (405, 1160)


def test_verify_price_quotes_the_panel_low_stock_hint():
    """面板只写低库存提示时，复核项引用页面原话而不是笼统说未读到库存。"""
    for stock in (
        "仅剩3件", "库存紧张", "仅剩最后3件", "还剩2件", "剩余5件库存",
        "库存紧张，余5件", "仅剩5包", "即将售完", "库存告急",
    ):
        adapter, device = _taobao_rtx3060_page(
            "杭州市 西湖区", "文三路测试街道88号", stock=stock,
        )

        result = _verify_rtx3060(adapter, device, "杭州市西湖区")

        purchase = result["purchase"]
        assert purchase["status"] == "pending", stock
        (pending,) = purchase["pending"]
        assert "stock" in pending["missing"]
        assert f"「{stock}」" in pending["checks"]["stock"], stock


def test_verify_price_keeps_a_low_stock_hint_beside_an_in_stock_label():
    """「有货」旁另有「仅剩3件」时，采购 4 张要按提示确认库存，不能直接核成可下单建议。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", stock_hint="仅剩3件",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区", quantity=4)

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert "stock" in pending["missing"]
    assert "仅剩3件" in pending["checks"]["stock"]
    assert "4 件" in pending["checks"]["stock"]
    # 下一步直接引用页面提示与可调整到的件数，不再只说去规格面板确认有货。
    action = pending["next_action"]
    assert "仅剩3件" in action
    assert "purchase.quantity 调整为 3 张" in action
    assert "重新核价，然后重新核价" not in action
    prices = pending["product"]["specifications"]["observed_sku_prices"]
    assert prices["stock_label"] == "仅剩3件"


def test_verify_price_orders_an_in_stock_panel_whose_hint_covers_the_quantity():
    """「有货」旁的「仅剩3件」足够采购 2 张时，仍一次给出可下单建议。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", stock_hint="仅剩3件",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区", quantity=2)

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert (choice["packages"], choice["quantity"]) == (2, 2.0)
    assert (choice["unit_price"], choice["total"]) == (2639.0, 5278.0)


def test_verify_price_orders_the_3060_panel_that_charges_shipping():
    """配送摘要写「运费¥8.00」时，按页面运费核出含运费的可下单建议。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", shipping_text="运费¥8.00",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    (choice,) = purchase["choices"]
    # 面板单价 2639 元加页面运费 8 元，应付总额 2647 元；单件均价含运费。
    assert (choice["shipping"], choice["total"]) == (8.0, 2647.0)
    assert choice["unit_price"] - choice["shipping"] == 2639.0
    assert "含运费 ¥8.00" in purchase["next_action"]


def test_verify_price_charges_the_page_shipping_once_for_a_multi_gpu_order():
    """面板写「运费¥8.00」时，采购 3 张只计一次整笔运费，建议写明总价与含运费均价。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", shipping_text="运费¥8.00",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区", quantity=3)

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert (choice["packages"], choice["quantity"], choice["shipping"]) == (3, 3.0, 8.0)
    # 页面运费是整笔订单运费，不能按件重复计入。
    assert choice["total"] == 2639.0 * 3 + 8.0
    for needle in ("购买 3 件", "共 3 张", "总价 ¥7925.00", "含运费 ¥8.00", "约合 ¥2641.67/张"):
        assert needle in purchase["next_action"]


def test_verify_price_keeps_a_conditional_free_shipping_banner_pending():
    """「满99包邮」是有条件的包邮，不能当作零运费核价。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", shipping_text="满99包邮",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert "delivery" in pending["missing"]
    # 待确认项要写清页面上的免邮条件，而不是只让用户重找运费。
    assert "满99包邮" in pending["checks"]["delivery"]
    assert "满99包邮" in pending["checks"]["total"]
    assert "满99包邮" in purchase["next_action"]
    # 地区已经核对过，不应再建议更换 purchase.region。
    assert "更换 purchase.region" not in purchase["next_action"]


def test_verify_price_names_a_minimum_quantity_free_shipping_banner():
    """「满2件包邮」的条件是件数，待确认项要写出该条件供用户对照采购量。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", shipping_text="满2件包邮",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    (pending,) = purchase["pending"]
    assert "满2件包邮" in pending["checks"]["delivery"]
    assert "杭州市 西湖区" in pending["checks"]["delivery"]
    assert "满2件包邮" in purchase["next_action"]


def test_verify_price_orders_the_3060_when_the_free_shipping_threshold_is_met():
    """「满99元包邮」在订单金额已达标时按包邮核价，一次核价就能给出下单建议。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", shipping_text="满99元包邮",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert (choice["shipping"], choice["total"]) == (0.0, 2639.0)
    assert choice["delivery_region"] == "杭州市 西湖区"
    action = purchase["next_action"]
    assert "包邮" in action
    assert "需确认所选规格与件数是否满足该条件" not in action


def test_verify_price_reports_the_page_region_when_it_differs_from_the_request():
    """地址弹层显示另一个地区时，待确认项与下一步都直接给出可改用的地区。"""
    adapter, device = _taobao_rtx3060_page("上海市 浦东新区", "文三路测试街道88号")
    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "pending"
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert "delivery" in pending["missing"]
    assert "上海市 浦东新区" in pending["checks"]["delivery"]
    assert "杭州市西湖区" in pending["checks"]["delivery"]
    assert "purchase.region" in purchase["next_action"]
    # 页面上可改用的地区直接写进下一步，省掉按 checks 再找一遍。
    assert "上海市 浦东新区" in purchase["next_action"]


def test_verify_price_gives_one_shot_jd_rtx3060_order_for_another_region():
    """京东页面按请求地区核对配送后，一次核价也给出 RTX 3060 12G 的可下单建议。"""
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": "浙江省杭州市西湖区 文三路88号，有货，包邮",
        "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        ' text="https://item.jd.com/100012043978.html" bounds="[0,0][10,10]" />'
    )
    device = DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>"))
    adapter = JDAdapter(device, sleep=lambda _: None)
    device.view_uri = lambda *_: True
    service = SearchService({"jd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "jd",
        "productUrl": "https://item.jd.com/100012043978.html",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["product_id"] == "100012043978"
    assert choice["sku"] == {"型号": "RTX 3060", "显存": "12GB"}
    assert choice["sku_option"] == "RTX3060 12G"
    assert choice["delivery_region"] == "浙江省杭州市西湖区"
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (1, 1.0, "张")
    assert (choice["total"], choice["shipping"], choice["unit_price"]) == (2699.0, 0.0, 2699.0)
    action = purchase["next_action"]
    for needle in (
        "选择「RTX3060 12G」",
        "购买 1 件",
        "¥2699.00",
        "包邮",
        "配送至 浙江省杭州市西湖区",
    ):
        assert needle in action


def test_verify_price_gives_one_shot_jd_order_when_the_row_omits_the_province_suffix():
    """京东方地址行写成「浙江 杭州 西湖区」时，请求写全称仍能一次核出可下单报价。"""
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": "浙江 杭州 西湖区 文三路88号，有货，包邮",
        "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        ' text="https://item.jd.com/100012043978.html" bounds="[0,0][10,10]" />'
    )
    device = DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>"))
    adapter = JDAdapter(device, sleep=lambda _: None)
    device.view_uri = lambda *_: True
    service = SearchService({"jd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "jd",
        "productUrl": "https://item.jd.com/100012043978.html",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "浙江省杭州市",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    (choice,) = purchase["choices"]
    assert (choice["total"], choice["shipping"]) == (2699.0, 0.0)
    assert "杭州" in choice["delivery_region"]
    assert "配送至" in purchase["next_action"] and "包邮" in purchase["next_action"]


@pytest.mark.parametrize("row", [
    "浙江省杭州市西湖区 文三路88号，有货，包邮",
    "浙江 杭州 西湖区 文三路88号，有货，包邮",
])
def test_verify_price_gives_one_shot_jd_order_for_a_district_level_region(row):
    """收货地区只写「西湖区」时，京东地址行里的同一区县也要一次核出可下单报价。"""
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": row,
        "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        ' text="https://item.jd.com/100012043978.html" bounds="[0,0][10,10]" />'
    )
    device = DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>"))
    adapter = JDAdapter(device, sleep=lambda _: None)
    device.view_uri = lambda *_: True
    service = SearchService({"jd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "jd",
        "productUrl": "https://item.jd.com/100012043978.html",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    (choice,) = purchase["choices"]
    assert (choice["total"], choice["shipping"]) == (2699.0, 0.0)
    assert "西湖区" in choice["delivery_region"]
    assert "配送至" in purchase["next_action"] and "包邮" in purchase["next_action"]


@pytest.mark.parametrize("row", [
    "浙江省杭州市西湖区 文三路88号，有货，包邮",
    "浙江省杭州市西湖区文三路88号，有货，包邮",
    "浙江省杭州市西湖区文一西路88号3区，有货，包邮",
])
def test_verify_price_keeps_another_district_pending_with_the_page_region(row):
    """区县与页面不一致时，待确认项要写出页面地区，而不是只说未核对到配送。"""
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": row,
        "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        ' text="https://item.jd.com/100012043978.html" bounds="[0,0][10,10]" />'
    )
    device = DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>"))
    adapter = JDAdapter(device, sleep=lambda _: None)
    device.view_uri = lambda *_: True
    service = SearchService({"jd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "jd",
        "productUrl": "https://item.jd.com/100012043978.html",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "余杭区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "pending", purchase
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert "delivery" in pending["missing"]
    assert "浙江省杭州市西湖区" in pending["checks"]["delivery"]
    # 门牌与「3区」这类写法不能跟着进页面地区。
    assert "文三路88号" not in pending["checks"]["delivery"]
    assert "文一西路88号" not in pending["checks"]["delivery"]
    assert "余杭区" in purchase["next_action"]


def test_verify_price_confirms_jd_delivery_from_the_address_sheet():
    """京东配送行只有地区、没有现货字样时，按地址弹层里选中的地址与现货提示确认配送。"""
    from adapters.jd import JDAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    product_id = "100012043978"
    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "cj": "技嘉RTX3060 WINDFORCE OC 12G 风魔 台式电脑显卡",
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        f'<node resource-id="{prefix}aoc" text="配送至" class="android.widget.TextView"'
        ' bounds="[0,1000][1080,1060]" />'
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        f' text="https://item.jd.com/{product_id}.html" bounds="[0,0][10,10]" />'
    )
    detail_xml = f"<hierarchy>{nodes}</hierarchy>"
    address_xml = """<hierarchy>
      <node package="com.jingdong.app.mall" text="选择地址"
        class="android.widget.TextView" bounds="[0,400][1080,460]" />
      <node package="com.jingdong.app.mall" text="浙江省杭州市西湖区 文三路88号"
        class="android.widget.RadioButton" checked="true" bounds="[0,800][1080,900]" />
      <node package="com.jingdong.app.mall" text="杭州"
        class="android.widget.RadioButton" checked="false" bounds="[0,940][200,1000]" />
      <node package="com.jingdong.app.mall" text="现货，预计明日送达"
        class="android.widget.TextView" bounds="[0,1200][1080,1260]" />
    </hierarchy>"""
    device = DeviceController(FakeDriver(detail_xml))
    adapter = JDAdapter(device, sleep=lambda _: None)
    screen = {"name": "detail"}
    record = {"name": "detail"}

    def intent():
        return ActivityIntent(
            record["name"],
            "com.jingdong.app.mall",
            "com.jingdong.common.ui.activity.JDWebAddressActivity"
            if screen["name"] == "address"
            else "com.jd.lib.productdetail.ProductDetailActivity",
            f"http://item.jd.com/{product_id}.html",
        )

    def click(x, y):
        screen["name"] = "address"
        record["name"] = "address"
        device.driver.xml = address_xml

    def press_back():
        screen["name"] = "detail"
        record["name"] = "detail"
        device.driver.xml = detail_xml

    device.driver.click = click
    device.driver.press_back = press_back
    device.foreground_intent = intent
    device.view_uri = lambda *_: True
    service = SearchService({"jd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "jd",
        "productUrl": f"https://item.jd.com/{product_id}.html",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    # 地址弹层只证明该地址现货可送，没有写运费，不能据此公布可下单总价。
    assert purchase["status"] == "pending", purchase
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert pending["missing"] == ["total"]
    assert pending["product"]["specifications"]["verified_delivery_region"] == "杭州市西湖区"
    assert "运费" in pending["checks"]["total"]
    assert "运费" in purchase["next_action"]


def test_verify_price_keeps_a_same_prefix_region_pending_with_the_page_region():
    """页面写「北京 朝阳区」时，请求写同名不同级的「朝阳市」不能当成已核对配送。"""
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": "北京 朝阳区 建国路1号，有货，包邮",
        "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        ' text="https://item.jd.com/100012043978.html" bounds="[0,0][10,10]" />'
    )
    device = DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>"))
    adapter = JDAdapter(device, sleep=lambda _: None)
    device.view_uri = lambda *_: True
    service = SearchService({"jd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "jd",
        "productUrl": "https://item.jd.com/100012043978.html",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "朝阳市",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "pending", purchase
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert "delivery" in pending["missing"]
    assert "北京 朝阳区" in pending["checks"]["delivery"]
    assert "朝阳市" in purchase["next_action"]


def test_verify_price_names_the_conditional_free_shipping_banner_of_a_jd_page():
    """京东配送行写「满99包邮」时，待确认项要写出该条件而不是泛泛要求核实运费。"""
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": "浙江省杭州市西湖区 文三路88号，有货，满99包邮",
        "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        ' text="https://item.jd.com/100012043978.html" bounds="[0,0][10,10]" />'
    )
    device = DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>"))
    adapter = JDAdapter(device, sleep=lambda _: None)
    device.view_uri = lambda *_: True
    service = SearchService({"jd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "jd",
        "productUrl": "https://item.jd.com/100012043978.html",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "pending", purchase
    (pending,) = purchase["pending"]
    assert "delivery" in pending["missing"]
    assert "满99包邮" in pending["checks"]["delivery"]
    assert "满99包邮" in purchase["next_action"]
    assert "核实目标地区实际运费" not in purchase["next_action"]
    # 只保留地区，地址行里的门牌不进待确认项与下一步。
    assert "页面地区已匹配浙江省杭州市西湖区" in pending["checks"]["delivery"]
    assert "文三路88号" not in pending["checks"]["delivery"]
    assert "文三路88号" not in purchase["next_action"]


def test_verify_price_keeps_jd_limited_time_free_shipping_pending():
    """「限时免运费」依赖活动资格，不能按零运费核价，待确认项要写出页面原文。"""
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": "浙江省杭州市西湖区 文三路88号，有货，限时免运费",
        "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        ' text="https://item.jd.com/100012043978.html" bounds="[0,0][10,10]" />'
    )
    device = DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>"))
    adapter = JDAdapter(device, sleep=lambda _: None)
    device.view_uri = lambda *_: True
    service = SearchService({"jd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "jd",
        "productUrl": "https://item.jd.com/100012043978.html",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "pending", purchase
    (pending,) = purchase["pending"]
    assert "delivery" in pending["missing"]
    assert "限时免运费" in pending["checks"]["delivery"]
    assert "限时免运费" in purchase["next_action"]


def test_verify_price_orders_the_jd_3060_when_the_free_shipping_threshold_is_met():
    """京东配送行写「满59元免基础运费」时，订单金额已达标就按包邮一次核出可下单报价。"""
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": "浙江省杭州市西湖区 文三路88号，有货，满59元免基础运费",
        "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        ' text="https://item.jd.com/100012043978.html" bounds="[0,0][10,10]" />'
    )
    device = DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>"))
    adapter = JDAdapter(device, sleep=lambda _: None)
    device.view_uri = lambda *_: True
    service = SearchService({"jd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "jd",
        "productUrl": "https://item.jd.com/100012043978.html",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert (choice["shipping"], choice["total"]) == (0.0, 2699.0)
    assert "包邮" in purchase["next_action"]
    # 条件已按本次订单金额满足，不能再让用户去确认运费。
    assert "需确认" not in purchase["next_action"]


def _verify_jd_3060_with_delivery_row(row: str) -> dict:
    """用指定京东配送行核价 RTX 3060 12G，库存写在单独的库存字段里。"""
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": row,
        "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        ' text="https://item.jd.com/100012043978.html" bounds="[0,0][10,10]" />'
    )
    device = DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>"))
    adapter = JDAdapter(device, sleep=lambda _: None)
    device.view_uri = lambda *_: True
    service = SearchService({"jd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    return verify({
        "platform": "jd",
        "productUrl": "https://item.jd.com/100012043978.html",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })


def test_verify_price_orders_the_jd_3060_from_a_row_that_only_states_free_shipping():
    """配送行只写「包邮」、库存写在库存字段时，仍能一次核出可下单报价。"""
    result = _verify_jd_3060_with_delivery_row("浙江省杭州市西湖区 文三路88号，包邮")

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert choice["delivery_region"] == "浙江省杭州市西湖区"
    assert (choice["shipping"], choice["total"]) == (0.0, 2699.0)
    assert "包邮，配送至 浙江省杭州市西湖区" in purchase["next_action"]


def test_verify_price_charges_the_jd_shipping_of_a_row_without_a_stock_word():
    """配送行只写运费金额时，运费仍按该地区核进总价，不必先去找「有货」。"""
    result = _verify_jd_3060_with_delivery_row("浙江省杭州市西湖区 文三路88号，运费：￥8.00")

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    (choice,) = purchase["choices"]
    assert (choice["shipping"], choice["total"]) == (8.0, 2707.0)
    assert "¥8.00" in purchase["next_action"]


def test_verify_price_names_the_conditional_shipping_of_a_row_without_a_stock_word():
    """配送行写「满99包邮」但没有「有货」时，待确认项仍要写出该条件。"""
    result = _verify_jd_3060_with_delivery_row("浙江省杭州市西湖区 文三路88号，满99包邮")

    purchase = result["purchase"]
    assert purchase["status"] == "pending", purchase
    (pending,) = purchase["pending"]
    assert "delivery" in pending["missing"]
    assert "满99包邮" in pending["checks"]["delivery"]
    assert "满99包邮" in purchase["next_action"]


def test_verify_price_orders_the_3060_when_the_banner_waives_shipping_by_amount():
    """淘宝配送摘要写「满99元免运费」时，订单金额已达标同样按包邮一次核出可下单报价。"""
    adapter, device = _taobao_rtx3060_page(
        "杭州市 西湖区", "文三路测试街道88号", shipping_text="满99元免运费",
    )

    result = _verify_rtx3060(adapter, device, "杭州市西湖区")

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    assert not purchase["pending"] and not result["excluded"]
    (choice,) = purchase["choices"]
    assert (choice["shipping"], choice["total"]) == (0.0, 2639.0)
    assert choice["delivery_region"] == "杭州市 西湖区"
    assert "包邮" in purchase["next_action"]


def test_verify_price_charges_jd_shipping_once_for_a_multi_unit_order():
    """京东多件采购同样只计一次整笔运费，一次核价给出含运费的 3060 下单建议。"""
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": "浙江省杭州市西湖区 文三路88号，有货，运费：￥8.00",
        "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        ' text="https://item.jd.com/100012043978.html" bounds="[0,0][10,10]" />'
    )
    device = DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>"))
    adapter = JDAdapter(device, sleep=lambda _: None)
    device.view_uri = lambda *_: True
    service = SearchService({"jd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "jd",
        "productUrl": "https://item.jd.com/100012043978.html",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
            "quantity": 3,
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    (choice,) = purchase["choices"]
    assert (choice["packages"], choice["quantity"]) == (3, 3.0)
    assert (choice["total"], choice["shipping"]) == (8105.0, 8.0)
    for needle in ("购买 3 件", "共 3 张", "总价 ¥8105.00", "含运费 ¥8.00"):
        assert needle in purchase["next_action"]


def test_verify_price_reports_a_sold_out_jd_spec_with_the_page_label():
    """京东面板写「无货」时排除原因引用页面标签，而不是笼统的未通过核价。"""
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "a9o": "已选中RTX3060 12G",
        "ae5": "¥2699",
        "ae9": "京东价",
        "b5p": "浙江省杭州市西湖区 文三路88号，有货，包邮",
        "b60": "无货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    nodes += (
        '<node resource-id="com.jingdong.app.mall:id/tv_link"'
        ' text="https://item.jd.com/100012043978.html" bounds="[0,0][10,10]" />'
    )
    device = DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>"))
    adapter = JDAdapter(device, sleep=lambda _: None)
    device.view_uri = lambda *_: True
    service = SearchService({"jd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "jd",
        "productUrl": "https://item.jd.com/100012043978.html",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "empty", purchase
    (excluded,) = result["excluded"]
    assert excluded["reason"] == "purchase:stock"
    assert "无货" in excluded["evidence_reasons"]["stock"]
    assert "改选同款其他规格" in purchase["next_action"]


def test_verify_price_switches_to_the_requested_12g_when_the_page_defaults_to_8g():
    """页面默认选中 8G 时，一次核价改选 12G 并给出可下单建议。"""
    import io

    from PIL import Image

    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from perception.ocr import OcrText
    from services.search import SearchService
    from tests.helpers import FakeDriver

    rows = [
        ("映众RTX3060 8G 曜夜 ¥2499", [30, 1000, 780, 1080]),
        ("映众RTX3060 12G 黑金至尊随机发货 ¥2639", [30, 1120, 780, 1200]),
    ]

    def lines(items):
        return [OcrText(text=text, confidence=0.99, bounds=bounds) for text, bounds in items]

    def panel(header_model, price):
        return lines([
            (header_model, [40, 560, 700, 640]),
            (price, [120, 700, 420, 780]),
            ("有货", [60, 800, 200, 860]),
            ("商品规格（29）", [20, 900, 400, 960]),
            *rows,
            ("文三路测试街道88号 ⋯1 包邮 预计5小时内发货", [760, 400, 1070, 470]),
            ("立即购买", [400, 2250, 700, 2320]),
        ])

    address = lines([
        ("收货地址", [430, 570, 650, 631]),
        ("杭州市 西湖区", [44, 830, 450, 873]),
        ("文三路测试街道88号", [44, 893, 730, 942]),
    ])
    script = [
        panel("映众RTX3060 8G 曜夜", "¥2499"),
        panel("映众RTX3060 12G 黑金至尊", "¥2639"),
        address,
        panel("映众RTX3060 12G 黑金至尊", "¥2639"),
    ]
    pngs = []
    for box in [(30, 1000, 260, 1080), (30, 1120, 260, 1200), (30, 1120, 260, 1200)]:
        image = Image.new("RGB", (1080, 2400), "white")
        image.paste((234, 90, 10), box)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        pngs.append(buffer.getvalue())

    class Driver(FakeDriver):
        def __init__(self) -> None:
            super().__init__("<hierarchy />")
            self.shots = 0

        def screenshot(self, path: str | None = None) -> bytes:
            index = min(self.shots, len(pngs) - 1)
            self.shots += 1
            return pngs[index]

    class Ocr:
        def __init__(self) -> None:
            self.calls = 0

        def extract(self, image):
            result = script[min(self.calls, len(script) - 1)]
            self.calls += 1
            return result, None

    class Perception:
        def __init__(self) -> None:
            self.ocr = Ocr()

    driver = Driver()
    device = DeviceController(driver)
    adapter = TaobaoAdapter(device, sleep=lambda _: None, perception=Perception())
    adapter._open_sku_panel = lambda: True
    adapter.back_to_list = lambda: None
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao",
        title="映众RTX3060 12G 黑金至尊 显卡 台式机独立显卡",
        shop_name="映众官方旗舰店",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    device.foreground_intent = lambda: ActivityIntent(
        "detail", "com.taobao.taobao", "com.taobao.taobao.TTDetailActivity",
        "http://item.taobao.com/item.htm?id=123",
    )
    device.view_uri = lambda *_: True
    service = SearchService({"taobao": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified", purchase
    (choice,) = purchase["choices"]
    assert choice["sku"] == {"型号": "RTX 3060", "显存": "12GB"}
    assert choice["sku_option"] == "映众RTX3060 12G 黑金至尊随机发货"
    assert (choice["total"], choice["unit_price"]) == (2639.0, 2639.0)
    assert "选择「映众RTX3060 12G 黑金至尊随机发货」" in purchase["next_action"]
    # 只点一次规格行；配送摘要另点一次。
    assert len(driver.clicks) == 2


def test_verify_price_reads_a_full_rtx3060_spec_panel_as_one_card(monkeypatch):
    """显卡参数面板混着尺寸、重量与风扇数时，一次核价仍给出按张下单的建议。"""
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    device = DeviceController(FakeDriver("<hierarchy />"))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    service = SearchService({"taobao": adapter})
    monkeypatch.setattr(device, "view_uri", lambda *_: True)
    detail = ProductDetail(
        platform="taobao",
        title="七彩虹RTX3060 12G 战斧 台式机独立显卡",
        shop_name="七彩虹官方旗舰店",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        specifications={"delivery_region": "杭州市 西湖区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="3060-12g",
            attributes={
                "型号": "RTX 3060",
                "显存": "12GB",
                "显存位宽": "192bit",
                "核心频率": "1320-1777MHz",
                "风扇数量": "2个",
                "CUDA核心": "3584个",
                "产品尺寸": "242×112×40mm",
                "重量": "约1.2kg",
                "包装清单": "显卡×1 说明书×1 保修卡×1",
            },
            selected=True,
            available=True,
            price=2639,
            price_verified=True,
        )
    ]
    monkeypatch.setattr(adapter, "read_purchase_offer", lambda: (detail, skus))
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "taobao",
        "productUrl": "https://item.taobao.com/item.htm?id=123",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "杭州市西湖区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "verified"
    assert not purchase["pending"]
    (choice,) = purchase["choices"]
    assert (choice["packages"], choice["quantity"], choice["unit"]) == (1, 1.0, "张")
    assert (choice["unit_price"], choice["total"]) == (2639.0, 2639.0)
    assert "共 1 张" in purchase["next_action"]


def test_verify_price_reports_the_selected_sku_of_a_pdd_group_offer():
    """拼多多直链核价读到唯一已选规格后，仍按拼团价与配送缺口给出可执行的下一步。"""
    from adapters.pdd import PDDAdapter
    from core.device import DeviceController
    from services.search import SearchService
    from tests.helpers import FakeDriver

    package = "com.xunmeng.pinduoduo"
    title = "技嘉RTX3060 WINDFORCE OC 12G风魔 台式电脑显卡 全新国行"
    xml = f"""<hierarchy>
      <node package="{package}" resource-id="{package}:id/tv_title"
        class="android.view.ViewGroup" clickable="true" content-desc="{title}"
        bounds="[0,300][1080,420]" />
      <node package="{package}" class="android.widget.TextView"
        text="已选：RTX3060 12G 风魔 1件" bounds="[0,1900][1080,1960]" />
      <node package="{package}" resource-id="{package}:id/pdd"
        class="android.view.ViewGroup" clickable="true" content-desc="最后19件 ¥2782"
        bounds="[0,2100][1080,2200]">
        <node package="{package}" class="android.widget.TextView"
          text="发起拼单" bounds="[0,2100][200,2160]" />
      </node>
    </hierarchy>"""
    device = DeviceController(FakeDriver(xml))
    adapter = PDDAdapter(device, sleep=lambda _: None)
    device.view_uri = lambda *_: True
    service = SearchService({"pdd": adapter})
    verify = next(spec["handler"] for spec in tool_specs(lambda: service, lambda: device)
                  if spec["name"] == "verifyPrice")
    result = verify({
        "platform": "pdd",
        "productUrl": "https://mobile.yangkeduo.com/goods.html?goods_id=123456789012",
        "purchase": {
            "sku": {"型号": "RTX 3060", "显存": "12GB"},
            "region": "上海市浦东新区",
            "unit": "张",
        },
    })

    purchase = result["purchase"]
    assert purchase["status"] == "pending", purchase
    assert not purchase["choices"]
    (pending,) = purchase["pending"]
    assert pending["product"]["specifications"]["verified_sku_attributes"] == {
        "型号": "RTX 3060", "显存": "12GB",
    }
    for key in ("identity", "link", "stock", "delivery", "total"):
        assert key in pending["missing"], pending["missing"]
    assert "最后19件" in pending["checks"]["stock"]
    assert "发起拼单" in pending["checks"]["total"]
    assert "配送" in pending["checks"]["total"]
    assert "purchase.region" in purchase["next_action"]
