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


def test_douyin_search_unwinds_only_cached_product_details(monkeypatch):
    from adapters.base import BaseShoppingAdapter
    from adapters.douyin import _DETAIL_ACTIVITY, DouyinAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    package = "com.ss.android.ugc.aweme"
    result = ".search.activity.SearchResultActivity"
    driver = FakeDriver("<hierarchy />")
    device = DeviceController(driver)
    monkeypatch.setattr(device, "foreground_intent", lambda: ActivityIntent(
        str(driver.back_count), package, _DETAIL_ACTIVITY if driver.back_count < 2 else result,
    ))

    def submit(self, keyword):
        assert driver.back_count == 2
        assert keyword == "RTX3060 12GB"
        return True

    monkeypatch.setattr(BaseShoppingAdapter, "search", submit)
    assert DouyinAdapter(device, sleep=lambda _: None).search("RTX3060 12GB")


@pytest.mark.parametrize("host", ["haohuo.jinritemai.com", "outside.example"])
def test_douyin_share_accepts_only_public_product_redirect(monkeypatch, host):
    from urllib.error import HTTPError

    from adapters import douyin

    short = "https://v.douyin.com/SpecTest/"

    class Opener:
        def open(self, url, timeout):
            assert url == short
            location = f"https://{host}/ecommerce/trade/detail/index.html?id=123&tracking=1"
            raise HTTPError(url, 302, "redirect", {"Location": location}, None)

    monkeypatch.setattr(douyin, "build_opener", lambda _: Opener())
    expected = (short, "123") if host == "haohuo.jinritemai.com" else None
    assert douyin._douyin_shared_offer(f"分享 {short}") == expected


def test_douyin_conflicting_selected_memory_excludes_offer(monkeypatch):
    from adapters.douyin import _DETAIL_ACTIVITY, DouyinAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from services.recommendation import classify_purchase, collect_purchase_evidence
    from tests.helpers import FakeDriver

    package = "com.ss.android.ugc.aweme"
    xml = f"""<hierarchy>
      <node package="{package}" class="android.widget.TextView"
        text="已选：RTX3060 12G，8GB" bounds="[20,400][800,495]" />
    </hierarchy>"""
    device = DeviceController(FakeDriver(xml))
    monkeypatch.setattr(
        device, "foreground_intent", lambda: ActivityIntent("detail", package, _DETAIL_ACTIVITY),
    )
    adapter = DouyinAdapter(device)
    product = Product(platform="douyin", title="耕升 RTX3060 12G")
    req = PurchaseRequirements(sku={"型号": "RTX 3060", "显存": "12GB"})
    collect_purchase_evidence(product, adapter.get_purchase_detail(), [], req)
    excluded = []
    verified, report = classify_purchase([product], req, excluded)
    assert not verified and not report.pending
    assert excluded[0].reason == "purchase:sku"
    assert "多个不同的显存容量" in excluded[0].model_dump()["evidence_reasons"]["sku"]


@pytest.mark.parametrize("option_brand", ["铭瑄", "索泰"])
def test_douyin_checks_selected_brand_against_detail_title(monkeypatch, option_brand):
    from adapters.douyin import _DETAIL_ACTIVITY, DouyinAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    package = "com.ss.android.ugc.aweme"
    xml = f"""<hierarchy>
      <node package="{package}" class="android.widget.TextView"
        text="索泰 RTX3060 12G 独立显卡电竞台式机电脑游戏图形黑神话悟空"
        bounds="[20,200][800,260]" />
      <node package="{package}" class="android.widget.TextView"
        text="已选：{option_brand} RTX3060 TRB 12G SO，12GB" bounds="[20,400][800,495]" />
    </hierarchy>"""
    device = DeviceController(FakeDriver(xml))
    monkeypatch.setattr(
        device, "foreground_intent", lambda: ActivityIntent("detail", package, _DETAIL_ACTIVITY),
    )
    detail, skus = DouyinAdapter(device).read_purchase_offer()
    if option_brand == "索泰":
        assert len(skus) == 1 and skus[0].selected
        assert skus[0].attributes == {"型号": "RTX 3060", "显存": "12GB", "品牌": "索泰"}
    else:
        assert not skus and detail.purchase_evidence["identity"].status == "rejected"


def test_purchase_priority_prefers_3060_12g_over_3060_ti_listing():
    from services.recommendation import verification_priority

    request = PurchaseRequirements(sku={"型号": "RTX 3060", "显存": "12GB"})
    target = Product(platform="taobao", title="全新ＲＴＸ３０６０-12G显卡", display_price=2100)
    other = Product(platform="taobao", title="RTX 3060 Ti 8GB", display_price=1900)
    assert verification_priority(target, request) < verification_priority(other, request)


@pytest.mark.parametrize(("label", "variant", "memory"), [
    # 型号与显存之间夹着厂商代号时仍按同一型号与显存读取。
    ("华硕 DUAL RTX3060 O12G V2", "", "12"),
    ("华硕 DUAL RTX3060-O12G-V2", "", "12"),
    ("索泰 RTX3060 TRB 12G SO", "", "12"),
    ("映众RTX3060 12G 黑金至尊随机发货", "", "12"),
    ("微星RTX3060Ti 8G", "Ti", "8"),
    ("RTX3060-12G", "", "12"),
])
def test_taobao_reads_the_gpu_option_behind_a_vendor_code(label, variant, memory):
    from adapters.taobao import _GPU

    (match,) = _GPU.finditer(label)
    assert match[1] == "3060"
    assert (match[2] or "").casefold() == variant.casefold()
    assert match[3] == memory


@pytest.mark.parametrize("district", ["浦东新区", "徐汇区"])
def test_taobao_delivery_ignores_matching_street_behind_address_sheet(district):
    from adapters.taobao import _address_region
    from perception.ocr import OcrText

    street = "样例街道测试门牌附近"
    lines = [
        OcrText(text=text, confidence=0.99, bounds=bounds)
        for text, bounds in [
            (street + " 包邮", [44, 420, 900, 470]),
            ("收货地址", [430, 570, 650, 631]),
            (f"上海市 {district}", [44, 830, 450, 873]),
            (street, [44, 893, 730, 942]),
            ("上海市 浦东新区", [44, 1060, 451, 1098]),
        ]
    ]
    assert _address_region(lines, street) == f"上海市 {district}"


def test_taobao_delivery_ignores_a_non_region_line_above_the_street():
    from adapters.taobao import _address_region
    from perception.ocr import OcrText

    street = "样例街道测试门牌附近"
    lines = [
        OcrText(text=text, confidence=0.99, bounds=bounds)
        for text, bounds in [
            ("收货地址", [430, 570, 650, 631]),
            ("张江测试园区 3 号楼", [44, 830, 450, 873]),
            (street, [44, 893, 730, 942]),
        ]
    ]
    assert _address_region(lines, street) is None


@pytest.mark.parametrize(("address", "expected"), [
    ("上海市 浦东新区 文三路测试街道88号", "上海市浦东新区"),
    ("张三 13800000000 上海市 浦东新区 文三路测试街道88号", "上海市浦东新区"),
    ("浙江省杭州市西湖区文三路测试街道88号", "浙江省杭州市西湖区"),
    ("上海市 浦东新区 （近城市广场）文三路测试街道88号", "上海市浦东新区"),
])
def test_taobao_delivery_reads_the_region_from_a_one_line_address(address, expected):
    """地址弹层把省市/区县与街道写在同一行时，仍要读出配送地区。"""
    from adapters.taobao import _address_region
    from perception.ocr import OcrText

    street = "文三路测试街道88号"
    lines = [
        OcrText(text=text, confidence=0.99, bounds=bounds)
        for text, bounds in [
            ("收货地址", [430, 570, 650, 631]),
            (address, [44, 830, 980, 873]),
            ("上海市 浦东新区", [44, 1060, 451, 1098]),
        ]
    ]
    assert _address_region(lines, street) == expected


def test_taobao_delivery_ignores_a_one_line_address_without_a_region():
    from adapters.taobao import _address_region
    from perception.ocr import OcrText

    street = "文三路测试街道88号"
    lines = [
        OcrText(text=text, confidence=0.99, bounds=bounds)
        for text, bounds in [
            ("收货地址", [430, 570, 650, 631]),
            ("张江测试园区 3 号楼 " + street, [44, 830, 980, 873]),
        ]
    ]
    assert _address_region(lines, street) is None


def _taobao_visual_page(region: str, street: str, *, one_line: bool = False):
    """搭一组真实形态的淘宝 3060 规格面板与地址弹层 OCR 行。"""
    import io

    from PIL import Image

    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from perception.ocr import OcrText
    from tests.helpers import FakeDriver

    image = Image.new("RGB", (1080, 2400), "white")
    image.paste((234, 90, 10), (30, 1000, 260, 1080))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    png = buffer.getvalue()

    def lines(items):
        return [OcrText(text=text, confidence=0.99, bounds=bounds) for text, bounds in items]

    panel = lines([
        ("映众RTX3060 12G 黑金至尊随机发货", [40, 560, 700, 640]),
        ("¥2639", [120, 700, 420, 780]),
        ("有货", [60, 800, 200, 860]),
        ("商品规格（29）", [20, 900, 400, 960]),
        ("映众RTX3060 12G 黑金至尊随机发货 ¥2639", [30, 1000, 780, 1080]),
        ("微星RTX3060Ti 8G ¥2639", [30, 1120, 780, 1200]),
        (f"{street} ⋯1 包邮 预计5小时内发货", [760, 400, 1070, 470]),
        ("立即购买", [400, 2250, 700, 2320]),
    ])
    address_rows = [
        ("收货地址", [430, 570, 650, 631]),
        ((f"{region} {street}" if one_line else region), [44, 830, 750, 873]),
    ]
    if not one_line:
        address_rows.append((street, [44, 893, 730, 942]))
    address = lines(address_rows)

    class Driver(FakeDriver):
        def screenshot(self, path: str | None = None) -> bytes:
            return png

    class Ocr:
        def __init__(self) -> None:
            self.script = [panel, address, panel]
            self.calls = 0

        def extract(self, image):
            lines_ = self.script[min(self.calls, 2)]
            self.calls += 1
            return lines_, None

    class Perception:
        def __init__(self) -> None:
            self.ocr = Ocr()

    driver = Driver("<hierarchy />")
    adapter = TaobaoAdapter(
        DeviceController(driver), sleep=lambda _: None, perception=Perception(),
    )
    adapter._open_sku_panel = lambda: True
    adapter.back_to_list = lambda: None
    return adapter, driver


@pytest.mark.parametrize(("requested", "observed"), [
    ("杭州市西湖区", "杭州市 西湖区"),
    ("上海市浦东新区", "上海市 浦东新区"),
])
def test_taobao_delivery_confirms_the_requested_region(requested, observed):
    from models.product import ProductDetail
    from services.recommendation import collect_purchase_evidence

    adapter, _ = _taobao_visual_page(observed, "文三路测试街道88号")
    adapter.set_purchase_region(requested)
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡",
    )
    detail, skus = adapter.read_purchase_offer()
    assert detail.specifications["delivery_region"] == observed
    assert detail.shipping == 0.0
    assert detail.purchase_evidence["delivery"].status == "confirmed"

    product = Product(platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡")
    request = PurchaseRequirements(
        sku={"型号": "RTX 3060", "显存": "12GB"}, region=requested, unit="张",
    )
    collect_purchase_evidence(product, detail, skus, request)
    assert product.purchase_evidence["delivery"].status == "confirmed"
    assert product.specifications["verified_delivery_region"] == observed


def test_taobao_delivery_confirms_a_street_with_a_building_letter():
    """门牌带楼座字母时，配送摘要与地址弹层仍唯一对应，可直接下单。"""
    from models.product import ProductDetail
    from services.recommendation import classify_purchase, collect_purchase_evidence

    adapter, _ = _taobao_visual_page("杭州市 西湖区", "张江路88号A座")
    adapter.set_purchase_region("杭州市西湖区")
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        purchase_evidence={"link": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )

    detail, skus = adapter.read_purchase_offer()
    assert detail.specifications["delivery_region"] == "杭州市 西湖区"
    assert detail.shipping == 0.0
    assert detail.purchase_evidence["delivery"].status == "confirmed"

    product = Product(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    request = PurchaseRequirements(
        sku={"型号": "RTX 3060", "显存": "12GB"}, region="杭州市西湖区", unit="张",
    )
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])
    assert verified == [product]
    (choice,) = result.choices
    assert (choice.total, choice.delivery_region) == (2639, "杭州市 西湖区")


def test_taobao_delivery_confirms_a_region_written_on_the_street_line():
    """地址弹层只有一行「省市 区县 + 街道」时，配送仍要一次核到地区。"""
    from models.product import ProductDetail
    from services.recommendation import classify_purchase, collect_purchase_evidence

    adapter, _ = _taobao_visual_page("上海市 浦东新区", "文三路测试街道88号", one_line=True)
    adapter.set_purchase_region("上海市浦东新区")
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        purchase_evidence={"link": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )

    detail, skus = adapter.read_purchase_offer()
    assert detail.specifications["delivery_region"] == "上海市浦东新区"
    assert detail.shipping == 0.0
    assert detail.purchase_evidence["delivery"].status == "confirmed"

    product = Product(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    request = PurchaseRequirements(
        sku={"型号": "RTX 3060", "显存": "12GB"}, region="上海市浦东新区", unit="张",
    )
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])
    assert verified == [product]
    (choice,) = result.choices
    assert (choice.sku, choice.total, choice.delivery_region) == (
        {"型号": "RTX 3060", "显存": "12GB"}, 2639, "上海市浦东新区",
    )


def test_taobao_reads_a_panel_left_open_by_a_previous_step():
    """上一次操作把规格面板留在打开状态时，仍按面板读价、库存与配送，并在读完关闭。"""
    from models.product import ProductDetail

    adapter, _ = _taobao_visual_page("杭州市 西湖区", "文三路测试街道88号")
    adapter._open_sku_panel = lambda: False
    closed = []
    adapter.back_to_list = lambda: closed.append(True)
    adapter.set_purchase_region("杭州市西湖区")
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡",
    )

    detail, skus = adapter.read_purchase_offer()

    (sku,) = skus
    assert (sku.price, sku.price_verified) == (2639.0, True)
    assert detail.shipping == 0.0
    assert detail.purchase_evidence["delivery"].status == "confirmed"
    # 面板已在打开状态，读完仍按已打开处理，交给回列表步骤关闭。
    assert closed == [True]


def test_taobao_delivery_restores_the_page_when_the_address_sheet_loses_its_title():
    """地址弹层已弹出但没读到标题时，仍要返回详情页，不能让后续候选停在错误页面。"""
    from models.product import ProductDetail

    adapter, driver = _taobao_visual_page("上海市 浦东新区", "文三路测试街道88号")
    adapter.set_purchase_region("上海市浦东新区")
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡",
    )
    adapter.perception.ocr.script[1] = [
        line for line in adapter.perception.ocr.script[1]
        if line.text.strip() != "收货地址"
    ]
    # 点击配送摘要后页面确实变过，只是标题没被 OCR 读到。
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (1080, 2400), (240, 240, 240)).save(buffer, format="PNG")
    sheet_png = buffer.getvalue()
    panel_png = driver.screenshot()
    driver.screenshot = lambda path=None: sheet_png if driver.clicks else panel_png

    detail, _ = adapter.read_purchase_offer()

    assert "delivery" not in detail.purchase_evidence
    assert driver.back_count == 1


def test_taobao_delivery_keeps_the_detail_page_when_the_click_changes_nothing():
    """点了配送摘要但页面没有变化时不能返回，否则会退出详情页。"""
    from models.product import ProductDetail

    adapter, driver = _taobao_visual_page("上海市 浦东新区", "文三路测试街道88号")
    adapter.set_purchase_region("上海市浦东新区")
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡",
    )
    adapter.perception.ocr.script[1] = [
        line for line in adapter.perception.ocr.script[1]
        if line.text.strip() != "收货地址"
    ]

    detail, _ = adapter.read_purchase_offer()

    assert "delivery" not in detail.purchase_evidence
    assert driver.clicks and driver.back_count == 0


def test_taobao_delivery_keeps_a_mismatched_region_for_the_caller():
    from models.product import ProductDetail
    from services.recommendation import classify_purchase, collect_purchase_evidence

    adapter, _ = _taobao_visual_page("上海市 浦东新区", "文三路测试街道88号")
    adapter.set_purchase_region("杭州市西湖区")
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    detail, skus = adapter.read_purchase_offer()
    assert detail.specifications["delivery_region"] == "上海市 浦东新区"
    assert detail.shipping is None
    assert "delivery" not in detail.purchase_evidence

    product = Product(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    request = PurchaseRequirements(
        sku={"型号": "RTX 3060", "显存": "12GB"}, region="杭州市西湖区",
    )
    collect_purchase_evidence(product, detail, skus, request)
    _, result = classify_purchase([product], request, [])
    (pending,) = result.pending
    assert "delivery" in pending.missing
    assert "上海市 浦东新区" in pending.checks["delivery"]
    assert "杭州市西湖区" in pending.checks["delivery"]


def test_taobao_delivery_is_not_read_without_a_requested_region():
    from models.product import ProductDetail

    adapter, driver = _taobao_visual_page("上海市 浦东新区", "文三路测试街道88号")
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡",
    )
    detail, skus = adapter.read_purchase_offer()
    assert "delivery_region" not in detail.specifications
    assert "delivery" not in detail.purchase_evidence
    assert driver.clicks == []


def test_taobao_delivery_skips_the_address_sheet_when_the_banner_names_the_region():
    """配送摘要已写出覆盖请求的省市/区县时，不再打开收货地址页。"""
    from models.product import ProductDetail

    adapter, driver = _taobao_visual_page(
        "杭州市 西湖区", "浙江省杭州市西湖区文三路测试街道88号",
    )
    adapter.set_purchase_region("杭州市西湖区")
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡",
    )

    detail, _ = adapter.read_purchase_offer()

    assert driver.clicks == []
    assert detail.specifications["delivery_region"] == "浙江省杭州市西湖区"
    assert detail.shipping == 0.0
    assert detail.purchase_evidence["delivery"].status == "confirmed"


@pytest.mark.parametrize("separator", ["⋯1", ".|", "…｜"])
def test_taobao_delivery_extracts_same_street_from_ocr_punctuation_variants(separator):
    from adapters.taobao import _delivery_street

    street = "样例小区模拟测试路段"
    assert _delivery_street(f"{street}{separator} 包邮 预计5小时内发货") == street
    assert _delivery_street(f"{street}{separator} 包邮 预计明日送达") == street
    assert _delivery_street(f"{street}⋯|包邮 预计后天送达") == street
    assert _delivery_street(f"{street}{separator} PLUS会员包邮 预计5小时内发货") is None


@pytest.mark.parametrize(("label", "shipping"), [
    ("{street}⋯1 免运费 预计明日送达", 0.0),
    ("{street}⋯1 包邮，预计明日送达", 0.0),
    ("{street}⋯1 包邮预计明日送达", 0.0),
    ("{street}⋯1 运费¥8.00，预计明日送达", 8.0),
])
def test_taobao_delivery_reads_free_shipping_and_punctuation_variants(label, shipping):
    """「免运费」与包邮同一口径；费用与预计时间之间带标点或没有空格时仍读出运费。"""
    from adapters.taobao import _delivery_terms

    street = "样例小区模拟测试路段"
    assert _delivery_terms(label.format(street=street)) == (street, shipping)


@pytest.mark.parametrize("label", [
    "满99免运费 预计明日送达",
    "满99包邮 预计明日送达",
    "不包邮 预计明日送达",
])
def test_taobao_delivery_rejects_conditional_shipping_claims(label):
    """有条件的免邮写在同一行时不能当成零运费。"""
    from adapters.taobao import _delivery_terms

    assert _delivery_terms(f"样例小区模拟测试路段⋯1 {label}") is None


@pytest.mark.parametrize("street", [
    "张江路88号A座",
    "张江路88-3号",
    "张江路88号#2单元",
])
def test_taobao_delivery_reads_a_street_with_a_building_letter_or_number(street):
    """门牌里的楼座字母、连字符与「#」不能把配送摘要截断成未读到街道。"""
    from adapters.taobao import _delivery_street, _delivery_terms

    assert _delivery_street(f"{street}⋯1 包邮 预计明日送达") == street
    assert _delivery_terms(f"{street}⋯1 运费¥8.00 预计明日送达") == (street, 8.0)


@pytest.mark.parametrize(
    ("highlighted", "suffix", "stock_status", "available", "footer", "price"), [
    (True, "", "有货", True, "", None),
    (True, "", "有货", True, "立即购买", 2080.0),
    (True, "", "有货", True, "立即购买|会员券后价", None),
    (True, "", "缺货", False, "立即购买", None),
    (False, "", "有货", None, "", None),
    (True, "/8G", "有货", None, "", None),
])
def test_taobao_visual_sku_needs_unambiguous_highlight(
    highlighted, suffix, stock_status, available, footer, price,
):
    from io import BytesIO

    from PIL import Image

    from adapters.taobao import _visual_gpu_sku
    from perception.ocr import OcrText

    image = Image.new("RGB", (200, 300), "white")
    if highlighted:
        image.paste((234, 90, 10), (20, 155, 65, 175))
    png = BytesIO()
    image.save(png, format="PNG")
    lines = [
        OcrText(text=text, confidence=0.99, bounds=bounds)
        for text, bounds in [
            ("RTX3060 12G", [10, 44, 80, 55]),
            ("¥2080", [90, 44, 130, 55]),
            (stock_status, [60, 76, 95, 88]),
            ("商品规格（67）", [10, 110, 120, 130]),
            (f"多品牌RTX3060 12G{suffix}随机发货 ¥2080", [20, 155, 190, 175]),
            ("微星RTX3060Ti 8G ¥2080", [20, 190, 190, 210]),
            *((label, [100, 247, 180, 272]) for label in footer.split("|")),
        ]
    ]
    sku = _visual_gpu_sku(png.getvalue(), lines)
    if available is not None:
        assert sku and sku.selected and sku.available is available and sku.price == price
        assert sku.price_verified is (price is not None)
        assert sku.attributes == {"型号": "RTX 3060", "显存": "12GB"}
    else:
        assert sku is None


@pytest.mark.parametrize("has_border", [True, False])
@pytest.mark.parametrize("price_label", ["平台加补后", ""])
def test_taobao_outlined_sku_matches_the_separate_price(has_border, price_label):
    from io import BytesIO

    from PIL import Image, ImageDraw

    from adapters.taobao import _visual_gpu_sku
    from perception.ocr import OcrText

    image = Image.new("RGB", (400, 500), "white")
    if has_border:
        ImageDraw.Draw(image).rectangle((20, 180, 350, 237), outline=(234, 90, 10), width=2)
    png = BytesIO()
    image.save(png, format="PNG")
    lines = [
        OcrText(text=text, confidence=0.99, bounds=bounds)
        for text, bounds in [
            (f"{price_label}¥2639", [120, 45, 255, 75]),
            ("商品规格（29）", [20, 130, 170, 150]),
            ("映众RTX3060 黑金至尊 显卡（12G）", [30, 193, 275, 225]),
            ("¥2639", [271, 195, 340, 226]),
        ]
    ]
    sku = _visual_gpu_sku(png.getvalue(), lines)
    if has_border:
        assert sku and sku.selected
        assert sku.attributes == {"型号": "RTX 3060", "显存": "12GB", "品牌": "映众"}
        assert sku.price is None and not sku.price_verified
    else:
        assert sku is None


def test_taobao_resume_verifies_query_in_header():
    from adapters.taobao import TaobaoAdapter
    from core.ui_tree import parse_ui_tree

    tree = parse_ui_tree("""<hierarchy>
      <node bounds="[30,145][900,200]" content-desc="RTX 3060 12GB 显卡" />
      <node bounds="[50,760][900,820]" text="RTX 3060 Ti 显卡" />
    </hierarchy>""", screen_size=(1080, 2400))
    assert TaobaoAdapter._has_query_header(tree, "RTX 3060 12GB 显卡")
    assert not TaobaoAdapter._has_query_header(tree, "RTX 3060 Ti 显卡")


def test_taobao_store_observations_do_not_prove_selected_sku_warranty():
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from core.ui_tree import parse_ui_tree
    from models.product import ProductDetail
    from services.recommendation import classify_purchase, collect_purchase_evidence
    from tests.helpers import FakeDriver

    tree = parse_ui_tree("""<hierarchy>
      <node resource-id="com.taobao.taobao:id/ll_dinamicx_container" bounds="[0,0][400,70]">
        <node text="店铺评分超过99%同行" bounds="[0,10][350,65]" />
      </node>
      <node bounds="[0,80][400,160]">
        <node class="android.widget.LinearLayout" clickable="true"
            content-desc="质保期:1年" bounds="[0,80][180,150]" />
        <node text="1年" bounds="[0,85][90,150]" />
      </node>
    </hierarchy>""")
    adapter = TaobaoAdapter(DeviceController(FakeDriver("<hierarchy />")))
    terms = adapter._observed_store_terms(tree)
    assert terms == {"rating_comparison": "店铺评分超过99%同行", "product_warranty_term": "1年"}
    request = PurchaseRequirements(service_tags=["一年质保"])
    product = Product(platform="taobao", title="二手 RTX 3060 12GB")
    detail = ProductDetail(
        platform="taobao", title=product.title, specifications={"observed_store_terms": terms},
    )
    collect_purchase_evidence(product, detail, [], request)
    _, result = classify_purchase([product], request, [])
    assert "service:一年质保" in result.pending[0].missing
    assert product.specifications["observed_store_terms"] == terms


@pytest.mark.parametrize(("reopened_id", "status"), [("123", "confirmed"), ("456", "rejected")])
def test_taobao_rechecks_the_card_against_the_original_item_id(reopened_id, status):
    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    package = "com.taobao.taobao"
    listing = ActivityIntent("list", package, "com.taobao.search.sf.MainSearchResultActivity")
    reopened = ActivityIntent(
        "detail", package, "com.taobao.android.detail.alittdetail.TTDetailActivity",
        f"https://item.taobao.com/item.htm?id={reopened_id}",
    )

    class Driver(FakeDriver):
        foreground = listing

        def foreground_intent(self):
            return self.foreground

        def press_back(self):
            self.foreground = listing

    class Adapter(TaobaoAdapter):
        def open_purchase_product(self, product):
            driver.foreground = reopened
            return True

    driver = Driver("<hierarchy />")
    adapter = Adapter(DeviceController(driver), sleep=lambda _: None)
    candidate = Product(platform="taobao", title="RTX 3060 12GB", data_source="ocr")
    evidence = adapter.recheck_purchase_identity(candidate, "123")
    assert evidence and evidence.status == status
    assert driver.foreground_intent() == listing


def test_taobao_uses_the_parsed_link_id_when_the_activity_has_none(monkeypatch):
    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    package = "com.taobao.taobao"
    xml = f"""<hierarchy>
      <node package="{package}" resource-id="{package}:id/tv_link"
        text="https://item.taobao.com/item.htm?id=123" bounds="[20,100][800,140]" />
      <node package="{package}" class="android.widget.TextView"
        text="A4打印纸500张办公用纸" bounds="[20,200][800,260]" />
    </hierarchy>"""
    device = DeviceController(FakeDriver(xml))
    monkeypatch.setattr(device, "foreground_intent", lambda: ActivityIntent(
        "detail", package, "com.taobao.taobao.detail.TTDetailActivity",
    ))
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    monkeypatch.setattr(adapter, "_reopen_product_link", lambda *_: "123")

    detail = adapter.get_purchase_detail()

    assert detail.product_id == "123"
    assert detail.purchase_evidence["link"].status == "confirmed"


def test_taobao_detail_skips_reopening_a_link_that_already_opened_the_page(monkeypatch):
    """verifyPrice 已用标准商品链接打开详情时，不能为同一商品再回跳一次。"""
    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from tests.helpers import FakeDriver, load_fixture

    package = "com.taobao.taobao"
    current = ActivityIntent(
        "detail", package, "com.taobao.android.detail.alittdetail.TTDetailActivity",
        "https://item.taobao.com/item.htm?id=123456&spm=verify",
    )
    device = DeviceController(FakeDriver(load_fixture("taobao_detail.xml")))
    monkeypatch.setattr(device, "foreground_intent", lambda: current)

    def unexpected(*_):
        pytest.fail("详情已由标准商品链接直接打开时不能再次回跳")

    monkeypatch.setattr(device, "view_uri", unexpected)
    detail = TaobaoAdapter(device, sleep=lambda _: None).get_purchase_detail()

    assert detail.product_url == "https://item.taobao.com/item.htm?id=123456"
    assert detail.purchase_evidence["link"].status == "confirmed"


def test_taobao_detail_reuses_the_checked_link_within_one_session():
    """同一会话第二次读同一商品时复用已回跳核对的链接，不再重复打开。"""
    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from tests.helpers import FakeDriver, load_fixture

    package = "com.taobao.taobao"
    activity = "com.taobao.android.detail.alittdetail.TTDetailActivity"
    original = ActivityIntent(
        "detail", package, activity, "http://item.taobao.com/item.htm?id=123456",
    )
    opened = []

    class Driver(FakeDriver):
        current = original

        def foreground_intent(self):
            return self.current

        def view_uri(self, package_name: str, uri: str) -> bool:
            opened.append((package_name, uri))
            self.current = ActivityIntent("reopened", package_name, activity, uri)
            return True

        def press_back(self) -> None:
            super().press_back()
            self.current = original

    driver = Driver(load_fixture("taobao_detail.xml"))
    adapter = TaobaoAdapter(DeviceController(driver), sleep=lambda _: None)

    first = adapter.get_purchase_detail()
    second = adapter.get_purchase_detail()

    assert opened == [("com.taobao.taobao", "https://item.taobao.com/item.htm?id=123456")]
    assert first.product_url == second.product_url == "https://item.taobao.com/item.htm?id=123456"
    assert second.purchase_evidence["link"].status == "confirmed"


def test_taobao_identity_recheck_ignores_cards_without_ocr_reference():
    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    adapter = TaobaoAdapter(DeviceController(FakeDriver("<hierarchy />")), sleep=lambda _: None)
    listed = Product(platform="taobao", title="测试商品", data_source="accessibility")
    assert adapter.recheck_purchase_identity(listed, "123") is None


def test_pdd_purchase_detail_distinguishes_title_from_reviews():
    from adapters.pdd import PDDAdapter
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    title = "技嘉RTX3060 WINDFORCE OC 12G风魔 台式电脑显卡 全新国行"
    resource = "com.xunmeng.pinduoduo:id/tv_title"
    xml = f"""<hierarchy>
      <node resource-id="{resource}" class="android.widget.TextView"
        text="商品评价(18)" bounds="[0,450][800,520]" />
      <node resource-id="{resource}" class="android.view.ViewGroup" clickable="true"
        content-desc="{title}" bounds="[0,320][800,420]" />
    </hierarchy>"""
    assert PDDAdapter(DeviceController(FakeDriver(xml))).get_purchase_detail().title == title


@pytest.mark.parametrize(("host", "expected"), [
    ("mobile.yangkeduo.com", "123456789012"),
    ("outside.example", None),
])
def test_pdd_share_only_accepts_the_first_same_domain_redirect(monkeypatch, host, expected):
    from urllib.error import HTTPError

    from adapters import pdd

    class Opener:
        def open(self, url, timeout):
            assert url == "https://mobile.yangkeduo.com/goods2.html?ps=test"
            location = f"https://{host}/goods.html?goods_id=123456789012&tracking=ignored"
            raise HTTPError(url, 307, "redirect", {"Location": location}, None)

    monkeypatch.setattr(pdd, "build_opener", lambda _: Opener())
    clipboard = "分享 https://mobile.yangkeduo.com/goods2.html?ps=test"
    assert pdd._shared_pdd_item_id(clipboard) == expected


def test_purchase_refresh_clears_old_price_and_explains_pdd_group_quote():
    from models.product import ProductDetail
    from services.recommendation import classify_purchase, collect_purchase_evidence

    title = "技嘉 RTX3060 12G"
    product = Product(platform="pdd", title=title, actual_price=2000, price_verified=True,
                      shipping=0)
    detail = ProductDetail(platform="pdd", title=title, specifications={
        "observed_sku_prices": {"price_label": "发起拼单", "prominent_price": "¥2782"},
    })
    request = PurchaseRequirements(sku={"型号": "RTX 3060", "显存": "12GB"})
    collect_purchase_evidence(product, detail, [], request)
    verified, result = classify_purchase([product], request, [])
    assert verified == [] and product.actual_price is None and product.price_verified is False
    assert product.shipping is None
    assert "拼团价" in result.pending[0].checks["total"]


def test_pdd_group_price_stays_explicit_after_the_selected_sku_is_known():
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import collect_purchase_evidence

    title = "技嘉RTX3060 WINDFORCE OC 12G风魔 台式电脑显卡"
    product = Product(platform="pdd", title=title)
    detail = ProductDetail(platform="pdd", title=title, specifications={
        "observed_sku_prices": {
            "price_label": "发起拼单", "prominent_price": "¥2782",
            "stock_label": "最后19件", "selected_sku": "RTX3060 12G 风魔",
        },
    })
    sku = SKU(
        sku_id="RTX3060 12G 风魔",
        attributes={"型号": "RTX 3060", "显存": "12GB"}, selected=True,
    )
    request = PurchaseRequirements(
        sku={"型号": "RTX 3060", "显存": "12GB"}, region="上海市浦东新区",
    )

    collect_purchase_evidence(product, detail, [sku], request)

    assert product.purchase_evidence["sku"].status == "confirmed"
    reason = product.purchase_evidence["total"].reason
    assert "发起拼单" in reason
    assert "配送" in reason


def test_pdd_reads_the_unique_selected_option_as_the_target_sku():
    from adapters.pdd import PDDAdapter
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    package = "com.xunmeng.pinduoduo"
    xml = f"""<hierarchy>
      <node package="{package}" class="android.widget.TextView"
        text="已选：RTX3060 12G 风魔 1件" bounds="[40,1830][700,1880]" />
    </hierarchy>"""
    adapter = PDDAdapter(DeviceController(FakeDriver(xml)), sleep=lambda _: None)

    detail = adapter.get_purchase_detail()
    assert detail.specifications["observed_sku_prices"] == {
        "selected_sku": "RTX3060 12G 风魔 1件",
    }
    skus = adapter.get_purchase_skus()
    assert [(sku.sku_id, sku.attributes, sku.selected) for sku in skus] == [
        ("RTX3060 12G 风魔 1件", {"型号": "RTX 3060", "显存": "12GB"}, True),
    ]
    assert skus[0].price is None and skus[0].price_verified is False


def test_pdd_selected_wrong_memory_is_rejected_for_the_requested_card():
    from adapters.pdd import PDDAdapter
    from core.device import DeviceController
    from services.recommendation import collect_purchase_evidence
    from tests.helpers import FakeDriver

    package = "com.xunmeng.pinduoduo"
    xml = f"""<hierarchy>
      <node package="{package}" class="android.widget.TextView"
        text="已选：RTX3060 8G 风魔" bounds="[40,1830][700,1880]" />
    </hierarchy>"""
    adapter = PDDAdapter(DeviceController(FakeDriver(xml)), sleep=lambda _: None)

    detail = adapter.get_purchase_detail()
    skus = adapter.get_purchase_skus()
    product = Product(platform="pdd", title="技嘉RTX3060 8G 风魔显卡")
    request = PurchaseRequirements(sku={"型号": "RTX 3060", "显存": "12GB"})

    collect_purchase_evidence(product, detail, skus, request)

    evidence = product.purchase_evidence["sku"]
    assert evidence.status == "rejected"
    assert "当前选中规格与采购条件冲突" in evidence.reason


def test_pdd_ambiguous_selected_option_is_not_used_as_evidence():
    from adapters.pdd import PDDAdapter
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    package = "com.xunmeng.pinduoduo"
    xml = f"""<hierarchy>
      <node package="{package}" class="android.widget.TextView"
        text="已选：RTX3060 12G 风魔" bounds="[40,1830][700,1880]" />
      <node package="{package}" class="android.widget.TextView"
        text="已选：RTX3060 8G 风魔" bounds="[40,1880][700,1930]" />
    </hierarchy>"""
    adapter = PDDAdapter(DeviceController(FakeDriver(xml)), sleep=lambda _: None)

    detail = adapter.get_purchase_detail()

    assert "observed_sku_prices" not in detail.specifications
    assert adapter.get_purchase_skus() == []


@pytest.mark.parametrize(("checked", "status", "expected"), [
    ("true", "现货，预计明日送达", True),
    ("false", "现货，预计明日送达", False),
    ("true", "无货，预计到货时间未知", False),
])
@pytest.mark.parametrize(("address", "requested", "same_region"), [
    ("上海市 浦东新区", "上海市浦东新区", True),
    ("浙江省杭州市西湖区 文三路88号", "杭州市西湖区", True),
    ("上海市 浦东新区", "杭州市西湖区", False),
])
def test_jd_stock_requires_the_requested_address_and_delivery(
    checked, status, expected, address, requested, same_region,
):
    from adapters.jd import _checked_address_has_stock

    package = 'package="com.jingdong.app.mall"'
    xml = f"""<hierarchy>
        <node {package} text="选择地址" />
        <node {package} class="android.widget.RadioButton"
            checked="{checked}" text="{address}" bounds="[44,541][1036,728]" />
        <node {package} class="android.widget.RadioButton" checked="true"
            text="辅助控件" bounds="[44,740][313,800]" />
        <node {package} class="android.widget.TextView" text="{status}" />
    </hierarchy>"""
    assert _checked_address_has_stock(xml, requested) is (expected and same_region)


@pytest.mark.parametrize(("row", "expected"), [
    ("上海市 浦东新区，有货，包邮", "上海市 浦东新区"),
    ("浙江省杭州市西湖区 文三路88号，有货，运费：￥8.50", "浙江省杭州市西湖区"),
    ("上海市浦东新区张江镇测试路88号，有货", "上海市浦东新区"),
    ("上海市 浦东新区 测试地址，无货", "上海市 浦东新区"),
    # 地区与街道之间没有分隔符时按区划名逐级读出，不再把整条地址当成读不到地区。
    ("浙江省杭州市西湖区文三路88号，有货，包邮", "浙江省杭州市西湖区"),
    ("浙江省台州市路桥区 文三路88号，有货", "浙江省台州市路桥区"),
    # 地址以「3区」这类写法结尾时，门牌不能跟着进地区。
    ("浙江省杭州市西湖区文一西路88号3区，有货", "浙江省杭州市西湖区"),
    ("广东省深圳市南山区科技园88号，有货", "广东省深圳市南山区"),
    # 只有街道、没有行政区划的行仍读不出地区。
    ("张江镇测试路88号，有货", None),
])
def test_jd_delivery_region_is_read_from_the_delivery_row(row, expected):
    from adapters.jd import _delivery_region

    assert _delivery_region(row) == expected


@pytest.mark.parametrize("prefix", ["", "PLUS正式会员专享，"])
def test_jd_warranty_reads_same_row_and_does_not_assume_membership(prefix):
    from adapters.jd import _three_year_warranty
    from core.ui_tree import parse_ui_tree

    resource = "com.jd.lib.productdetail.feature:id/"
    clause = "签收后的3年内，因商品质量问题可享受维修服务"
    tree = parse_ui_tree(f"""<hierarchy>
      <node bounds="[0,0][100,100]" resource-id="{resource}brx" text="安心保障" />
      <node bounds="[0,0][100,100]" class="android.view.ViewGroup">
        <node bounds="[0,0][100,100]" resource-id="{resource}bqj">
          <node bounds="[0,0][100,100]" resource-id="{resource}bqi" text="三年质保" />
        </node>
        <node bounds="[0,0][100,100]" resource-id="{resource}bq6" text="{prefix}{clause}" />
      </node>
      <node bounds="[0,0][100,100]" resource-id="{resource}bq6" text="其他售后条款" />
    </hierarchy>""")
    assert _three_year_warranty(tree) == (None if prefix else clause)


def test_jd_waits_for_native_detail_and_reads_explicit_title():
    from adapters.jd import JDAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    package = "com.jingdong.app.mall"
    title = "梅捷 RTX3060 焱龙双风扇 12G"

    class Driver(FakeDriver):
        def foreground_intent(self):
            activity = "ProductDetailActivity" if self.loaded else "SearchActivity"
            return ActivityIntent("record", package, f"com.jd.{activity}")

    driver = Driver("<hierarchy />")
    driver.loaded = False

    def load_detail(_):
        driver.loaded = True
        driver.xml = (
            '<hierarchy><node resource-id="com.jd.lib.productdetail.feature:id/cj" '
            f'text="{title}" bounds="[0,0][100,80]" /></hierarchy>'
        )

    adapter = JDAdapter(DeviceController(driver), sleep=load_detail)
    assert adapter._wait_for_purchase_detail().title == title


@pytest.mark.parametrize(("activity", "backs"), [
    ("com.jd.lib.search.view.Activity.ProductListActivity", 0),
    ("com.jd.lib.search.view.Activity.SearchActivity", 0),
    ("com.jd.lib.productdetail.ProductDetailActivity", 1),
])
def test_jd_failed_detail_open_does_not_back_out_of_results(monkeypatch, activity, backs):
    from adapters.jd import JDAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    driver = FakeDriver("<hierarchy />")
    device = DeviceController(driver)
    monkeypatch.setattr(device, "foreground_intent", lambda: ActivityIntent(
        "current", "com.jingdong.app.mall", activity,
    ))
    JDAdapter(device, sleep=lambda _: None).back_to_list()
    assert driver.back_count == backs


@pytest.mark.parametrize("editor_matches", [True, False])
def test_jd_search_submits_only_the_verified_editor_query(monkeypatch, editor_matches):
    from adapters.jd import JDAdapter
    from core.device import DeviceController, DeviceError
    from core.ui_tree import UiNode
    from tests.helpers import FakeDriver

    query = "RTX3060 12G 显卡"
    driver = FakeDriver(
        f'<hierarchy><node class="android.widget.TextView" text="{query}" '
        'bounds="[0,0][300,80]" /></hierarchy>'
    )
    device = DeviceController(driver)
    submissions = []

    def wait_for(selector, *, timeout):
        assert selector.text == query and selector.class_name == "android.widget.EditText"
        return UiNode(short_id="editor", text=query) if editor_matches else None

    monkeypatch.setattr(device, "wait_for", wait_for)
    monkeypatch.setattr(device, "press_enter", lambda: submissions.append(query))
    adapter = JDAdapter(device, sleep=lambda _: None)
    if editor_matches:
        adapter._submit_search(query)
        assert submissions == [query]
    else:
        with pytest.raises(DeviceError, match="未回显"):
            adapter._submit_search(query)
        assert submissions == []


def test_jd_share_strips_tracking_and_rejects_external_redirect(monkeypatch) -> None:
    from urllib.error import HTTPError

    from adapters import jd

    class Opener:
        def open(self, url, timeout):
            assert url == "https://3.cn/abc-def"
            raise HTTPError(url, 302, "redirect", {"Location": target}, None)

    monkeypatch.setattr(jd, "build_opener", lambda _: Opener())
    target = "https://item.m.jd.com/product/abc123XYZtoken.html?tracking=fixture"
    assert jd._canonical_jd_link("https://3.cn/abc-def") == (
        "https://item.jd.com/product/abc123XYZtoken.html"
    )
    target = "https://item.m.jd.com/product/234567890123.html?tracking=fixture"
    assert jd._canonical_jd_link("https://3.cn/abc-def") == "https://item.jd.com/234567890123.html"
    target = "https://outside.example/product/abc123XYZtoken.html"
    assert jd._canonical_jd_link("https://3.cn/abc-def") is None


@pytest.mark.parametrize(("id_after", "sku_after", "status"), [
    ("123", "RTX 3060 12G", "confirmed"),
    ("456", "RTX 3060 12G", "rejected"),
    ("123", "RTX 3060 8G", None),
])
def test_jd_reopened_link_checks_id_and_selected_sku(id_after, sku_after, status) -> None:
    from adapters.jd import JDAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from models.product import ProductDetail
    from models.sku import SKU
    from tests.helpers import FakeDriver

    package = "com.jingdong.app.mall"
    activity = "com.jd.lib.productdetail.ProductDetailActivity"

    class Driver(FakeDriver):
        def foreground_intent(self):
            return ActivityIntent("reopened" if self.reopened else "original", package, activity)

        def view_uri(self, package_name, uri):
            assert (package_name, uri) == (package, "https://item.jd.com/123.html")
            self.reopened = True
            return True

        def press_back(self):
            self.reopened = False

    class Adapter(JDAdapter):
        def _copy_offer_link(self):
            return f"https://item.jd.com/{id_after}.html"

        def get_purchase_detail(self):
            return ProductDetail(platform="jd", title="显卡", specifications={
                "observed_sku_prices": {"selected_sku": f"已选中{sku_after}"},
            })

    driver = Driver("<hierarchy />")
    driver.reopened = False
    adapter = Adapter(DeviceController(driver), sleep=lambda _: None)
    detail = ProductDetail(platform="jd", title="显卡", product_url="https://item.jd.com/123.html")
    adapter._verify_offer_link(detail, [SKU(sku_id="RTX 3060 12G")])
    assert not driver.reopened
    evidence = detail.purchase_evidence.get("link")
    assert (evidence.status if evidence else None) == status


@pytest.mark.parametrize(("label", "status"), [("RTX3060 12G", "confirmed"),
                                               ("RTX3060Ti 8G", "rejected")])
def test_jd_selected_sku_keeps_new_customer_price_out_of_total(label, status) -> None:
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.recommendation import collect_purchase_evidence
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {"a9o": f"已选中{label}", "ae5": "¥2479", "ae9": "新人到手价", "aec": "¥2499"}
    nodes = "".join(f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][5,5]"/>'
                    for key, value in fields.items())
    nodes += (
        f'<node resource-id="{prefix}a9o" text="RTX3060 8G" bounds="[0,0][5,5]"/>'
        f'<node resource-id="{prefix}b5p" text="上海市 浦东新区 测试地址，无货" '
        'bounds="[0,0][5,5]"/>'
        f'<node resource-id="{prefix}bcx" bounds="[0,0][5,5]">'
        f'<node resource-id="{prefix}bcy" text="以旧换新" bounds="[0,0][5,5]"/>'
        f'<node resource-id="{prefix}bco" text="预估仅需¥2300" bounds="[0,0][5,5]"/>'
        '</node>'
    )
    adapter = JDAdapter(DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>")))
    product = Product(platform="jd", title="RTX 3060 显卡")
    detail = adapter.get_purchase_detail()
    request = PurchaseRequirements(sku={"型号": "RTX 3060", "显存": "12GB"},
                                   region="上海市浦东新区")
    collect_purchase_evidence(product, detail, adapter.get_purchase_skus(), request)
    assert product.purchase_evidence["sku"].status == status
    assert product.specifications["observed_sku_prices"]["price_label"] == "新人到手价"
    assert product.specifications["observed_sku_prices"]["trade_in_estimate"] == "预估仅需¥2300"
    assert product.purchase_evidence["delivery"].status == "rejected"
    assert "测试地址" not in product.model_dump_json()
    assert product.actual_price is None


def test_strict_sku_price_refuses_conflicting_accessibility_description() -> None:
    from core.ui_tree import parse_ui_tree
    from services.product_parser import PlatformProfile, ProductParser

    tree = parse_ui_tree('''<hierarchy><node resource-id="com.taobao.taobao:id/sku_price"
        text="¥2499" content-desc="新人到手价¥2479" bounds="[0,0][5,5]" /></hierarchy>''')
    parser = ProductParser(PlatformProfile(platform="taobao", package_name="com.taobao.taobao"))
    assert parser.extract_purchase_sku_price(tree) is None


@pytest.mark.parametrize(
    ("regional_shipping", "total"), [
        ("上海市 浦东新区，有货，包邮", 1999),
        ("上海市 浦东新区，有货，运费：￥8.50", 2007.5),
        ("上海市 浦东新区，有货，PLUS会员免运费", None),
        ("上海市 浦东新区，有货，包邮，运费：8元", None),
        ("上海市 浦东新区，有货", None),
    ],
)
def test_jd_quote_requires_shipping_tied_to_the_region(regional_shipping, total) -> None:
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.recommendation import collect_purchase_evidence
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {"a9o": "已选中RTX3060 12G", "ae5": "¥1999", "ae9": "京东价", "a5x": "包邮",
              "b5p": regional_shipping, "b60": "有货"}
    nodes = "".join(f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][5,5]"/>'
                    for key, value in fields.items())
    adapter = JDAdapter(DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>")))
    detail, skus = adapter.read_purchase_offer()
    request = PurchaseRequirements(sku={"型号": "RTX 3060", "显存": "12GB"},
                                   region="上海市浦东新区")
    product = Product(platform="jd", title="RTX 3060 12G")
    collect_purchase_evidence(product, detail, skus, request)
    assert product.purchase_evidence["stock"].status == "confirmed"
    assert product.purchase_evidence["delivery"].status == "confirmed"
    assert product.actual_price == total
    assert product.shipping == (None if total is None else total - 1999)


def test_jd_price_with_thousands_separator_is_verified() -> None:
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {
        "a9o": "已选中RTX3060 12G", "ae5": "¥2,699", "ae9": "京东价",
        "b5p": "上海市 浦东新区，有货，运费：￥1,008.50", "b60": "有货",
    }
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][5,5]"/>'
        for key, value in fields.items()
    )
    adapter = JDAdapter(DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>")))
    detail, skus = adapter.read_purchase_offer()
    assert detail.display_price == 2699
    assert detail.specifications["observed_sku_prices"]["prominent_price"] == "¥2,699"
    assert detail.shipping == 1008.5
    (sku,) = skus
    assert (sku.price, sku.price_verified) == (2699.0, True)


def test_jd_alternate_detail_price_keeps_new_customer_quote_conditional():
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    p = "com.jd.lib.productdetail.feature:id/"
    xml = f"""<hierarchy>
      <node resource-id="{p}a9o" text="已选中全新RTX 3060 12G公版涡轮" bounds="[0,0][5,5]" />
      <node resource-id="{p}sl" bounds="[0,10][400,300]">
        <node resource-id="{p}so" bounds="[0,10][400,110]">
          <node resource-id="{p}sv" text="¥2699" bounds="[0,20][100,95]" />
          <node resource-id="{p}t0" text="新人到手价" bounds="[101,20][200,95]" />
        </node>
        <node resource-id="{p}se" bounds="[0,115][400,200]">
          <node text="¥2799" bounds="[0,117][90,175]" />
        </node>
      </node>
    </hierarchy>"""
    adapter = JDAdapter(DeviceController(FakeDriver(xml)))
    detail, skus = adapter.read_purchase_offer()
    prices = detail.specifications["observed_sku_prices"]
    assert prices["prominent_price"] == "¥2699" and prices["reference_price"] == "¥2799"
    assert prices["price_label"] == "新人到手价"
    assert len(skus) == 1 and not skus[0].price_verified and skus[0].price is None


def test_quoted_card_review_is_not_the_product_title() -> None:
    from core.ui_tree import parse_ui_tree
    from services.product_parser import PlatformProfile, ProductParser

    xml = '''<hierarchy><node clickable="true" bounds="[0,0][500,500]">
    <node content-desc="万丽RTX3060 12GB星云台式机显卡" bounds="[0,50][475,100]" />
    <node content-desc="上机一次性点亮" bounds="[0,120][475,155]">
      <node text="“" bounds="[0,120][15,155]" />
      <node text="上机一次性点亮" bounds="[15,120][450,155]" />
      <node text="”" bounds="[450,120][475,155]" />
    </node>
    <node text="¥1999" bounds="[0,165][200,200]" />
    </node></hierarchy>'''
    parser = ProductParser(PlatformProfile(platform="jd", package_name="com.jingdong.app.mall"))
    products, _ = parser.parse_list(parse_ui_tree(xml))
    assert [product.title for product in products] == ["万丽RTX3060 12GB星云台式机显卡"]


@pytest.mark.parametrize(("relocated", "suffix", "confirmed"), [
    (True, "", True),
    (False, "", False),
    (True, "配件", False),
])
def test_jd_identity_requires_relocated_card_and_same_complete_title(relocated, suffix, confirmed):
    from models.product import ProductDetail
    from services.recommendation import collect_purchase_evidence

    title = "梅捷 RTX3060 焱龙 12G 双风扇独立显卡"
    product = Product(platform="jd", title=title, shop_name="逛过的店")
    detail = ProductDetail(
        platform="jd", title=title + suffix, product_id="123",
        product_url="https://item.jd.com/123.html",
        purchase_evidence={"link": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    collect_purchase_evidence(
        product, detail, [], PurchaseRequirements(), card_relocated=relocated,
    )
    identity = product.purchase_evidence.get("identity")
    assert identity is not None
    assert identity.status == ("confirmed" if confirmed else "unknown")


@pytest.mark.parametrize(("term", "title", "missing"), [
    ("12GB", "RTX3060 12G 显卡", False),
    ("rtx 3060", "万丽ＲＴＸ３０６０ 12GB 显卡", False),
    ("12GB", "RTX3060 8G 显卡", True),
])
def test_required_title_terms_share_sku_normalization(term, title, missing) -> None:
    from services.recommendation import missing_title_terms

    product = Product(platform="taobao", title=title)
    request = PurchaseRequirements(required_title_terms=[term])

    assert bool(missing_title_terms(product, request)) is missing


def test_multi_package_purchase_reports_the_bought_quantity() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=501, unit="张", region="测试地区")
    product = Product(
        platform="taobao",
        product_id="1",
        title="A4 打印纸 500张",
        product_url="https://example.com/item",
    )
    detail = ProductDetail(
        platform="taobao",
        product_id="1",
        title="A4 打印纸 500张",
        product_url="https://example.com/item",
        shipping=0,
        specifications={"delivery_region": "测试地区", "available_packages": 2},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="a4-500",
        attributes={"数量": "500张"},
        selected=True,
        available=True,
        price=10,
        price_verified=True,
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 1000, "张")
    assert (choice.unit_price, choice.total) == (0.02, 20)


def test_unread_stock_state_stays_pending_with_a_specific_check() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    evidence = {
        "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
    }
    product = Product(
        platform="taobao",
        product_id="1",
        title="RTX3060 12G 显卡",
        product_url="https://example.com/item",
    )
    detail = ProductDetail(
        platform="taobao",
        product_id="1",
        title="RTX3060 12G 显卡",
        product_url="https://example.com/item",
        shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence=evidence,
    )
    sku = SKU(
        sku_id="12g", attributes={"显存": "12GB"}, selected=True, price=10, price_verified=True
    )

    collect_purchase_evidence(product, detail, [sku], PurchaseRequirements(region="测试地区"))
    verified, result = classify_purchase(
        [product], PurchaseRequirements(region="测试地区"), []
    )

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["stock"]
    assert pending.checks["stock"] == "详情页未读到目标规格的库存状态，请在规格面板确认有货"


def test_blank_list_title_is_not_treated_as_a_title_mismatch() -> None:
    from services.recommendation import missing_title_terms

    request = PurchaseRequirements(required_title_terms=["12GB"])

    assert missing_title_terms(Product(platform="taobao", title=""), request) == []
    assert missing_title_terms(
        Product(platform="taobao", title="RTX3060 8G 显卡"), request
    ) == ["12GB"]


def test_page_label_list_title_is_not_treated_as_a_title_mismatch() -> None:
    from services.recommendation import missing_title_terms

    request = PurchaseRequirements(required_title_terms=["12GB"])

    for label in ("商品详情", "淘宝", "纸"):
        assert missing_title_terms(Product(platform="taobao", title=label), request) == []


@pytest.mark.parametrize(("term", "title", "missing"), [
    ("RTX 3060", "RTX3060Ti 8G 显卡", True),
    ("RTX 3060", "RTX3060 Super 12G 显卡", True),
    ("RTX 3060 Ti", "RTX3060Ti 8G 显卡", False),
    ("RTX 3060", "RTX3060 12G 显卡", False),
])
def test_required_title_terms_do_not_match_a_model_suffix(term, title, missing) -> None:
    from services.recommendation import missing_title_terms

    product = Product(platform="taobao", title=title)
    request = PurchaseRequirements(required_title_terms=[term])

    assert bool(missing_title_terms(product, request)) is missing


def test_required_title_terms_also_apply_to_the_detail_sku() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    def candidate(title: str):
        product = Product(
            platform="taobao", title="万丽 RTX3060 12GB 显卡", product_id="123",
            product_url="https://item.taobao.com/item.htm?id=123",
        )
        detail = ProductDetail(
            platform="taobao", title=title, product_id="123",
            product_url="https://item.taobao.com/item.htm?id=123", shipping=0,
            specifications={"delivery_region": "测试地区"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        skus = [SKU(
            sku_id="8g" if "8G" in title else "12g",
            attributes={"型号": "RTX 3060", "显存": "8GB" if "8G" in title else "12GB"},
            selected=True, available=True, price=100, price_verified=True,
        )]
        request = PurchaseRequirements(required_title_terms=["12GB"], region="测试地区")
        collect_purchase_evidence(product, detail, skus, request)
        return product, request

    mismatched, request = candidate("万丽 RTX3060 8G 显卡")
    verified, result = classify_purchase([mismatched], request, [])
    assert not verified
    (pending,) = result.pending
    assert "sku" in pending.missing
    assert "12GB" in pending.checks["sku"]
    assert mismatched.actual_price is None

    matched, request = candidate("万丽 RTX3060 12GB 显卡")
    verified, result = classify_purchase([matched], request, [])
    assert [product.product_id for product in verified] == ["123"]
    assert not result.pending


def test_missing_detail_title_reports_the_unread_title() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product = Product(
        platform="taobao", title="万丽 RTX3060 12GB 显卡", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    detail = ProductDetail(
        platform="taobao", title="", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    skus = [SKU(
        sku_id="default", attributes={"颜色": "黑色"}, selected=True,
        available=True, price=100, price_verified=True,
    )]
    request = PurchaseRequirements(required_title_terms=["12GB"], region="测试地区")
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert "12GB" in pending.checks["sku"]
    assert "未读到商品标题" in pending.checks["sku"]
    assert "详情标题与已选规格" not in pending.checks["sku"]


def test_required_title_terms_filter_before_verification() -> None:
    from models.result import SearchParams
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    xml = load_fixture("taobao_list.xml")
    xml = xml.replace("A4打印纸 70g 500张", "万丽ＲＴＸ３０６０ 12GB 显卡")
    adapter = FakeAdapter(xml)
    service, _, _ = _service(adapter)
    result = service.search(SearchParams(
        platforms=["taobao"], keyword="RTX 3060", verify_limit=1,
        purchase=PurchaseRequirements(required_title_terms=["RTX-3060"]),
    ))
    assert result.purchase is not None
    assert result.purchase.coverage["taobao"].verify_attempts == 1
    assert [item.reason for item in result.excluded] == ["purchase:missing_title_terms"]
    (excluded,) = result.excluded
    assert excluded.evidence_reasons == {"title": "标题未包含必要条件：RTX-3060"}
    (candidate,) = result.purchase.pending
    assert candidate.product.title == "万丽ＲＴＸ３０６０ 12GB 显卡"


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
    assert result.purchase.coverage["taobao"].verify_budget_exhausted is False
    (candidate,) = result.purchase.pending
    assert "stock" not in candidate.missing
    assert {"identity", "delivery", "link", "total"} <= set(candidate.missing)
    assert candidate.product.actual_price is None


def test_limited_purchase_result_reports_omitted_pending_items() -> None:
    from models.result import SearchParams
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    result = service.search(SearchParams(
        platforms=["taobao"],
        keyword="打印纸",
        limit=1,
        verify_sku=False,
        purchase=PurchaseRequirements(region="测试地区"),
    ))

    assert result.purchase is not None
    (candidate,) = result.purchase.pending
    assert candidate.verification_stage == "verification_disabled"
    assert result.purchase.pending_omitted == 1
    assert "另有 1 个待确认项因 limit 未展示" in result.purchase.next_action


def test_zero_limit_explains_candidates_that_were_not_shown() -> None:
    from models.result import SearchParams
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    result = service.search(SearchParams(
        platforms=["taobao"],
        keyword="打印纸",
        limit=0,
        verify_sku=False,
        purchase=PurchaseRequirements(region="测试地区"),
    ))

    assert result.purchase is not None
    assert result.purchase.status == "empty"
    assert not result.purchase.pending
    assert result.purchase.pending_omitted > 0
    assert "因 limit 未展示" in result.purchase.next_action


@pytest.mark.parametrize(("key", "requested", "observed"), [
    ("显存", "12GB", "12G"),
    ("显存", "12gb", "12GB"),
    ("型号", "RTX 3060", "RTX3060"),
    ("型号", "ＲＴＸ　３０６０", "rtx3060"),
])
def test_sku_matching_normalizes_width_space_and_memory_suffix(
    key, requested, observed
) -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import collect_purchase_evidence

    product = Product(platform="taobao", title="测试显卡")
    detail = ProductDetail(platform="taobao", title="测试显卡")
    sku = SKU(sku_id="target", attributes={key: observed}, selected=True, price=10)
    request = PurchaseRequirements(sku={key: requested})

    collect_purchase_evidence(product, detail, [sku], request)

    assert product.purchase_evidence["sku"].status == "confirmed"


def test_sku_matching_still_rejects_a_different_capacity() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import collect_purchase_evidence, note_option_selection

    product = Product(platform="taobao", title="测试显卡")
    detail = ProductDetail(platform="taobao", title="测试显卡")
    sku = SKU(sku_id="target", attributes={"显存": "8GB"}, selected=True, price=10)
    request = PurchaseRequirements(sku={"显存": "12GB"})

    collect_purchase_evidence(product, detail, [sku], request)
    note_option_selection(product, request, supported=True)

    evidence = product.purchase_evidence["sku"]
    assert evidence.status == "rejected"
    assert "当前选中规格与采购条件冲突" in evidence.reason
    assert "purchase.sku_option_prefix" in evidence.reason


def test_option_selection_hint_respects_platform_support() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import collect_purchase_evidence, note_option_selection

    def rejected_product(prefix: str | None):
        product = Product(platform="jd", title="测试显卡")
        detail = ProductDetail(platform="jd", title="测试显卡")
        sku = SKU(sku_id="target", attributes={"显存": "8GB"}, selected=True, price=10)
        request = PurchaseRequirements(sku={"显存": "12GB"}, sku_option_prefix=prefix)
        collect_purchase_evidence(product, detail, [sku], request)
        return product, request

    unsupported, request = rejected_product("RTX3060 12G")
    note_option_selection(unsupported, request, supported=False)
    assert "不支持按 purchase.sku_option_prefix" in unsupported.purchase_evidence["sku"].reason

    failed, request = rejected_product("RTX3060 12G")
    note_option_selection(failed, request, supported=True)
    assert "未能按「RTX3060 12G」选中目标规格" in failed.purchase_evidence["sku"].reason

    plain, request = rejected_product(None)
    note_option_selection(plain, request, supported=False)
    assert "sku_option_prefix" not in plain.purchase_evidence["sku"].reason


def test_verified_choice_keeps_the_observed_identity_without_a_link_id() -> None:
    from services.recommendation import classify_purchase

    now = now_cn()
    product = Product(
        platform="douyin",
        title="耕升 RTX3060 12G 显卡",
        product_url="https://v.douyin.com/SpecTest/",
        actual_price=1000,
        purchase_evidence={
            "identity": PurchaseEvidence(
                status="confirmed", source="accessibility", checked_at=now, observed="456",
            ),
            **{
                key: PurchaseEvidence(
                    status="confirmed", source="accessibility", checked_at=now,
                )
                for key in ("sku", "stock", "delivery", "link", "total")
            },
        },
    )

    _, result = classify_purchase([product], PurchaseRequirements(), [])

    (choice,) = result.choices
    assert choice.product_url == "https://v.douyin.com/SpecTest/"
    assert choice.product_id == "456"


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
    assert excluded[0].evidence_reasons["identity"] == "列表商品与详情商品的编号不同"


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
    assert result.excluded[0].product_ref == "offer-1"
    assert result.excluded[0].evidence_reasons["stock"] == "目标规格在详情页显示无货"
    assert adapter.opened_refs == ["offer-1", "offer-2"]
    assert result.purchase is not None
    assert result.purchase.coverage["taobao"].model_dump() == {
        "scanned": 3,
        "pages": 2,
        "verify_attempts": 2,
        "stop_reason": "max_pages",
        "verify_budget_exhausted": True,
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


def test_verify_time_budget_marks_remaining_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from models.result import SearchParams
    from services import search
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    clock = 0.0

    class SlowVerify(FakeAdapter):
        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    platform="taobao", title=f"测试商品 {index}", product_id=str(index),
                    source_ref=f"offer-{index}", display_price=8,
                )
                for index in (1, 2)
            ]

        def open_purchase_product(self, product: Product) -> bool:
            nonlocal clock
            clock = 2.0
            return super().open_purchase_product(product)

    monkeypatch.setattr(search.time, "monotonic", lambda: clock)
    adapter = SlowVerify(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    result = service.search(
        SearchParams(
            platforms=["taobao"], keyword="打印纸", limit=2, scan_limit=2,
            purchase=PurchaseRequirements(region="测试地区", timeout_seconds=1),
        )
    )
    assert result.purchase is not None
    coverage = result.purchase.coverage["taobao"]
    assert (coverage.stop_reason, coverage.verify_attempts) == ("time_budget", 1)
    assert coverage.verify_budget_exhausted is False
    stages = {
        item.product.product_id: item.verification_stage for item in result.purchase.pending
    }
    assert stages == {"1": "evidence_collected", "2": "time_budget"}
    (skipped,) = [
        item for item in result.purchase.pending if item.product.product_id == "2"
    ]
    assert "timeout_seconds" in skipped.next_action


def test_empty_purchase_result_names_the_time_budget(monkeypatch) -> None:
    from models.result import SearchParams
    from services import search
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    clock = 0.0

    def ticking() -> float:
        nonlocal clock
        clock += 2.0
        return clock

    monkeypatch.setattr(search.time, "monotonic", ticking)
    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    result = service.search(
        SearchParams(
            platforms=["taobao"], keyword="打印纸", limit=2, scan_limit=2,
            purchase=PurchaseRequirements(region="测试地区", timeout_seconds=1),
        )
    )
    assert result.purchase is not None
    assert result.purchase.status == "empty"
    assert result.purchase.coverage["taobao"].stop_reason == "time_budget"
    assert "timeout_seconds" in result.purchase.next_action
    assert "scan_limit" not in result.purchase.next_action


def test_purchase_without_verification_explains_the_disabled_stage() -> None:
    from models.result import SearchParams
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    result = service.search(
        SearchParams(
            platforms=["taobao"], keyword="打印纸", verify_sku=False,
            purchase=PurchaseRequirements(region="测试地区"),
        )
    )
    assert result.purchase is not None
    assert result.purchase.coverage["taobao"].verify_attempts == 0
    assert result.purchase.pending
    assert {
        candidate.verification_stage for candidate in result.purchase.pending
    } == {"verification_disabled"}
    assert all(
        "verify_sku" in candidate.next_action for candidate in result.purchase.pending
    )


def test_purchase_resume_keeps_the_verified_offer_when_its_sku_proves_the_terms() -> None:
    from models.result import SearchParams
    from models.task import TaskContext, TaskStatus
    from storage.repository import purchase_offer_storage_id
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    service, repository, tasks = _service(adapter)
    params = SearchParams(
        platforms=["taobao"],
        keyword="RTX3060",
        verify_limit=0,
        purchase=PurchaseRequirements(
            required_title_terms=["12GB"], region="测试地区", scan_limit=1,
        ),
    )
    now = now_cn()
    product = Product(
        platform="taobao",
        title="万丽 RTX3060 显卡",
        product_id="1",
        product_url="https://item.taobao.com/item.htm?id=1",
        shop_name="示例旗舰店",
        actual_price=1299,
        shipping=0,
        specifications={
            "verified_sku_attributes": {"型号": "RTX 3060", "显存": "12GB"},
            "verified_delivery_region": "测试地区",
        },
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=now)
            for key in ("identity", "sku", "stock", "delivery", "link", "total")
        },
    )
    task = TaskContext(
        platform="taobao",
        keyword=params.keyword,
        params=params.model_dump(mode="json"),
        status=TaskStatus.PAUSED,
        page=1,
    )
    key = purchase_offer_storage_id(task.task_id, product)
    repository.upsert(product, record_id=key)
    task.collected_ids.append(key)
    tasks.save(task)

    result = service.resume(task.task_id)
    assert result.purchase is not None
    assert [choice.product_id for choice in result.purchase.choices] == ["1"]
    excluded_titles = [
        item.title for item in result.excluded if item.reason == "purchase:missing_title_terms"
    ]
    assert "万丽 RTX3060 显卡" not in excluded_titles


def test_purchases_saved_without_evidence_report_the_resume_gap() -> None:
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
        purchase=PurchaseRequirements(region="测试地区", scan_limit=1),
    )
    product = Product(
        platform="taobao",
        title="已保存待核价报价",
        product_id="999",
        product_url="https://item.taobao.com/item.htm?id=999",
    )
    task = TaskContext(
        platform="taobao",
        keyword=params.keyword,
        params=params.model_dump(mode="json"),
        status=TaskStatus.PAUSED,
        page=1,
    )
    key = purchase_offer_storage_id(task.task_id, product)
    repository.upsert(product, record_id=key)
    task.collected_ids.append(key)
    tasks.save(task)

    result = service.resume(task.task_id)
    assert result.purchase is not None
    (saved,) = [
        item for item in result.purchase.pending if item.product.product_id == "999"
    ]
    assert saved.verification_stage == "resume_pending"
    assert "verifyPrice" in saved.next_action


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


@pytest.mark.parametrize("matching_rows", [1, 2])
def test_taobao_targeted_option_requires_unique_visible_match(monkeypatch, matching_rows):
    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent
    from core.device import DeviceController
    from perception.ocr import OcrText
    from tests.helpers import FakeDriver

    driver = FakeDriver("<hierarchy />")
    device = DeviceController(driver)
    monkeypatch.setattr(device, "foreground_intent", lambda: ActivityIntent(
        "123", "com.taobao.taobao", "com.taobao.DetailActivity",
        "https://item.taobao.com/item.htm?id=123",
    ))
    prefix = "多品牌RTX3060 12G随机发货"
    lines = [OcrText(text="商品规格（60）", confidence=0.9, bounds=[30, 820, 250, 860])]
    lines.extend(
        OcrText(text=prefix, confidence=0.9, bounds=[120, y, 700, y + 44])
        for y in range(1300, 1300 + matching_rows * 80, 80)
    )
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    assert adapter._select_visible_option(lines, prefix, "123") == (matching_rows == 1)
    assert driver.clicks == ([(410, 1322)] if matching_rows == 1 else [])


def test_expired_sku_and_delivery_remove_verified_values() -> None:
    from datetime import timedelta

    from services.recommendation import classify_purchase

    now = now_cn()
    evidence = {
        key: PurchaseEvidence(status="confirmed", checked_at=now)
        for key in ("identity", "sku", "stock", "delivery", "total", "link")
    }
    for key in ("sku", "delivery"):
        evidence[key].checked_at = now - timedelta(seconds=60)
    product = Product(
        platform="taobao", title="测试报价", product_url="https://example.com/item",
        actual_price=2080, shipping=0,
        specifications={
            "verified_sku_attributes": {"显存": "12GB"},
            "verified_delivery_region": "上海市浦东新区",
            "observed_sku_prices": {"prominent_price": "¥2080"},
        },
        purchase_evidence=evidence,
    )
    verified, result = classify_purchase(
        [product], PurchaseRequirements(evidence_max_age_seconds=30), [],
    )
    assert not verified and result.pending[0].missing == ["sku", "delivery", "total"]
    assert product.shipping is None and product.actual_price is None
    assert product.specifications == {"observed_sku_prices": {"prominent_price": "¥2080"}}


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
    assert result.pending[0].product.actual_price is None

    product.purchase_evidence["link"] = PurchaseEvidence(status="rejected", checked_at=now)
    excluded = []
    verified, result = classify_purchase([product], request, excluded)
    assert not verified and not result.pending
    assert excluded[0].reason == "purchase:link"


def test_purchase_choice_includes_platform_link_and_checked_at() -> None:
    from datetime import timedelta

    from services.recommendation import classify_purchase

    now = now_cn()
    required = ("identity", "sku", "stock", "delivery", "link", "total")
    offsets = {"identity": 50, "sku": 10, "stock": 20, "delivery": 30, "link": 5, "total": 40}
    product = Product(
        platform="taobao",
        title="测试报价",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        actual_price=10,
        purchase_evidence={
            key: PurchaseEvidence(
                status="confirmed", checked_at=now - timedelta(seconds=offsets[key])
            )
            for key in required
        },
    )

    verified, result = classify_purchase([product], PurchaseRequirements(), [])

    assert verified == [product]
    (choice,) = result.choices
    assert choice.platform == "taobao"
    assert choice.product_id == "123"
    assert choice.product_url == "https://item.taobao.com/item.htm?id=123"
    assert choice.checked_at == now - timedelta(seconds=50)


def test_purchase_choice_describes_an_orderable_offer() -> None:
    from models.recommendation import PurchasePriceBreakdown
    from services.recommendation import classify_purchase

    now = now_cn()
    required = ("identity", "sku", "stock", "delivery", "link", "quantity", "total")
    product = Product(
        platform="taobao",
        title="A4打印纸 500张",
        shop_name="示例旗舰店",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        actual_price=20,
        shipping=0,
        unit_price=0.02,
        specifications={"verified_sku_attributes": {"规格": "A4", "数量": "500张"}},
        purchase_price=PurchasePriceBreakdown(
            packages=2,
            quantity=1000,
            unit="张",
            subtotal=20,
            shipping=0,
            base_total=20,
            unit_price=0.02,
        ),
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=now) for key in required
        },
    )

    verified, result = classify_purchase([product], PurchaseRequirements(unit="张"), [])

    assert verified == [product]
    (choice,) = result.choices
    assert choice.title == "A4打印纸 500张"
    assert choice.shop_name == "示例旗舰店"
    assert choice.sku == {"规格": "A4", "数量": "500张"}
    assert choice.packages == 2
    assert choice.quantity == 1000
    assert choice.unit == "张"
    assert choice.unit_price == 0.02
    assert choice.shipping == 0
    assert choice.base_total == 20


@pytest.mark.parametrize(("stage", "needle"), [
    ("verify_budget", "verify_limit"),
    ("verify_page_budget", "purchase.verify_per_page"),
    ("missing_card_reference", "verifyPrice"),
    ("card_not_relocated", "商品链接"),
    ("verification_error", "重试"),
    ("evidence_collected", "checks"),
    ("opening_detail", "resumeSearch"),
    ("reading_detail", "resumeSearch"),
])
def test_unverified_candidates_explain_the_blocking_stage(stage: str, needle: str) -> None:
    from services.recommendation import classify_purchase

    product = Product(
        platform="taobao",
        title="测试商品",
        # 缺少卡片引用时 verifyPrice 需要一条可回验的链接。
        product_url=(
            "https://item.taobao.com/item.htm?id=9"
            if stage == "missing_card_reference"
            else None
        ),
        specifications={"verification_stage": stage},
    )
    _, result = classify_purchase([product], PurchaseRequirements(), [])

    (candidate,) = result.pending
    assert candidate.verification_stage == stage
    assert needle in (candidate.next_action or "")


def test_missing_card_reference_without_a_link_asks_to_relocate_the_card() -> None:
    """没有可回验链接时不能再让调用方去调用 verifyPrice，只能重新检索定位卡片。"""
    from services.recommendation import classify_purchase

    product = Product(
        platform="taobao",
        title="测试商品",
        specifications={"verification_stage": "missing_card_reference"},
    )
    _, result = classify_purchase([product], PurchaseRequirements(), [])

    (candidate,) = result.pending
    assert candidate.verification_stage == "missing_card_reference"
    assert "重新检索该商品并定位卡片" in (candidate.next_action or "")
    assert "verifyPrice" not in (candidate.next_action or "")


@pytest.mark.parametrize(
    "stage",
    [
        "missing_card_reference", "card_not_relocated", "verification_error", "evidence_stale",
        "manual_required", "interrupted", "opening_detail", "reading_detail",
    ],
)
def test_stage_without_a_link_never_asks_to_call_verify_price(stage: str) -> None:
    """没有可回验链接时，任何阶段的下一步都不能让调用方去调用 verifyPrice。"""
    from services.recommendation import classify_purchase

    product = Product(
        platform="taobao",
        title="测试商品",
        specifications={"verification_stage": stage},
    )
    _, result = classify_purchase([product], PurchaseRequirements(), [])

    (candidate,) = result.pending
    action = candidate.next_action or ""
    assert "重新检索" in action
    assert "verifyPrice" not in action


def _stock_action_probe(quantity: int):
    """已核实规格、配送与总价，只缺库存状态时的 3060 报价。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import collect_purchase_evidence

    detail = ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123", shipping=0,
        specifications={"delivery_region": "上海市 浦东新区"},
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
            for key in ("delivery", "link")
        },
    )
    sku = SKU(
        sku_id="映众RTX3060 12G 黑金至尊随机发货",
        attributes={"型号": "RTX 3060", "显存": "12GB"}, selected=True,
        available=None, price=2639, price_verified=True,
    )
    request = PurchaseRequirements(
        sku={"型号": "RTX 3060", "显存": "12GB"}, region="上海市 浦东新区",
        unit="张", quantity=quantity,
    )
    product = Product(platform="taobao", title=detail.title, product_id="123")
    collect_purchase_evidence(product, detail, [sku], request)
    return product, request


def test_single_unit_stock_gap_does_not_ask_to_reduce_the_quantity() -> None:
    """采购量已是最小 1 件时，下一步不能建议减少 purchase.quantity。"""
    from services.recommendation import classify_purchase

    product, request = _stock_action_probe(1)

    _, result = classify_purchase([product], request, [])

    (candidate,) = result.pending
    assert "stock" in candidate.missing
    assert "在规格面板确认目标规格有货" in candidate.next_action
    assert "减少 purchase.quantity" not in candidate.next_action


def test_multi_unit_stock_gap_still_offers_a_smaller_quantity() -> None:
    from services.recommendation import classify_purchase

    product, request = _stock_action_probe(4)

    _, result = classify_purchase([product], request, [])

    (candidate,) = result.pending
    assert "减少 purchase.quantity" in candidate.next_action


def test_unread_specification_leads_the_multi_gap_action() -> None:
    """规格未确定时库存、配送和单件数量都会重读，下一步先给选定规格的动作。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    detail = ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123", shipping=0,
        specifications={"observed_sku_prices": {"selected_sku": "RTX3060 12G"}},
        purchase_evidence={"link": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    sku = SKU(
        sku_id="RTX3060 12G", attributes={"型号": "RTX 3060", "显存": "12GB"},
        selected=None, available=None, price=2639, price_verified=False,
    )
    request = PurchaseRequirements(
        sku={"显存": "12GB"}, region="上海市 浦东新区", unit="张",
    )
    product = Product(platform="taobao", title=detail.title, product_id="123")

    collect_purchase_evidence(product, detail, [sku], request)
    _, result = classify_purchase([product], request, [])

    (candidate,) = result.pending
    assert set(candidate.missing) >= {"sku", "stock", "delivery"}
    action = candidate.next_action
    assert action.startswith("在详情页选择要求的规格")
    assert action.index("规格") < action.index("更换 purchase.region")
    assert "减少 purchase.quantity" not in action


def _link_gap_action_probe(product_url: str | None) -> str:
    """规格行未读到、链接也不可用时，多缺口动作里链接复核该怎么说。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    detail = ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id="123",
        shipping=0,
        specifications={"delivery_region": "上海市 浦东新区"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    sku = SKU(
        sku_id="RTX3060 12G", attributes={"型号": "RTX 3060", "显存": "12GB"},
        selected=None, available=None, price=2639, price_verified=False,
    )
    request = PurchaseRequirements(
        sku={"显存": "12GB"}, region="上海市 浦东新区", unit="张",
    )
    product = Product(
        platform="taobao", title=detail.title, product_url=product_url,
        source_ref="ocr:10,20", data_source="ocr",
    )
    collect_purchase_evidence(product, detail, [sku], request)
    _, result = classify_purchase([product], request, [])
    return result.pending[0].next_action


def _quantity_gap_action_probe(attributes: dict[str, str], unit: str, url: str | None) -> str:
    """只缺单件数量的报价：规格里读不出与采购单位的换算关系。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    detail = ProductDetail(
        platform="taobao", title="晨光 48色 马克笔", product_id="123",
        product_url=url, shipping=0,
        specifications={"delivery_region": "上海市 浦东新区"},
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
            for key in ("delivery", "link")
        },
    )
    sku = SKU(
        sku_id="48色/盒", attributes=attributes, selected=True,
        available=True, price=39, price_verified=True,
    )
    request = PurchaseRequirements(
        region="上海市 浦东新区", unit=unit, quantity=2,
    )
    product = Product(platform="taobao", title=detail.title, product_id="123")
    collect_purchase_evidence(product, detail, [sku], request)
    _, result = classify_purchase([product], request, [])
    assert result.pending, result.choices
    return result.pending[0].next_action


def test_quantity_gap_does_not_offer_a_count_unit_that_is_already_used() -> None:
    """按「支」采购时，「改用按件计数的单位」无法执行。"""
    action = _quantity_gap_action_probe(
        {"数量": "48色/盒"}, "支", "https://item.taobao.com/item.htm?id=123",
    )

    assert "确认单件数量" in action
    assert "改用按件计数的单位" not in action
    # 仍可执行的替代路径要保留：省略 unit 按整份规格购买。
    assert "省略 purchase.unit 按整份规格购买" in action


def test_quantity_gap_keeps_both_alternatives_when_other_evidence_is_missing_too() -> None:
    """数量与库存同时缺证据时，合并动作也要带上两条可执行的替代路径。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    detail = ProductDetail(
        platform="taobao", title="晨光 48色 马克笔", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123", shipping=0,
        specifications={"delivery_region": "上海市 浦东新区"},
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
            for key in ("delivery", "link")
        },
    )
    sku = SKU(
        sku_id="48色/盒 ¥39", attributes={"数量": "48色/盒"}, selected=True,
        price=39, price_verified=True,
    )
    request = PurchaseRequirements(
        region="上海市 浦东新区", unit="克", quantity=2,
    )
    product = Product(platform="taobao", title=detail.title, product_id="123")
    collect_purchase_evidence(product, detail, [sku], request)
    _, result = classify_purchase([product], request, [])

    assert result.pending
    action = result.pending[0].next_action
    assert {"quantity", "stock"} <= set(result.pending[0].missing)
    assert "确认单件数量" in action
    assert "改用按件计数的单位" in action
    assert "省略 purchase.unit 按整份规格购买" in action


def test_quantity_gap_without_a_usable_link_skips_verify_price() -> None:
    action = _quantity_gap_action_probe({"数量": "48色/盒"}, "支", None)

    assert "在规格面板确认单件数量后重新检索该商品并核价" in action
    assert "确认单件数量后用 verifyPrice" not in action


def test_quantity_gap_keeps_both_options_for_a_measure_unit() -> None:
    action = _quantity_gap_action_probe(
        {"规格": "12瓶/箱 单瓶500ml"}, "克", "https://item.taobao.com/item.htm?id=123",
    )

    assert "改用按件计数的单位" in action


def test_link_gap_without_a_usable_link_asks_to_relocate_the_card() -> None:
    """没有可回验的商品链接时，下一步不能要求用该链接调用 verifyPrice。"""
    action = _link_gap_action_probe(None)

    assert "link" in action or "重新检索" in action
    assert "用商品链接调用 verifyPrice" not in action
    assert "重新检索该商品并定位卡片" in action


def test_link_gap_with_a_usable_link_still_offers_verify_price() -> None:
    action = _link_gap_action_probe("https://item.taobao.com/item.htm?id=123")

    assert "用商品链接调用 verifyPrice" in action


def test_delivery_gap_without_a_region_asks_to_confirm_one() -> None:
    """未提供收货地区时，下一步应是补充 purchase.region，而不是更换一个不存在的地区。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    detail = ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123", shipping=0,
        specifications={"observed_sku_prices": {"selected_sku": "RTX3060 12G"}},
        purchase_evidence={"link": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    sku = SKU(
        sku_id="RTX3060 12G", attributes={"型号": "RTX 3060", "显存": "12GB"},
        selected=None, available=None, price=2639, price_verified=False,
    )
    request = PurchaseRequirements(sku={"显存": "12GB"}, unit="张")
    product = Product(platform="taobao", title=detail.title, product_id="123")

    collect_purchase_evidence(product, detail, [sku], request)
    _, result = classify_purchase([product], request, [])

    (candidate,) = result.pending
    assert "delivery" in candidate.missing
    assert "在 purchase.region 指定收货地区" in candidate.next_action
    assert "更换 purchase.region" not in candidate.next_action


def test_empty_quantity_hint_does_not_ask_to_add_a_unit_that_is_already_set() -> None:
    """单件数量缺口只在要求采购单位时出现，提示不能再让用户「补充 purchase.unit」。"""
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    action = result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:quantity")],
        request=PurchaseRequirements(unit="支"),
    )

    assert "补充 purchase.unit" not in action
    assert "改用页面标注的采购单位" in action


def test_empty_sku_hint_does_not_offer_unsupported_prefix_selection() -> None:
    """未指定规格前缀时，不能让用户去调整一个没设置、且未必支持的字段。"""
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    action = result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:sku")],
        request=PurchaseRequirements(),
    )

    assert "purchase.sku_option_prefix" not in action
    assert "调整 purchase.sku" in action

    given = result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:sku")],
        request=PurchaseRequirements(sku_option_prefix="RTX 3060 12G"),
    )
    assert "purchase.sku_option_prefix" in given


def test_empty_quantity_hint_keeps_the_unit_option_when_no_unit_is_required() -> None:
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    action = result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:quantity")],
    )

    assert "补充 purchase.unit" in action


def test_empty_link_hint_is_executable_without_an_existing_link() -> None:
    """候选都没有可回验链接时，「改用商品链接」无从下手，必须先重新检索定位卡片。"""
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    for reason in ("purchase:link", "purchase:identity"):
        action = result_next_action("empty", [], [ExcludedItem(reason=reason)])
        assert "重新检索" in action, reason
        assert "verifyPrice" in action, reason


def test_empty_delivery_hint_without_a_region_asks_to_confirm_one() -> None:
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    action = result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:delivery")],
        request=PurchaseRequirements(),
    )
    assert "补充 purchase.region" in action
    assert "更换收货地区" not in action

    given = result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:delivery")],
        request=PurchaseRequirements(region="上海市 浦东新区"),
    )
    assert "更换收货地区" in given


def test_empty_stock_hint_does_not_ask_to_reduce_a_single_unit_order() -> None:
    """采购 1 张时无货的空结果提示不再建议减少 purchase.quantity。"""
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    action = result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:stock")],
        request=PurchaseRequirements(quantity=1),
    )

    assert "目标规格无货" in action
    assert "减少 purchase.quantity" not in action
    assert "改选同款其他规格" in action


def test_empty_stock_hint_keeps_the_quantity_option_for_a_bulk_order() -> None:
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    action = result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:stock")],
        request=PurchaseRequirements(quantity=4),
    )

    assert "减少 purchase.quantity" in action


@pytest.mark.parametrize("stage", ["verify_budget", "time_budget"])
def test_budget_stage_actions_do_not_assume_a_resumable_task(stage: str) -> None:
    from services.recommendation import classify_purchase

    product = Product(
        platform="taobao",
        title="测试商品",
        specifications={"verification_stage": stage},
    )
    _, result = classify_purchase([product], PurchaseRequirements(), [])

    action = result.pending[0].next_action or ""
    assert "重新检索" in action
    # 没有商品链接时不能建议调用 verifyPrice，只有带链接的候选才有这条兜底。
    assert "verifyPrice" not in action
    assert "任务已暂停时可续采" in action

    linked = Product(
        platform="taobao",
        title="测试商品",
        product_url="https://item.taobao.com/item.htm?id=1",
        specifications={"verification_stage": stage},
    )
    _, result = classify_purchase([linked], PurchaseRequirements(), [])
    assert "verifyPrice" in (result.pending[0].next_action or "")


def test_missing_region_makes_the_delivery_check_actionable() -> None:
    from services.recommendation import classify_purchase

    product = Product(platform="taobao", title="测试商品")

    _, without_region = classify_purchase([product], PurchaseRequirements(), [])
    assert "purchase.region" in without_region.pending[0].checks["delivery"]

    _, with_region = classify_purchase(
        [product], PurchaseRequirements(region="测试地区"), []
    )
    assert (
        with_region.pending[0].checks["delivery"] == "确认目标收货地区可配送并查看运费"
    )


def test_missing_link_check_names_the_revalidation_step() -> None:
    from services.recommendation import classify_purchase

    evidence = {
        key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
        for key in ("identity", "sku", "stock", "delivery", "total")
    }
    product = Product(
        platform="taobao", title="测试报价", actual_price=5, purchase_evidence=evidence,
    )

    _, result = classify_purchase([product], PurchaseRequirements(), [])
    assert "未读到商品链接" in result.pending[0].checks["link"]

    product.product_url = "http://example.com/item"
    _, invalid = classify_purchase([product], PurchaseRequirements(), [])
    check = invalid.pending[0].checks["link"]
    assert "不是有效的 https 商品链接" in check and "http://example.com/item" in check


def _confirmed_purchase_evidence(*keys: str) -> dict[str, PurchaseEvidence]:
    return {
        key: PurchaseEvidence(status="confirmed", checked_at=now_cn()) for key in keys
    }


@pytest.mark.parametrize(
    ("evidence_keys", "purchase", "needles"),
    [
        (
            ("identity", "sku", "stock", "link", "total"),
            {},
            ("purchase.region",),
        ),
        (
            ("identity", "sku", "stock", "link", "total"),
            {"region": "测试地区"},
            ("运费",),
        ),
        (
            ("identity", "sku", "delivery", "link", "total"),
            {},
            ("有货",),
        ),
        (
            ("identity", "sku", "stock", "delivery", "total"),
            {},
            ("verifyPrice",),
        ),
        (
            ("sku", "stock", "delivery", "link", "total"),
            {},
            ("同一商品",),
        ),
        (
            ("identity", "stock", "delivery", "link", "total"),
            {},
            ("purchase.sku",),
        ),
        (
            ("identity", "sku", "stock", "delivery", "link", "total"),
            {"condition": "new"},
            ("purchase.condition",),
        ),
    ],
)
def test_pending_items_name_the_next_concrete_step(
    evidence_keys: tuple[str, ...], purchase: dict, needles: tuple[str, ...]
) -> None:
    from services.recommendation import classify_purchase

    product = Product(
        platform="taobao",
        title="测试报价",
        product_id="1",
        product_url="https://item.taobao.com/item.htm?id=1",
        actual_price=10,
        purchase_evidence=_confirmed_purchase_evidence(*evidence_keys),
    )

    _, result = classify_purchase([product], PurchaseRequirements(**purchase), [])

    (candidate,) = result.pending
    action = candidate.next_action or ""
    for needle in needles:
        assert needle in action
    assert needles[0] in (result.next_action or "")


def test_missing_link_action_only_offers_verify_price_when_the_link_is_usable() -> None:
    from services.recommendation import classify_purchase

    product = Product(
        platform="taobao",
        title="测试报价",
        product_id="1",
        actual_price=5,
        purchase_evidence=_confirmed_purchase_evidence(
            "identity", "sku", "stock", "delivery", "total"
        ),
    )

    _, without_link = classify_purchase([product], PurchaseRequirements(), [])
    action = without_link.pending[0].next_action or ""
    assert "未读到商品链接" in action
    assert "重新检索" in action
    assert "用商品链接调用 verifyPrice" not in action

    product.product_url = "http://example.com/item"
    _, invalid = classify_purchase([product], PurchaseRequirements(), [])
    action = invalid.pending[0].next_action or ""
    assert "http://example.com/item" in action
    assert "重新检索" in action
    assert "用商品链接调用 verifyPrice" not in action


def test_direct_verification_pending_actions_do_not_reference_verify_price_again() -> None:
    """verifyPrice 的待确认动作只说先改看什么，不再让调用方再调一次自己。"""
    from services.recommendation import classify_purchase

    identity_gap = Product(
        platform="taobao",
        title="编号缺失",
        product_id="1",
        product_url="https://item.taobao.com/item.htm?id=1",
        actual_price=10,
        purchase_evidence=_confirmed_purchase_evidence("sku", "stock", "delivery", "total"),
    )
    _, direct = classify_purchase(
        [identity_gap], PurchaseRequirements(), [], direct_verify=True
    )
    action = direct.pending[0].next_action or ""
    assert "换用能显示商品编号的标准商品链接" in action
    assert "verifyPrice" not in action
    assert "重新检索" not in action
    _, searched = classify_purchase([identity_gap], PurchaseRequirements(), [])
    assert "verifyPrice" in (searched.pending[0].next_action or "")

    quantity_gap = Product(
        platform="taobao",
        title="数量缺失",
        product_id="1",
        product_url="https://item.taobao.com/item.htm?id=1",
        actual_price=10,
        purchase_evidence=_confirmed_purchase_evidence(
            "identity", "sku", "stock", "delivery", "link", "total"
        ),
    )
    _, direct = classify_purchase(
        [quantity_gap], PurchaseRequirements(unit="张"), [], direct_verify=True
    )
    action = direct.pending[0].next_action or ""
    assert "在规格面板确认单件数量" in action
    assert "verifyPrice" not in action
    _, searched = classify_purchase(
        [quantity_gap], PurchaseRequirements(unit="张"), []
    )
    assert "verifyPrice" in (searched.pending[0].next_action or "")


def test_composed_actions_do_not_repeat_the_reprice_step() -> None:
    """多缺口组合里末项已写「重新核价」时，不再追加第二次。"""
    from services.recommendation import classify_purchase

    product = Product(
        platform="taobao",
        title="A4打印纸 500张",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        actual_price=10,
        shipping=0,
        specifications={"verification_stage": "evidence_collected"},
        purchase_evidence=_confirmed_purchase_evidence("sku", "stock", "total"),
    )

    _, result = classify_purchase(
        [product], PurchaseRequirements(region="测试地区"), [], direct_verify=True
    )

    action = result.pending[0].next_action or ""
    assert "换用能显示商品编号的标准商品链接后重新核价" in action
    assert "重新核价，然后重新核价" not in action


def test_multiple_missing_evidence_still_names_each_next_step() -> None:
    """同时缺数量、总价与售后时，也要逐项给出动作，而不是没有下一步。"""
    from services.recommendation import classify_purchase

    product = Product(
        platform="taobao",
        title="测试报价",
        product_id="1",
        product_url="https://item.taobao.com/item.htm?id=1",
        actual_price=10,
        purchase_evidence=_confirmed_purchase_evidence(
            "identity", "sku", "stock", "delivery", "link"
        ),
    )

    _, result = classify_purchase(
        [product],
        PurchaseRequirements(
            quantity=25, unit="板", region="测试地区", service_tags=["七天无理由"]
        ),
        [],
    )

    (candidate,) = result.pending
    assert set(candidate.missing) == {"quantity", "total", "service:七天无理由"}
    action = candidate.next_action or ""
    assert "单件数量" in action and "七天无理由" in action and "重新核价" in action
    assert action in (result.next_action or "")


_LAYERED_PATTERNS = (
    "{g}g/袋 {b}袋/盒 {c}盒/箱 {n}箱",
    "{n}箱 {g}g/袋 {b}袋/盒 {c}盒/箱",
    "每袋{g}g 每盒{b}袋 每箱{c}盒 {n}箱",
    "{g}g×{b}袋/盒 {c}盒/箱 {n}箱",
    "{n}箱 {c}盒/箱 {b}袋/盒 {g}g/袋",
)


def test_generated_layered_specs_match_known_totals() -> None:
    """按已知正确的层级随机组合，语序和分隔符变化都不应改变换算结果。"""
    from fractions import Fraction
    from itertools import product

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    for template in _LAYERED_PATTERNS:
        for g, b, c, n in product((2, 3, 5), (2, 3, 5), (2, 3, 5), (2, 3)):
            label = template.format(g=g, b=b, c=c, n=n)
            sku = SKU(sku_id="generated", attributes={"规格": label})
            expected = {"克": g * b * c * n, "袋": b * c * n, "盒": c * n, "箱": n}
            for unit, value in expected.items():
                amount = package_in_request_units(
                    sku, PurchaseRequirements(unit=unit), None
                )
                assert amount == Fraction(value), (label, unit, amount, value)


def test_generated_conflicting_total_is_not_read_as_a_number() -> None:
    """层级能读出、但总数对不上时只能报缺口，不能给出某个层级的推算值。"""
    from itertools import product

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    for template in _LAYERED_PATTERNS[:3]:
        for g, b, c, n in product((2, 3), (2, 3), (2, 3), (2,)):
            base = template.format(g=g, b=b, c=c, n=n)
            label = f"{base} 共{b * c * n + 1}袋"
            sku = SKU(sku_id="generated-conflict", attributes={"规格": label})
            for unit in ("克", "袋", "盒", "箱"):
                request = PurchaseRequirements(unit=unit)
                assert package_in_request_units(sku, request, None) is None, (label, unit)
                reason = quantity_gap_reason(sku, request, None)
                assert reason is not None and "对不上" in reason


def test_order_instruction_states_each_package_size_for_a_packaged_sku() -> None:
    """按瓶买 24 瓶、规格是「12瓶/箱」时，写明 2 件每件 12 瓶，免得只买 2 瓶。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    detail = ProductDetail(
        platform="taobao", title="某矿泉水 500ml 12瓶/箱", product_id="900",
        product_url="https://item.taobao.com/item.htm?id=900", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="12瓶/箱 单瓶500ml", attributes={"规格": "12瓶/箱 单瓶500ml"},
        selected=True, available=True, price=30, price_verified=True,
    )
    request = PurchaseRequirements(region="测试地区", unit="瓶", quantity=24)
    product = Product(platform="taobao", title=detail.title, product_id="900")
    collect_purchase_evidence(product, detail, [sku], request)
    _, paid = classify_purchase([product], request, [])

    assert paid.status == "verified"
    assert "购买 2 件（每件 12 瓶，共 24 瓶）" in (paid.next_action or "")


def test_order_instruction_omits_package_split_for_single_unit_packages() -> None:
    """一件就是一件时不再写「每件」，避免把显卡 3060 的动作写啰嗦。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    detail = ProductDetail(
        platform="taobao", title="测试显卡 RTX 3060 12G", product_id="901",
        product_url="https://item.taobao.com/item.htm?id=901", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="RTX 3060 12G ¥2699", attributes={"规格": "RTX 3060 12G"},
        selected=True, available=True, price=2699, price_verified=True,
    )
    request = PurchaseRequirements(region="测试地区", unit="张", quantity=3)
    product = Product(platform="taobao", title=detail.title, product_id="901")
    collect_purchase_evidence(product, detail, [sku], request)
    _, paid = classify_purchase([product], request, [])

    assert paid.status == "verified"
    assert "购买 3 件（共 3 张）" in (paid.next_action or "")


def test_order_instruction_asks_to_confirm_a_page_without_condition() -> None:
    """页面未写明新旧时不能默认全新，下单动作要提醒先确认二手或翻新。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    def ordered(title: str) -> str:
        detail = ProductDetail(
            platform="taobao", title=title, product_id="902",
            product_url="https://item.taobao.com/item.htm?id=902", shipping=0,
            specifications={"delivery_region": "测试地区"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        sku = SKU(
            sku_id="RTX 3060 12G", attributes={"规格": "RTX 3060 12G"},
            selected=True, available=True, price=2699, price_verified=True,
        )
        request = PurchaseRequirements(region="测试地区", unit="张")
        product = Product(platform="taobao", title=title, product_id="902")
        collect_purchase_evidence(product, detail, [sku], request)
        _, paid = classify_purchase([product], request, [])
        assert paid.status == "verified"
        return paid.next_action or ""

    assert "页面未写明新旧状态，下单前请在详情页确认" in ordered("RTX 3060 12G 显卡")
    stated = ordered("全新 RTX 3060 12G 显卡")
    assert "商品为全新" in stated
    assert "未写明新旧状态" not in stated


def test_order_instruction_names_the_platform_before_the_shop() -> None:
    """跨平台比价时先写平台，免得只凭店铺名去错 App 下单。"""
    from models.result import PurchaseChoice
    from services.recommendation import _order_instruction

    choice = PurchaseChoice(
        rank=1, role="lowest_verified_price", total=2699, platform="jd",
        shop_name="映众旗舰店", packages=1, quantity=1.0, unit="张",
    )

    assert _order_instruction(choice).startswith("按已核实报价下单（京东·映众旗舰店）")
    assert _order_instruction(
        choice.model_copy(update={"shop_name": None})
    ).startswith("按已核实报价下单（京东）")
    assert _order_instruction(
        choice.model_copy(update={"platform": None})
    ).startswith("按已核实报价下单（映众旗舰店）")


def test_order_instruction_prints_the_verified_offer_link() -> None:
    """多卖家同款时，下单动作要带已核实链接，避免只凭店铺和规格点错商品。"""
    from models.result import PurchaseChoice
    from services.recommendation import _order_instruction

    url = "https://item.taobao.com/item.htm?id=123"
    choice = PurchaseChoice(
        rank=1, role="lowest_verified_price", total=2639, platform="taobao",
        product_url=url, shop_name="映众官方旗舰店", packages=1, quantity=1.0, unit="张",
    )

    assert _order_instruction(choice).endswith(f"商品链接 {url}")
    # 没有商品链接的报价不能凭空补一段链接。
    assert "商品链接" not in _order_instruction(
        choice.model_copy(update={"product_url": None})
    )


def test_verified_advice_quotes_the_cheapest_alternative() -> None:
    """还有已核实备选时，把次低的平台、店铺和总价写进同一句，省去再翻 choices。"""
    from models.result import PurchaseChoice
    from services.recommendation import verified_next_action

    first = PurchaseChoice(
        rank=1, role="lowest_verified_price", total=2639, platform="taobao",
        shop_name="映众官方旗舰店", packages=1, quantity=1.0, unit="张",
    )
    second = PurchaseChoice(
        rank=2, role="verified_alternative", total=2799, platform="jd",
        shop_name="京东自营旗舰店", packages=1, quantity=1.0, unit="张",
    )

    action = verified_next_action([first, second], None)
    assert "另有 1 个已核实报价「京东·京东自营旗舰店 ¥2799.00」" in action
    third = second.model_copy(update={"rank": 3, "total": 2899})
    action = verified_next_action([first, second, third], None)
    assert "另有 2 个已核实报价，次低为「京东·京东自营旗舰店 ¥2799.00」" in action

    # 首选是二手、次低是全新时，价格旁边要写明状态，避免只比价格。
    used = first.model_copy(update={"total": 2199, "condition": "used"})
    new_offer = second.model_copy(update={"condition": "new"})
    action = verified_next_action([used, new_offer], None)
    assert "另有 1 个已核实报价「京东·京东自营旗舰店 ¥2799.00（全新）」" in action
    # 次低与首选同为二手时不重复标注状态。
    same = new_offer.model_copy(update={"condition": "used"})
    action = verified_next_action([used, same], None)
    assert "（全新）" not in action and "（二手）" not in action


def test_verified_advice_flags_a_conditional_price_on_the_runner_up() -> None:
    """次低报价还有需确认资格的更低总价时，比较句要一并写出，避免只看已核实总价。"""
    from models.result import PurchaseChoice
    from services.recommendation import verified_next_action

    first = PurchaseChoice(
        rank=1, role="lowest_verified_price", total=2639, platform="taobao",
        shop_name="映众官方旗舰店", packages=1, quantity=1.0, unit="张",
    )
    second = PurchaseChoice(
        rank=2, role="verified_alternative", total=2799, platform="jd",
        shop_name="京东自营旗舰店", packages=1, quantity=1.0, unit="张",
        condition="new", conditional_totals={"会员价": 2599.0},
    )

    action = verified_next_action([first, second], None)
    assert "京东自营旗舰店 ¥2799.00（全新；若「会员价」资格可用则 ¥2599.00）" in action
    plain = second.model_copy(update={"conditional_totals": {}})
    assert "会员价" not in verified_next_action([first, plain], None)


def test_selected_option_text_that_covers_the_request_is_not_a_conflict() -> None:
    """规格面板把型号和卖点写在一起时，包含采购值即视为同一规格，不能判成冲突。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    when = now_cn()

    def classify(attributes):
        detail = ProductDetail(
            platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", shop_name="映众旗舰店",
            product_id="123", product_url="https://item.taobao.com/item.htm?id=123",
            shipping=0, specifications={"delivery_region": "浙江 杭州"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=when),
                "link": PurchaseEvidence(status="confirmed", checked_at=when),
            },
        )
        sku = SKU(
            sku_id="rtx", attributes=attributes, price=2639, available=True,
            stock_count=5, selected=True, price_verified=True,
        )
        product = Product(
            platform="taobao", title=detail.title, product_id="123",
            product_url=detail.product_url, display_price=2639,
        )
        request = PurchaseRequirements(
            sku={"型号": "RTX 3060"}, quantity=1, unit="张",
            region="浙江 杭州", max_total=3000,
        )
        collect_purchase_evidence(product, detail, [sku], request)
        return classify_purchase([product], request, [])

    verified, result = classify({"型号": "RTX3060 12G 黑金至尊"})
    assert [product.product_id for product in verified] == ["123"]
    assert result.status == "verified"
    assert "选择「RTX3060 12G 黑金至尊」" in (result.next_action or "")

    # 只是包含相同字样但型号不同的选项仍要按规格冲突排除。
    for attributes in ({"型号": "RTX3060Ti 12G"}, {"型号": "RTX 3070 12G"}):
        verified, result = classify(attributes)
        assert not verified, attributes
        assert result.status == "empty", attributes


def test_verified_advice_flags_a_cheaper_candidate_that_is_still_pending() -> None:
    """已能下单时，页面价更低的待确认候选要让用户看见，避免把当前总价当成最低价。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    when = now_cn()

    def build(pid: str, price: float, shipping: float | None, shop: str):
        detail = ProductDetail(
            platform="taobao", title="映众RTX3060 12G 显卡", shop_name=shop,
            product_id=pid, product_url=f"https://item.taobao.com/item.htm?id={pid}",
            shipping=shipping, specifications={"delivery_region": "浙江省杭州市"},
            purchase_evidence={
                key: PurchaseEvidence(status="confirmed", checked_at=when)
                for key in ("delivery", "link")
            },
        )
        sku = SKU(
            sku_id="a", attributes={"显存": "12GB"}, price=price, available=True,
            stock_count=9, selected=True, price_verified=True,
        )
        product = Product(
            platform="taobao", title=detail.title, product_id=pid,
            product_url=detail.product_url, display_price=price, shop_name=shop,
        )
        return product, detail, sku

    request = PurchaseRequirements(
        sku={"显存": "12GB"}, quantity=1, unit="张", region="杭州", max_total=9000,
    )

    def action_for(pending_price: float) -> str:
        products = []
        for pid, price, shipping, shop in (
            ("1", 2639, 0, "映众旗舰店"), ("2", pending_price, None, "耕升专卖店"),
        ):
            product, detail, sku = build(pid, price, shipping, shop)
            collect_purchase_evidence(product, detail, [sku], request)
            products.append(product)
        verified, result = classify_purchase(products, request, [])
        assert verified and result.pending
        return result.next_action

    cheaper = action_for(2599)
    assert "另有 1 个候选待确认（其中「耕升专卖店」页面价 ¥2599.00 低于该总价）" in cheaper
    # 待确认候选更贵时不必提示，避免噪音。
    assert "¥2699.00 低于该总价" not in action_for(2699)


def test_cheaper_pending_advice_names_the_platform_when_two_platforms_are_searched() -> None:
    """跨平台检索时只写店铺名说明不了去哪个 App 复核，更低价待确认项要带平台名。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    when = now_cn()

    def build(
        pid: str, price: float, shipping: float | None, shop: str,
        platform: str, product_url: str,
    ):
        detail = ProductDetail(
            platform=platform, title="映众RTX3060 12G 显卡", shop_name=shop,
            product_id=pid, product_url=product_url,
            shipping=shipping, specifications={"delivery_region": "浙江省杭州市"},
            purchase_evidence={
                key: PurchaseEvidence(status="confirmed", checked_at=when)
                for key in ("delivery", "link")
            },
        )
        sku = SKU(
            sku_id="a", attributes={"显存": "12GB"}, price=price, available=True,
            stock_count=9, selected=True, price_verified=True,
        )
        product = Product(
            platform=platform, title=detail.title, product_id=pid,
            product_url=detail.product_url, display_price=price, shop_name=shop,
        )
        return product, detail, sku

    request = PurchaseRequirements(
        sku={"显存": "12GB"}, quantity=1, unit="张", region="杭州", max_total=9000,
    )
    products = []
    for pid, price, shipping, shop, platform, product_url in (
        ("1", 2639, 0, "映众旗舰店", "taobao", "https://item.taobao.com/item.htm?id=1"),
        ("2", 2599, None, "耕升专卖店", "jd", "https://item.jd.com/2.html"),
    ):
        product, detail, sku = build(pid, price, shipping, shop, platform, product_url)
        collect_purchase_evidence(product, detail, [sku], request)
        products.append(product)
    verified, result = classify_purchase(products, request, [])
    assert verified and result.pending
    action = result.next_action or ""
    assert "「京东·耕升专卖店」页面价 ¥2599.00 低于该总价" in action
    # 只写店铺名会让用户在错误的 App 里找货，不能留下这种歧义写法。
    assert "「耕升专卖店」页面价" not in action


def test_empty_budget_advice_names_a_cheaper_member_price() -> None:
    """条件价也比预算高时，先确认资格比直接抬预算更省，空结果要把两条路径都写出。"""
    from decimal import Decimal

    from models.product import ProductDetail
    from models.recommendation import PurchasePromotion
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    when = now_cn()
    detail = ProductDetail(
        platform="taobao", title="映众RTX3060 12G 显卡", shop_name="映众旗舰店",
        product_id="9", product_url="https://item.taobao.com/item.htm?id=9", shipping=0,
        specifications={"delivery_region": "浙江省杭州市"},
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=when)
            for key in ("delivery", "link")
        },
    )
    sku = SKU(
        sku_id="a", attributes={"显存": "12GB"}, price=2639, available=True,
        stock_count=9, selected=True, price_verified=True,
        purchase_promotions=[
            PurchasePromotion(
                label="会员价", kind="member_package_price", amount=Decimal("2500"),
                eligible=None, checked_at=when,
            )
        ],
    )
    product = Product(
        platform="taobao", title=detail.title, product_id="9",
        product_url=detail.product_url, display_price=2639,
    )
    request = PurchaseRequirements(
        sku={"显存": "12GB"}, quantity=1, unit="张", region="杭州", max_total=2400,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert not verified and result.status == "empty"
    assert "已核实最低总价 ¥2639.00" in result.next_action
    assert "若「会员价」资格可用则 ¥2500.00 即可成交" in result.next_action


def test_pending_member_price_names_the_condition_and_total() -> None:
    """只差会员资格时，下一步直接带出资格后的总价，而不是只说「确认优惠条件」。"""
    from decimal import Decimal

    from models.product import ProductDetail
    from models.recommendation import PurchasePromotion
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    when = now_cn()
    detail = ProductDetail(
        platform="taobao", title="映众RTX3060 12G 显卡", shop_name="映众旗舰店",
        product_id="9", product_url="https://item.taobao.com/item.htm?id=9", shipping=0,
        specifications={"delivery_region": "浙江省杭州市"},
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=when)
            for key in ("delivery", "link")
        },
    )
    sku = SKU(
        sku_id="a", attributes={"显存": "12GB"}, price=2639, available=True,
        stock_count=9, selected=True, price_verified=True,
        purchase_promotions=[
            PurchasePromotion(
                label="会员价", kind="member_package_price", amount=Decimal("2339"),
                eligible=None, checked_at=when,
            )
        ],
    )
    product = Product(
        platform="taobao", title=detail.title, product_id="9",
        product_url=detail.product_url, display_price=2639,
    )
    request = PurchaseRequirements(
        sku={"显存": "12GB"}, quantity=1, unit="张", region="杭州", max_total=2400,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert not verified and result.pending
    assert result.pending[0].next_action == (
        "确认「会员价」资格后可按 ¥2339.00 核价；满足条件后再按该价格下单"
    )
    assert "会员价" in result.next_action and "¥2339.00" in result.next_action


def test_region_covers_a_district_request_against_a_city_only_page() -> None:
    """页面只写「浙江省杭州市」时，请求写到「杭州市西湖区」仍可用同一运费。"""
    from services.recommendation import region_covers

    assert region_covers("杭州市西湖区", "浙江省杭州市")
    assert region_covers("杭州市余杭区", "浙江省杭州市")
    assert region_covers("内蒙古自治区呼和浩特市赛罕区", "内蒙古自治区呼和浩特市")
    # 跨市、只到省、以及不相干的区县仍不能复用该页面的运费。
    assert not region_covers("苏州市姑苏区", "浙江省杭州市")
    assert not region_covers("杭州市", "浙江省")
    assert not region_covers("南山区", "苏州市姑苏区")


def test_region_match_rejects_a_same_prefix_zone_and_a_same_name_other_tier() -> None:
    """「杭州湾新区」不是杭州市辖区，「朝阳市」与「朝阳区」也是两地，都不能复用运费。"""
    from services.recommendation import region_covers, region_in_address

    assert not region_covers("杭州", "杭州湾新区")
    assert not region_covers("杭州市", "杭州湾新区")
    assert not region_covers("朝阳市", "朝阳区")
    assert not region_covers("朝阳区", "朝阳市")
    assert not region_in_address("杭州", "杭州湾新区 滨海大道1号")
    assert not region_in_address("朝阳市", "北京 朝阳区 建国路1号")
    # 有分隔的省市地名序列仍按主干比较，同一城市下的地区不受影响。
    assert region_covers("浙江省杭州市", "浙江 杭州 西湖区")
    assert region_covers("杭州市", "杭州 西湖区")
    assert region_in_address("浙江省杭州市西湖区", "浙江 杭州 西湖区 文三路88号")


def test_bundled_card_option_reports_both_cards_in_one_package() -> None:
    """规格面板写「12GB 2张装」时，一份规格是 2 张，件数与单价都要按 2 张算。"""
    from models.product import ProductDetail
    from models.recommendation import PurchaseEvidence
    from models.result import SearchParams
    from models.sku import SKU
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    class BundleAdapter(FakeAdapter):
        def get_product_list(self):
            return [
                Product(
                    platform="taobao", title="映众RTX3060 12G 双卡装",
                    product_id="77", source_ref="77", shop_name="映众旗舰店",
                )
            ]

        def get_product_detail(self):
            return ProductDetail(
                platform="taobao", title="映众RTX3060 12G 双卡装",
                product_id="77", shop_name="映众旗舰店", shipping=0,
                product_url="https://item.taobao.com/item.htm?id=77",
                specifications={"delivery_region": "浙江省杭州市"},
                purchase_evidence={
                    key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
                    for key in ("delivery", "link")
                },
            )

        def get_skus(self):
            return [
                SKU(
                    sku_id="bundle", attributes={"型号": "RTX 3060", "显存": "12GB 2张装"},
                    price=2639, price_verified=True, selected=True, available=True,
                    stock_count=1,
                )
            ]

        def scroll_next(self):
            return False

    service, _, _ = _service(BundleAdapter(load_fixture("taobao_list.xml")))
    result = service.search(
        SearchParams(
            platforms=["taobao"], keyword="RTX 3060 12G", limit=3, verify_limit=2,
            purchase=PurchaseRequirements(
                sku={"显存": "12GB"}, quantity=1, unit="张", region="杭州", max_total=3000,
            ),
        )
    )
    assert result.purchase is not None and result.purchase.status == "verified"
    choice = result.purchase.choices[0]
    assert choice.quantity == 2
    assert choice.over_supply == 1
    assert choice.unit_price == 1319.5
    assert "共 2 张" in result.purchase.next_action


def test_mixed_stock_and_budget_reports_the_observed_numbers() -> None:
    """缺货与超预算同时命中时，「同时调整」要带出页面库存和超预算总价。"""
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    action = result_next_action(
        "empty",
        [],
        [
            ExcludedItem(
                reason="purchase:stock,budget",
                evidence_reasons={
                    "stock": "详情页显示目标规格库存 2 件，少于一次购买所需 3 件",
                    "budget": "已核实总价 ¥6717.00 超过预算 ¥4000.00",
                },
            )
        ],
    )
    assert "库存 2 件，少于一次购买所需 3 件" in action, action
    assert "¥6717.00 超过预算 ¥4000.00" in action, action
    assert "同时调整 purchase.quantity 与 purchase.max_total" in action, action


def test_verified_advice_names_candidates_filtered_locally() -> None:
    """已核实结果也要说明被本地筛选挡掉的候选，否则像是全量比价结果。"""
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    action = result_next_action("verified", [], [ExcludedItem(reason="brand_mismatch")])
    assert action == "另有候选未通过本地筛选（品牌不符），可放宽 filters 后重试", action
    assert result_next_action("verified", [], []) is None


def test_order_instruction_states_the_requested_service_confirmed_on_the_page() -> None:
    """用户要求的三年质保已核实后，下单动作直接写明，不必再让用户核对。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    detail = ProductDetail(
        platform="jd", title="映众RTX3060 12G 黑金至尊 显卡", product_id="1001",
        product_url="https://item.jd.com/1001.html", shipping=0,
        specifications={"delivery_region": "测试地区"},
        service_tags=["三年质保"],
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "service:三年质保": PurchaseEvidence(
                status="confirmed", checked_at=now_cn(), reason="详情页写明支持三年质保"
            ),
        },
    )
    sku = SKU(
        sku_id="RTX3060 12G", attributes={"规格": "RTX 3060 12G"}, selected=True,
        available=True, price=2699, price_verified=True,
    )
    request = PurchaseRequirements(
        region="测试地区", unit="张", service_tags=["三年质保"]
    )
    product = Product(platform="jd", title=detail.title, product_id="1001")
    collect_purchase_evidence(product, detail, [sku], request)
    _, paid = classify_purchase([product], request, [])

    assert paid.status == "verified"
    (choice,) = paid.choices
    assert choice.confirmed_services == ["三年质保"]
    assert "详情页确认支持「三年质保」" in (paid.next_action or "")


def test_verified_result_states_one_actionable_order() -> None:
    """已核实时，整体下一步要直接说明规格、购买件数、多买量与总价构成。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product = Product(
        platform="taobao",
        title="抽纸整箱",
        product_id="900",
        product_url="https://item.taobao.com/item.htm?id=900",
    )
    sku = SKU(
        sku_id="case",
        attributes={"规格": "500g/袋 2袋/盒 12盒/箱", "颜色": "白色"},
        selected=True,
        available=True,
        price=40,
        price_verified=True,
        stock_count=60,
    )
    request = PurchaseRequirements(quantity=25, unit="袋", region="测试地区")

    def build(shipping: float):
        detail = ProductDetail(
            platform="taobao",
            title="抽纸整箱",
            shop_name="示例旗舰店",
            product_id="900",
            product_url="https://item.taobao.com/item.htm?id=900",
            shipping=shipping,
            specifications={"delivery_region": "测试地区"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        target = product.model_copy(deep=True)
        collect_purchase_evidence(target, detail, [sku], request)
        return classify_purchase([target], request, [])

    verified, paid = build(6.5)
    assert verified
    (choice,) = paid.choices
    assert (choice.packages, choice.quantity, choice.over_supply) == (2, 48.0, 23.0)
    action = paid.next_action or ""
    assert action.startswith("按已核实报价下单")
    for needle in (
        "（淘宝·示例旗舰店）",
        "「500g/袋 2袋/盒 12盒/箱」",
        "购买 2 件",
        "超出需求 23 袋",
        "页面显示可购 60 件",
        "¥86.50",
        "配送至 测试地区",
        "约合 ¥1.80/袋",
    ):
        assert needle in action
    assert "含运费 ¥6.50" in action

    _, free = build(0.0)
    assert "（包邮，配送至 测试地区）" in (free.next_action or "")


def test_verified_result_mentions_other_verified_choices() -> None:
    """有多个已核实报价时，下一步要说明还可以比较，而不是只提第一条。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=1, unit="袋", region="测试地区")
    products = []
    for index, price in ((1, 40), (2, 45)):
        item = Product(
            platform="taobao",
            title=f"抽纸整箱{index}",
            product_id=str(index),
            product_url=f"https://item.taobao.com/item.htm?id={index}",
        )
        detail = ProductDetail(
            platform="taobao",
            title=f"抽纸整箱{index}",
            shop_name=f"示例店{index}",
            product_id=str(index),
            product_url=f"https://item.taobao.com/item.htm?id={index}",
            shipping=0,
            specifications={"delivery_region": "测试地区"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        sku = SKU(
            sku_id=str(index), attributes={"规格": "500g/袋 2袋/盒 12盒/箱"},
            selected=True, available=True, price=price, price_verified=True,
        )
        collect_purchase_evidence(item, detail, [sku], request)
        products.append(item)

    verified, result = classify_purchase(products, request, [])

    assert len(verified) == 2 and len(result.choices) == 2
    action = result.next_action or ""
    assert action.startswith("按已核实报价下单（淘宝·示例店1）")
    assert "另有 1 个已核实报价" in action
    assert "¥40.00" in action


def test_verified_advice_names_a_cheaper_offer_that_only_lacks_stock() -> None:
    """有更便宜报价只因数量不够被排除时，已核实建议要给出可成交的数量。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(region="测试地区", unit="张", quantity=3)

    def offer(product_id: str, price: int, stock: int) -> Product:
        detail = ProductDetail(
            platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id=product_id,
            product_url=f"https://item.taobao.com/item.htm?id={product_id}", shipping=0,
            specifications={"delivery_region": "测试地区"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        sku = SKU(
            sku_id="映众RTX3060 12G 黑金至尊", attributes={"规格": "RTX 3060 12G"},
            selected=True, available=True, price=price, price_verified=True,
            stock_count=stock,
        )
        product = Product(
            platform="taobao", title=detail.title, product_id=product_id,
        )
        collect_purchase_evidence(product, detail, [sku], request)
        return product

    verified, result = classify_purchase(
        [offer("1", 2499, 2), offer("2", 2639, 8)], request, []
    )

    assert [item.product_id for item in verified] == ["2"]
    assert result.stock_limit == 2
    action = result.next_action or ""
    assert "另有更便宜报价仅因库存不足未通过" in action
    assert "页面最多可购 2 张" in action
    # 只报数量仍要调用方自己推一遍参数名，这里直接给出可执行的重试动作。
    assert "可将 purchase.quantity 调整为 2 张后重试" in action


def test_verified_advice_drops_a_stock_limit_that_is_not_cheaper() -> None:
    """缺货报价并不更便宜时，不能写成「更便宜报价仅因库存不足未通过」。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(region="测试地区", unit="张", quantity=3)

    def offer(product_id: str, price: int, stock: int) -> Product:
        detail = ProductDetail(
            platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id=product_id,
            product_url=f"https://item.taobao.com/item.htm?id={product_id}", shipping=0,
            specifications={"delivery_region": "测试地区"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        sku = SKU(
            sku_id="映众RTX3060 12G 黑金至尊", attributes={"规格": "RTX 3060 12G"},
            selected=True, available=True, price=price, price_verified=True,
            stock_count=stock,
        )
        product = Product(
            platform="taobao", title=detail.title, product_id=product_id,
        )
        collect_purchase_evidence(product, detail, [sku], request)
        return product

    verified, result = classify_purchase(
        [offer("1", 2799, 2), offer("2", 2639, 8)], request, []
    )

    assert [item.product_id for item in verified] == ["2"]
    assert result.stock_limit is None
    assert "仅因库存不足" not in (result.next_action or "")

    # 没有已核实报价时，页面可购数量仍是唯一可执行的调整方向，继续给出。
    verified, result = classify_purchase([offer("1", 2799, 2)], request, [])
    assert not verified
    assert result.stock_limit == 2
    assert "最多可购 2 张" in (result.next_action or "")


def test_purchase_box_total_with_inner_rank_is_read_as_the_box_count() -> None:
    """「一箱24瓶 12瓶/排」里的分排件数能整除整箱件数，成交件数是整箱数。"""
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    for label in ("一箱24瓶 12瓶/排", "整箱24瓶 12瓶/排", "1箱24瓶 12瓶/排"):
        sku = SKU(sku_id="rank", attributes={"规格": label})
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="瓶"), None
        ) == 24
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="箱"), None
        ) == 1
        assert quantity_gap_reason(sku, PurchaseRequirements(unit="瓶"), None) is None

    conflict = SKU(sku_id="rank-conflict", attributes={"规格": "一箱10瓶 4瓶/排"})
    request = PurchaseRequirements(unit="瓶")
    assert package_in_request_units(conflict, request, None) is None
    reason = quantity_gap_reason(conflict, request, None)
    assert reason is not None and "对不上" in reason


def test_purchase_boxed_quantity_with_total_boxes_is_read_as_the_total() -> None:
    """「整箱24瓶 共2箱」与「一箱24瓶 共2箱」同义，成交件数与箱数一致。"""
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    for label in ("整箱24瓶 共2箱", "一箱24瓶 共2箱"):
        sku = SKU(sku_id="boxed-total", attributes={"规格": label})
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="瓶"), None
        ) == 48
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="箱"), None
        ) == 2

    barrels = SKU(sku_id="boxed-barrels", attributes={"规格": "整箱6桶 共3箱"})
    assert package_in_request_units(
        barrels, PurchaseRequirements(unit="桶"), None
    ) == 18

    # 末尾容量说明不改变件数，也不应让整箱写法失效。
    with_capacity = SKU(
        sku_id="boxed-capacity", attributes={"规格": "整箱24瓶 共2箱 500ml"}
    )
    assert package_in_request_units(
        with_capacity, PurchaseRequirements(unit="瓶"), None
    ) == 48
    assert package_in_request_units(
        with_capacity, PurchaseRequirements(unit="毫升"), None
    ) == 24000

    # 再补箱内分排说明时，分排能整除每箱件数就仍按整箱与总箱数读取。
    with_rank = SKU(
        sku_id="boxed-rank", attributes={"规格": "整箱24瓶 共2箱 12瓶/排"}
    )
    assert package_in_request_units(
        with_rank, PurchaseRequirements(unit="瓶"), None
    ) == 48
    contradicting = SKU(
        sku_id="boxed-rank-conflict", attributes={"规格": "整箱10瓶 共2箱 4瓶/排"}
    )
    assert package_in_request_units(
        contradicting, PurchaseRequirements(unit="瓶"), None
    ) is None

    # 分排写在斜杠前（每箱几排）时同样只是箱内摆放说明，成交件数仍按整箱。
    by_box = SKU(
        sku_id="boxed-rank-per-box", attributes={"规格": "整箱24瓶 共2箱 4排/箱"}
    )
    assert package_in_request_units(
        by_box, PurchaseRequirements(unit="瓶"), None
    ) == 48
    assert package_in_request_units(
        by_box, PurchaseRequirements(unit="箱"), None
    ) == 2
    # 分排后还写容量时，件数与容量都要读出来。
    with_capacity = SKU(
        sku_id="boxed-rank-capacity",
        attributes={"规格": "整箱24瓶 共2箱 4排/箱 500ml"},
    )
    assert package_in_request_units(
        with_capacity, PurchaseRequirements(unit="瓶"), None
    ) == 48
    assert package_in_request_units(
        with_capacity, PurchaseRequirements(unit="毫升"), None
    ) == 24000
    # 分排数除不尽每箱件数时说明读不出件数，不能按一份一件静默放行。
    uneven = SKU(
        sku_id="boxed-rank-uneven", attributes={"规格": "整箱24瓶 共2箱 5排/箱"}
    )
    assert package_in_request_units(
        uneven, PurchaseRequirements(unit="瓶"), None
    ) is None
    uneven_reason = quantity_gap_reason(uneven, PurchaseRequirements(unit="瓶"), None)
    assert uneven_reason is not None and "分排" in uneven_reason

    # 总箱数与整箱写法换序、或容量写在最前面时，仍按同一份规格读取。
    reordered = SKU(
        sku_id="boxed-rank-reordered",
        attributes={"规格": "整箱24瓶 4排/箱 2箱"},
    )
    assert package_in_request_units(
        reordered, PurchaseRequirements(unit="瓶"), None
    ) == 48
    prefixed = SKU(
        sku_id="boxed-rank-prefixed",
        attributes={"规格": "500ml 整箱24瓶 共2箱 4排/箱"},
    )
    assert package_in_request_units(
        prefixed, PurchaseRequirements(unit="瓶"), None
    ) == 48
    assert package_in_request_units(
        prefixed, PurchaseRequirements(unit="毫升"), None
    ) == 24000
    counted = SKU(
        sku_id="boxed-rank-counted", attributes={"规格": "2箱装 整箱24瓶"}
    )
    assert package_in_request_units(
        counted, PurchaseRequirements(unit="瓶"), None
    ) == 48
    # 换序后分排除不尽时同样报缺口，不能按连乘静默放大件数。
    uneven_reordered = SKU(
        sku_id="boxed-rank-uneven-reordered",
        attributes={"规格": "整箱24瓶 5排/箱 2箱"},
    )
    assert package_in_request_units(
        uneven_reordered, PurchaseRequirements(unit="瓶"), None
    ) is None
    reordered_reason = quantity_gap_reason(
        uneven_reordered, PurchaseRequirements(unit="瓶"), None
    )
    assert reordered_reason is not None and "分排" in reordered_reason


def test_purchase_box_rank_is_decorative_without_a_total() -> None:
    """没有总箱数时，箱内分排只是摆放说明，不能乘成 4 倍件数。"""
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    for label in ("整箱24瓶 4排/箱", "整箱24瓶 12瓶/排", "整箱24瓶 4排×6瓶/箱",
                  "整箱24瓶 12瓶/排 2排/箱", "整箱24瓶 4排", "整箱24瓶 4排装",
                  "整箱24瓶 6瓶/排 4排"):
        sku = SKU(sku_id="rank-decoration", attributes={"规格": label})
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="瓶"), None
        ) == 24, label
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="箱"), None
        ) == 1, label

    # 分排后另标容量时，容量按每箱件数换算，而不是乘上分排数。
    with_capacity = SKU(
        sku_id="rank-decoration-capacity",
        attributes={"规格": "整箱12瓶 3排/箱 330ml"},
    )
    assert package_in_request_units(
        with_capacity, PurchaseRequirements(unit="瓶"), None
    ) == 12
    assert package_in_request_units(
        with_capacity, PurchaseRequirements(unit="毫升"), None
    ) == 3960

    # 分排后另写赠品时，赠品与分排都不参与成交件数。
    with_gift = SKU(
        sku_id="rank-decoration-gift", attributes={"规格": "整箱24瓶 4排/箱 赠2瓶"}
    )
    assert package_in_request_units(
        with_gift, PurchaseRequirements(unit="瓶"), None
    ) == 24

    # 分排除不尽每箱件数时读不出摆放关系，不能按连乘静默放大件数。
    for label in ("整箱24瓶 5排/箱", "整箱10瓶 4排/箱", "整箱24瓶 4排×7瓶/箱",
                  "整箱24瓶 5排", "整箱24瓶 3排 2排"):
        sku = SKU(sku_id="rank-decoration-uneven", attributes={"规格": label})
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="瓶"), None
        ) is None, label
        reason = quantity_gap_reason(sku, PurchaseRequirements(unit="瓶"), None)
        assert reason is not None and ("分排" in reason or "对不上" in reason)


def test_purchase_box_rank_pair_must_multiply_to_the_box_count() -> None:
    """分排件数乘分排数正好是一箱时只作摆放说明，对不上就报缺口。"""
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    for label in (
        "整箱24瓶 12瓶/排 2排/箱 共2箱",
        "整箱24瓶 2排/箱 12瓶/排 共2箱",
        "整箱24瓶 12瓶/排×2排/箱 共2箱",
        "整箱24瓶 4排×6瓶/箱 共2箱",
        "整箱24瓶 共2箱 6瓶/排×4排/箱",
        "4排×6瓶/箱 整箱24瓶 共2箱",
        "整箱24瓶（4排×6瓶）共2箱",
    ):
        sku = SKU(sku_id="rank-pair", attributes={"规格": label})
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="瓶"), None
        ) == 48, label
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="箱"), None
        ) == 2, label

    for label in (
        "整箱24瓶 12瓶/排 3排/箱 共2箱",
        "整箱24瓶 5瓶/排 4排/箱 共2箱",
        "整箱24瓶 4排×7瓶/箱 共2箱",
    ):
        sku = SKU(sku_id="rank-pair-conflict", attributes={"规格": label})
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="瓶"), None
        ) is None, label
        reason = quantity_gap_reason(sku, PurchaseRequirements(unit="瓶"), None)
        assert reason is not None and "对不上" in reason, label


def test_purchase_boxed_total_ignores_the_price_promotion_after_it() -> None:
    """整箱总箱数后面的满减说明只是价格促销，不是第二个箱数。"""
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    for label in (
        "整箱24瓶 共2箱 满2箱减20元",
        "整箱24瓶 共2箱 买2箱减20元",
        "整箱24瓶 共2箱 立减20元",
        "整箱24瓶 共2箱 优惠券减20元",
    ):
        sku = SKU(sku_id="boxed-promo", attributes={"规格": label})
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="瓶"), None
        ) == 48, label
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="箱"), None
        ) == 2, label

    # 促销说明夹在总箱数与容量之间时，也一样不改变件数。
    middle = SKU(
        sku_id="boxed-promo-middle",
        attributes={"规格": "整箱24瓶 共2箱 满2箱减20元 500ml"},
    )
    assert package_in_request_units(
        middle, PurchaseRequirements(unit="瓶"), None
    ) == 48
    assert package_in_request_units(
        middle, PurchaseRequirements(unit="毫升"), None
    ) == 24000

    # 「买2箱送1箱」改变实发箱数，促销门槛与赠品混写时仍要报缺口。
    bundled = SKU(
        sku_id="boxed-promo-bundle", attributes={"规格": "整箱24瓶 共2箱 买2箱送1箱"}
    )
    assert package_in_request_units(
        bundled, PurchaseRequirements(unit="瓶"), None
    ) is None


def test_purchase_boxed_weight_is_not_multiplied_by_the_piece_count() -> None:
    """整箱说明旁另标的整份重量不是单件容量，不能乘成 576kg。"""
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    for label in (
        "整箱24瓶 共2箱 净重12kg",
        "整箱24瓶 共2箱 毛重12kg",
        "整箱24瓶 净重12kg",
        "净重12kg 整箱24瓶",
        "24瓶/箱 净重12kg",
    ):
        sku = SKU(sku_id="boxed-weight", attributes={"规格": label})
        assert quantity_gap_reason(
            sku, PurchaseRequirements(unit="千克"), None
        ) is not None, label
        assert package_in_request_units(
            sku, PurchaseRequirements(unit="千克"), None
        ) is None, label

    boxed = SKU(sku_id="boxed-weight-total", attributes={"规格": "整箱24瓶 共2箱 净重12kg"})
    assert package_in_request_units(
        boxed, PurchaseRequirements(unit="瓶"), None
    ) == 48
    assert package_in_request_units(
        boxed, PurchaseRequirements(unit="箱"), None
    ) == 2

    # 写成「净重500g/瓶」「净重500g×2袋」时是明确的单件量，仍按件数换算。
    per_bottle = SKU(sku_id="per-bottle-weight", attributes={"规格": "整箱24瓶 净重500g/瓶"})
    assert package_in_request_units(
        per_bottle, PurchaseRequirements(unit="千克"), None
    ) == 12
    per_bag = SKU(sku_id="per-bag-weight", attributes={"规格": "整箱24瓶 净重500g×2袋"})
    assert package_in_request_units(
        per_bag, PurchaseRequirements(unit="千克"), None
    ) == 24


def test_classify_purchase_is_repeatable_and_hides_unverified_prices() -> None:
    """重复分类结果一致；未核实的报价不对外保留价格。"""
    from services.recommendation import classify_purchase

    products = [
        Product(
            platform="taobao",
            title=f"测试商品{index}",
            product_id=str(index),
            product_url=f"https://item.taobao.com/item.htm?id={index}",
            actual_price=price,
            purchase_evidence=_confirmed_purchase_evidence(*keys),
        )
        for index, price, keys in (
            (1, 50, ("identity", "sku", "stock", "delivery", "link", "total")),
            (2, 80, ("identity", "sku", "stock", "delivery", "link")),
            (3, 10, ("sku",)),
        )
    ]
    request = PurchaseRequirements(region="测试地区")

    first_excluded, first = classify_purchase(list(products), request, [])
    second_excluded, second = classify_purchase(list(products), request, [])

    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert first_excluded == second_excluded
    assert products[0].price_verified and products[0].actual_price == 50
    for unverified in products[1:]:
        assert not unverified.price_verified and unverified.actual_price is None


def test_purchase_result_invariants_hold_across_generated_matrix() -> None:
    """同一批生成矩阵下，报价构成、排序、预算与待确认说明必须始终自洽。"""
    from datetime import timedelta
    from itertools import product

    from models.product import Product, ProductDetail, now_cn
    from models.recommendation import PurchasePromotion
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    labels = (
        {"规格": "500g/袋 2袋/盒 12盒/箱"},
        {"规格": "每片0.25g 每板12片 每盒5板 每箱4盒 共40板"},
        {"规格": "500ml×6瓶"},
        {"规格": "整箱装"},
    )
    requests = (
        ("袋", 1, False, None),
        ("袋", 25, False, None),
        ("板", 40, True, "七天无理由"),
        ("瓶", 6, True, None),
        ("件", 3, False, None),
    )
    promotions = (
        (),
        (
            PurchasePromotion(
                label="满50减5", kind="order_discount", amount=5,
                minimum_subtotal=50, eligible=True, checked_at=now_cn(),
            ),
        ),
        (
            PurchasePromotion(
                label="会员价", kind="member_package_price", amount=4,
                eligible=None, checked_at=now_cn() - timedelta(days=1),
            ),
        ),
    )

    combo = product(labels, requests, (5.0, 120.0), (0.0, 6.5), (None, 30.0), promotions)
    for index, (attributes, (unit, quantity, with_region, tag), price, shipping,
                budget, offers) in enumerate(combo):
        if index % 7:
            continue
        request = PurchaseRequirements(
            quantity=quantity,
            unit=unit,
            region="测试地区" if with_region else None,
            max_total=budget,
            service_tags=[tag] if tag else [],
        )
        detail = ProductDetail(
            platform="taobao",
            title="示例商品",
            product_id="900",
            product_url="https://item.taobao.com/item.htm?id=900",
            shipping=shipping,
            specifications={"delivery_region": "测试地区"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        item = Product(
            platform="taobao",
            title="示例商品",
            product_id="900",
            product_url="https://item.taobao.com/item.htm?id=900",
        )
        sku = SKU(
            sku_id="matrix", attributes=attributes, selected=True, available=True,
            price=price, price_verified=True, purchase_promotions=list(offers),
        )
        collect_purchase_evidence(item, detail, [sku], request)
        verified, result = classify_purchase([item], request, [])
        context = (attributes, unit, quantity, price, shipping)

        totals = [choice.total for choice in result.choices]
        assert totals == sorted(totals), context
        for choice in result.choices:
            assert choice.base_total is not None, context
            assert choice.applied_discount is not None, context
            assert choice.total == pytest.approx(
                choice.base_total - choice.applied_discount, abs=0.011
            ), context
            if choice.requested_quantity is not None:
                assert choice.quantity >= choice.requested_quantity, context
                over = choice.quantity - choice.requested_quantity
                assert choice.over_supply == (over if over > 0 else None), context
            else:
                assert choice.unit is None and choice.over_supply is None, context
            for amount in (choice.conditional_totals or {}).values():
                assert amount < choice.total, context
            if budget is not None:
                assert choice.total <= budget + 1e-9, context
        for pending in result.pending:
            assert pending.missing and pending.checks, context
            assert pending.next_action, context
            assert all(key in pending.checks for key in pending.missing), context
        assert (result.status == "verified") == bool(verified), context
        assert (result.status == "pending") == (not verified and bool(result.pending)), context



def test_missing_identity_action_without_a_link_asks_for_a_new_scan() -> None:
    from services.recommendation import classify_purchase

    product = Product(
        platform="taobao",
        title="测试报价",
        product_id="1",
        actual_price=5,
        purchase_evidence=_confirmed_purchase_evidence(
            "sku", "stock", "delivery", "total"
        ),
    )

    _, result = classify_purchase([product], PurchaseRequirements(), [])

    action = result.pending[0].next_action or ""
    assert "重新检索" in action
    assert "用商品链接调用 verifyPrice" not in action


def test_pending_shipping_gap_ends_with_a_retry_step() -> None:
    """只缺运费时，下一步在「核实运费」之后还要说明补证后重新核价。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    when = now_cn()
    detail = ProductDetail(
        platform="taobao", title="映众RTX3060 12G 显卡", shop_name="映众旗舰店",
        product_id="9", product_url="https://item.taobao.com/item.htm?id=9", shipping=None,
        specifications={"delivery_region": "浙江省杭州市"},
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=when)
            for key in ("delivery", "link")
        },
    )
    sku = SKU(
        sku_id="a", attributes={"显存": "12GB"}, price=2639, available=True,
        stock_count=9, selected=True, price_verified=True,
    )
    product = Product(
        platform="taobao", title=detail.title, product_id="9",
        product_url=detail.product_url, display_price=2639,
    )
    request = PurchaseRequirements(
        sku={"显存": "12GB"}, quantity=1, unit="张", region="杭州", max_total=9000,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert not verified and result.pending
    assert result.pending[0].next_action == "核实目标地区实际运费，然后重新核价"
    assert result.next_action.endswith("核实目标地区实际运费，然后重新核价")


def test_total_only_pending_uses_the_recorded_review_reason_as_the_next_step() -> None:
    """只缺总价时，下一步引用页面给出的具体缺口，而不是笼统重核件数与运费。"""
    from services.recommendation import classify_purchase

    product = Product(
        platform="taobao",
        title="映众RTX3060 12G 黑金至尊",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        purchase_evidence={
            **_confirmed_purchase_evidence("identity", "link", "sku", "stock", "delivery"),
            "total": PurchaseEvidence(
                status="unknown", checked_at=now_cn(),
                reason="核实当前账号能否使用「平台补贴后」，或读取普通售价",
            ),
        },
    )

    _, result = classify_purchase([product], PurchaseRequirements(), [])

    (candidate,) = result.pending
    assert candidate.missing == ["total"]
    # 具体缺口原样引用，并在后面补上补齐证据后如何继续。
    assert candidate.next_action == (
        "核实当前账号能否使用「平台补贴后」，或读取普通售价，然后重新核价"
    )


def test_purchase_offer_adopts_the_detail_title_and_shop() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import collect_purchase_evidence

    product = Product(platform="taobao", title="RTX3060 12G 二手 显卡", product_id="123")
    detail = ProductDetail(
        platform="taobao",
        title="耕升 GeForce RTX 3060 12GB 追风 电竞显卡 二手",
        shop_name="示例旗舰店",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        purchase_evidence={"link": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    skus = [
        SKU(
            sku_id="12g",
            attributes={"显存": "12GB"},
            selected=True,
            available=True,
            price=100,
            price_verified=True,
        )
    ]

    collect_purchase_evidence(
        product, detail, skus, PurchaseRequirements(region="测试地区")
    )

    assert product.title == detail.title
    assert product.shop_name == "示例旗舰店"


@pytest.mark.parametrize(("selected", "needle"), [
    (True, "8GB 显存版"),
    (False, "未读取到已选规格"),
])
def test_unmatched_selection_explains_which_sku_is_observed(
    selected: bool, needle: str
) -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product = Product(
        platform="taobao",
        title="测试显卡",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    detail = ProductDetail(
        platform="taobao",
        title="测试显卡",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        shipping=0,
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    skus = [
        SKU(
            sku_id="8GB 显存版",
            attributes={"型号": "RTX 3060 Ti"},
            selected=selected,
            available=True,
            price=100,
            price_verified=True,
        )
    ]
    request = PurchaseRequirements(sku={"显存": "12GB"}, region="测试地区")

    collect_purchase_evidence(product, detail, skus, request)
    _, result = classify_purchase([product], request, [])

    (candidate,) = result.pending
    assert "sku" in candidate.missing
    assert needle in candidate.checks["sku"]


def test_purchase_sku_names_the_panel_attribute_keys_when_the_request_keys_are_absent() -> None:
    """页面用「显卡型号」这类键名时，直接指出真实键名，而不是只说不符合采购条件。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    def pending_for(
        request: PurchaseRequirements, attributes: dict[str, str]
    ):
        product = Product(
            platform="taobao",
            title="映众RTX3060 12G 黑金至尊 显卡",
            product_id="123",
            product_url="https://item.taobao.com/item.htm?id=123",
        )
        detail = ProductDetail(
            platform="taobao",
            title="映众RTX3060 12G 黑金至尊 显卡",
            product_id="123",
            product_url="https://item.taobao.com/item.htm?id=123",
            shipping=0,
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        sku = SKU(
            sku_id="映众RTX3060 12G 黑金至尊",
            attributes=attributes,
            selected=True,
            available=True,
            price=2639,
            price_verified=True,
        )
        collect_purchase_evidence(product, detail, [sku], request)
        _, result = classify_purchase([product], request, [])
        (candidate,) = result.pending
        return candidate

    renamed = pending_for(
        PurchaseRequirements(sku={"型号": "RTX 3060"}, region="测试地区"),
        {"显卡型号": "RTX3060 12G"},
    )
    check = renamed.checks["sku"]
    assert "详情页规格属性为「显卡型号」" in check
    assert "未包含 purchase.sku 的「型号」" in check
    assert "当前选中「映众RTX3060 12G 黑金至尊」" in check
    assert "按页面实际键名调整 purchase.sku" in check

    partial = pending_for(
        PurchaseRequirements(
            sku={"显卡型号": "RTX3060 12G", "显存": "12GB"}, region="测试地区"
        ),
        {"显卡型号": "RTX3060 12G"},
    )
    assert "未包含 purchase.sku 的「显存」" in partial.checks["sku"]


def test_stale_evidence_check_explains_revalidation() -> None:
    from datetime import timedelta

    from services.recommendation import classify_purchase

    now = now_cn()
    evidence = {
        key: PurchaseEvidence(status="confirmed", checked_at=now)
        for key in ("identity", "sku", "stock", "delivery", "link", "total")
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

    _, result = classify_purchase(
        [product], PurchaseRequirements(evidence_max_age_seconds=30), []
    )

    (candidate,) = result.pending
    assert candidate.stale == ["link", "total"]
    assert candidate.checks["link"] == "证据已过期，需重新核验"
    assert candidate.checks["total"] == "证据已过期，需重新核验"


def test_fully_stale_evidence_asks_for_a_fresh_verification() -> None:
    from datetime import timedelta

    from services.recommendation import classify_purchase

    old = now_cn() - timedelta(seconds=60)
    evidence = {
        key: PurchaseEvidence(status="confirmed", checked_at=old)
        for key in ("identity", "sku", "stock", "delivery", "link", "total")
    }
    product = Product(
        platform="taobao",
        title="测试报价",
        product_url="https://example.com/item",
        actual_price=5,
        purchase_evidence=evidence,
    )

    _, result = classify_purchase(
        [product], PurchaseRequirements(evidence_max_age_seconds=30), []
    )

    (candidate,) = result.pending
    assert set(candidate.missing) == set(candidate.stale)
    assert candidate.verification_stage == "evidence_stale"
    assert "verifyPrice" in candidate.next_action


def test_stale_sku_explains_the_invalidated_total() -> None:
    from datetime import timedelta

    from services.recommendation import classify_purchase

    now = now_cn()
    evidence = {
        key: PurchaseEvidence(status="confirmed", checked_at=now)
        for key in ("identity", "sku", "stock", "delivery", "link", "total")
    }
    evidence["sku"].checked_at = now - timedelta(seconds=60)
    product = Product(
        platform="taobao",
        title="测试报价",
        product_url="https://example.com/item",
        actual_price=5,
        purchase_evidence=evidence,
    )

    _, result = classify_purchase(
        [product], PurchaseRequirements(evidence_max_age_seconds=30), []
    )

    (candidate,) = result.pending
    assert candidate.stale == ["sku"]
    assert candidate.checks["sku"] == "证据已过期，需重新核验"
    assert candidate.checks["total"] == "所选规格的证据已过期，原已核实总价需重新核定"
    assert candidate.verification_stage == "evidence_stale"


@pytest.mark.parametrize(("detail_id", "needle"), [
    ("123", "列表卡片未带商品编号"),
    (None, "详情页未读到商品编号"),
])
def test_unverifiable_identity_points_to_link_verification(detail_id, needle) -> None:
    from models.product import ProductDetail
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product = Product(platform="douyin", title="索泰 RTX3060 12G 显卡")
    detail = ProductDetail(
        platform="douyin",
        title=product.title,
        product_id=detail_id,
        product_url="https://v.douyin.com/SpecTest/",
        purchase_evidence={"link": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    request = PurchaseRequirements()

    collect_purchase_evidence(product, detail, [], request)
    _, result = classify_purchase([product], request, [])

    (candidate,) = result.pending
    assert "identity" in candidate.missing
    assert needle in candidate.checks["identity"]
    assert "verifyPrice" in candidate.checks["identity"]


def test_card_detail_without_product_id_explains_the_link_gap() -> None:
    """检索路径的链接缺口也要说明页面没读到商品编号，而不是笼统让人再核一次链接。"""
    from models.product import ProductDetail
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product = Product(platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡")
    detail = ProductDetail(
        platform="taobao",
        title=product.title,
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    request = PurchaseRequirements(region="杭州市西湖区")

    collect_purchase_evidence(product, detail, [], request, card_relocated=True)
    _, result = classify_purchase([product], request, [])

    (candidate,) = result.pending
    assert "link" in candidate.missing
    assert "已从列表卡片打开详情" in candidate.checks["link"]
    assert "页面未读取到商品编号" in candidate.checks["link"]


def test_verify_price_style_detail_without_product_id_keeps_its_origin() -> None:
    """直链核价的同一缺口仍写明是从输入链接打开，便于调用方知道还能换哪一步。"""
    from models.product import ProductDetail
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product = Product(
        platform="taobao",
        title="映众RTX3060 12G 黑金至尊 显卡",
        product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    detail = ProductDetail(platform="taobao", title=product.title)
    request = PurchaseRequirements(region="杭州市西湖区")

    collect_purchase_evidence(product, detail, [], request)
    _, result = classify_purchase([product], request, [], direct_verify=True)

    (candidate,) = result.pending
    assert "link" in candidate.missing
    assert "已从输入链接打开详情" in candidate.checks["link"]
    assert "换用能显示商品编号的标准商品链接" in candidate.next_action


def test_explicitly_rejected_service_tag_says_unsupported() -> None:
    from models.product import ProductDetail
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product = Product(platform="jd", title="梅捷 RTX3060 12G")
    detail = ProductDetail(
        platform="jd",
        title=product.title,
        purchase_evidence={
            "service:三年质保": PurchaseEvidence(status="rejected", checked_at=now_cn()),
        },
    )
    request = PurchaseRequirements(service_tags=["三年质保"])

    collect_purchase_evidence(product, detail, [], request)
    excluded = []
    verified, result = classify_purchase([product], request, excluded)

    assert not verified and not result.pending
    (item,) = excluded
    assert item.reason == "purchase:service:三年质保"
    assert item.evidence_reasons["service:三年质保"] == "详情页显示不支持「三年质保」"


def test_condition_mismatch_names_the_observed_state() -> None:
    from models.product import ProductDetail
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product = Product(platform="taobao", title="RTX 3060 12GB")
    detail = ProductDetail(
        platform="taobao",
        title=product.title,
        specifications={"condition": "used"},
        purchase_evidence={"condition": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    request = PurchaseRequirements(condition="new")

    collect_purchase_evidence(product, detail, [], request)
    excluded = []
    verified, result = classify_purchase([product], request, excluded)

    assert not verified and not result.pending
    (item,) = excluded
    assert item.reason == "purchase:condition"
    assert item.evidence_reasons["condition"] == "详情页标注商品为二手，与采购条件「全新」不符"


def _condition_probe(title: str, requested: str | None, *, field: str | None = None):
    """同一份已核实的 3060 报价，只改详情标题与页面新旧字段。"""
    from models.product import ProductDetail
    from models.sku import SKU

    detail = ProductDetail(
        platform="taobao", title=title, product_id="123", shipping=0,
        product_url="https://item.taobao.com/item.htm?id=123",
        specifications={"delivery_region": "上海市 浦东新区"},
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
            for key in ("delivery", "link")
        },
    )
    if field is not None:
        detail.specifications["condition"] = field
        detail.purchase_evidence["condition"] = PurchaseEvidence(
            status="confirmed", checked_at=now_cn(),
        )
    sku = SKU(
        sku_id="多品牌 RTX3060 12G 随机发货",
        attributes={"型号": "RTX 3060", "显存": "12GB"},
        selected=True, available=True, price=2148, price_verified=True,
    )
    request = PurchaseRequirements(
        sku={"型号": "RTX 3060", "显存": "12GB"}, region="上海市 浦东新区",
        unit="张", condition=requested,
    )
    product = Product(platform="taobao", title=title, product_id="123")
    return product, detail, sku, request


def test_used_marker_in_the_detail_title_confirms_the_used_condition() -> None:
    """淘宝详情标题写着「二手」时，二手采购条件也能一次给出可下单建议。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "耕升 GeForce RTX 3060 12GB 追风 电竞显卡 二手", "used",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert not result.pending
    (choice,) = result.choices
    assert choice.condition == "used"
    assert choice.total == 2148
    assert result.next_action.startswith("按已核实报价下单")


def test_used_marker_in_the_detail_title_rejects_a_new_request() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "耕升 GeForce RTX 3060 12GB 追风 电竞显卡 二手", "new",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    excluded = []
    verified, result = classify_purchase([product], request, excluded)

    assert not verified and not result.pending
    (item,) = excluded
    assert item.reason == "purchase:condition"
    assert item.evidence_reasons["condition"] == "详情页标注商品为二手，与采购条件「全新」不符"


def test_a_title_naming_both_states_stays_pending() -> None:
    """标题同时出现「二手」与「全新」时读不出确定的新旧状态，仍留在待确认。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "二手 全新未拆封 RTX3060 12G 显卡", "used",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["condition"]
    assert pending.checks["condition"] == "在详情页确认商品新旧状态"


def test_negated_used_marker_keeps_the_new_condition() -> None:
    """「非二手」不算二手标记，标题写明全新时按全新核实。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "非二手 全新 RTX3060 12G 显卡 台式机", "new",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert result.choices[0].condition == "new"


def test_page_condition_field_wins_over_the_title() -> None:
    """页面控件已给出新旧字段时，以该字段为准，不用标题改写结论。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "二手 RTX3060 12G 显卡 台式机", "new", field="new",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert result.choices[0].condition == "new"


def test_used_marker_in_the_selected_option_confirms_the_used_condition() -> None:
    """标题没写新旧、只有已选规格行写着「二手」时同样按页面原文核实。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe("RTX3060 12G 显卡 台式机", "used")
    sku.sku_id = "二手 多品牌 RTX3060 12G 随机发货"

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert result.choices[0].condition == "used"


def test_title_and_option_naming_different_states_stays_pending() -> None:
    """标题写全新、已选规格写二手时两种说法冲突，仍留在待确认。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe("全新 RTX3060 12G 显卡 台式机", "new")
    sku.sku_id = "二手 多品牌 RTX3060 12G 随机发货"

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["condition"]
    assert pending.checks["condition"] == "在详情页确认商品新旧状态"


def test_the_page_stated_condition_reaches_the_choice_without_a_request() -> None:
    """没传 purchase.condition 时也把页面写明的新旧状态带进建议，避免把二手当全新推荐。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "耕升 GeForce RTX 3060 12GB 追风 电竞显卡 二手", None,
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert result.choices[0].condition == "used"


@pytest.mark.parametrize("wording", ["9成新", "95新", "99新", "九五成新"])
def test_used_condition_wording_in_the_title_reaches_the_choice(wording) -> None:
    """显卡标题常写成色（9成新/99新）而不是「二手」，一次核价也要把二手状态写进建议。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        f"耕升 GeForce RTX 3060 12GB 追风 电竞显卡 {wording}", None,
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    (choice,) = result.choices
    assert choice.condition == "used"
    # 二手状态直接写进下单建议，不能只说「页面未写明新旧状态」。
    assert "商品为二手" in result.next_action


@pytest.mark.parametrize("wording", ["9成新", "95新", "99新"])
def test_used_condition_wording_satisfies_a_used_request(wording) -> None:
    """采购条件写二手时，成色写法的标题同样能一次核出可下单报价。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        f"耕升 GeForce RTX 3060 12GB 追风 电竞显卡 {wording}", "used",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert result.choices[0].condition == "used"


@pytest.mark.parametrize("wording", ["9成新", "95新", "99新"])
def test_used_condition_wording_rejects_a_new_request(wording) -> None:
    """成色写法的二手显卡不能留在待确认，要直接写明页面原文与采购条件不符。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        f"耕升 GeForce RTX 3060 12GB 追风 电竞显卡 {wording}", "new",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    excluded = []
    verified, result = classify_purchase([product], request, excluded)

    assert not verified and not result.pending
    (item,) = excluded
    assert item.reason == "purchase:condition"
    assert item.evidence_reasons["condition"] == (
        f"详情页标注商品为二手（原文「{wording}」），与采购条件「全新」不符"
    )


def test_a_pulled_graphics_card_marker_confirms_the_used_condition() -> None:
    """「拆机显卡」是拆自整机的二手件，采购条件写二手时一次核价即可下单。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "RTX3060 12G 拆机显卡 台式机 独立显卡", "used",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert result.choices[0].condition == "used"


def test_a_dismantling_tool_title_keeps_the_new_condition() -> None:
    """「拆机工具」是工具类商品名，不能据此把全新商品判成二手。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "拆机工具套装 螺丝刀 全新 RTX3060 12G 显卡", "new",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert result.choices[0].condition == "new"


def test_a_mining_card_marker_confirms_the_used_condition() -> None:
    """标题直写「矿卡」时按二手核实，二手采购条件也能一次给出可下单建议。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "RTX3060 12G 显卡 矿卡 拆机 台式机", "used",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert result.choices[0].condition == "used"


def test_a_rejected_mining_card_phrase_keeps_the_new_condition() -> None:
    """「拒绝矿卡」是卖点说明，不能因为出现「矿卡」把全新显卡判成二手。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "映众 RTX3060 12G 黑金至尊 显卡 全新 拒绝矿卡", "new",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert result.choices[0].condition == "new"


def test_a_negated_mining_card_marker_keeps_the_new_condition() -> None:
    """「非矿卡」是否定写法，不能把全新显卡判成二手。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "非矿卡 全新 RTX3060 12G 显卡 台式机", "new",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert result.choices[0].condition == "new"


def test_an_unsealed_marker_confirms_a_new_condition() -> None:
    """标题写「全新未拆封」时按全新核实，无需再让用户去详情页确认。"""
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "映众 RTX3060 12G 黑金至尊 显卡 全新未拆封", "new",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert result.choices[0].condition == "new"


def test_a_page_condition_field_reaches_the_choice_without_a_request() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _condition_probe(
        "梅捷 RTX3060 12G 焱龙", None, field="new",
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified, (result.pending, result.next_action)
    assert result.choices[0].condition == "new"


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


def test_over_budget_offer_explains_observed_and_allowed_totals() -> None:
    from services.recommendation import classify_purchase

    product = Product(
        platform="taobao",
        title="超预算报价",
        actual_price=12,
        product_url="https://example.com/item",
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
            for key in ("identity", "sku", "stock", "delivery", "link", "total")
        },
    )

    excluded = []
    verified, result = classify_purchase(
        [product], PurchaseRequirements(max_total=10), excluded
    )

    assert not verified and result.status == "empty"
    (item,) = excluded
    assert item.reason == "purchase:budget"
    assert "12.00" in item.evidence_reasons["budget"]
    assert "purchase.max_total" in result.next_action


def test_empty_budget_hint_names_the_lowest_verified_total() -> None:
    """全部超预算时，空结果直接给出已核实的最低总价，按它调预算即可下单。"""
    from services.recommendation import classify_purchase

    def offer(title: str, price: float) -> Product:
        return Product(
            platform="taobao",
            title=title,
            actual_price=price,
            product_url="https://example.com/item",
            purchase_evidence={
                key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
                for key in ("identity", "sku", "stock", "delivery", "link", "total")
            },
        )

    excluded = []
    verified, result = classify_purchase(
        [offer("超预算一", 15), offer("超预算二", 12)],
        PurchaseRequirements(max_total=10),
        excluded,
    )

    assert not verified and result.status == "empty"
    assert result.budget_floor == 12
    assert "已核实最低总价 ¥12.00" in result.next_action
    assert "12.00 或以上" in result.next_action
    assert "可提高 purchase.max_total 后重试" not in result.next_action


def test_budget_floor_ignores_offers_waiting_for_a_discount() -> None:
    """待确认优惠价的候选没有被排除，不能把它当成需要提高预算的下限。"""
    from models.recommendation import PurchasePriceBreakdown
    from services.recommendation import classify_purchase

    evidence = {
        key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
        for key in ("identity", "sku", "stock", "delivery", "link", "total")
    }
    discounted = Product(
        platform="taobao",
        title="优惠待确认",
        actual_price=20,
        product_url="https://example.com/item",
        purchase_evidence=evidence,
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
    too_expensive = Product(
        platform="taobao",
        title="只超预算",
        actual_price=30,
        product_url="https://example.com/item",
        purchase_evidence=evidence,
    )

    excluded = []
    verified, result = classify_purchase(
        [discounted, too_expensive], PurchaseRequirements(max_total=12), excluded
    )

    assert not verified
    assert [item.reason for item in excluded] == ["purchase:budget"]
    assert result.budget_floor == 30


def test_empty_result_names_the_other_reasons_in_one_go() -> None:
    """首条建议之外仍要列出其余排除原因，避免下一轮才发现另一个缺口。"""
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    action = result_next_action(
        "empty",
        [],
        [
            ExcludedItem(reason="purchase:budget"),
            ExcludedItem(reason="purchase:stock"),
            ExcludedItem(reason="purchase:service:七天无理由"),
        ],
        budget_floor=120,
    )

    assert "purchase.max_total" in action and "120.00" in action
    assert "库存不足" in action
    assert "不支持「七天无理由」" in action
    assert "同时还有候选" in action
    single = result_next_action("empty", [], [ExcludedItem(reason="purchase:stock")])
    assert "同时还有候选" not in single


def test_empty_result_keeps_each_actionable_limit_when_reasons_differ() -> None:
    """缺货与超预算分属不同候选时，两个可成交数值都要给出，不能只留第一项。"""
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    request = PurchaseRequirements(quantity=2, unit="张")
    stock_first = result_next_action(
        "empty",
        [],
        [ExcludedItem(reason="purchase:stock"), ExcludedItem(reason="purchase:budget")],
        request=request,
        budget_floor=1200.0,
    )
    assert "可减少 purchase.quantity" in stock_first, stock_first
    assert "purchase.max_total" in stock_first and "1200.00" in stock_first, stock_first
    # 已给出具体预算数值，不再用同一原因的短标签重复一次。
    assert "同时还有候选因超出预算未通过" not in stock_first, stock_first

    budget_first = result_next_action(
        "empty",
        [],
        [ExcludedItem(reason="purchase:budget"), ExcludedItem(reason="purchase:stock")],
        request=request,
        stock_limit=1.0,
    )
    assert "最多可购 1 张" in budget_first, budget_first
    assert "purchase.quantity" in budget_first, budget_first
    assert "同时还有候选因库存不足未通过" not in budget_first, budget_first


def test_direct_verification_hint_never_points_back_at_itself() -> None:
    """verifyPrice 只核一个链接，提示不能再让调用方重新检索卡片或再调 verifyPrice。"""
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    for reason in ("purchase:identity", "purchase:link", "purchase:missing_title_terms"):
        direct = result_next_action(
            "empty", [], [ExcludedItem(reason=reason)], direct_verify=True
        )
        assert "verifyPrice" not in direct, direct
        assert "重新检索" not in direct, direct
        searched = result_next_action("empty", [], [ExcludedItem(reason=reason)])
        assert searched != direct
    assert "核对链接" in result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:identity")], direct_verify=True
    )


def test_direct_verification_empty_hints_stay_on_the_same_link() -> None:
    """直链核价只有一个链接，空结果提示不能建议换关键词或改用链接复核。"""
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    delivery = result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:delivery")],
        request=PurchaseRequirements(region="香港特别行政区"), direct_verify=True,
    )
    assert "关键词" not in delivery, delivery
    assert "purchase.region" in delivery and "重新核价" in delivery

    missing_region = result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:delivery")],
        request=PurchaseRequirements(), direct_verify=True,
    )
    assert "补充 purchase.region" in missing_region, missing_region
    assert "关键词" not in missing_region

    quantity = result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:quantity")],
        request=PurchaseRequirements(unit="张"), direct_verify=True,
    )
    assert "改用链接复核" not in quantity, quantity
    assert "省略 purchase.unit" in quantity, quantity
    searched = result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:quantity")],
        request=PurchaseRequirements(unit="张"),
    )
    assert "候选" in searched and searched != quantity


def test_direct_verification_empty_hints_never_speak_of_other_candidates() -> None:
    """verifyPrice 只核一个链接，空结果不能用「候选」这类多候选措辞。"""
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    request = PurchaseRequirements(service_tags=["七天无理由"])
    for reason in (
        "purchase:sku",
        "purchase:condition",
        "purchase:promotion_eligibility",
        "purchase:service:七天无理由",
    ):
        direct = result_next_action(
            "empty", [], [ExcludedItem(reason=reason)],
            request=request, direct_verify=True,
        ) or ""
        body = direct.split("没有可下单候选：", 1)[-1]
        assert "候选" not in body, body
        assert "重新核价" in body, body
        searched = result_next_action(
            "empty", [], [ExcludedItem(reason=reason)], request=request,
        ) or ""
        assert "候选" in searched, searched


def test_resume_pending_only_points_at_verify_price_when_a_link_exists() -> None:
    """续采前未核完的候选：有链接才提 verifyPrice，没有链接只说明重新检索。"""
    from services.recommendation import classify_purchase

    saved = Product(
        platform="taobao",
        title="映众RTX3060 12G 显卡",
        product_id="1",
        specifications={"verification_stage": "resume_pending"},
    )
    _, result = classify_purchase([saved], PurchaseRequirements(), [])
    action = result.pending[0].next_action or ""
    assert "续采不会重新打开已保存的卡片" in action
    assert "verifyPrice" not in action, action
    assert "重新检索" in action, action

    linked = saved.model_copy(
        update={"product_url": "https://item.taobao.com/item.htm?id=1"}
    )
    _, result = classify_purchase([linked], PurchaseRequirements(), [])
    action = result.pending[0].next_action or ""
    assert "verifyPrice" in action, action
    assert "有商品链接时" not in action, action


def test_budget_stages_without_a_link_drop_the_verify_price_clause() -> None:
    """无链接候选的预算类阶段不再建议调用 verifyPrice，只留可执行的重新检索。"""
    from services.recommendation import classify_purchase

    cases = (
        ("not_attempted", "提高核价预算"),
        ("verify_budget", "verify_limit"),
        ("verify_page_budget", "purchase.verify_per_page"),
        ("time_budget", "timeout_seconds"),
    )
    for stage, needle in cases:
        product = Product(
            platform="taobao",
            title="映众RTX3060 12G 黑金至尊 显卡",
            product_id="1",
            actual_price=2639,
            specifications={"verification_stage": stage},
        )
        _, result = classify_purchase(
            [product],
            PurchaseRequirements(quantity=1, unit="张", region="浙江 杭州"),
            [],
        )
        action = result.pending[0].next_action or ""
        assert needle in action, (stage, action)
        assert "verifyPrice" not in action, (stage, action)
        assert "重新检索" in action, (stage, action)


def test_quantity_advice_ignores_offers_that_are_also_over_budget() -> None:
    """同时超预算的缺货候选，调低采购量仍买不到，不能把它的件数当成可执行建议。"""
    from services.recommendation import classify_purchase

    evidence = _confirmed_purchase_evidence(
        "identity", "sku", "delivery", "link", "total"
    )
    evidence["stock"] = PurchaseEvidence(
        status="rejected", checked_at=now_cn(),
        reason="详情页显示目标规格库存 3 件，少于一次购买所需 4 件",
    )
    product = Product(
        platform="taobao",
        title="缺货又超预算",
        actual_price=120,
        product_url="https://item.taobao.com/item.htm?id=1",
        purchase_evidence=evidence,
        specifications={"observed_stock": 3},
    )

    excluded = []
    verified, result = classify_purchase(
        [product], PurchaseRequirements(quantity=4, max_total=100), excluded
    )

    assert not verified
    assert excluded[0].reason == "purchase:stock,budget"
    assert result.stock_limit is None and result.budget_floor is None
    action = result.next_action
    assert "最多可购 3 件" not in action
    assert "超出预算" in action
    # 两个缺口都在同一个候选上，单独调哪一项都成交不了，直接给同时调整的动作。
    assert "同时调整 purchase.quantity 与 purchase.max_total" in action


def test_quantity_and_budget_limits_only_count_single_gap_offers() -> None:
    """可执行的采购量与预算只取「只差这一项」的候选，混合缺口给不出可下单数值。"""
    from services.recommendation import classify_purchase

    mixed_evidence = _confirmed_purchase_evidence(
        "identity", "sku", "delivery", "link", "total"
    )
    mixed_evidence["stock"] = PurchaseEvidence(
        status="rejected", checked_at=now_cn(),
        reason="详情页显示目标规格库存 3 件，少于一次购买所需 4 件",
    )
    mixed = Product(
        platform="taobao",
        title="缺货又超预算",
        actual_price=11,
        product_url="https://item.taobao.com/item.htm?id=1",
        purchase_evidence=mixed_evidence,
        specifications={"observed_stock": 3},
    )
    over_budget = Product(
        platform="taobao",
        title="只超预算",
        actual_price=15,
        product_url="https://item.taobao.com/item.htm?id=2",
        purchase_evidence=_confirmed_purchase_evidence(
            "identity", "sku", "stock", "delivery", "link", "total"
        ),
    )

    excluded = []
    verified, result = classify_purchase(
        [mixed, over_budget], PurchaseRequirements(quantity=4, max_total=10), excluded
    )

    assert not verified
    assert sorted(item.reason for item in excluded) == [
        "purchase:budget", "purchase:stock,budget",
    ]
    assert result.budget_floor == 15
    assert result.stock_limit is None
    # 还有只超预算的候选，单独调高预算就能成交，不能用「必须同时调整」的措辞。
    assert "同时调整 purchase.quantity 与 purchase.max_total" not in result.next_action
    assert "purchase.max_total 调整为 15.00" in result.next_action


def test_order_instruction_never_prints_a_missing_package_count() -> None:
    """价格构成缺失时也要写出一句能照做的动作，不能出现「购买 None 件」。"""
    from models.result import PurchaseChoice
    from services.recommendation import _order_instruction

    choice = PurchaseChoice(
        rank=1, role="lowest_verified_price", total=2639.0,
        platform="taobao", shop_name="映众官方旗舰店",
    )
    action = _order_instruction(choice)

    assert "购买 1 件" in action
    assert "None" not in action


def test_stock_action_quotes_the_purchase_unit_when_the_page_sells_fewer() -> None:
    """可购数量按 purchase.unit 换算过，建议里的数量也要用同一单位。"""
    from models.recommendation import PurchaseRequirements
    from services.recommendation import _stock_action

    product = Product(platform="taobao", title="映众RTX3060 12G 黑金至尊")
    product.specifications["observed_stock"] = 2
    product.purchase_evidence["stock"] = PurchaseEvidence(status="unknown", checked_at=now_cn())

    action = _stock_action(PurchaseRequirements(quantity=3, unit="张"), product)

    assert "最多可购 2 张" in action
    assert "调整为 2 张" in action
    assert "2 件" not in action


def test_empty_purchase_advice_names_the_unconfirmed_service_tag() -> None:
    """售后条件是用户要求时，空结果要直接说明哪个条件没被确认。"""
    from models.recommendation import PurchaseRequirements
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    action = result_next_action(
        "empty",
        [],
        [ExcludedItem(reason="purchase:service:三年质保")],
        request=PurchaseRequirements(service_tags=["三年质保"]),
    ) or ""

    assert "「三年质保」" in action
    assert "移除该售后条件" in action
    assert "可调整采购条件后重试" not in action


def test_pending_summary_also_names_the_rejected_candidates() -> None:
    """有候选待确认时，被排除的报价也要说明原因，避免只看待确认项漏掉其余报价。"""
    from models.result import ExcludedItem, PurchaseCandidate
    from services.recommendation import result_next_action

    pending = [
        PurchaseCandidate(
            product=Product(platform="taobao", title="待确认"), next_action="确认运费后重试"
        )
    ]
    action = result_next_action(
        "pending",
        pending,
        [
            ExcludedItem(reason="purchase:budget"),
            ExcludedItem(reason="purchase:stock"),
            ExcludedItem(reason="price_above_max"),
            ExcludedItem(reason="weight_mismatch"),
        ],
    )

    assert "1 个候选待确认" in action
    assert "另有 2 个候选已排除" in action
    assert "超出预算" in action and "库存不足" in action
    # 被本地 filters 挡掉的候选也要在待确认说明里露出来。
    assert "另有候选未通过本地筛选（价格高于上限、重量不符）" in action
    assert "price_above_max" not in action
    assert result_next_action("pending", pending, []) == "1 个候选待确认：确认运费后重试"


def test_pending_summary_keeps_numeric_retry_and_drops_repeated_labels() -> None:
    """待确认说明里，已给出数值的排除原因不再用短标签重复，数值排在标签之前。"""
    from models.result import ExcludedItem, PurchaseCandidate
    from services.recommendation import result_next_action

    pending = [
        PurchaseCandidate(
            product=Product(platform="taobao", title="待确认"), next_action="确认运费后重试"
        )
    ]
    action = result_next_action(
        "pending",
        pending,
        [
            ExcludedItem(reason="purchase:stock"),
            ExcludedItem(reason="purchase:budget"),
            ExcludedItem(reason="purchase:sku"),
        ],
        request=PurchaseRequirements(quantity=2, unit="张"),
        stock_limit=1.0,
        budget_floor=120.0,
    )

    assert "最多可购 1 张" in action and "purchase.quantity" in action, action
    assert "purchase.max_total" in action and "120.00" in action, action
    assert "另有 3 个候选已排除：规格不符" in action, action
    assert action.index("最多可购 1 张") < action.index("候选已排除"), action


def test_empty_purchase_advice_names_the_local_filter_reasons() -> None:
    """候选被本地 filters 挡掉时，空结果要说明筛除原因，不能报成未扫描到商品。"""
    from models.result import ExcludedItem
    from services.recommendation import result_next_action

    action = result_next_action(
        "empty",
        [],
        [
            ExcludedItem(reason="quantity_below_min"),
            ExcludedItem(reason="brand_mismatch"),
            ExcludedItem(reason="price_above_max"),
        ],
    ) or ""

    assert "本地筛选" in action
    assert "数量低于下限" in action and "品牌不符" in action
    assert "价格高于上限" in action
    assert "未扫描到匹配商品" not in action


def test_coverage_action_names_platforms_in_app_language() -> None:
    """平台未完成检索时用 App 名称说明，和下单动作里的平台写法保持一致。"""
    from models.result import PurchaseCoverage
    from services.recommendation import result_next_action

    coverage = {
        "taobao": PurchaseCoverage(scanned=1, stop_reason="manual_required"),
        "jd": PurchaseCoverage(scanned=1, stop_reason="manual_required"),
        "pdd": PurchaseCoverage(scanned=1, stop_reason="time_budget"),
    }
    action = result_next_action("empty", [], [], coverage=coverage) or ""

    assert "淘宝、京东：需人工完成平台验证，完成后调用 resumeSearch 续采" in action
    assert "拼多多：因时间预算用完未完成检索" in action
    assert "taobao" not in action and "jd" not in action


def test_verified_advice_reports_a_platform_that_failed() -> None:
    """有平台检索失败时不能只给下单动作，否则会把部分覆盖当成全平台比价。"""
    from models.result import PurchaseCoverage
    from services.recommendation import result_next_action

    coverage = {
        "taobao": PurchaseCoverage(scanned=1, stop_reason="limit"),
        "jd": PurchaseCoverage(stop_reason="failed"),
    }
    action = result_next_action("verified", [], [], coverage=coverage) or ""

    assert "京东：检索失败" in action
    assert "verifyPrice" in action


def test_verified_advice_reports_the_scan_cap() -> None:
    """扫到数量或页数上限就收尾时，下单建议要说明可能还有更便宜的候选。"""
    from models.result import PurchaseCoverage
    from services.recommendation import result_next_action

    capped = result_next_action(
        "verified", [], [],
        coverage={"taobao": PurchaseCoverage(scanned=50, stop_reason="limit")},
    ) or ""
    assert "淘宝：检索已按 scan_limit 商品数量上限结束" in capped
    assert "purchase.scan_limit" in capped

    paged = result_next_action(
        "verified", [], [],
        coverage={"jd": PurchaseCoverage(scanned=30, stop_reason="max_pages")},
    ) or ""
    assert "京东：检索已按页数上限结束" in paged
    assert "purchase.max_pages" in paged

    # 已扫完所有结果时不再补扫描上限的提示，避免每条建议都带一句无用说明。
    assert result_next_action(
        "verified", [], [],
        coverage={"taobao": PurchaseCoverage(scanned=3, stop_reason="no_more")},
    ) is None


def test_verified_advice_reports_candidates_left_unverified_by_the_verify_budget() -> None:
    """核价次数用完时，「最低已核实价」不代表扫到的全部候选，必须说明。"""
    from models.result import PurchaseCoverage
    from services.recommendation import result_next_action

    coverage = {
        "taobao": PurchaseCoverage(
            scanned=6, verify_attempts=2, stop_reason="no_more", verify_budget_exhausted=True
        )
    }
    action = result_next_action("verified", [], [], coverage=coverage) or ""

    assert "另有候选因核价次数用完未核价" in action
    assert "verify_limit" in action


def test_result_next_action_summarizes_pending_and_omits_it_when_verified() -> None:
    from models.result import ExcludedItem, PurchaseCandidate
    from services.recommendation import result_next_action

    pending = [
        PurchaseCandidate(
            product=Product(platform="taobao", title="待确认一"),
            next_action="确认目标地区运费后重试",
        ),
        PurchaseCandidate(
            product=Product(platform="taobao", title="待确认二"),
            next_action="确认目标地区运费后重试",
        ),
    ]

    assert (
        result_next_action("pending", pending, [])
        == "2 个候选均待确认：确认目标地区运费后重试"
    )
    orphan = [pending[0].model_copy(update={"next_action": None})]
    orphan_summary = result_next_action("pending", orphan, [])
    assert "next_action" not in orphan_summary
    assert "checks" in orphan_summary
    assert "next_action 与 checks" in result_next_action(
        "pending", [pending[0], *orphan], []
    )
    assert result_next_action("verified", [], []) is None
    assert "scan_limit" in result_next_action("empty", [], [])
    assert "「七天无理由」" in result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:service:七天无理由")]
    )
    assert "优惠资格" in result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:promotion_eligibility")]
    )
    assert "purchase.quantity" in result_next_action(
        "empty", [], [ExcludedItem(reason="purchase:stock")]
    )
    assert result_next_action("empty", [], [], choices_omitted=2) == (
        "已核实 2 个可下单报价，但因 limit 未展示；提高 limit 后可获取"
    )
    assert "已核实 2 个可下单报价" in result_next_action(
        "pending", pending, [], choices_omitted=2
    )
    assert "已核实 1 个可下单报价" in result_next_action(
        "verified", [], [], choices_omitted=1
    )
    verified_hidden = result_next_action("verified", [], [], omitted=2, choices_omitted=1)
    assert "已核实 1 个可下单报价" in verified_hidden
    assert "另有 2 个待确认项因 limit 未展示" in verified_hidden
    empty_hidden = result_next_action("empty", [], [], omitted=2, choices_omitted=1)
    assert "已核实 1 个可下单报价" in empty_hidden
    assert "已扫描到 2 个待确认候选" in empty_hidden


def test_pending_advice_names_the_purchasable_quantity_of_a_short_stock() -> None:
    """只有待确认项时，库存不足的报价也要给出可直接重试的采购量。"""
    from models.result import ExcludedItem, PurchaseCandidate
    from services.recommendation import result_next_action

    pending = [
        PurchaseCandidate(
            product=Product(platform="taobao", title="待确认一"),
            next_action="确认目标地区运费后重试",
        )
    ]
    action = result_next_action(
        "pending",
        pending,
        [ExcludedItem(reason="purchase:stock")],
        request=PurchaseRequirements(unit="张", quantity=3),
        stock_limit=2,
    )
    assert action.startswith("1 个候选待确认：确认目标地区运费后重试")
    assert "另有候选页面最多可购 2 张" in action
    assert "可将 purchase.quantity 调整为 2 张后重试" in action


def test_pending_advice_names_the_budget_floor_of_a_rejected_offer() -> None:
    """只有待确认项时，只差预算的已核实总价也要给出可调整到的数值。"""
    from models.result import ExcludedItem, PurchaseCandidate
    from services.recommendation import result_next_action

    action = result_next_action(
        "pending",
        [
            PurchaseCandidate(
                product=Product(platform="taobao", title="待确认一"),
                next_action="确认目标地区运费后重试",
            )
        ],
        [ExcludedItem(reason="purchase:budget")],
        budget_floor=2639.0,
    )
    assert "另有已核实总价 ¥2639.00 的候选超出预算" in action
    assert "可将 purchase.max_total 调整为 2639.00 或以上后重试" in action


def test_result_next_action_names_blocked_platform_coverage() -> None:
    from models.result import ExcludedItem, PurchaseCoverage
    from services.recommendation import result_next_action

    assert "timeout_seconds" in result_next_action(
        "empty", [], [], coverage={"taobao": PurchaseCoverage(stop_reason="time_budget")}
    )
    assert "resumeSearch" in result_next_action(
        "empty", [], [], coverage={"taobao": PurchaseCoverage(stop_reason="paused")}
    )
    assert "resumeSearch" in result_next_action(
        "empty", [], [], coverage={"taobao": PurchaseCoverage(stop_reason="manual_required")}
    )
    assert "适配器" in result_next_action(
        "empty", [], [], coverage={"jd": PurchaseCoverage(stop_reason="adapter_not_registered")}
    )
    assert "scan_limit" in result_next_action(
        "empty", [], [], coverage={"taobao": PurchaseCoverage(stop_reason="limit")}
    )
    combined = result_next_action(
        "empty",
        [],
        [ExcludedItem(reason="purchase:budget")],
        coverage={"jd": PurchaseCoverage(stop_reason="time_budget")},
    )
    assert "purchase.max_total" in combined and "timeout_seconds" in combined


def test_affordable_conditional_price_names_the_promotion_to_confirm() -> None:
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

    _, result = classify_purchase([product], PurchaseRequirements(max_total=12), [])

    (candidate,) = result.pending
    assert candidate.missing == ["promotion_eligibility"]
    assert "会员价" in candidate.checks["promotion_eligibility"]
    assert "10.00" in candidate.checks["promotion_eligibility"]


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


def test_purchase_parser_reads_the_selected_sku_stock_count() -> None:
    from adapters.taobao import TaobaoAdapter
    from core.ui_tree import parse_ui_tree
    from services.sku_parser import SkuParser
    from tests.helpers import load_fixture

    parser = SkuParser(TaobaoAdapter.profile)
    xml = load_fixture("taobao_detail.xml").replace(
        "</hierarchy>",
        '<node text="库存：2件" resource-id="com.taobao.taobao:id/sku_stock"'
        ' bounds="[0,930][10,940]" /></hierarchy>',
    )
    (sku,) = parser.parse(parse_ui_tree(xml), strict=True)[0]
    assert (sku.available, sku.stock_count) == (True, 2)

    conflicting = load_fixture("taobao_detail.xml").replace(
        "</hierarchy>",
        '<node text="库存：2件" resource-id="com.taobao.taobao:id/sku_stock"'
        ' bounds="[0,930][10,940]" />'
        '<node text="库存：5件" resource-id="com.taobao.taobao:id/sku_stock"'
        ' bounds="[0,950][10,960]" /></hierarchy>',
    )
    (sku,) = parser.parse(parse_ui_tree(conflicting), strict=True)[0]
    assert (sku.available, sku.stock_count) == (True, None)


@pytest.mark.parametrize(
    ("package_label", "target_unit", "expected"),
    [
        ("500g", "kg", "1/2"),
        ("1.5L", "毫升", "1500"),
        ("500张", "张", "500"),
        ("500张×3包", "张", "1500"),
        ("500张×3包", "包", "3"),
        ("3包×500张", "张", "1500"),
        ("2×500g", "kg", "1"),
        ("500g×3", "g", "1500"),
        ("５００ｇ×３包", "g", "1500"),
        ("５００ｍｌ", "毫升", "500"),
        ("500张×0包", "张", None),
        ("500ml", "kg", None),
        ("2斤", "kg", "1"),
        ("500g", "斤", "1"),
        ("500g", "ＫＧ", "1/2"),
        ("1.5米", "厘米", "150"),
        ("200厘米", "米", "2"),
        ("1.5公分", "毫米", "15"),
        ("1两", "g", "50"),
        ("2市斤", "kg", "1"),
        ("500g/袋", "kg", "1/2"),
        ("500张/包", "张", "500"),
        ("500张/包", "包", "1"),
        ("1.5L/瓶", "毫升", "1500"),
        ("1.5L/瓶", "瓶", "1"),
        ("500张/包×3包", "张", "1500"),
        ("500张/包×3包", "包", "3"),
        ("500张／包＊3", "张", "1500"),
        ("3包×500张/包", "张", "1500"),
        ("3包×500张/包", "包", "3"),
        ("500张/包×1包", "张", "500"),
        ("500张/包×1包", "包", "1"),
        ("500张/包×0包", "张", None),
        ("500张/盒×3包", "张", None),
        ("3箱×500张/包", "张", None),
        ("500张×20包/箱", "张", "10000"),
        ("500张×20包/箱", "包", "20"),
        ("500张×20包/箱", "箱", "1"),
        ("500张×0包/箱", "张", None),
        ("500张×20张/箱", "张", None),
        ("500ml/瓶×12瓶/箱", "毫升", "6000"),
        ("500ml/瓶×12瓶/箱", "瓶", "12"),
        ("500ml/瓶×12瓶/箱", "箱", "1"),
        ("500ml/盒×12瓶/箱", "瓶", None),
        ("500张/包 20包/箱", "张", "10000"),
        ("500张/包 20包/箱", "包", "20"),
        ("500张/包 20包/箱", "箱", "1"),
        ("500张/包 20袋/箱", "包", "20"),
        ("2.5kg/袋(5斤)", "g", "2500"),
        ("2.5kg/袋(5斤)", "袋", "1"),
        ("5斤装（2.5kg）", "g", "2500"),
        ("500g/袋(500g)", "g", "500"),
        ("500g/袋(2袋)", "g", "1000"),
        ("100抽×3包×24提", "抽", "7200"),
        ("100抽×3包×24提", "包", "72"),
        ("100抽×3包×24提", "提", "24"),
        ("500ml×12瓶（整箱）", "箱", "1"),
        ("500ml×12瓶(整箱装)", "瓶", "12"),
        ("500g×2袋 共2袋", "g", "1000"),
        ("500g×2袋 共3袋", "g", None),
        ("500张 20包/箱", "张", "10000"),
        ("500张 20包/箱", "包", "20"),
        ("500张 20包/箱", "箱", "1"),
        ("2袋×500g×3箱", "g", "3000"),
        ("2袋×500g×3箱", "箱", "3"),
        ("3箱×2袋×500g", "箱", "3"),
        ("3箱×500g×2袋", "g", "3000"),
        ("500ml；12瓶/箱", "毫升", "6000"),
        ("500ml;12瓶", "瓶", "12"),
        ("500ml，12瓶/箱", "箱", "1"),
        ("500g×2袋，共1kg", "g", "1000"),
        ("500g×2袋，共1.2kg", "g", None),
        ("500ml×12瓶（2箱）", "毫升", "12000"),
        ("500ml×12瓶（2箱）", "箱", "2"),
        ("500g 2袋 12盒", "g", "12000"),
        ("500g 2袋 12盒", "袋", "24"),
        ("500g 2袋 12盒", "盒", "12"),
        ("1件 6瓶 500g", "g", "3000"),
        ("1件 6瓶 500g", "瓶", "6"),
        ("500ml/瓶×12瓶/箱（整箱）", "毫升", "6000"),
        ("500ml/瓶×12瓶/箱（整箱）", "瓶", "12"),
        ("500ml/瓶×12瓶/箱（整箱）", "箱", "1"),
        ("1件12瓶500ml", "毫升", "6000"),
        ("1件12瓶500ml", "瓶", "12"),
        ("1件12瓶500ml", "件", "1"),
        ("12瓶500ml/箱", "毫升", "6000"),
        ("12瓶500ml/箱", "瓶", "12"),
        ("12瓶500ml/箱", "箱", "1"),
        ("20包500g/箱", "g", "10000"),
        ("500g×12瓶/箱 2箱", "g", "12000"),
        ("500g×12瓶/箱 2箱", "瓶", "24"),
        ("500g×12瓶/箱 2箱", "箱", "2"),
        ("500ml×12瓶/箱×2箱", "毫升", "12000"),
        ("500ml×12瓶/箱×2箱", "瓶", "24"),
        ("500ml×12瓶/箱×2箱", "箱", "2"),
        ("500g×12袋/整箱", "g", "6000"),
        ("500g×12袋/整箱", "箱", "1"),
        ("500g×12袋/整箱装", "箱", "1"),
        ("500g×12袋 共6000g", "g", "6000"),
        ("500g×12袋 共6kg", "g", "6000"),
        ("500g×12袋 共5kg", "g", None),
        ("500g×2袋 12盒/箱", "g", "12000"),
        ("500g×2袋 12盒/箱", "袋", "24"),
        ("500g×2袋 12盒/箱", "箱", "1"),
        ("500g×2袋 12盒/箱", "盒", "12"),
        ("500g×2袋×6提/箱", "g", "6000"),
        ("500g×2袋×6提/箱", "袋", "12"),
        ("500g×2袋×6提/箱", "提", "6"),
        ("500g×2袋×6提/箱", "箱", "1"),
        ("500g×2袋（6提/箱）", "g", "6000"),
        ("500g×2袋（6提/箱）", "箱", "1"),
        ("500g×2袋装×3箱", "g", "3000"),
        ("500g×2袋装×3箱", "袋", "6"),
        ("500g×2袋装×3箱", "箱", "3"),
        ("净含量500g×12袋/箱", "g", "6000"),
        ("500g×2袋*整箱", "g", "1000"),
        ("500g×2袋*整箱", "箱", "1"),
        ("500ml/12瓶/箱", "毫升", "6000"),
        ("500ml/12瓶/箱", "瓶", "12"),
        ("500ml/12瓶/箱", "箱", "1"),
        ("500张/20包/箱", "张", "10000"),
        ("500张/20包/箱", "包", "20"),
        ("500张/20包/箱", "箱", "1"),
        ("12袋/箱×500g", "g", "6000"),
        ("12袋/箱×500g", "袋", "12"),
        ("12袋/箱×500g", "箱", "1"),
        ("12瓶/箱*500ml", "毫升", "6000"),
        ("12瓶/箱*500ml", "瓶", "12"),
        ("500g/袋/箱", "g", None),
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


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"数量": "500张", "包装": "3包"}, "张", "1500"),
        ({"数量": "1件", "净含量": "500g"}, "g", "500"),
        ({"数量": "2件", "净含量": "500g"}, "g", "1000"),
        ({"数量": "1件"}, "件", "1"),
        ({"数量": "500张", "包装": "3包"}, "包", "3"),
        ({"净含量": "500g", "包装": "2袋"}, "g", "1000"),
        ({"包装量": "500g/袋", "包装": "2袋"}, "g", "1000"),
        ({"数量": "500张", "规格": "500张/包"}, "张", "500"),
        ({"规格": "500张/包", "包装": "3包"}, "张", "1500"),
        ({"数量": "500张", "包装": "3包/件"}, "张", "1500"),
        ({"净含量": "500ml", "包装": "12瓶/箱"}, "毫升", "6000"),
        ({"包装": "500g/袋"}, "g", "500"),
        ({"包装": "500ml×2瓶"}, "毫升", "1000"),
        ({"净重": "500g"}, "g", "500"),
        ({"容量": "1.5L"}, "毫升", "1500"),
        ({"包装": "3包"}, "张", None),
        ({"包装": "3包", "装箱": "20箱"}, "张", None),
        ({"规格": "12GB"}, "张", "1"),
        # 「RTX3060 12G」的 12G 是显存容量，不是 12 克；按件采购仍是一份一件。
        ({"规格": "RTX3060 12G 双风扇"}, "张", "1"),
        ({"规格": "华硕RTX3060 12G 显卡"}, "张", "1"),
        ({"规格": "RTX3060 12G 2张装"}, "张", "2"),
        ({"规格": "RTX3060 12G 整箱6张"}, "张", "6"),
        # 其他商品的 G 仍是质量单位。
        ({"规格": "500G"}, "g", "500"),
        ({"规格": "12G"}, "g", "12"),
        # 规格面板只写商品重量时，按件采购仍是一份一件；按重量采购照常换算。
        ({"重量": "1.2kg"}, "张", "1"),
        ({"净重": "1.2kg"}, "袋", "1"),
        ({"重量": "1.2kg"}, "g", "1200"),
        ({"型号": "RTX 3060", "显存": "12GB", "重量": "1.2kg"}, "张", "1"),
        ({"重量": "1.2kg", "规格": "RTX3060 12G 双风扇"}, "张", "1"),
        ({"重量": "1.2kg", "规格": "RTX3060 12G 2张装"}, "张", "2"),
        # 只写长度或尺寸同样只是商品说明，按件采购仍是一份一件；按长度采购照常换算。
        ({"长度": "242mm"}, "张", "1"),
        ({"线长": "1.5m"}, "张", "1"),
        ({"尺寸": "242mm"}, "张", "1"),
        ({"型号": "RTX 3060", "显存": "12GB", "长度": "242mm"}, "张", "1"),
        ({"长度": "5m"}, "米", "5"),
        # 重量或尺寸带约数时仍是商品说明，按件采购仍是一份一件。
        ({"重量": "约1.2kg"}, "张", "1"),
        ({"重量": "1.2kg左右"}, "张", "1"),
        ({"尺寸": "约242mm"}, "张", "1"),
        # 显卡参数里的风扇数、CUDA 核心数是商品参数，不是一份规格的包装件数。
        ({"风扇数量": "2个"}, "张", "1"),
        ({"CUDA核心": "3584个"}, "张", "1"),
        ({"型号": "RTX 3060", "风扇数量": "2个", "重量": "约1.2kg"}, "张", "1"),
        # 完整显卡参数面板混着规格、尺寸与重量时，按张采购仍是一份一张。
        ({
            "品牌": "七彩虹", "型号": "RTX 3060", "显存容量": "12GB", "显存类型": "GDDR6",
            "显存位宽": "192bit", "核心频率": "1320-1777MHz", "输出接口": "HDMI×1 DP×3",
            "供电接口": "8pin", "建议电源": "550W", "风扇数量": "2个",
            "产品尺寸": "242×112×40mm", "重量": "约1.2kg", "质保": "三年",
        }, "张", "1"),
        # 纸巾的层数只是纸张说明，写在抽数前不影响件数。
        ({"规格": "3层100抽×24包"}, "抽", "2400"),
        ({"规格": "3层100抽×24包"}, "包", "24"),
        ({"规格": "3层100抽"}, "抽", "100"),
        # 层数夹在抽数与包数之间时仍只是纸张说明。
        ({"规格": "100抽×3层 24包"}, "抽", "2400"),
        ({"规格": "100抽×3层 24包"}, "包", "24"),
        ({"规格": "100抽×3层×24包"}, "抽", "2400"),
        # 每片重量写在前面时，片数按件数读取，不能少算成一份一件。
        ({"规格": "1.2g×100片"}, "片", "100"),
        ({"规格": "1.2g×100片"}, "g", "120"),
        # 内容量写在包装层上时，按「每层内容量 × 层数」换算，不能按一份一件猜测。
        ({"规格": "100只/卷", "包装": "3卷"}, "卷", "3"),
        ({"规格": "100只/卷", "包装": "3卷"}, "只", "300"),
        ({"规格": "100只/盒", "装箱": "10盒"}, "盒", "10"),
        ({"规格": "100只/盒", "装箱": "10盒"}, "只", "1000"),
        ({"规格": "100只/盒", "装箱": "10盒"}, "箱", "1"),
        ({"净含量": "5L/桶", "装箱": "4桶"}, "桶", "4"),
        ({"净含量": "5L/桶", "装箱": "4桶"}, "L", "20"),
        ({"净含量": "5L/桶", "装箱": "4桶"}, "箱", "1"),
        ({"规格": "250ml", "数量": "100只/包"}, "只", "100"),
        ({"规格": "250ml", "数量": "100只/包"}, "包", "1"),
        # 商品尺寸不是每份件数，不能当作包装量参与换算。
        ({"规格": "45×50cm", "数量": "100只/卷", "包装": "5卷"}, "卷", "5"),
        ({"规格": "45×50cm", "数量": "100只/卷", "包装": "5卷"}, "只", "500"),
        ({"规格": "45×50cm", "数量": "100只/卷", "包装": "5卷"}, "cm", None),
        # 卷是最内层内容量，按提、箱逐层读取。
        ({"规格": "10卷/提", "装箱": "6提"}, "卷", "60"),
        ({"规格": "10卷/提", "装箱": "6提"}, "提", "6"),
        ({"规格": "10卷/提", "装箱": "6提"}, "箱", "1"),
        # 两个件数字段里内层带包装层时按相邻两层衔接读取。
        ({"包装": "12瓶/箱", "装箱": "2箱"}, "瓶", "24"),
        ({"包装": "12瓶/箱", "装箱": "2箱"}, "箱", "2"),
        ({"包装": "2袋/盒", "装箱": "12盒/箱"}, "袋", "24"),
        ({"包装": "2袋/盒", "装箱": "12盒/箱"}, "盒", "12"),
        ({"包装": "2袋/盒", "装箱": "12盒/箱"}, "箱", "1"),
        ({"包装": "10包/提", "装箱": "6提"}, "包", "60"),
        ({"包装": "10包/提", "装箱": "6提"}, "提", "6"),
        # 同一包装量重复标注时只按详细的一处换算。
        ({"净含量": "750ml", "规格": "750ml/瓶", "包装": "2瓶"}, "瓶", "2"),
        ({"净含量": "750ml", "规格": "750ml/瓶", "包装": "2瓶"}, "ml", "1500"),
        # 前缀是尺寸型号时不影响后面的包装量。
        ({"规格": "日用240mm 10片/包", "包装": "8包"}, "片", "80"),
        ({"规格": "日用240mm 10片/包", "包装": "8包"}, "包", "8"),
        ({"规格": "夜用420mm 8片/包", "装箱": "24包"}, "片", "192"),
        # 页面对同一层内容会用不同量词，按同一量词换算。
        ({"规格": "30颗/盒", "包装": "4盒"}, "粒", "120"),
        ({"规格": "30颗/盒", "包装": "4盒"}, "盒", "4"),
        ({"规格": "50×70cm", "数量": "10只"}, "个", "10"),
        # 药品把每片/每粒剂量写在前面、再写整盒件数时，片数按内容件数读取。
        ({"规格": "0.25g×24粒/盒"}, "粒", "24"),
        ({"规格": "0.25g×24粒/盒"}, "g", "6"),
        ({"规格": "0.25g×24粒/盒"}, "盒", "1"),
        ({"规格": "0.5g×36片/盒"}, "片", "36"),
        ({"规格": "0.25g*24粒/盒"}, "粒", "24"),
        ({"规格": "500mg×24粒/盒"}, "mg", "12000"),
        ({"规格": "500mg×24粒/盒"}, "g", "12"),
        # 每片剂量、盒内件数与整箱写在一行时逐层连乘。
        ({"规格": "0.25g×24粒×10盒/箱"}, "粒", "240"),
        ({"规格": "0.25g×24粒×10盒/箱"}, "盒", "10"),
        ({"规格": "0.25g×24粒×10盒/箱"}, "箱", "1"),
        ({"规格": "0.25g×24粒×10盒/箱"}, "g", "60"),
        # 每层都用斜杠写明上下层时，按斜杠关系逐层换算（不只按容器大小排序）。
        ({"规格": "100只/包×6包/提×4提/箱"}, "只", "2400"),
        ({"规格": "100只/包×6包/提×4提/箱"}, "包", "24"),
        ({"规格": "100只/包×6包/提×4提/箱"}, "提", "4"),
        ({"规格": "100只/包×6包/提×4提/箱"}, "箱", "1"),
        ({"规格": "10只/包*6包/提*4提/箱"}, "只", "240"),
        # 容量与多层包装拆成两个字段时，中间层与整箱数都要并进来。
        ({"净含量": "100g", "包装": "10袋/盒×4盒/箱"}, "袋", "40"),
        ({"净含量": "100g", "包装": "10袋/盒×4盒/箱"}, "盒", "4"),
        ({"净含量": "100g", "包装": "10袋/盒×4盒/箱"}, "箱", "1"),
        ({"净含量": "100g", "包装": "10袋/盒×4盒/箱"}, "g", "4000"),
        # 一份规格含多箱时，整箱数写在件数字段末尾也不能丢。
        ({"净含量": "500ml", "包装": "6瓶/箱×2箱"}, "瓶", "12"),
        ({"净含量": "500ml", "包装": "6瓶/箱×2箱"}, "箱", "2"),
        ({"净含量": "500ml", "包装": "6瓶/箱×2箱"}, "毫升", "6000"),
        # 「中包」是包与箱之间的常见中转层，按层换算。
        ({"净含量": "330ml", "装箱": "6罐/中包×4中包/箱"}, "罐", "24"),
        ({"净含量": "330ml", "装箱": "6罐/中包×4中包/箱"}, "中包", "4"),
        ({"净含量": "330ml", "装箱": "6罐/中包×4中包/箱"}, "箱", "1"),
        ({"净含量": "330ml", "装箱": "6罐/中包×4中包/箱"}, "毫升", "7920"),
        # 页面只写「整箱装」时可按箱采购，但箱内件数仍未知。
        ({"净含量": "500g", "包装": "整箱装"}, "箱", "1"),
        ({"净含量": "500g", "包装": "整箱装"}, "袋", None),
        # 整箱说明与每袋容量写在同一格时，箱内袋数同样未知，不能按一袋读取。
        ({"规格": "500g/袋 整箱装"}, "箱", "1"),
        ({"规格": "500g/袋 整箱装"}, "袋", None),
        ({"规格": "500g/袋（整箱）"}, "袋", None),
        # 末尾用「每瓶」复核单件容量，与标注一致时按已标件数读取。
        ({"规格": "500ml×6瓶 每瓶500ml"}, "瓶", "6"),
        ({"规格": "500ml×6瓶 每瓶500ml"}, "毫升", "3000"),
        ({"规格": "500ml×6瓶 每瓶250ml"}, "瓶", None),
        # 箱内件数与每瓶容量分开写时按件数乘容量读取，量词对不上仍待确认。
        ({"规格": "12瓶/箱 每瓶500ml"}, "毫升", "6000"),
        ({"规格": "12瓶/箱 每瓶500ml"}, "瓶", "12"),
        ({"规格": "12瓶/箱 每瓶500ml"}, "箱", "1"),
        ({"规格": "每瓶500ml 12瓶/箱"}, "毫升", "6000"),
        ({"规格": "整箱12瓶 每瓶500ml"}, "毫升", "6000"),
        ({"规格": "24瓶/箱 每瓶500ml 整箱装"}, "毫升", "12000"),
        ({"规格": "12瓶/箱 每袋500g"}, "毫升", None),
        # 「每袋20g 每盒10袋」逐层说明每层内容量，按层连乘。
        ({"规格": "每袋20g 每盒10袋"}, "袋", "10"),
        ({"规格": "每袋20g 每盒10袋"}, "盒", "1"),
        ({"规格": "每袋20g 每盒10袋"}, "克", "200"),
        # 外层总件数写在每层说明之前或中间时，仍按同一组明确层级换算。
        ({"规格": "共2盒 每片500g 每盒3片"}, "克", "3000"),
        ({"规格": "共2盒 每片500g 每盒3片"}, "片", "6"),
        ({"规格": "共2盒 每片500g 每盒3片"}, "盒", "2"),
        ({"规格": "共2盒 每盒3片 每片500g"}, "克", "3000"),
        ({"规格": "共2盒 每盒3片 每片500g"}, "片", "6"),
        ({"规格": "共2盒 每盒3片 每片500g"}, "盒", "2"),
        ({"规格": "每盒3片 共2盒 每片500g"}, "克", "3000"),
        ({"规格": "每盒3片 共2盒 每片500g"}, "片", "6"),
        ({"规格": "每盒3片 共2盒 每片500g"}, "盒", "2"),
        ({"规格": "每片500g 共2盒 每盒3片"}, "克", "3000"),
        ({"规格": "每片500g 共2盒 每盒3片"}, "片", "6"),
        ({"规格": "每片500g 共2盒 每盒3片"}, "盒", "2"),
        ({"规格": "共2盒，每盒3片，每片500g"}, "克", "3000"),
        ({"规格": "共2盒，每盒3片，每片500g"}, "片", "6"),
        ({"规格": "共2盒，每盒3片，每片500g"}, "盒", "2"),
        ({"规格": "每袋500g，每盒2袋，共3盒"}, "克", "3000"),
        ({"规格": "每袋500g，每盒2袋，共3盒"}, "袋", "6"),
        ({"规格": "每袋500g，每盒2袋，共3盒"}, "盒", "3"),
        ({"规格": "共3盒 每盒2袋 每袋500g"}, "克", "3000"),
        ({"规格": "共3盒 每盒2袋 每袋500g"}, "袋", "6"),
        ({"规格": "共3盒 每盒2袋 每袋500g"}, "盒", "3"),
        ({"规格": "共2片 每片500g 每盒3片"}, "片", None),
        ({"规格": "每盒3片 共2片 每片500g"}, "片", None),
        ({"规格": "每盒3片 每片500g 共2片"}, "片", None),
        # 总量与每层含量一致时折算外层件数，前置、中置与单位换算不改变结果。
        ({"规格": "每片500g 每盒3片 共3000g"}, "克", "3000"),
        ({"规格": "每片500g 每盒3片 共3000g"}, "片", "6"),
        ({"规格": "每片500g 每盒3片 共3000g"}, "盒", "2"),
        ({"规格": "共3000g 每片500g 每盒3片"}, "克", "3000"),
        ({"规格": "共3000g 每片500g 每盒3片"}, "片", "6"),
        ({"规格": "共3000g 每片500g 每盒3片"}, "盒", "2"),
        ({"规格": "共3000g 每盒3片 每片500g"}, "克", "3000"),
        ({"规格": "共3000g 每盒3片 每片500g"}, "片", "6"),
        ({"规格": "共3000g 每盒3片 每片500g"}, "盒", "2"),
        ({"规格": "每片500g 共3000g 每盒3片"}, "克", "3000"),
        ({"规格": "每片500g 共3000g 每盒3片"}, "片", "6"),
        ({"规格": "每片500g 共3000g 每盒3片"}, "盒", "2"),
        ({"规格": "每盒3片 共3000g 每片500g"}, "克", "3000"),
        ({"规格": "每盒3片 共3000g 每片500g"}, "片", "6"),
        ({"规格": "每盒3片 共3000g 每片500g"}, "盒", "2"),
        ({"规格": "每片500g，每盒3片，共3000g"}, "克", "3000"),
        ({"规格": "每片500g，每盒3片，共3000g"}, "片", "6"),
        ({"规格": "每片500g，每盒3片，共3000g"}, "盒", "2"),
        ({"规格": "共3kg 每盒3片 每片500g"}, "克", "3000"),
        ({"规格": "共3kg 每盒3片 每片500g"}, "片", "6"),
        ({"规格": "共3kg 每盒3片 每片500g"}, "盒", "2"),
        ({"规格": "每袋500g 每盒2袋 共3kg"}, "克", "3000"),
        ({"规格": "每袋500g 每盒2袋 共3kg"}, "袋", "6"),
        ({"规格": "每袋500g 每盒2袋 共3kg"}, "盒", "3"),
        ({"规格": "共3kg 每盒2袋 每袋500g"}, "克", "3000"),
        ({"规格": "共3kg 每盒2袋 每袋500g"}, "袋", "6"),
        ({"规格": "共3kg 每盒2袋 每袋500g"}, "盒", "3"),
        ({"规格": "共3000ml 每瓶500ml 每盒3瓶"}, "毫升", "3000"),
        ({"规格": "共3000ml 每瓶500ml 每盒3瓶"}, "瓶", "6"),
        ({"规格": "共3000ml 每瓶500ml 每盒3瓶"}, "盒", "2"),
        # 总量不能对应整盒、小于一盒或维度不符时，不从单侧数量猜测报价。
        ({"规格": "共2500g 每片500g 每盒3片"}, "克", None),
        ({"规格": "共2500g 每片500g 每盒3片"}, "片", None),
        ({"规格": "共2500g 每片500g 每盒3片"}, "盒", None),
        ({"规格": "每片500g 共2500g 每盒3片"}, "克", None),
        ({"规格": "每片500g 共2500g 每盒3片"}, "片", None),
        ({"规格": "每片500g 共2500g 每盒3片"}, "盒", None),
        ({"规格": "共1000g 每片500g 每盒3片"}, "盒", None),
        ({"规格": "共3000ml 每片500g 每盒3片"}, "克", None),
        ({"规格": "每片500g 每盒3片 共1500ml"}, "克", None),
        ({"规格": "每袋20g 每盒10袋 每箱6盒"}, "袋", "60"),
        ({"规格": "每袋20g 每盒10袋 每箱6盒"}, "箱", "1"),
        # 三层以盒收尾时同样是完整规格，不需要再补一个外箱才能报价。
        ({"规格": "每片0.25g 每板12片 每盒5板"}, "克", "15"),
        ({"规格": "每片0.25g 每板12片 每盒5板"}, "片", "60"),
        ({"规格": "每片0.25g 每板12片 每盒5板"}, "板", "5"),
        ({"规格": "每片0.25g 每板12片 每盒5板"}, "盒", "1"),
        ({"规格": "每片0.25g 每板12片 每盒5板"}, "箱", None),
        ({"规格": "每盒5板 每板12片 每片0.25g"}, "克", "15"),
        ({"规格": "每盒5板 每板12片 每片0.25g"}, "片", "60"),
        ({"规格": "每盒5板 每板12片 每片0.25g"}, "板", "5"),
        ({"规格": "每盒5板 每板12片 每片0.25g"}, "盒", "1"),
        ({"规格": "每片0.25g，每板12片，每盒5板"}, "克", "15"),
        ({"规格": "每片0.25g，每板12片，每盒5板"}, "片", "60"),
        ({"规格": "每片0.25g，每板12片，每盒5板"}, "板", "5"),
        ({"规格": "每片0.25g，每板12片，每盒5板"}, "盒", "1"),
        ({"规格": "每板12片 每片0.25g 每盒5板"}, "板", "5"),
        ({"规格": "每盒5板 每片0.25g 每板12片"}, "片", "60"),
        ({"规格": "每板12片 每盒5板 每片0.25g"}, "克", "15"),
        ({"规格": "每片0.25g 每盒5板 每板12片"}, "盒", "1"),
        ({"规格": "每板12片 每箱4盒 每片0.25g 每盒5板"}, "板", "20"),
        ({"规格": "每片0.25g 每板12片 每盒5板 共2盒"}, "克", "30"),
        ({"规格": "每片0.25g 每板12片 每盒5板 共2盒"}, "片", "120"),
        ({"规格": "每片0.25g 每板12片 每盒5板 共2盒"}, "板", "10"),
        ({"规格": "每片0.25g 每板12片 每盒5板 共2盒"}, "盒", "2"),
        ({"规格": "共2盒 每片0.25g 每板12片 每盒5板"}, "克", "30"),
        ({"规格": "共2盒 每片0.25g 每板12片 每盒5板"}, "片", "120"),
        ({"规格": "共2盒 每片0.25g 每板12片 每盒5板"}, "板", "10"),
        ({"规格": "共2盒 每片0.25g 每板12片 每盒5板"}, "盒", "2"),
        ({"规格": "每片0.25g 每板12片 共2盒 每盒5板"}, "克", "30"),
        ({"规格": "每片0.25g 每板12片 共2盒 每盒5板"}, "片", "120"),
        ({"规格": "每片0.25g 每板12片 共2盒 每盒5板"}, "板", "10"),
        ({"规格": "每片0.25g 每板12片 共2盒 每盒5板"}, "盒", "2"),
        ({"规格": "每片0.25g 每板12片 每盒5板 共30g"}, "克", "30"),
        ({"规格": "每片0.25g 每板12片 每盒5板 共30g"}, "片", "120"),
        ({"规格": "每片0.25g 每板12片 每盒5板 共30g"}, "板", "10"),
        ({"规格": "每片0.25g 每板12片 每盒5板 共30g"}, "盒", "2"),
        ({"规格": "共30g 每盒5板 每板12片 每片0.25g"}, "克", "30"),
        ({"规格": "共30g 每盒5板 每板12片 每片0.25g"}, "片", "120"),
        ({"规格": "共30g 每盒5板 每板12片 每片0.25g"}, "板", "10"),
        ({"规格": "共30g 每盒5板 每板12片 每片0.25g"}, "盒", "2"),
        # 总片数不是整盒倍数、总量不能整除或相邻层量词不符时继续待确认。
        ({"规格": "每片0.25g 每板12片 每盒5板 共100片"}, "片", None),
        ({"规格": "每片0.25g 每板12片 每盒5板 共100片"}, "盒", None),
        ({"规格": "每片0.25g 每板12片 每盒5板 共25g"}, "克", None),
        ({"规格": "每片0.25g 每板12片 每盒5板 共25g"}, "盒", None),
        ({"规格": "每片0.25g 每板12片 每盒5片"}, "片", None),
        # 四层都逐层写明内容时，按片、板、盒、箱与剂量完整换算。
        ({"规格": "每片0.25g 每板12片 每盒5板 每箱4盒"}, "片", "240"),
        ({"规格": "每片0.25g 每板12片 每盒5板 每箱4盒"}, "板", "20"),
        ({"规格": "每片0.25g 每板12片 每盒5板 每箱4盒"}, "盒", "4"),
        ({"规格": "每片0.25g 每板12片 每盒5板 每箱4盒"}, "箱", "1"),
        ({"规格": "每片0.25g 每板12片 每盒5板 每箱4盒"}, "g", "60"),
        ({"规格": "每箱4盒 每盒5板 每板12片 每片0.25g"}, "片", "240"),
        ({"规格": "每箱4盒 每盒5板 每板12片 每片0.25g"}, "板", "20"),
        ({"规格": "每箱4盒 每盒5板 每板12片 每片0.25g"}, "盒", "4"),
        ({"规格": "每箱4盒 每盒5板 每板12片 每片0.25g"}, "箱", "1"),
        ({"规格": "每箱4盒 每盒5板 每板12片 每片0.25g"}, "g", "60"),
        ({"规格": "共2箱 每箱4盒 每盒5板 每板12片 每片0.25g"}, "板", "40"),
        # 同样的四层拆成四个字段时，按斜杠衔接合并，字段顺序不影响结果。
        ({"净含量": "0.25g", "包装": "12片/板", "规格": "5板/盒", "装箱": "4盒/箱"}, "g", "60"),
        ({"净含量": "0.25g", "包装": "12片/板", "规格": "5板/盒", "装箱": "4盒/箱"}, "片", "240"),
        ({"净含量": "0.25g", "包装": "12片/板", "规格": "5板/盒", "装箱": "4盒/箱"}, "板", "20"),
        ({"净含量": "0.25g", "包装": "12片/板", "规格": "5板/盒", "装箱": "4盒/箱"}, "盒", "4"),
        ({"净含量": "0.25g", "包装": "12片/板", "规格": "5板/盒", "装箱": "4盒/箱"}, "箱", "1"),
        ({"净含量": "0.25g", "包装": "12片/板", "规格": "5板/盒", "数量": "4盒"}, "g", "60"),
        ({"净含量": "0.25g", "包装": "12片/板", "规格": "5板/盒", "数量": "4盒"}, "片", "240"),
        ({"净含量": "0.25g", "包装": "12片/板", "规格": "5板/盒", "数量": "4盒"}, "板", "20"),
        ({"净含量": "0.25g", "包装": "12片/板", "规格": "5板/盒", "数量": "4盒"}, "盒", "4"),
        ({"装箱": "4盒/箱", "规格": "5板/盒", "净含量": "0.25g", "包装": "12片/板"}, "片", "240"),
        # 四个字段无法合并时，不仅容量待确认，也不能回退为整份一件。
        ({"净含量": "0.25g", "包装": "12片/板", "规格": "5板/盒", "装箱": "4包/箱"}, "片", None),
        ({"净含量": "0.25g", "包装": "12片/板", "规格": "5板/盒", "装箱": "4包/箱"}, "件", None),
        ({"净含量": "0.25g", "规格": "0.5g", "包装": "12片/板", "装箱": "5板/盒"}, "件", None),
        # 相邻两层量词对不上时不能猜层级。
        ({"规格": "每片0.25g 每板12片 每盒5板 每箱4板"}, "片", None),
        # 外层容器不能比已写明的内层容器更小。
        ({"规格": "每箱6瓶 2箱 3盒"}, "瓶", None),
        # 箱内件数写在每件容量前时同样按件数乘容量读取。
        ({"规格": "每箱12瓶 每瓶500ml"}, "瓶", "12"),
        ({"规格": "每箱12瓶 每瓶500ml"}, "毫升", "6000"),
        ({"规格": "每箱12瓶 每瓶500ml"}, "箱", "1"),
        ({"规格": "每盒12袋 每袋500g"}, "袋", "12"),
        ({"规格": "每盒12袋 每袋500g"}, "克", "6000"),
        ({"规格": "每盒12袋 每瓶500g"}, "袋", None),
        # 「包」「袋」按同一层换算；两层量词对不上时保持待确认。
        ({"规格": "每袋20g 每盒10包"}, "袋", "10"),
        ({"规格": "每袋20g 每盒10包"}, "盒", "1"),
        ({"规格": "每袋20g 每盒10包"}, "克", "200"),
        ({"规格": "每袋20g 每瓶10ml"}, "袋", None),
        # 「共24瓶」在已标整箱件数后补总瓶数时，按总瓶数折算出箱数。
        ({"规格": "500ml×12瓶/箱 共24瓶"}, "瓶", "24"),
        ({"规格": "500ml×12瓶/箱 共24瓶"}, "箱", "2"),
        ({"规格": "500ml×12瓶/箱 共24瓶"}, "毫升", "12000"),
        # 先写总量再写每件规格时按总量折算出件数。
        ({"规格": "共5斤 500g/袋"}, "袋", "5"),
        ({"规格": "共5斤 500g/袋"}, "克", "2500"),
        ({"规格": "共5斤 500g×2袋"}, "袋", None),
        # 后一段用整箱总量复核袋数与单袋容量，一致时按整箱读取。
        ({"规格": "500g*5袋 2.5kg/箱"}, "袋", "5"),
        ({"规格": "500g*5袋 2.5kg/箱"}, "箱", "1"),
        ({"规格": "500g*5袋 3kg/箱"}, "箱", None),
        # 只写「N件/箱」再补总件数时，按总件数折算出外层件数。
        ({"规格": "6卷/提 共30卷"}, "卷", "30"),
        ({"规格": "6卷/提 共30卷"}, "提", "5"),
        ({"规格": "24包/箱 共120包"}, "包", "120"),
        ({"规格": "24包/箱 共120包"}, "箱", "5"),
        ({"规格": "6卷/提 共25卷"}, "提", None),
        # 四层包装以「中包」收尾时同样按层换算。
        ({"规格": "12片×3板/盒×5盒/中包"}, "片", "180"),
        ({"规格": "12片×3板/盒×5盒/中包"}, "板", "15"),
        ({"规格": "12片×3板/盒×5盒/中包"}, "盒", "5"),
        ({"规格": "12片×3板/盒×5盒/中包"}, "中包", "1"),
        ({"规格": "12片×3板/盒", "装箱": "5盒/中包"}, "片", "180"),
        ({"规格": "12片×3板/盒", "装箱": "5盒/中包"}, "板", "15"),
        ({"规格": "12片×3板/盒", "装箱": "5盒/中包"}, "盒", "5"),
        ({"规格": "12片×3板/盒", "装箱": "5盒/中包"}, "中包", "1"),
        # 剂量与内容件数各占一段、再接到中包的药品写法同样逐层连乘。
        ({"规格": "0.35g×12片×2板/盒×5盒/中包"}, "片", "120"),
        ({"规格": "0.35g×12片×2板/盒×5盒/中包"}, "板", "10"),
        ({"规格": "0.35g×12片×2板/盒×5盒/中包"}, "盒", "5"),
        ({"规格": "0.35g×12片×2板/盒×5盒/中包"}, "g", "42"),
        # 型号前缀（如电池「5号」）不影响后面的包装量。
        ({"规格": "5号 4粒/板×10板/盒"}, "粒", "40"),
        ({"规格": "5号 4粒/板×10板/盒"}, "板", "10"),
        ({"规格": "5号 4粒/板×10板/盒"}, "盒", "1"),
        # 件数后缀带「装」时仍按件数读取，末尾电压也不影响件数。
        ({"规格": "5号 4粒装"}, "粒", "4"),
        ({"规格": "5号 4粒装 1.5V"}, "粒", "4"),
        ({"规格": "5双装"}, "双", "5"),
        ({"规格": "5双装"}, "只", "10"),
        ({"规格": "2对/盒"}, "对", "2"),
        ({"规格": "2对/盒"}, "盒", "1"),
        ({"规格": "2对/盒"}, "个", "4"),
        # 尺码只说明大小，按双/对采购时仍按一整份的件数换算。
        ({"规格": "48×74cm 一对装"}, "对", "1"),
        ({"规格": "48×74cm 一对装"}, "个", "2"),
        ({"规格": "一双装 260mm"}, "双", "1"),
        ({"规格": "一对装 24寸+16寸"}, "只", "2"),
        ({"规格": "30cm×40cm 5片装"}, "片", "5"),
        ({"规格": "1.5m×2m 200g"}, "g", "200"),
        # 型号前缀（A4、M6×20）与电气参数（12V、220V 8W）都不影响包装量。
        ({"规格": "A4 500张/包 5包/箱"}, "张", "2500"),
        ({"规格": "A4 500张/包 5包/箱"}, "包", "5"),
        ({"规格": "A4 500张/包 5包/箱"}, "箱", "1"),
        ({"规格": "M6×20 100个/盒"}, "个", "100"),
        ({"规格": "M6×20 100个/盒"}, "盒", "1"),
        # 纸张克重只是规格说明，不能当作整包重量，件数仍按后面的标注读取。
        ({"规格": "70g 500张/包"}, "张", "500"),
        ({"规格": "70g 500张/包"}, "包", "1"),
        ({"规格": "70g 500张/包"}, "克", None),
        ({"规格": "80g A4 500张/包"}, "张", "500"),
        ({"规格": "A4 70g 500张/包 5包/箱"}, "张", "2500"),
        ({"规格": "A4 70g 500张/包 5包/箱"}, "包", "5"),
        ({"规格": "A4 70g 500张/包 5包/箱"}, "g", None),
        # 「120目」「4寸」「16K 40页」这类规格前缀不是件数，后面的包装量照常读取。
        ({"规格": "120目 10张/包"}, "张", "10"),
        ({"规格": "120目 10张/包"}, "包", "1"),
        ({"规格": "4寸 50片/盒"}, "片", "50"),
        ({"规格": "4寸 50片/盒"}, "盒", "1"),
        ({"规格": "16K 40页 10本/包"}, "本", "10"),
        ({"规格": "16K 40页 10本/包"}, "包", "1"),
        # 型号带版本号、电压写在最前面时，后面的件数照常读取。
        ({"规格": "USB3.0 0.5米 3条"}, "条", "3"),
        ({"规格": "USB3.0 0.5米 3条"}, "cm", "150"),
        ({"规格": "HDMI2.1 2米 1条"}, "条", "1"),
        ({"规格": "220V 5米 2卷"}, "卷", "2"),
        ({"规格": "220V 5米 2卷"}, "米", "10"),
        # 「12色 1盒」里的色数是配色数量，按「12色/盒」读取。
        ({"规格": "12色 1盒"}, "盒", "1"),
        ({"规格": "12色 1盒"}, "色", "12"),
        ({"规格": "12色 1盒"}, "支", None),
        ({"规格": "24色 2盒"}, "盒", "2"),
        # 「16开」「4B」「1/2寸」这类规格参数不是件数，后面的包装量照常读取。
        ({"规格": "16开 40页 10本"}, "本", "10"),
        ({"规格": "4B 30块/盒"}, "块", "30"),
        ({"规格": "1/2寸 20个/包"}, "个", "20"),
        # 型号写在标注末尾时同样不是件数，前面的包装量照常读取。
        ({"规格": "500张/包 5包/箱 A4纸"}, "张", "2500"),
        ({"规格": "500张/包 5包/箱 A4纸"}, "包", "5"),
        ({"规格": "500张/包 5包/箱 A4纸"}, "箱", "1"),
        ({"规格": "500张 1包 A4"}, "张", "500"),
        ({"规格": "500张/包 5包/箱 16K纸"}, "张", "2500"),
        # 「单瓶」写在容量后面时，一份规格就是一件容器。
        ({"规格": "1L 单瓶"}, "瓶", "1"),
        ({"规格": "1L 单瓶"}, "L", "1"),
        ({"规格": "1L 单瓶 变速箱油"}, "瓶", "1"),
        # 纸张末尾的克重是规格说明，不是整包重量，不能当成单件容量乘件数。
        ({"规格": "500张 1包 70g"}, "张", "500"),
        ({"规格": "500张/包 5包/箱 70g"}, "张", "2500"),
        ({"规格": "500张/包 5包/箱 70g"}, "g", None),
        # 奶粉段数写在末尾时只是适用阶段，不是件数。
        ({"规格": "400g 1罐 1段"}, "克", "400"),
        ({"规格": "400g 1罐 1段"}, "罐", "1"),
        ({"规格": "800g×2罐 2段奶粉"}, "g", "1600"),
        ({"规格": "900g 罐装 3段"}, "g", "900"),
        ({"规格": "900g 罐装 3段"}, "罐", "1"),
        # 「顶」是帐篷与帽子的计数单位，「2人」是容量说明。
        ({"规格": "1顶"}, "顶", "1"),
        ({"规格": "2人 1顶 帐篷"}, "顶", "1"),
        # 「10kg 装 1袋」把「装」写在空格之间不影响容量换算。
        ({"规格": "10kg 装 1袋"}, "g", "10000"),
        ({"规格": "10kg 装 1袋"}, "袋", "1"),
        # 「把」「副」「棵」等常用量词按件数读取。
        ({"规格": "4寸 1把 刷子"}, "把", "1"),
        ({"规格": "2把 刷子"}, "把", "2"),
        ({"规格": "1副 手套"}, "副", "1"),
        ({"规格": "2副手套"}, "副", "2"),
        ({"规格": "1副眼镜"}, "副", "1"),
        ({"规格": "3棵 绿植"}, "棵", "3"),
        ({"规格": "1束 鲜花"}, "束", "1"),
        ({"规格": "2串 手串"}, "串", "2"),
        ({"规格": "1床 被子"}, "床", "1"),
        ({"规格": "1辆 自行车"}, "辆", "1"),
        ({"规格": "1部 手机"}, "部", "1"),
        ({"规格": "2架 无人机"}, "架", "2"),
        ({"规格": "1扇 门"}, "扇", "1"),
        # 电线的截面积只是型号，长度按后面的标注读取。
        ({"规格": "2.5平方 100米 电线"}, "米", "100"),
        ({"规格": "2.5平方毫米 100米 电线"}, "米", "100"),
        # 内存的容量型号后面已写明条数时按条数读取。
        ({"规格": "16GB×2条 内存"}, "条", "2"),
        ({"规格": "16GB×2条 内存"}, "GB", "32"),
        # 轮胎规格只是型号，条数按后面的标注读取。
        ({"规格": "205/55R16 4条 轮胎"}, "条", "4"),
        ({"规格": "195/65R15 1条"}, "条", "1"),
        ({"规格": "225/60R17 2条装"}, "条", "2"),
        # 「节」是电池的计数单位。
        ({"规格": "AA 4节 电池"}, "节", "4"),
        ({"规格": "5号 8节装"}, "节", "8"),
        # 公差写在中间时也只是误差说明，净含量仍按标称量读取。
        ({"规格": "500g±50g 1只 螃蟹"}, "只", "1"),
        ({"规格": "500g±50g 1只 螃蟹"}, "g", "500"),
        ({"规格": "500g±5% 1袋"}, "g", "500"),
        # 「1斤半」「两斤半」按 1.5 斤、2.5 斤换算。
        ({"规格": "1斤半 2袋"}, "g", "1500"),
        ({"规格": "1斤半"}, "克", "750"),
        ({"规格": "两斤半 2袋"}, "g", "2500"),
        # 括号里的分层件数与已标注袋数一致时按标注读取。
        ({"规格": "500g×12袋（2袋/盒×6盒）"}, "袋", "12"),
        ({"规格": "500g×12袋（2袋/盒×6盒）"}, "g", "6000"),
        ({"规格": "500g×12袋（2袋/盒×5盒）"}, "袋", None),
        # 先写总量、再写袋数与每袋容量时按核对一致的标注读取。
        ({"规格": "10kg 2袋 5kg/袋"}, "g", "10000"),
        ({"规格": "10kg 2袋 5kg/袋"}, "袋", "2"),
        ({"规格": "10kg 2袋 4kg/袋"}, "g", None),
        # 「90g 3杯」按每杯 90g 的三杯读取。
        ({"规格": "90g 3杯"}, "杯", "3"),
        ({"规格": "90g 3杯"}, "g", "270"),
        # 罐头标注里的固形物占比只是说明，净含量仍按前面的标注读取。
        ({"规格": "净含量500g 固形物≥60%"}, "克", "500"),
        ({"规格": "500g 固形物≥60%"}, "克", "500"),
        # 「家庭装」「特惠装」这类宣传词不是件数，后面的件数照常读取。
        ({"规格": "家庭装 12瓶"}, "瓶", "12"),
        ({"规格": "特惠装 3包"}, "包", "3"),
        ({"规格": "新老包装随机 24包"}, "包", "24"),
        # 「一件装」这类逐件说明仍读不出准确件数，保持待确认。
        ({"规格": "一件装 500ml"}, "瓶", None),
        # 螺栓的强度等级与材质牌号只是型号前缀，不是件数。
        ({"规格": "M8×40 4.8级 200个/盒"}, "个", "200"),
        ({"规格": "M8×40 4.8级 200个/盒"}, "盒", "1"),
        ({"规格": "304不锈钢 M6×30 50个/盒"}, "个", "50"),
        ({"规格": "201不锈钢 50个/盒"}, "个", "50"),
        # 「48色/盒」里的色数不是已知件数量词，不能按一份一支猜测。
        ({"数量": "48色/盒"}, "支", None),
        ({"数量": "48色/盒"}, "盒", "1"),
        ({"数量": "12色/盒"}, "支", None),
        ({"规格": "5米/卷 12V"}, "米", "5"),
        ({"规格": "5米/卷 220V 8W"}, "米", "5"),
        ({"规格": "12V 5米/卷"}, "米", "5"),
        # 先写每层内容量、再写一份规格含几层的「每提10卷 共6提」。
        ({"规格": "每提10卷 共6提"}, "卷", "60"),
        ({"规格": "每提10卷 共6提"}, "提", "6"),
        ({"规格": "每袋500g 共6袋"}, "g", "3000"),
        ({"规格": "每袋500g 共6袋"}, "袋", "6"),
        # 总件数写在前面或只写空格分隔时，同样按层数换算。
        ({"规格": "共12包 每包500张"}, "张", "6000"),
        ({"规格": "共12包 每包500张"}, "包", "12"),
        ({"规格": "每包500张 12包"}, "张", "6000"),
        ({"规格": "每包500张 12包"}, "包", "12"),
        # 「单瓶」只是逐件说明，整箱件数仍按后面的标注读取。
        ({"规格": "12瓶/箱 单瓶500ml"}, "瓶", "12"),
        ({"规格": "12瓶/箱 单瓶500ml"}, "箱", "1"),
        ({"规格": "500g×2袋 单袋500g"}, "袋", "2"),
        ({"规格": "单瓶500ml 12瓶/箱"}, "毫升", "6000"),
        ({"规格": "单瓶500ml 12瓶/箱"}, "瓶", "12"),
        ({"规格": "500g×2袋 单件500g"}, "袋", None),
        # 同格用空格写「整箱：12瓶」时按两段标注合并。
        ({"规格": "净含量：500ml 整箱：12瓶"}, "瓶", "12"),
        ({"规格": "净含量：500ml 整箱：12瓶"}, "箱", "1"),
        ({"规格": "净含量：500ml 整箱：12瓶"}, "毫升", "6000"),
    ],
)
def test_purchase_size_combines_pack_multiplier_attributes(
    attributes: dict[str, str], target_unit: str, expected: str | None
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="pack", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == (Fraction(expected) if expected is not None else None)


@pytest.mark.parametrize(
    ("segments", "expected"),
    [
        (
            ("每片0.25g", "每板12片", "每盒5板"),
            {"克": "15", "片": "60", "板": "5", "盒": "1", "箱": None},
        ),
        (
            ("每片0.25g", "每板12片", "每盒5板", "每箱4盒"),
            {"克": "60", "片": "240", "板": "20", "盒": "4", "箱": "1"},
        ),
        (
            ("500g/袋", "2袋/盒", "12盒/箱", "3箱"),
            {"克": "36000", "袋": "72", "盒": "36", "箱": "3"},
        ),
        (
            ("500g/袋", "2袋/盒", "12盒/箱", "共3箱"),
            {"克": "36000", "袋": "72", "盒": "36", "箱": "3"},
        ),
        (
            ("500g/袋", "2袋/盒", "12盒/箱", "共72袋"),
            {"克": "36000", "袋": "72", "盒": "36", "箱": "3"},
        ),
        (
            ("500g/袋", "2袋/盒", "12盒/箱", "共36kg"),
            {"克": "36000", "袋": "72", "盒": "36", "箱": "3"},
        ),
        (
            ("500g/袋", "2袋/盒", "12盒/箱", "共36盒"),
            {"克": "36000", "袋": "72", "盒": "36", "箱": "3"},
        ),
        (
            ("每片0.25g", "每板12片", "每盒5板", "每箱4盒", "共40板"),
            {"克": "120", "片": "480", "板": "40", "盒": "8", "箱": "2"},
        ),
    ],
)
def test_purchase_explicit_layer_segment_order_does_not_change_quantity(
    segments: tuple[str, ...], expected: dict[str, str | None]
) -> None:
    from fractions import Fraction
    from itertools import permutations

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    for ordered in permutations(segments):
        label = " ".join(ordered)
        sku = SKU(sku_id="permuted-layers", attributes={"规格": label})
        for unit, value in expected.items():
            amount = package_in_request_units(
                sku, PurchaseRequirements(unit=unit), None
            )
            assert amount == (Fraction(value) if value is not None else None), (
                label, unit
            )


@pytest.mark.parametrize(
    "label",
    [
        "共40板 每片0.25g 每板12片 每盒5板 每箱4盒 2箱",
        "每片0.25g 每板12片 共40板 每盒5板 每箱4盒 2箱",
        "每片0.25g 每板12片 每盒5板 每箱4盒 共40板 2箱",
        "2箱 每片0.25g 每板12片 每盒5板 每箱4盒 共40板",
        "共40板 每片0.25g 每板12片 2箱 每盒5板 每箱4盒",
        "共40板 2箱 每板12片 每片0.25g 每箱4盒 每盒5板",
    ],
)
def test_purchase_each_chain_written_carton_and_total_allow_any_order(
    label: str,
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="each-written-carton-total", attributes={"规格": label})
    expected = {"克": 120, "片": 480, "板": 40, "盒": 8, "箱": 2}
    for unit, value in expected.items():
        assert package_in_request_units(
            sku, PurchaseRequirements(unit=unit), None
        ) == Fraction(value)


@pytest.mark.parametrize("total", ["共70袋", "共35kg", "共36L"])
def test_purchase_folded_chain_rejects_an_inconsistent_total_at_any_position(
    total: str,
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    chain = ("500g/袋", "2袋/盒", "12盒/箱")
    labels = (
        " ".join((total, *chain)),
        " ".join((chain[0], total, *chain[1:])),
        " ".join((*chain, total)),
    )
    for label in labels:
        sku = SKU(sku_id="folded-total-conflict", attributes={"规格": label})
        for unit in ("克", "袋", "盒", "箱"):
            request = PurchaseRequirements(unit=unit)
            assert package_in_request_units(sku, request, None) is None
            assert quantity_gap_reason(sku, request, None) is not None


@pytest.mark.parametrize(
    "label",
    [
        "500g/袋 2袋/盒 12盒/箱 1箱 共48袋",
        "500g/袋 2袋/盒 12盒/箱 1箱 共24kg",
        "500g/袋 2袋/盒 12盒/箱 3箱 共144袋",
        "500g/袋 2袋/盒 12盒/箱 3箱 共72kg",
        "500g/袋 2袋/盒 12盒/箱 3箱 共72盒",
        "每袋500g 每盒12袋 每箱3盒 1箱 共6盒",
        "每袋500g 每盒12袋 每箱3盒 2箱 共12盒",
        "每袋500g 每盒12袋 每箱3盒 2箱 共72kg",
        "每片0.25g 每板12片 每盒5板 每箱4盒 2箱 共80板",
        "共80板 每片0.25g 每板12片 每盒5板 每箱4盒 2箱",
        "每片0.25g 每板12片 共80板 每盒5板 每箱4盒 2箱",
        "共80板 2箱 每板12片 每片0.25g 每盒5板 每箱4盒",
    ],
)
def test_purchase_written_carton_count_cannot_be_overridden_by_a_total(
    label: str,
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    sku = SKU(sku_id="written-carton-total-conflict", attributes={"规格": label})
    for unit in ("克", "袋", "盒", "箱", "片", "板"):
        request = PurchaseRequirements(unit=unit)
        assert package_in_request_units(sku, request, None) is None
        reason = quantity_gap_reason(sku, request, None)
        assert reason is not None and "对不上" in reason


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        # 纸品与文具：层数、克重、粗细、开本都不改变整份件数。
        ({"规格": "3层 120抽×24包"}, "包", "24"),
        ({"规格": "A4 70g 500张/包 5包/箱"}, "包", "5"),
        ({"规格": "0.5mm 12支/盒"}, "支", "12"),
        ({"规格": "B5 60页 5本"}, "本", "5"),
        ({"规格": "A4 100张/包 5包/盒"}, "张", "500"),
        # 食品与饮料：每件容量乘件数，含整箱与杯装。
        ({"规格": "1kg 5袋"}, "袋", "5"),
        ({"规格": "净含量2.5kg（5斤）"}, "克", "2500"),
        ({"规格": "228ml×24罐"}, "罐", "24"),
        ({"规格": "1.5L 6瓶/箱"}, "瓶", "6"),
        ({"规格": "净含量 180g 12包/箱"}, "包", "12"),
        ({"规格": "85g×12杯"}, "杯", "12"),
        # 总重与枚数并列时读不出是每枚含量还是合计净重，不能按枚数直接下单。
        ({"规格": "500g 20枚"}, "枚", None),
        # 粮油调味与罐头。
        ({"规格": "5L 4桶/箱"}, "桶", "4"),
        ({"规格": "900ml 12瓶/箱"}, "瓶", "12"),
        ({"规格": "312g 6罐/提"}, "罐", "6"),
        # 日化与母婴。
        ({"规格": "2kg 2瓶/箱"}, "瓶", "2"),
        ({"规格": "1.5kg 补充装 2袋"}, "袋", "2"),
        ({"规格": "L码 52片/包 6包/箱"}, "包", "6"),
        ({"规格": "XL 40片 4包"}, "包", "4"),
        ({"规格": "NB码 30片/包"}, "片", "30"),
        # 宠物食品。
        ({"规格": "2kg×4袋"}, "袋", "4"),
        ({"规格": "85g 12罐/箱"}, "罐", "12"),
        # 五金与工具。
        # 「30cm×100m 3卷」是保鲜膜/胶带的宽×长，100m 是每卷长度，按米采购时不能丢。
        ({"规格": "30cm×100m 3卷"}, "米", "300"),
        ({"规格": "30cm×100m 3卷"}, "卷", "3"),
        ({"规格": "4.5cm×50m 6卷/筒"}, "米", "300"),
        ({"规格": "4.5cm×50m 6卷/筒"}, "筒", "1"),
        # 先写外层包数、再写每包件数时，包数要计入总件数。
        ({"规格": "3包×20只"}, "只", "60"),
        ({"规格": "3包×20只"}, "包", "3"),
        ({"规格": "3包×20条"}, "条", "60"),
        ({"规格": "12瓶×2盒"}, "盒", "2"),
        # 斜杠后重复外层量词时，先写的是外层件数、再写每件内容。
        ({"规格": "5盒×100只/盒"}, "只", "500"),
        ({"规格": "5盒×100只/盒"}, "盒", "5"),
        ({"规格": "3箱×12瓶/箱"}, "瓶", "36"),
        ({"规格": "3卷×100只/卷"}, "只", "300"),
        ({"规格": "3卷×100只/卷"}, "卷", "3"),
        ({"规格": "M6×20 100只/盒 10盒/箱"}, "盒", "10"),
        ({"规格": "120目 10张/包 20包/箱"}, "包", "20"),
        ({"规格": "6mm 100颗/袋"}, "颗", "100"),
        ({"规格": "M8×60 50套/盒"}, "套", "50"),
        ({"规格": "3W 10只装"}, "只", "10"),
        # 数码配件：型号与电压不影响件数。
        ({"规格": "1m 3条装"}, "条", "3"),
        ({"规格": "5V 2A 2个"}, "个", "2"),
        ({"规格": "Type-C 1.5米 3条"}, "条", "3"),
        ({"规格": "iPhone15 2个"}, "个", "2"),
        # 家居与家纺。
        # 「双装 5包」先写每包装一双、再写包数，按 5 双读取而不是一整份算一件。
        ({"规格": "双装 5包"}, "双", "5"),
        ({"规格": "双装 5包"}, "只", "10"),
        ({"规格": "双装 5包"}, "包", "5"),
        ({"规格": "对装 4包"}, "对", "4"),
        ({"规格": "对装 4包"}, "只", "8"),
        # 「6副 2副装」按副读取；按整份规格采购时一份仍是一件。
        ({"规格": "6副 2副装"}, "副", "12"),
        ({"规格": "6副 2副装"}, "件", "1"),
        ({"规格": "副装 3包"}, "副", "3"),
        ({"规格": "副装 3包"}, "包", "3"),
        ({"规格": "40×40cm 4片装"}, "片", "4"),
        ({"规格": "1.5m×2m 2条"}, "条", "2"),
        ({"规格": "200×230cm 2条/套"}, "条", "2"),
        ({"规格": "1.5m床 4件套"}, "套", "1"),
        # 套装件数只是套装内容，按整份规格采购时仍是一件。
        ({"包装量": "200×230cm 4件套"}, "套", "1"),
        ({"包装量": "200×230cm 4件套"}, "件", "1"),
        # 抽纸、湿巾常把「每包张数」与「每袋包数」「每箱袋数」分段写。
        ({"规格": "100只/包 10包/袋 5袋/箱"}, "只", "5000"),
        ({"规格": "100只/包 10包/袋 5袋/箱"}, "包", "50"),
        ({"规格": "100只/包 10包/袋 5袋/箱"}, "袋", "5"),
        ({"规格": "100只/包 10包/袋 5袋/箱"}, "箱", "1"),
        # 「每袋容量 × 件数 = 总重」写在同格时按件数换算。
        ({"规格": "500g 2袋 1kg"}, "g", "1000"),
        ({"规格": "500g 2袋 1kg"}, "袋", "2"),
        ({"规格": "500g×2袋 1kg"}, "g", "1000"),
        ({"规格": "500g×2袋 1kg"}, "袋", "2"),
        ({"规格": "500张 5包 2500张"}, "张", "2500"),
        ({"规格": "500张 5包 2500张"}, "包", "5"),
        # 板、盒、箱逐层用不同量词时仍按每层件数连乘。
        ({"规格": "10片/板 12板/盒 10盒/箱"}, "片", "1200"),
        ({"规格": "10片/板 12板/盒 10盒/箱"}, "箱", "1"),
        # 斤两写法带件数时按每袋斤两乘袋数换算。
        ({"规格": "一斤二两 2袋"}, "g", "1200"),
        ({"规格": "一斤二两 2袋"}, "袋", "2"),
        ({"规格": "1斤2两 4袋"}, "斤", "4.8"),
        # 空调规格里的匹数是制冷量，台数按后面的标注读取。
        ({"规格": "1.5匹 1台"}, "台", "1"),
        ({"规格": "3级能效 大1.5匹 1台"}, "台", "1"),
        # 医药：片数分板时按板数连乘。
        ({"规格": "0.25g×24粒/盒 5盒/条"}, "盒", "5"),
        ({"规格": "0.5g×12片×2板/盒"}, "片", "24"),
        ({"规格": "10ml×10支 5盒"}, "支", "50"),
        # 生鲜与电器。
        ({"规格": "2.5kg 1箱"}, "箱", "1"),
        ({"规格": "500g×4袋 净重2kg"}, "袋", "4"),
        ({"规格": "220V 1台"}, "台", "1"),
    ],
)
def test_purchase_realistic_panel_corpus_converts(
    attributes: dict[str, str], target_unit: str, expected: str | None
) -> None:
    """市面常见规格面板按同一套规则换算，避免越修越窄。"""
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="corpus", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == (Fraction(expected) if expected is not None else None)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"净含量": "500ml", "包装": "12瓶", "装箱": "1箱"}, "毫升", "6000"),
        ({"净含量": "500ml", "包装": "12瓶", "装箱": "1箱"}, "瓶", "12"),
        ({"净含量": "500ml", "包装": "12瓶", "装箱": "1箱"}, "箱", "1"),
        ({"数量": "500张", "包装": "3包", "装箱": "20箱"}, "张", "30000"),
        ({"数量": "500张", "包装": "3包", "装箱": "20箱"}, "包", "60"),
        ({"数量": "500张", "包装": "3包", "装箱": "20箱"}, "箱", "20"),
        ({"装箱": "20箱", "数量": "500张", "包装": "3包"}, "张", "30000"),
        ({"包装": "12瓶", "净含量": "500ml", "装箱": "2箱"}, "瓶", "24"),
        ({"包装": "12瓶/箱", "净含量": "500ml", "装箱": "2箱"}, "瓶", "24"),
        ({"包装": "12瓶/箱", "净含量": "500ml", "装箱": "2箱"}, "毫升", "12000"),
        # 两个件数字段是同一类量词时读不出内外层关系，保持待确认。
        ({"数量": "500张", "包装": "3包", "装箱": "20包"}, "张", None),
        # 两个字段都写外层整箱时读不出上下层关系，保持待确认。
        ({"数量": "500张", "包装": "2件", "装箱": "20箱"}, "张", None),
        # 只有件数字段、没有单件容量时无法换算。
        ({"包装": "3包", "装箱": "20箱"}, "张", None),
        # 两个基准包装量本身冲突时不能借件数合并。
        ({"净含量": "500ml", "数量": "600ml", "装箱": "2箱"}, "毫升", None),
        # 三层件数读不出外层关系，保持待确认。
        ({"数量": "500张", "包装": "3包", "装箱": "20箱", "规格": "5包"}, "张", None),
        # 两个字段重复写同一包装件数时按已标注读取，件数对不上时保持待确认。
        ({"包装量": "500g×2袋", "包装": "2袋"}, "g", "1000"),
        ({"包装量": "500g×2袋", "包装": "3袋"}, "g", None),
        # 已标整箱的一侧再重复写同一箱数时按已标注读取，不再相乘。
        ({"包装量": "500g 2袋 12盒", "包装": "12盒"}, "g", "12000"),
        ({"包装量": "500g 2袋 12盒", "包装": "12盒"}, "盒", "12"),
        ({"包装量": "500g 2袋 12盒", "包装": "6盒"}, "g", None),
        ({"包装量": "500g×12袋/箱 2箱", "装箱": "2箱"}, "g", "12000"),
        ({"包装量": "500g×12袋/箱 2箱", "装箱": "2箱"}, "箱", "2"),
        ({"包装量": "500g×12袋/箱 2箱", "装箱": "1箱"}, "g", None),
        ({"包装量": "500g×12袋/箱", "装箱": "2箱"}, "箱", "2"),
        # 内层、中层与整箱拆成三个字段时，按盒、箱逐层核对。
        ({"净含量": "500g", "包装": "2袋/盒", "装箱": "12盒/箱"}, "g", "12000"),
        ({"净含量": "500g", "包装": "2袋/盒", "装箱": "12盒/箱"}, "袋", "24"),
        ({"净含量": "500g", "包装": "2袋/盒", "装箱": "12盒/箱"}, "盒", "12"),
        ({"净含量": "500g", "包装": "2袋/盒", "装箱": "12盒/箱"}, "箱", "1"),
        ({"净含量": "500ml", "包装": "12瓶/盒", "装箱": "6盒/箱"}, "毫升", "36000"),
        ({"净含量": "500ml", "包装": "12瓶/盒", "装箱": "6盒/箱"}, "盒", "6"),
        ({"净含量": "500ml", "包装": "12瓶/盒", "装箱": "6盒/箱"}, "箱", "1"),
        # 规格已写内层件数、装箱再写盒与箱时，盒为中转层、箱为外层。
        ({"规格": "500g×2袋", "装箱": "12盒/箱"}, "g", "12000"),
        ({"规格": "500g×2袋", "装箱": "12盒/箱"}, "袋", "24"),
        ({"规格": "500g×2袋", "装箱": "12盒/箱"}, "盒", "12"),
        ({"规格": "500g×2袋", "装箱": "12盒/箱"}, "箱", "1"),
        # 装箱字段只写箱内件数时，按「每箱该件数」读取，不能少算箱内包装。
        ({"净含量": "500g", "包装": "2袋", "装箱": "12盒"}, "g", "12000"),
        ({"净含量": "500g", "包装": "2袋", "装箱": "12盒"}, "袋", "24"),
        ({"净含量": "500g", "包装": "2袋", "装箱": "12盒"}, "盒", "12"),
        ({"净含量": "500g", "包装": "2袋", "装箱": "12盒"}, "箱", "1"),
        ({"净含量": "500ml", "装箱": "12瓶"}, "毫升", "6000"),
        ({"净含量": "500ml", "装箱": "12瓶"}, "瓶", "12"),
        ({"净含量": "500ml", "装箱": "12瓶"}, "箱", "1"),
        # 前缀写整份规格的容器时，件数仍按后面的标注读取。
        ({"规格": "盒装500ml×12瓶"}, "毫升", "6000"),
        ({"规格": "盒装500ml×12瓶"}, "瓶", "12"),
        ({"规格": "盒装500ml×12瓶"}, "盒", "1"),
        ({"规格": "箱装500ml×12瓶"}, "瓶", "12"),
        ({"规格": "箱装500ml×12瓶"}, "箱", "1"),
        ({"规格": "袋装500g×2袋"}, "g", "1000"),
        ({"规格": "袋装500g×2袋"}, "袋", "2"),
        ({"规格": "盒装500ml"}, "毫升", "500"),
        ({"规格": "盒装500ml"}, "盒", "1"),
        # 另一个字段只写「整箱装」时，一份规格就是一整箱，箱内件数按规格读取。
        ({"规格": "550ml*24瓶", "包装": "整箱装"}, "毫升", "13200"),
        ({"规格": "550ml*24瓶", "包装": "整箱装"}, "瓶", "24"),
        ({"规格": "550ml*24瓶", "包装": "整箱装"}, "箱", "1"),
        # 标注公差只是误差说明，按标称量换算。
        ({"规格": "500g±5g"}, "g", "500"),
        ({"规格": "500g（±5g）"}, "g", "500"),
        # 末尾「箱装」说明一份规格就是一整箱。
        ({"规格": "500ml×12瓶 箱装"}, "箱", "1"),
        ({"规格": "500ml×12瓶 箱装"}, "瓶", "12"),
        ({"规格": "箱装500ml×12瓶"}, "箱", "1"),
        # 整箱说明写在件数与单件容量之间时，件数仍按标注读取，按箱采购即一整箱。
        ({"规格": "24瓶整箱装550ml"}, "瓶", "24"),
        ({"规格": "24瓶整箱装550ml"}, "毫升", "13200"),
        ({"规格": "24瓶整箱装550ml"}, "箱", "1"),
        ({"规格": "24瓶 整箱装 550ml"}, "瓶", "24"),
        ({"规格": "24瓶 整箱装 550ml"}, "毫升", "13200"),
        ({"规格": "24瓶 整箱装 550ml"}, "箱", "1"),
        # 「每箱24瓶」说明箱内件数，一份规格就是一整箱。
        ({"净含量": "550ml", "规格": "每箱24瓶"}, "箱", "1"),
        ({"净含量": "550ml", "规格": "每箱24瓶"}, "瓶", "24"),
        ({"净含量": "550ml", "规格": "每箱24瓶"}, "毫升", "13200"),
        ({"净含量": "550ml", "规格": "每箱装24瓶"}, "毫升", "13200"),
        # 字段名写整箱的同时给出箱内件数，一份规格就是一整箱。
        ({"净含量": "500ml", "整箱数量": "24瓶"}, "毫升", "12000"),
        ({"净含量": "500ml", "整箱数量": "24瓶"}, "瓶", "24"),
        ({"净含量": "500ml", "整箱数量": "24瓶"}, "箱", "1"),
        ({"净含量": "500ml", "装箱数": "24瓶"}, "瓶", "24"),
        ({"净含量": "500ml", "装箱数": "24瓶"}, "箱", "1"),
        ({"净含量": "500ml", "每箱": "24瓶"}, "箱", "1"),
        # 已标中层后再写整箱时，在盒外再套一整箱。
        ({"规格": "500g×2袋×6盒 整箱"}, "g", "6000"),
        ({"规格": "500g×2袋×6盒 整箱"}, "袋", "12"),
        ({"规格": "500g×2袋×6盒 整箱"}, "盒", "6"),
        ({"规格": "500g×2袋×6盒 整箱"}, "箱", "1"),
        # 只写件数的组合再写整箱时，件数不能读成箱数。
        ({"规格": "24×500ml 整箱"}, "箱", "1"),
        ({"规格": "24×500ml 整箱"}, "毫升", "12000"),
        ({"规格": "箱装24×500ml"}, "箱", "1"),
        ({"规格": "箱装24×500ml"}, "毫升", "12000"),
        # 括号里写单件容量、括号外写件数时按件数乘容量读取。
        ({"规格": "24瓶装(500ml)"}, "瓶", "24"),
        ({"规格": "24瓶装(500ml)"}, "毫升", "12000"),
        ({"规格": "12瓶(500g)"}, "瓶", "12"),
        ({"规格": "12瓶(500g)"}, "g", "6000"),
        # 「1×」只声明一件，件数仍按后面的标注读取。
        ({"规格": "1×24瓶 500ml"}, "瓶", "24"),
        ({"规格": "1×24瓶 500ml"}, "毫升", "12000"),
        # 只有件数没有容器量词时保持待确认，不按一份一件猜测。
        ({"规格": "500ml 1×24"}, "瓶", None),
        # 箱内层数写在前面、单件容量以斜杠收整箱时，按每层件数与整箱连乘。
        ({"规格": "12盒×2袋×500g/箱"}, "盒", "12"),
        ({"规格": "12盒×2袋×500g/箱"}, "袋", "24"),
        ({"规格": "12盒×2袋×500g/箱"}, "箱", "1"),
        ({"规格": "12盒×2袋×500g/箱"}, "g", "12000"),
        ({"规格": "2袋×12盒×500g/箱"}, "袋", "24"),
        ({"规格": "12盒×2袋 500g/箱"}, "盒", "12"),
        # 箱内两层量词同义或读不出容器大小时保持待确认。
        ({"规格": "12包×2袋×500g/箱"}, "包", None),
        ({"规格": "12盒×2盒×500g/箱"}, "盒", None),
        # 括号里写整箱与箱内件数时，按整箱数乘箱内件数读取。
        ({"规格": "500ml×24瓶（整箱装2箱）"}, "瓶", "48"),
        ({"规格": "500ml×24瓶（整箱装2箱）"}, "箱", "2"),
        ({"规格": "500ml/瓶（整箱24瓶）"}, "瓶", "24"),
        ({"规格": "500ml/瓶（整箱24瓶）"}, "箱", "1"),
        ({"规格": "500ml（整箱24瓶）"}, "瓶", "24"),
        ({"规格": "500ml（整箱24瓶）"}, "毫升", "12000"),
        # 括号内箱内件数与括号外标注对不上时保持待确认。
        ({"规格": "500ml×12瓶（整箱24瓶）"}, "瓶", None),
        # 末尾「N箱装」与斜杠写法的整箱数同样按购买箱数读取。
        ({"规格": "10斤/箱 5箱装"}, "斤", "50"),
        ({"规格": "10斤/箱 5箱装"}, "箱", "5"),
        ({"规格": "500ml×24瓶/箱 2箱装"}, "瓶", "48"),
        ({"规格": "500ml×24瓶/箱 2箱装"}, "箱", "2"),
        ({"规格": "1箱/24瓶"}, "瓶", "24"),
        ({"规格": "1箱/24瓶"}, "箱", "1"),
        ({"规格": "2箱/12瓶"}, "瓶", "24"),
        # 分号后只写整箱说明时，箱内件数仍按另一段标注读取。
        ({"规格": "净含量：500ml×24瓶；整箱装"}, "瓶", "24"),
        ({"规格": "净含量：500ml×24瓶；整箱装"}, "箱", "1"),
        ({"规格": "净含量：500ml×24瓶；整箱装"}, "毫升", "12000"),
        # 括号里复核外层每盒件数时，一份规格就是一盒。
        ({"规格": "500g×2袋（2袋/盒）"}, "袋", "2"),
        ({"规格": "500g×2袋（2袋/盒）"}, "盒", "1"),
        ({"规格": "500g×2袋（2袋/盒）"}, "g", "1000"),
        ({"规格": "500g×2袋（2袋/箱）"}, "箱", "1"),
        ({"规格": "500g×2袋（3袋/盒）"}, "袋", None),
        # 字段值内写了净重与公差、括号里写约数个数时按标称量读取。
        ({"规格": "净重5kg±0.1kg"}, "kg", "5"),
        ({"规格": "10斤/箱（约5-6个）"}, "斤", "10"),
        # 药品按片计量、装箱只写盒数时，片数按盒内件数逐层读取。
        ({"规格": "1.2g×100片/盒", "装箱": "10盒"}, "片", "1000"),
        ({"规格": "1.2g×100片/盒", "装箱": "10盒"}, "g", "1200"),
        ({"规格": "1.2g×100片/盒", "装箱": "10盒"}, "盒", "10"),
        ({"规格": "1.2g×100片/盒", "装箱": "10盒"}, "箱", "1"),
        # 卷、提、箱拆成三个字段时，按最内层的卷衔接逐层读取。
        ({"规格": "100只/卷", "包装": "10卷/提", "装箱": "6提"}, "只", "6000"),
        ({"规格": "100只/卷", "包装": "10卷/提", "装箱": "6提"}, "卷", "60"),
        ({"规格": "100只/卷", "包装": "10卷/提", "装箱": "6提"}, "提", "6"),
        ({"规格": "100只/卷", "包装": "10卷/提", "装箱": "6提"}, "箱", "1"),
        # 两个字段写在同一格时，空格分隔的字段名同样按分段标注读取。
        ({"规格": "净含量：500ml 规格：1×12瓶"}, "ml", "6000"),
        ({"规格": "净含量：500ml 规格：1×12瓶"}, "瓶", "12"),
        ({"规格": "净含量：500ml 规格：12瓶/箱"}, "箱", "1"),
        ({"规格": "净含量500ml 规格1×12瓶"}, "瓶", "12"),
        # 净含量字段只复核单粒/单片剂量时，不当作第二个冲突包装量。
        ({"规格": "0.25g×24粒/盒", "净含量": "0.25g", "装箱": "10盒"}, "粒", "240"),
        ({"规格": "0.25g×24粒/盒", "净含量": "0.25g", "装箱": "10盒"}, "g", "60"),
        ({"规格": "1.2g×100片/盒", "净含量": "1.2g", "装箱": "10盒"}, "片", "1000"),
        ({"规格": "1.2g×100片/盒", "净含量": "1.2g", "装箱": "10盒"}, "g", "1200"),
        ({"规格": "1.2g×100片/盒", "净含量": "1.2g", "装箱": "10盒"}, "盒", "10"),
        ({"规格": "1.2g×100片/盒", "净含量": "1.2g", "装箱": "10盒"}, "箱", "1"),
        ({"规格": "100只/卷", "净含量": "100只", "包装": "10卷/提", "装箱": "6提"}, "只", "6000"),
        ({"规格": "100只/卷", "净含量": "100只", "包装": "10卷/提", "装箱": "6提"}, "箱", "1"),
        # 每粒剂量与盒内件数分开写时按内容层衔接，再按装箱盒数套外层。
        ({"规格": "24粒/盒 0.25g/粒"}, "g", "6"),
        ({"规格": "24粒/盒 0.25g/粒"}, "粒", "24"),
        ({"规格": "24粒/盒 0.25g/粒"}, "盒", "1"),
        ({"规格": "0.25g/粒 24粒/盒"}, "g", "6"),
        ({"规格": "0.25g×24粒", "装箱": "10盒"}, "粒", "240"),
        ({"规格": "0.25g×24粒", "装箱": "10盒"}, "g", "60"),
        ({"规格": "0.25g×24粒", "装箱": "10盒"}, "盒", "10"),
        ({"规格": "0.25g×24粒", "装箱": "10盒"}, "箱", "1"),
        # 计量单位后的「装」只是说明，不参与前后件数判断。
        ({"规格": "5斤装×2袋"}, "斤", "10"),
        ({"规格": "5斤装×2袋"}, "袋", "2"),
        ({"规格": "500ml装×6瓶"}, "ml", "3000"),
        ({"规格": "1kg装×4袋"}, "kg", "4"),
        ({"规格": "2.5L装×4桶"}, "L", "10"),
        # 每粒剂量写在净含量、盒内件数写在规格时，两个字段同样按内容层衔接。
        ({"规格": "24粒/盒", "净含量": "0.25g/粒", "装箱": "10盒"}, "g", "60"),
        ({"规格": "24粒/盒", "净含量": "0.25g/粒", "装箱": "10盒"}, "粒", "240"),
        ({"规格": "24粒/盒", "净含量": "0.25g/粒", "装箱": "10盒"}, "盒", "10"),
        ({"规格": "24粒/盒", "净含量": "0.25g/粒", "装箱": "10盒"}, "箱", "1"),
    ],
)
def test_purchase_size_merges_separate_pack_and_box_fields(
    attributes: dict[str, str], target_unit: str, expected: str | None
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="pack", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == (Fraction(expected) if expected is not None else None)


def test_purchase_weight_in_jin_keeps_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=2, unit="斤", region="测试地区")
    product = Product(
        platform="taobao", title="五常大米 500g", product_id="321",
        product_url="https://item.taobao.com/item.htm?id=321",
    )
    detail = ProductDetail(
        platform="taobao", title="五常大米 500g 真空装", product_id="321",
        product_url="https://item.taobao.com/item.htm?id=321", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="500g", attributes={"包装量": "500g"}, selected=True,
        available=True, price=20, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 2, "斤")
    assert (choice.unit_price, choice.total) == (20, 40)


def test_purchase_double_bag_panel_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=3, unit="袋", region="测试地区")
    product = Product(
        platform="taobao", title="大米 500g", product_id="681",
        product_url="https://item.taobao.com/item.htm?id=681",
    )
    detail = ProductDetail(
        platform="taobao", title="大米 500g 双袋装", product_id="681",
        product_url="https://item.taobao.com/item.htm?id=681", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="double-bag", attributes={"规格": "500g 双袋装"}, selected=True,
        available=True, price=25, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    # 「双袋装」是两袋装，3 袋正好两件规格、共 4 袋。
    assert (choice.packages, choice.quantity, choice.unit) == (2, 4, "袋")
    assert (choice.unit_price, choice.total) == (12.5, 50)


def test_purchase_tile_panel_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=8, unit="片", region="测试地区")
    product = Product(
        platform="taobao", title="瓷砖 600×600mm", product_id="682",
        product_url="https://item.taobao.com/item.htm?id=682",
    )
    detail = ProductDetail(
        platform="taobao", title="瓷砖 600×600mm 哑光", product_id="682",
        product_url="https://item.taobao.com/item.htm?id=682", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="tile-box", attributes={"规格": "4片 1.44㎡/箱"}, selected=True,
        available=True, price=30, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    # 一箱 4 片，8 片正好两箱；每箱 1.44㎡，可用于按面积核对覆盖量。
    assert (choice.packages, choice.quantity, choice.unit) == (2, 8, "片")
    assert (choice.unit_price, choice.total) == (7.5, 60)

    area_request = PurchaseRequirements(quantity=3, unit="平方米", region="测试地区")
    area_sku = SKU(
        sku_id="tile-box", attributes={"规格": "4片 1.44㎡/箱"}, selected=True,
        available=True, price=30, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [area_sku], area_request)
    area_verified, area_result = classify_purchase([product], area_request, [])

    assert area_verified and not area_result.pending
    (area_choice,) = area_result.choices
    # 需要 3㎡ 时买三箱，共 4.32㎡，单箱价 30 元。
    assert (area_choice.packages, area_choice.quantity, area_choice.unit) == (3, 4.32, "平方米")
    assert (area_choice.unit_price, area_choice.total) == (20.8333, 90)


def test_purchase_length_in_meters_keeps_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=5, unit="米", region="测试地区")
    product = Product(
        platform="taobao", title="数据线 1.5米", product_id="322",
        product_url="https://item.taobao.com/item.htm?id=322",
    )
    detail = ProductDetail(
        platform="taobao", title="数据线 1.5米 快充", product_id="322",
        product_url="https://item.taobao.com/item.htm?id=322", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="1.5米", attributes={"长度": "1.5米"}, selected=True,
        available=True, price=12, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (4, 6, "米")
    assert (choice.unit_price, choice.total) == (8, 48)


def test_purchase_combo_package_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=2500, unit="张", region="测试地区")
    product = Product(
        platform="taobao", title="晨光 A4 打印纸 500张", product_id="654",
        product_url="https://item.taobao.com/item.htm?id=654",
    )
    detail = ProductDetail(
        platform="taobao", title="晨光 A4 打印纸 500张复印纸", product_id="654",
        product_url="https://item.taobao.com/item.htm?id=654", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="combo", attributes={"包装量": "500张×3包"}, selected=True,
        available=True, price=30, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 3000, "张")
    assert (choice.unit_price, choice.total) == (0.02, 60)


def test_purchase_slash_combo_package_matches_packs_and_stays_orderable() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=3000, unit="张", region="测试地区")
    product = Product(
        platform="taobao", title="晨光 A4 打印纸 500张", product_id="656",
        product_url="https://item.taobao.com/item.htm?id=656",
    )
    detail = ProductDetail(
        platform="taobao", title="晨光 A4 打印纸 500张复印纸", product_id="656",
        product_url="https://item.taobao.com/item.htm?id=656", shipping=0,
        specifications={"delivery_region": "测试地区", "quantity_unit": "包"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="slash", attributes={"包装量": "500张/包×3包"}, quantity=3,
        selected=True, available=True, price=30, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 3000, "张")
    assert (choice.unit_price, choice.total) == (0.02, 60)


def test_purchase_boxed_combo_package_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=12000, unit="张", region="测试地区")
    product = Product(
        platform="taobao", title="晨光 A4 打印纸 500张", product_id="657",
        product_url="https://item.taobao.com/item.htm?id=657",
    )
    detail = ProductDetail(
        platform="taobao", title="晨光 A4 打印纸 500张复印纸", product_id="657",
        product_url="https://item.taobao.com/item.htm?id=657", shipping=0,
        specifications={"delivery_region": "测试地区", "quantity_unit": "箱"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="box", attributes={"包装量": "500张×20包/箱"}, quantity=1,
        selected=True, available=True, price=100, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 20000, "张")
    assert (choice.unit_price, choice.total) == (0.01, 200)


def test_purchase_parenthesized_carton_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=40, unit="瓶", region="测试地区")
    product = Product(
        platform="jd", title="农夫山泉 天然水 500ml", product_id="659",
        product_url="https://item.jd.com/659.html",
    )
    detail = ProductDetail(
        platform="jd", title="农夫山泉 天然水 500ml 整箱", product_id="659",
        product_url="https://item.jd.com/659.html", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="carton", attributes={"规格": "500ml×24瓶（整箱装2箱）"},
        selected=True, available=True, price=96, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (1, 48, "瓶")
    assert (choice.unit_price, choice.total) == (2, 96)


def test_purchase_three_level_package_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=6000, unit="g", region="测试地区")
    product = Product(
        platform="taobao", title="东北大米 500g", product_id="658",
        product_url="https://item.taobao.com/item.htm?id=658",
    )
    detail = ProductDetail(
        platform="taobao", title="东北大米 500g 真空装", product_id="658",
        product_url="https://item.taobao.com/item.htm?id=658", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="chain-box", attributes={"包装量": "500g×2包×3箱"}, selected=True,
        available=True, price=100, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 6000, "g")
    assert choice.total == 200


def test_purchase_count_chain_panel_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=12, unit="瓶", region="测试地区")
    product = Product(
        platform="taobao", title="饮用天然水 500ml", product_id="659",
        product_url="https://item.taobao.com/item.htm?id=659",
    )
    detail = ProductDetail(
        platform="taobao", title="饮用天然水 500ml 整件装", product_id="659",
        product_url="https://item.taobao.com/item.htm?id=659", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="case", attributes={"包装量": "1件12瓶500ml"}, selected=True,
        available=True, price=48, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (1, 12, "瓶")
    assert (choice.unit_price, choice.total) == (4.0, 48)


def test_purchase_three_level_slash_box_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=2, unit="箱", region="测试地区")
    product = Product(
        platform="taobao", title="东北大米 500g", product_id="660",
        product_url="https://item.taobao.com/item.htm?id=660",
    )
    detail = ProductDetail(
        platform="taobao", title="东北大米 500g 真空装", product_id="660",
        product_url="https://item.taobao.com/item.htm?id=660", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="chain-slash-box", attributes={"包装量": "500g×2袋 12盒/箱"},
        selected=True, available=True, price=120, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 2, "箱")
    assert choice.total == 240


def test_purchase_multilayer_carton_panel_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=24, unit="袋", region="测试地区")
    product = Product(
        platform="taobao", title="东北大米 500g", product_id="661",
        product_url="https://item.taobao.com/item.htm?id=661",
    )
    detail = ProductDetail(
        platform="taobao", title="东北大米 500g 真空袋装", product_id="661",
        product_url="https://item.taobao.com/item.htm?id=661", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="multilayer-carton", attributes={"包装量": "500g/袋，2袋/盒，12盒/箱"},
        selected=True, available=True, price=120, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (1, 24, "袋")
    assert choice.total == 120


def test_purchase_leading_layer_counts_become_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=12, unit="袋", region="测试地区")
    product = Product(
        platform="taobao", title="抽纸 500g", product_id="662",
        product_url="https://item.taobao.com/item.htm?id=662",
    )
    detail = ProductDetail(
        platform="taobao", title="抽纸 500g 整箱装", product_id="662",
        product_url="https://item.taobao.com/item.htm?id=662", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="leading-layer", attributes={"包装量": "12盒×2袋×500g/箱"},
        selected=True, available=True, price=60, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    # 一箱 12 盒、每盒 2 袋，12 袋正好半箱。
    assert (choice.packages, choice.quantity, choice.unit) == (1, 24, "袋")
    assert choice.total == 60


def test_purchase_count_first_container_panel_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=24, unit="瓶", region="测试地区")
    product = Product(
        platform="taobao", title="苏打水 500ml", product_id="663",
        product_url="https://item.taobao.com/item.htm?id=663",
    )
    detail = ProductDetail(
        platform="taobao", title="苏打水 500ml 整箱装", product_id="663",
        product_url="https://item.taobao.com/item.htm?id=663", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="count-first", attributes={"包装量": "每箱12瓶 每瓶500ml"},
        selected=True, available=True, price=60, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 24, "瓶")
    assert (choice.unit_price, choice.total) == (5, 120)


def test_purchase_paper_grammage_panel_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=1000, unit="张", region="测试地区")
    product = Product(
        platform="taobao", title="打印纸 A4 70g", product_id="664",
        product_url="https://item.taobao.com/item.htm?id=664",
    )
    detail = ProductDetail(
        platform="taobao", title="打印纸 A4 70g 500张/包", product_id="664",
        product_url="https://item.taobao.com/item.htm?id=664", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="grammage", attributes={"规格": "A4 70g 500张/包"},
        selected=True, available=True, price=25, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    # 70g 是纸张克重，每包 500 张；1000 张正好两包。
    assert (choice.packages, choice.quantity, choice.unit) == (2, 1000, "张")
    assert (choice.unit_price, choice.total) == (0.05, 50)


def test_purchase_sandpaper_mesh_panel_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=25, unit="张", region="测试地区")
    product = Product(
        platform="taobao", title="砂纸 120目", product_id="676",
        product_url="https://item.taobao.com/item.htm?id=676",
    )
    detail = ProductDetail(
        platform="taobao", title="砂纸 120目 10张/包", product_id="676",
        product_url="https://item.taobao.com/item.htm?id=676", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="mesh", attributes={"规格": "120目 10张/包"},
        selected=True, available=True, price=10, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    # 120目 是砂纸目数，每包 10 张；买 25 张要 3 包。
    assert (choice.packages, choice.quantity, choice.unit) == (3, 30, "张")
    assert (choice.unit_price, choice.total) == (1, 30)


def test_purchase_color_count_panel_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=2, unit="盒", region="测试地区")
    product = Product(
        platform="taobao", title="水彩笔 12色", product_id="677",
        product_url="https://item.taobao.com/item.htm?id=677",
    )
    detail = ProductDetail(
        platform="taobao", title="水彩笔 12色 1盒", product_id="677",
        product_url="https://item.taobao.com/item.htm?id=677", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="colors", attributes={"规格": "12色 1盒"},
        selected=True, available=True, price=15, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    # 12色 是配色数量，一盒算一盒；买 2 盒就是 2 盒。
    assert (choice.packages, choice.quantity, choice.unit) == (2, 2, "盒")
    assert (choice.unit_price, choice.total) == (15, 30)


def test_purchase_middle_pack_unit_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=12, unit="盒", region="测试地区")
    product = Product(
        platform="taobao", title="东北大米 500g", product_id="673",
        product_url="https://item.taobao.com/item.htm?id=673",
    )
    detail = ProductDetail(
        platform="taobao", title="东北大米 500g 真空盒装", product_id="673",
        product_url="https://item.taobao.com/item.htm?id=673", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="middle-box", attributes={"包装量": "500g/袋，2袋/盒，12盒/箱"},
        selected=True, available=True, price=120, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (1, 12, "盒")
    assert choice.total == 120


def test_purchase_content_per_roll_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=8, unit="卷", region="测试地区")
    product = Product(
        platform="taobao", title="垃圾袋 45×50cm", product_id="674",
        product_url="https://item.taobao.com/item.htm?id=674",
    )
    detail = ProductDetail(
        platform="taobao", title="垃圾袋 45×50cm 加厚", product_id="674",
        product_url="https://item.taobao.com/item.htm?id=674", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="per-roll", attributes={"规格": "45×50cm", "数量": "100只/卷", "包装": "5卷"},
        selected=True, available=True, price=25, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    # 一份规格含 5 卷，8 卷需要买 2 份。
    assert (choice.packages, choice.quantity, choice.unit) == (2, 10, "卷")
    assert (choice.unit_price, choice.total) == (5, 50)


def test_purchase_drug_dose_per_pill_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=30, unit="粒", region="测试地区")
    product = Product(
        platform="taobao", title="示例胶囊 0.25g", product_id="675",
        product_url="https://item.taobao.com/item.htm?id=675",
    )
    detail = ProductDetail(
        platform="taobao", title="示例胶囊 0.25g×24粒/盒", product_id="675",
        product_url="https://item.taobao.com/item.htm?id=675", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="per-pill", attributes={"规格": "0.25g×24粒/盒", "装箱": "10盒/箱"},
        selected=True, available=True, price=12, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    # 一份规格含 10 盒、每盒 24 粒，30 粒需要买 1 份。
    assert (choice.packages, choice.quantity, choice.unit) == (1, 240, "粒")
    assert (choice.unit_price, choice.total) == (0.05, 12)


def test_purchase_three_field_roll_chain_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=100, unit="卷", region="测试地区")
    product = Product(
        platform="taobao", title="保鲜袋 100只/卷", product_id="676",
        product_url="https://item.taobao.com/item.htm?id=676",
    )
    detail = ProductDetail(
        platform="taobao", title="保鲜袋 100只/卷 整箱", product_id="676",
        product_url="https://item.taobao.com/item.htm?id=676", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="three-layer",
        attributes={"规格": "100只/卷", "包装": "10卷/提", "装箱": "6提"},
        selected=True, available=True, price=30, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    # 一份规格是一整箱，含 6 提、每提 10 卷，100 卷需要买 2 份。
    assert (choice.packages, choice.quantity, choice.unit) == (2, 120, "卷")
    assert (choice.unit_price, choice.total) == (0.5, 60)


def test_purchase_split_middle_box_chain_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=10, unit="盒", region="测试地区")
    product = Product(
        platform="taobao", title="坚果 100g", product_id="677",
        product_url="https://item.taobao.com/item.htm?id=677",
    )
    detail = ProductDetail(
        platform="taobao", title="坚果 100g 整箱", product_id="677",
        product_url="https://item.taobao.com/item.htm?id=677", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="middle-box-chain",
        attributes={"净含量": "100g", "包装": "10袋/盒×4盒/箱"},
        selected=True, available=True, price=80, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    # 一份规格是一整箱，含 4 盒，10 盒需要买 3 份。
    assert (choice.packages, choice.quantity, choice.unit) == (3, 12, "盒")
    assert (choice.unit_price, choice.total) == (20, 240)


def test_purchase_equal_total_prefers_the_pack_with_less_over_supply() -> None:
    """总价相同时优先更贴近需求量的规格，避免为凑单多买。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=5, unit="片", region="测试地区")
    products = []
    for product_id, label in (("100", "10片/盒"), ("200", "6片/盒")):
        url = f"https://item.taobao.com/item.htm?id={product_id}"
        product = Product(
            platform="taobao", title=f"示例商品 {label}", product_id=product_id,
            product_url=url,
        )
        detail = ProductDetail(
            platform="taobao", title=f"示例商品 {label}", product_id=product_id,
            product_url=url, shipping=0,
            specifications={"delivery_region": "测试地区"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        sku = SKU(
            sku_id=product_id, attributes={"规格": label},
            selected=True, available=True, price=6, price_verified=True,
        )
        collect_purchase_evidence(product, detail, [sku], request)
        products.append(product)

    verified, result = classify_purchase(products, request, [])

    assert len(verified) == 2 and not result.pending
    first, second = result.choices
    assert (first.product_id, first.quantity, first.over_supply) == ("200", 6, 1)
    assert second.product_id == "100" and second.over_supply == 5


def test_purchase_cheaper_total_outranks_less_over_supply() -> None:
    """价格不同时仍先比总价，不能为了少买而选更贵的方案。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=5, unit="片", region="测试地区")
    products = []
    for product_id, label, price in (("100", "6片/盒", 6), ("200", "10片/盒", 5)):
        url = f"https://item.taobao.com/item.htm?id={product_id}"
        product = Product(
            platform="taobao", title=f"示例商品 {label}", product_id=product_id,
            product_url=url,
        )
        detail = ProductDetail(
            platform="taobao", title=f"示例商品 {label}", product_id=product_id,
            product_url=url, shipping=0,
            specifications={"delivery_region": "测试地区"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        sku = SKU(
            sku_id=product_id, attributes={"规格": label},
            selected=True, available=True, price=price, price_verified=True,
        )
        collect_purchase_evidence(product, detail, [sku], request)
        products.append(product)

    verified, result = classify_purchase(products, request, [])

    assert len(verified) == 2 and not result.pending
    assert result.choices[0].product_id == "200"
    assert result.choices[0].total == 5


@pytest.mark.parametrize(
    ("quantity", "packages", "purchased", "over_supply"),
    [
        (24, 1, 24, None),
        (25, 2, 48, 23),
        (1, 1, 24, 23),
        (72, 3, 72, None),
    ],
)
def test_purchase_choice_discloses_whole_pack_over_supply(
    quantity: int, packages: int, purchased: int, over_supply: int | None,
) -> None:
    """只能整箱购买时，建议必须写明请求量与超出量，避免多买却不自知。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=quantity, unit="袋", region="测试地区")
    product = Product(
        platform="taobao", title="示例商品", product_id="680",
        product_url="https://item.taobao.com/item.htm?id=680",
    )
    detail = ProductDetail(
        platform="taobao", title="示例商品 整箱", product_id="680",
        product_url="https://item.taobao.com/item.htm?id=680", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="whole-box", attributes={"规格": "500g/袋 2袋/盒 12盒/箱"},
        selected=True, available=True, price=10, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity) == (packages, purchased)
    assert choice.requested_quantity == quantity
    assert choice.over_supply == over_supply
    assert choice.total == 10 * packages


def test_purchase_choice_omits_over_supply_without_a_requested_unit() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(region="测试地区")
    product = Product(
        platform="taobao", title="示例商品", product_id="681",
        product_url="https://item.taobao.com/item.htm?id=681",
    )
    detail = ProductDetail(
        platform="taobao", title="示例商品 整箱", product_id="681",
        product_url="https://item.taobao.com/item.htm?id=681", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="whole-spec", attributes={"规格": "500g×2袋"},
        selected=True, available=True, price=10, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert choice.requested_quantity is None and choice.over_supply is None


@pytest.mark.parametrize(
    ("attributes", "quantity", "unit", "price", "packages", "per_pack", "unit_price"),
    [
        ("0.35g×12片×2板/盒×5盒/中包", 5, "盒", 50, 1, 5, 10),
        ("每提10卷 共6提", 100, "卷", 30, 2, 120, 0.5),
        ("每片0.25g 每板12片 每盒5板 每箱4盒", 20, "板", 50, 1, 20, 2.5),
        ("每片0.25g 每板12片 每盒5板 每箱4盒 共40板", 80, "板", 120, 2, 80, 3),
    ],
)
def test_purchase_four_layer_chain_and_each_total_are_one_shot_orderable_offers(
    attributes: str, quantity: int, unit: str, price: int, packages: int,
    per_pack: int, unit_price: float,
) -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=quantity, unit=unit, region="测试地区")
    product = Product(
        platform="taobao", title="示例商品", product_id="679",
        product_url="https://item.taobao.com/item.htm?id=679",
    )
    detail = ProductDetail(
        platform="taobao", title="示例商品 整箱", product_id="679",
        product_url="https://item.taobao.com/item.htm?id=679", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="four-layer", attributes={"规格": attributes},
        selected=True, available=True, price=price, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (packages, per_pack, unit)
    assert (choice.unit_price, choice.total) == (unit_price, price * packages)


def test_purchase_folded_bag_layer_becomes_a_one_shot_orderable_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=30, unit="包", region="测试地区")
    product = Product(
        platform="taobao", title="湿巾 10片 便携装", product_id="660",
        product_url="https://item.taobao.com/item.htm?id=660",
    )
    detail = ProductDetail(
        platform="taobao", title="湿巾 10片 便携装 整箱", product_id="660",
        product_url="https://item.taobao.com/item.htm?id=660", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="folded-bag", attributes={"包装量": "10片×3包×20袋/箱"},
        selected=True, available=True, price=18, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (1, 60, "包")
    assert (choice.unit_price, choice.total) == (0.3, 18)


def test_purchase_bag_wording_reads_as_the_same_package() -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="bag", attributes={"规格": "500g/袋", "包装": "3包"})
    for unit, expected in [("g", "1500"), ("袋", "3"), ("包", "3")]:
        amount = package_in_request_units(sku, PurchaseRequirements(unit=unit), None)
        assert amount == Fraction(expected)


def test_purchase_bag_wording_keeps_the_box_count() -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(
        sku_id="bag-box", attributes={"规格": "500g/袋", "包装": "3包", "装箱": "2箱"},
    )
    expected = {"g": "3000", "袋": "6", "包": "6", "箱": "2"}
    for unit, amount in expected.items():
        converted = package_in_request_units(sku, PurchaseRequirements(unit=unit), None)
        assert converted == Fraction(amount)


def test_purchase_bag_wording_does_not_merge_a_box_field() -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="box-bag", attributes={"规格": "500g/盒", "包装": "3包"})
    assert package_in_request_units(sku, PurchaseRequirements(unit="g"), None) is None


def test_purchase_separate_bag_fields_become_a_one_shot_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=1500, unit="g", region="测试地区")
    product = Product(
        platform="taobao", title="东北大米 500g", product_id="667",
        product_url="https://item.taobao.com/item.htm?id=667",
    )
    detail = ProductDetail(
        platform="taobao", title="东北大米 500g 真空装", product_id="667",
        product_url="https://item.taobao.com/item.htm?id=667", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="bag-fields", attributes={"规格": "500g/袋", "包装": "3包"}, selected=True,
        available=True, price=30, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (1, 1500, "g")
    assert choice.total == 30


def test_purchase_joined_label_becomes_a_one_shot_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=24, unit="瓶", region="测试地区")
    product = Product(
        platform="taobao", title="矿泉水 500ml", product_id="668",
        product_url="https://item.taobao.com/item.htm?id=668",
    )
    detail = ProductDetail(
        platform="taobao", title="矿泉水 500ml 整箱装", product_id="668",
        product_url="https://item.taobao.com/item.htm?id=668", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="joined", attributes={"包装量": "500ml；12瓶/箱"}, selected=True,
        available=True, price=50, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 24, "瓶")
    assert choice.total == 100


def test_purchase_split_box_pair_becomes_a_one_shot_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=20000, unit="张", region="测试地区")
    product = Product(
        platform="taobao", title="晨光 A4 打印纸 500张", product_id="669",
        product_url="https://item.taobao.com/item.htm?id=669",
    )
    detail = ProductDetail(
        platform="taobao", title="晨光 A4 打印纸 500张复印纸", product_id="669",
        product_url="https://item.taobao.com/item.htm?id=669", shipping=0,
        specifications={"delivery_region": "测试地区", "quantity_unit": "箱"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="split-pair", attributes={"包装量": "500张 20包/箱"}, quantity=1,
        selected=True, available=True, price=100, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 20000, "张")
    assert choice.total == 200


def test_purchase_outer_first_slash_pair_becomes_a_one_shot_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=20000, unit="张", region="测试地区")
    product = Product(
        platform="taobao", title="晨光 A4 打印纸 500张", product_id="671",
        product_url="https://item.taobao.com/item.htm?id=671",
    )
    detail = ProductDetail(
        platform="taobao", title="晨光 A4 打印纸 500张复印纸", product_id="671",
        product_url="https://item.taobao.com/item.htm?id=671", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="outer-first-pair", attributes={"包装量": "20包/箱 500张/包"},
        selected=True, available=True, price=100, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 20000, "张")
    assert choice.total == 200


def test_purchase_separate_pack_and_box_fields_become_a_one_shot_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=30000, unit="张", region="测试地区")
    product = Product(
        platform="taobao", title="晨光 A4 打印纸 500张", product_id="665",
        product_url="https://item.taobao.com/item.htm?id=665",
    )
    detail = ProductDetail(
        platform="taobao", title="晨光 A4 打印纸 500张复印纸", product_id="665",
        product_url="https://item.taobao.com/item.htm?id=665", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="three-fields",
        attributes={"数量": "500张", "包装": "3包", "装箱": "20箱"}, selected=True,
        available=True, price=100, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (1, 30000, "张")
    assert choice.total == 100


def test_purchase_bare_carton_count_becomes_a_one_shot_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=12, unit="盒", region="测试地区")
    product = Product(
        platform="taobao", title="东北大米 500g", product_id="674",
        product_url="https://item.taobao.com/item.htm?id=674",
    )
    detail = ProductDetail(
        platform="taobao", title="东北大米 500g 真空装", product_id="674",
        product_url="https://item.taobao.com/item.htm?id=674", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="bare-carton",
        attributes={"净含量": "500g", "包装": "2袋", "装箱": "12盒"}, selected=True,
        available=True, price=120, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (1, 12, "盒")
    assert choice.total == 120


def test_purchase_packaging_prefix_becomes_a_one_shot_offer() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=12, unit="瓶", region="测试地区")
    product = Product(
        platform="taobao", title="矿泉水 500ml", product_id="675",
        product_url="https://item.taobao.com/item.htm?id=675",
    )
    detail = ProductDetail(
        platform="taobao", title="矿泉水 500ml 盒装", product_id="675",
        product_url="https://item.taobao.com/item.htm?id=675", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="packed-prefix", attributes={"规格": "盒装500ml×12瓶"}, selected=True,
        available=True, price=60, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (1, 12, "瓶")
    assert choice.total == 60


def test_purchase_three_level_package_matches_detail_box_quantity() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=6, unit="箱", region="测试地区")
    product = Product(
        platform="taobao", title="东北大米 500g", product_id="664",
        product_url="https://item.taobao.com/item.htm?id=664",
    )
    detail = ProductDetail(
        platform="taobao", title="东北大米 500g 真空装", product_id="664",
        product_url="https://item.taobao.com/item.htm?id=664", shipping=0,
        specifications={"delivery_region": "测试地区", "quantity_unit": "箱"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="chain-detail-box", attributes={"包装量": "500g×2包×3箱"}, quantity=3,
        selected=True, available=True, price=100, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 6, "箱")
    assert choice.total == 200


def test_purchase_attributes_split_into_size_and_pack_count_stay_orderable() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=3000, unit="张", region="测试地区")
    product = Product(
        platform="taobao", title="晨光 A4 打印纸 500张", product_id="659",
        product_url="https://item.taobao.com/item.htm?id=659",
    )
    detail = ProductDetail(
        platform="taobao", title="晨光 A4 打印纸 500张复印纸", product_id="659",
        product_url="https://item.taobao.com/item.htm?id=659", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="split", attributes={"数量": "500张", "包装": "3包"}, selected=True,
        available=True, price=30, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 3000, "张")
    assert (choice.unit_price, choice.total) == (0.02, 60)


def test_purchase_boxed_combo_matches_a_detail_quantity_counted_in_packs() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    def probe(quantity: int):
        request = PurchaseRequirements(quantity=3, unit="箱", region="测试地区")
        product = Product(
            platform="taobao", title="晨光 A4 打印纸 500张", product_id="658",
            product_url="https://item.taobao.com/item.htm?id=658",
        )
        detail = ProductDetail(
            platform="taobao", title="晨光 A4 打印纸 500张复印纸", product_id="658",
            product_url="https://item.taobao.com/item.htm?id=658", shipping=0,
            specifications={"delivery_region": "测试地区", "quantity_unit": "包"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        sku = SKU(
            sku_id="box", attributes={"包装量": "500张×20包/箱"}, quantity=quantity,
            selected=True, available=True, price=100, price_verified=True,
        )
        collect_purchase_evidence(product, detail, [sku], request)
        return classify_purchase([product], request, [])

    verified, result = probe(20)

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (3, 3, "箱")
    assert (choice.unit_price, choice.total) == (100, 300)

    verified, result = probe(10)
    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["total", "quantity"]
    assert "详情页单件数量「10包」" in pending.checks["quantity"]


def test_purchase_combo_package_matches_a_detail_quantity_counted_in_packs() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=2500, unit="张", region="测试地区")
    product = Product(
        platform="taobao", title="晨光 A4 打印纸 500张", product_id="655",
        product_url="https://item.taobao.com/item.htm?id=655",
    )
    detail = ProductDetail(
        platform="taobao", title="晨光 A4 打印纸 500张复印纸", product_id="655",
        product_url="https://item.taobao.com/item.htm?id=655", shipping=0,
        specifications={"delivery_region": "测试地区", "quantity_unit": "包"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="combo", attributes={"包装量": "500张×3包"}, quantity=3,
        selected=True, available=True, price=30, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 3000, "张")
    assert (choice.unit_price, choice.total) == (0.02, 60)


@pytest.mark.parametrize(
    "attributes",
    [
        {"数量": "500张", "包装量": "400张"},
        {"包装": "3包", "装箱": "20箱"},
    ],
)
def test_purchase_conflicting_package_labels_offer_whole_spec_purchase(
    attributes: dict[str, str],
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="pack", attributes=attributes)
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="张"), None)
    assert reason is not None
    assert "按整份规格购买" in reason


@pytest.mark.parametrize("target_unit", ["件", "箱", "提", "桶"])
def test_purchase_outer_pack_unit_defaults_to_one_spec(target_unit: str) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="one", attributes={"颜色": "黑色"})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(1)


def test_purchase_by_box_without_a_package_label_stays_orderable() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=2, unit="箱", region="测试地区")
    product = Product(
        platform="taobao", title="测试商品", product_id="660",
        product_url="https://item.taobao.com/item.htm?id=660",
    )
    detail = ProductDetail(
        platform="taobao", title="测试商品", product_id="660",
        product_url="https://item.taobao.com/item.htm?id=660", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="box", attributes={"颜色": "黑色"}, selected=True,
        available=True, price=100, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 2, "箱")
    assert (choice.unit_price, choice.total) == (100, 200)


def test_purchase_combo_package_conflicts_with_detail_quantity_as_pending() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=2, unit="张", region="测试地区")
    product = Product(platform="taobao", title="测试商品", product_id="1")
    detail = ProductDetail(
        platform="taobao", title="测试商品", product_id="1", shipping=0,
        specifications={"delivery_region": "测试地区", "quantity_unit": "张"},
        purchase_evidence={"delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    sku = SKU(
        sku_id="combo", attributes={"包装量": "500张×3包"}, quantity=1000,
        selected=True, available=True, price=30, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    _, result = classify_purchase([product], request, [])

    (pending,) = result.pending
    assert "quantity" in pending.missing
    assert "500张×3包" in pending.checks["quantity"]
    assert "不一致" in pending.checks["quantity"]
    assert "按整份规格购买" in pending.checks["quantity"]


@pytest.mark.parametrize(
    ("label", "detail_quantity", "detail_unit", "target_unit", "expected"),
    [
        ("500ml×6瓶【12瓶】", 12, "瓶", "瓶", None),
        ("500ml【250ml】", 250, "ml", "ml", None),
        ("500ml【250ml】", 250, "ml", "件", None),
        ("1kg 400g/袋 2袋", 2, "袋", "袋", None),
        ("1kg 400g/袋 2袋", 800, "g", "g", None),
        ("500ml（250ml）", 250, "ml", "ml", None),
        ("200抽×3盒 12盒/箱", 12, "盒", "盒", None),
        ("12瓶 500ml 24瓶", 24, "瓶", "瓶", None),
        ("500g×2袋+赠品200g", 2, "袋", "袋", None),
        ("500g×2袋+赠品200g", 200, "g", "g", None),
        ("500ml×6瓶 赠100g", 6, "瓶", "瓶", None),
        ("500ml×6瓶 赠100g", 100, "g", "g", None),
        ("500ml 6瓶/箱 12瓶", 12, "瓶", "瓶", None),
        ("500ml/瓶 6瓶/箱 12瓶", 12, "瓶", "瓶", None),
        ("500ml 6瓶/箱 12瓶", 2, "箱", "箱", None),
        ("2.5kg 4斤", 2500, "g", "g", None),
        ("500g 5斤", 500, "g", "g", None),
        ("1.5L 1000ml", 1500, "ml", "ml", None),
        ("500ml×6瓶 每瓶250ml", 6, "瓶", "瓶", None),
        ("500ml×6瓶 每瓶250ml", 3000, "ml", "ml", None),
        ("500ml×12瓶/箱（每瓶250ml）", 12, "瓶", "瓶", None),
        ("500g×2袋 每袋250g", 2, "袋", "袋", None),
        ("12瓶/箱 每袋500g", 12, "瓶", "瓶", None),
        ("共5斤 500g×2袋", 2, "袋", "袋", None),
        ("共5斤 500g×2袋", 1000, "g", "g", None),
        ("500g*5袋 3kg/箱", 5, "袋", "袋", None),
        ("500g*5袋 3kg/箱", 2500, "g", "g", None),
        # 同一规格把箱内件数与容量乘数各写一遍且不一致，详情数量不能任选一侧。
        ("6瓶/箱 500ml×12", 6, "瓶", "瓶", None),
        ("6瓶/箱 500ml×12", 12, "瓶", "瓶", None),
        ("6瓶/箱 500ml×12", 6000, "ml", "ml", None),
        ("6袋/箱 500g×2", 2, "袋", "袋", None),
        # 多段数量已经暴露重复层、同义层或相邻层断链，详情数量不能替代层级确认。
        ("12盒×2盒×500g/箱", 24, "盒", "盒", None),
        ("12盒×2盒×500g/箱", 12000, "g", "g", None),
        ("12包×2袋×500g/箱", 24, "袋", "袋", None),
        ("每片0.25g 每板12片 每盒5板 每箱4板", 240, "片", "片", None),
        ("每片0.25g 每板12片 每盒5板 每箱4板", 60, "g", "g", None),
        ("每盒12袋 每瓶500g", 12, "袋", "袋", None),
        ("每箱6瓶 2箱 3盒", 12, "瓶", "瓶", None),
        # 总量与片/枚数没有写明每件关系，详情数量不能只选总量或件数一侧。
        ("共1kg 500g 3片", 1000, "g", "g", None),
        ("共1kg 500g 3片", 3, "片", "片", None),
        ("500g 3片 总1kg", 1000, "g", "g", None),
        ("500g 3片 总1kg", 3, "片", "片", None),
        ("500g 3片 共2盒", 3, "片", "片", None),
        ("500g 3片 共2盒", 2, "盒", "盒", 2),
        ("每片500g 3片 共2盒", 6, "片", "片", 6),
        ("共2盒 每片500g 3片", 6, "片", "片", 6),
        ("共2盒 每片500g 3片", 3000, "g", "g", 3000),
        ("每片500g 3片 共2片", 2, "片", "片", None),
        ("500g×3片 共2片", 2, "片", "片", None),
        ("共3片 每片500g 3片", 3, "片", "片", 3),
        ("500g 3片", 500, "g", "g", None),
        ("500g 3片", 3, "片", "片", None),
        ("冻干 3片 500g", 500, "g", "g", None),
        ("鸡蛋 30枚 1.5kg", 1500, "g", "g", None),
        ("鸡蛋 30枚 1.5kg", 30, "枚", "枚", None),
        # 不同物理维度不能相加成一个详情数量，也不能由详情数量压成件数。
        ("50ml+15ml+0.5g", 65, "ml", "ml", None),
        ("50ml+15ml+0.5g", 500, "g", "g", None),
        ("50ml+15ml+0.5g", 3, "件", "件", None),
        ("50ml/瓶+0.5g/瓶+10ml/瓶", 3, "瓶", "瓶", None),
        # 一致的详情数量、总量复核、每件复核、等价计量、同单位赠品与明确箱数仍可报价。
        # 明确乘号、每件含量、同维度求和和独立计数单位不属于上述真歧义。
        ("500g×3片", 3, "片", "片", 3),
        ("500g×3片", 1500, "g", "g", 1500),
        ("共1500g 500g×3片", 3, "片", "片", 3),
        ("共1500g 500g×3片", 1500, "g", "g", 1500),
        ("每片500g 3片 共1500g", 3, "片", "片", 3),
        ("每片500g 3片 共1500g", 1500, "g", "g", 1500),
        ("每片500g 3片", 1500, "g", "g", 1500),
        ("50ml+15ml+10ml", 75, "ml", "ml", 75),
        ("1kg+500g+250g", 1750, "g", "g", 1750),
        ("50ml×1支+15ml×2支", 3, "支", "支", 3),
        ("50ml×1支+15ml×2支", 80, "ml", "ml", 80),
        ("500张100抽", 500, "张", "张", 500),
        ("500g/2袋", 2, "袋", "袋", 2),
        ("500g 约20小包", 500, "g", "g", 500),
        ("500g(瓶装)", 500, "g", "g", 500),
        # 已解析多层规格的详情数量可以按任意明确层计数；单段含量仍可合法补足信息。
        ("12盒×2袋×500g/箱", 24, "袋", "袋", 24),
        ("12盒×2袋×500g/箱", 12, "盒", "盒", 12),
        ("12盒×2袋×500g/箱", 1, "箱", "箱", 1),
        ("每片0.25g 每板12片 每盒5板 每箱4盒", 240, "片", "片", 240),
        ("每片0.25g 每板12片 每盒5板 每箱4盒", 20, "板", "板", 20),
        ("每片0.25g 每板12片 每盒5板 每箱4盒", 4, "盒", "盒", 4),
        ("每片0.25g 每板12片 每盒5板 每箱4盒", 1, "箱", "箱", 1),
        ("每盒12袋 每袋500g", 12, "袋", "袋", 12),
        ("每包500张", 500, "张", "张", 500),
        ("500g*2*12", 24, "袋", "袋", 24),
        ("6瓶/箱 500ml×6", 6, "瓶", "瓶", 6),
        ("6瓶/箱 500ml×6", 3000, "ml", "ml", 3000),
        ("6瓶/箱 500ml×6", 1, "箱", "箱", 1),
        ("2袋/箱 500g×2", 2, "袋", "袋", 2),
        ("共1kg 500g×2袋", 2, "袋", "袋", 2),
        ("共1kg 500g×2袋", 1000, "g", "g", 1000),
        ("500g*5袋 2.5kg/箱", 5, "袋", "袋", 5),
        ("500g*5袋 2.5kg/箱", 1, "箱", "箱", 1),
        ("500ml×6瓶 每瓶500ml", 6, "瓶", "瓶", 6),
        ("500ml×12瓶/箱（每瓶500ml）", 12, "瓶", "瓶", 12),
        ("500g×2袋 每袋500g", 2, "袋", "袋", 2),
        ("2.5kg 5斤", 2500, "g", "g", 2500),
        ("1.5L 1500ml", 1500, "ml", "ml", 1500),
        ("500ml 6瓶/箱 2箱", 2, "箱", "箱", 2),
        ("500ml 6瓶/箱 2箱", 12, "瓶", "瓶", 12),
        ("500g×2袋 赠1袋", 2, "袋", "袋", 2),
        ("500ml×6瓶", 6, "瓶", "瓶", 6),
        ("1kg 500g/袋 2袋", 2, "袋", "袋", 2),
    ],
)
def test_purchase_detail_quantity_respects_spec_panel(
    label: str,
    detail_quantity: int,
    detail_unit: str,
    target_unit: str,
    expected: int | None,
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    sku = SKU(sku_id="detail-conflict", attributes={"规格": label}, quantity=detail_quantity)
    request = PurchaseRequirements(unit=target_unit)
    amount = package_in_request_units(sku, request, detail_unit)
    if expected is None:
        assert amount is None
        assert quantity_gap_reason(sku, request, detail_unit) is not None
    else:
        assert amount == Fraction(expected)


def test_purchase_by_item_ignores_a_package_content_conflict() -> None:
    """按件数采购时一份规格就是一件，净含量冲突不影响包数与应付金额。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=2, unit="件", region="测试地区")
    product = Product(
        platform="taobao", title="测试商品", product_id="1",
        product_url="https://item.taobao.com/item.htm?id=1",
    )
    detail = ProductDetail(
        platform="taobao", title="测试商品", product_id="1",
        product_url="https://item.taobao.com/item.htm?id=1", shipping=0,
        specifications={"delivery_region": "测试地区", "quantity_unit": "张"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="combo", attributes={"包装量": "500张×3包"}, quantity=1000,
        selected=True, available=True, price=30, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 2, "件")
    assert (choice.unit_price, choice.total) == (30, 60)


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


def test_count_unit_purchase_treats_one_specification_as_one_item() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    def probe(unit: str):
        request = PurchaseRequirements(quantity=2, unit=unit, region="测试地区")
        detail = ProductDetail(
            platform="taobao", title="测试商品", product_id="1", shipping=0,
            product_url="https://item.taobao.com/item.htm?id=1",
            specifications={"delivery_region": "测试地区"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        sku = SKU(
            sku_id="black", attributes={"颜色": "黑色"}, selected=True,
            available=True, price=10, price_verified=True,
        )
        product = Product(
            platform="taobao", title="测试商品", product_id="1",
            product_url="https://item.taobao.com/item.htm?id=1",
        )
        collect_purchase_evidence(product, detail, [sku], request)
        return product

    product = probe("件")
    verified, result = classify_purchase(
        [product], PurchaseRequirements(quantity=2, unit="件", region="测试地区"), []
    )
    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 2, "件")
    assert (choice.unit_price, choice.total) == (10, 20)

    product = probe("g")
    request = PurchaseRequirements(quantity=2, unit="g", region="测试地区")
    _, report = classify_purchase([product], request, [])
    (pending,) = report.pending
    assert "quantity" in pending.missing and "total" in pending.missing


def test_a_graphics_card_counted_in_cards_is_verified_in_one_run() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=2, unit="张", region="测试地区")
    detail = ProductDetail(
        platform="taobao", title="测试显卡", product_id="1", shipping=0,
        product_url="https://item.taobao.com/item.htm?id=1",
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="gpu", attributes={"型号": "RTX 3060"}, selected=True,
        available=True, price=2100, price_verified=True,
    )
    product = Product(
        platform="taobao", title="测试显卡", product_id="1",
        product_url="https://item.taobao.com/item.htm?id=1",
    )
    collect_purchase_evidence(product, detail, [sku], request)

    verified, result = classify_purchase([product], request, [])
    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 2, "张")
    assert (choice.unit_price, choice.total) == (2100, 4200)


def test_a_page_label_title_is_not_presented_as_the_ordering_name() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    def probe(title: str) -> str | None:
        request = PurchaseRequirements(region="测试地区")
        detail = ProductDetail(
            platform="taobao", title=title, product_id="1", shipping=0,
            product_url="https://item.taobao.com/item.htm?id=1",
            specifications={"delivery_region": "测试地区"},
            purchase_evidence={
                "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
                "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            },
        )
        sku = SKU(
            sku_id="only", attributes={"颜色": "黑色"}, selected=True,
            available=True, price=10, price_verified=True,
        )
        product = Product(
            platform="taobao", title=title, product_id="1",
            product_url="https://item.taobao.com/item.htm?id=1",
        )
        collect_purchase_evidence(product, detail, [sku], request)
        verified, result = classify_purchase([product], request, [])
        assert verified
        (choice,) = result.choices
        return choice.title

    assert probe("商品详情") is None
    assert probe("茅台") == "茅台"


@pytest.mark.parametrize(
    ("package_label", "unit", "needle"),
    [
        ("500ml", "kg", "不能换算"),
        (None, "g", "未标注单件容量"),
    ],
)
def test_purchase_quantity_gap_explains_what_to_confirm(
    package_label: str | None, unit: str, needle: str
) -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=2, unit=unit, region="测试地区")
    detail = ProductDetail(
        platform="taobao", title="测试商品", product_id="1", shipping=0,
        product_url="https://item.taobao.com/item.htm?id=1",
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    attributes = {"包装量": package_label} if package_label else {"颜色": "黑色"}
    sku = SKU(
        sku_id="pack", attributes=attributes, selected=True,
        available=True, price=10, price_verified=True,
    )
    product = Product(
        platform="taobao", title="测试商品", product_id="1",
        product_url="https://item.taobao.com/item.htm?id=1",
    )
    collect_purchase_evidence(product, detail, [sku], request)

    _, result = classify_purchase([product], request, [])
    (pending,) = result.pending
    assert "quantity" in pending.missing
    assert needle in pending.checks["quantity"]
    assert needle in pending.checks["total"]
    assert "省略 purchase.unit" in pending.checks["quantity"]
    assert "省略 purchase.unit" in pending.checks["total"]


def test_purchase_whole_box_without_inner_count_explains_the_gap() -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    sku = SKU(sku_id="whole-box", attributes={"净含量": "500g", "包装": "整箱装"})
    # 页面只写整箱装时，一份规格就是一整箱。
    assert package_in_request_units(sku, PurchaseRequirements(unit="箱"), None) == Fraction(1)
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="袋"), None)
    assert reason is not None
    assert "未写箱内「袋」数" in reason


def test_purchase_whole_box_with_only_a_bottle_size_does_not_count_one_bottle() -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    sku = SKU(sku_id="whole-box-bottle", attributes={"规格": "500ml/瓶", "包装": "整箱装"})
    # 「500ml/瓶」只说明每瓶容量，整箱装又说明按箱出售，箱内瓶数仍未标注。
    assert package_in_request_units(sku, PurchaseRequirements(unit="箱"), None) == Fraction(1)
    assert package_in_request_units(sku, PurchaseRequirements(unit="瓶"), None) is None
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="瓶"), None)
    assert reason is not None
    assert "未写箱内「瓶」数" in reason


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
    # 续采的覆盖信息要累计暂停前读过的页，不能只报本轮页数。
    assert resumed.purchase.coverage["taobao"].pages == 2
    assert resumed.stats[0].pages == 2
    assert [offer.product.product_id for offer in resumed.purchase.pending] == ["2"]
    assert adapter.opened == 1


@pytest.mark.parametrize(
    ("status", "fee", "expected_status", "expected_fee"),
    [
        ("可配送", "运费：¥5.00", "confirmed", 5),
        ("可配送", "包邮", "confirmed", 0),
        ("可配送", "满99元包邮", "unknown", None),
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


def test_delivery_region_mismatch_names_both_regions() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(sku={"规格": "A4"}, region="上海市浦东新区")
    detail = ProductDetail(
        platform="taobao", title="测试商品", product_id="1", shipping=0,
        product_url="https://item.taobao.com/item.htm?id=1",
        specifications={"delivery_region": "杭州市"},
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
            for key in ("delivery", "link")
        },
    )
    sku = SKU(
        sku_id="1", attributes={"规格": "A4"}, selected=True, available=True,
        price=10, price_verified=True,
    )
    product = Product(platform="taobao", title="测试商品", product_id="1")
    collect_purchase_evidence(product, detail, [sku], request)

    excluded = []
    verified, result = classify_purchase([product], request, excluded)
    assert not verified and not excluded
    (pending,) = result.pending
    assert pending.missing == ["delivery", "total"]
    assert pending.checks["delivery"] == (
        "详情页配送地区为「杭州市」，与请求的「上海市浦东新区」不一致；"
        "可将 purchase.region 设为「杭州市」重新核价"
    )
    assert pending.product.shipping is None and pending.product.actual_price is None


def _region_probe(observed_region: str, requested_region: str):
    from models.product import ProductDetail
    from models.sku import SKU

    request = PurchaseRequirements(sku={"规格": "A4"}, region=requested_region)
    detail = ProductDetail(
        platform="taobao", title="测试商品", product_id="1", shipping=0,
        product_url="https://item.taobao.com/item.htm?id=1",
        specifications={"delivery_region": observed_region},
        purchase_evidence={
            key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
            for key in ("delivery", "link")
        },
    )
    sku = SKU(
        sku_id="1", attributes={"规格": "A4"}, selected=True, available=True,
        price=10, price_verified=True,
    )
    return Product(platform="taobao", title="测试商品", product_id="1"), detail, sku, request


def test_a_more_specific_delivery_region_supports_the_requested_region() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _region_probe("上海市浦东新区", "上海")
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert choice.delivery_region == "上海市浦东新区"
    assert (choice.shipping, choice.total) == (0, 10)


def test_a_vaguer_delivery_region_stays_pending_with_the_observed_one() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _region_probe("上海", "上海市浦东新区")
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert "上海市浦东新区" in pending.checks["delivery"]
    assert "purchase.region 设为「上海」" in pending.checks["delivery"]


@pytest.mark.parametrize(("observed", "requested"), [
    ("上海市浦东新区 ", "上海市浦东新区"),
    (" 上海市浦东新区", "上海 市 浦东新区"),
])
def test_delivery_region_ignores_width_and_padding(observed, requested) -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, sku, request = _region_probe(observed, requested)
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert choice.delivery_region == observed.strip()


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


@pytest.mark.parametrize(("opened_id", "expected", "canonical_supported"), [
    ("123", "confirmed", True),
    ("123", "confirmed", False),
    ("456", "rejected", True),
])
def test_taobao_purchase_link_reopens_and_compares_product_id(
    opened_id, expected, canonical_supported,
) -> None:
    from adapters.taobao import TaobaoAdapter
    from core.adb import ActivityIntent, parse_foreground_intent
    from core.device import DeviceController
    from tests.helpers import FakeDriver, load_fixture

    url = "https://e.tb.cn/h.TestLink?tracking=fixture"
    canonical = "https://item.taobao.com/item.htm?id=123"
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
            if uri == canonical and not canonical_supported:
                return False
            assert package_name == "com.taobao.taobao"
            assert uri == (canonical if canonical_supported else url)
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
    assert detail.product_url == (canonical if canonical_supported else url)
    assert detail.purchase_evidence["link"].status == expected
    assert driver.current == original
    assert driver.back_count == 1


def test_documented_stock_and_delivery_states_are_excluded_or_pending() -> None:
    from services.recommendation import classify_purchase

    case = CASES["A03"]
    now = now_cn()
    required = ("identity", "sku", "stock", "delivery", "link", "total")

    def product(index: int, **overrides: PurchaseEvidence) -> Product:
        evidence = {
            key: PurchaseEvidence(status="confirmed", checked_at=now) for key in required
        }
        evidence.update(overrides)
        return Product(
            platform="taobao",
            title=f"测试商品{index}",
            product_url=f"https://example.com/item/{index}",
            actual_price=10,
            purchase_evidence=evidence,
        )

    out_of_stock = product(1, stock=PurchaseEvidence(status="rejected", checked_at=now))
    undeliverable = product(2, delivery=PurchaseEvidence(status="rejected", checked_at=now))
    unknown_stock = product(3, stock=PurchaseEvidence(status="unknown", checked_at=now))
    excluded = []
    verified, result = classify_purchase(
        [out_of_stock, undeliverable, unknown_stock],
        PurchaseRequirements(region=case["request"]["region"]),
        excluded,
    )

    assert not verified
    assert [item.reason for item in excluded] == ["purchase:stock", "purchase:delivery"]
    (candidate,) = result.pending
    assert candidate.product is unknown_stock
    assert candidate.missing == ["stock"]
    assert candidate.checks["stock"] == "确认目标规格的可购数量满足采购量"


def test_partial_platform_failure_keeps_completed_results() -> None:
    from models.result import SearchParams
    from services.search import SearchService
    from storage.database import Database
    from storage.repository import ProductRepository, TaskRepository
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter

    case = CASES["A10"]

    class TimeoutAdapter(FakeAdapter):
        def get_product_list(self) -> list[Product]:
            raise RuntimeError("timeout")

    class WorkingAdapter(FakeAdapter):
        platform = "jd"

        def get_product_list(self) -> list[Product]:
            return [
                Product(
                    platform="jd",
                    title="A4打印纸 80g 500张",
                    display_price=9,
                    product_id="1",
                    product_url="https://item.jd.com/1.html",
                )
            ]

    database = Database(":memory:")
    service = SearchService(
        adapters={
            "taobao": TimeoutAdapter(load_fixture("taobao_list.xml")),
            "jd": WorkingAdapter(load_fixture("taobao_list.xml")),
        },
        repository=ProductRepository(database),
        task_repository=TaskRepository(database),
        sleep=lambda _: None,
    )
    result = service.search(
        SearchParams(
            platforms=list(case["observed"]),
            keyword="A4打印纸",
            purchase=PurchaseRequirements(region="测试地区"),
        )
    )

    stats = {stat.platform: stat for stat in result.stats}
    assert stats["taobao"].status == "failed"
    assert stats["jd"].status == "completed"
    assert set(case["expected"]["keep_platforms"]) == {
        stat.platform for stat in result.stats if stat.status == "completed"
    }
    assert set(case["expected"]["report_platforms"]) == {
        stat.platform for stat in result.stats if stat.status == "failed"
    }
    assert result.purchase is not None
    assert [item.product.platform for item in result.purchase.pending] == ["jd"]
    assert any("检索失败" in item.title for item in result.excluded)


def test_conflicting_listing_ocr_and_detail_prices_need_unique_sku() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    case = CASES["A05"]
    observed, expected = case["observed"], case["expected"]
    request = PurchaseRequirements(region="测试地区", unit="张")

    def listing_and_detail() -> tuple[Product, ProductDetail]:
        product = Product(
            platform="taobao",
            title="A4打印纸 500张",
            display_price=observed["listing_price"],
            product_id="1",
        )
        detail = ProductDetail(
            platform="taobao",
            title="A4打印纸 500张",
            product_id="1",
            shipping=0,
            product_url="https://item.taobao.com/item.htm?id=1",
            specifications={
                "delivery_region": "测试地区",
                "observed_sku_prices": {"prominent_price": f"¥{observed['ocr_price']}"},
            },
            purchase_evidence={
                key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
                for key in ("delivery", "link")
            },
        )
        return product, detail

    def selected_sku(suffix: str) -> SKU:
        return SKU(
            sku_id=suffix,
            attributes={"数量": "500张"},
            selected=True,
            available=True,
            price=observed["matched_detail_price"],
            price_verified=True,
        )

    product, detail = listing_and_detail()
    collect_purchase_evidence(product, detail, [selected_sku("a")], request)
    assert product.actual_price == expected["sku_price"]
    verified, _ = classify_purchase([product], request, [])
    assert verified == [product]

    product, detail = listing_and_detail()
    collect_purchase_evidence(product, detail, [selected_sku("a"), selected_sku("b")], request)
    assert product.actual_price is None
    _, result = classify_purchase([product], request, [])
    assert result.status == case["unmatched_expected"]["eligibility"]
    assert "total" in result.pending[0].missing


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
    assert product.purchase_evidence["identity"].status == "unknown"

    detail.purchase_evidence["link"] = PurchaseEvidence(status="confirmed", checked_at=now_cn())
    collect_purchase_evidence(product, detail, [], request)
    assert product.purchase_evidence["identity"].status == "confirmed"
    assert product.purchase_evidence["identity"].observed == "123"

    detail.title = "晨光A4复印打印纸80g500张办公用纸"
    collect_purchase_evidence(product, detail, [], request)
    assert product.purchase_evidence["identity"].status == "unknown"


def _purchase_probe(*, detail_title: str, available_packages: int | None = None,
                    stock_label: str | None = None, attributes: dict[str, str] | None = None,
                    quantity: int = 1500, stock_count: int | None = None):
    from models.product import ProductDetail
    from models.sku import SKU

    request = PurchaseRequirements(quantity=quantity, unit="张", region="测试地区")
    product = Product(
        platform="taobao", title="晨光 A4 打印纸 500张", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
    )
    specifications: dict[str, object] = {"delivery_region": "测试地区"}
    if available_packages is not None:
        specifications["available_packages"] = available_packages
    if stock_label is not None:
        specifications["observed_sku_prices"] = {
            "price_label": "发起拼单", "prominent_price": "¥10", "stock_label": stock_label,
        }
    detail = ProductDetail(
        platform="taobao", title=detail_title, product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123", shipping=0,
        specifications=specifications,
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="500张", attributes=attributes or {"数量": "500张"}, selected=True,
        available=True, stock_count=stock_count, price=10, price_verified=True,
    )
    return product, detail, [sku], request


def test_a_generic_detail_title_is_not_shown_as_the_product_title() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="商品详情", available_packages=3, quantity=500,
    )
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    assert product.title == "晨光 A4 打印纸 500张"
    (choice,) = result.choices
    assert choice.title == "晨光 A4 打印纸 500张"


def test_a_generic_detail_title_is_reported_as_not_a_product_title() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="商品详情", attributes={"颜色": "黑色"}, quantity=500,
    )
    request = request.model_copy(update={"required_title_terms": ["500张"]})
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    check = pending.checks["sku"]
    assert "「商品详情」不是商品标题" in check
    assert "500张" in check
    assert "详情标题与已选规格" not in check


def test_multi_package_purchase_reports_the_insufficient_stock() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="晨光 A4 打印纸 500张", available_packages=2,
    )
    collect_purchase_evidence(product, detail, skus, request)
    excluded = []
    verified, result = classify_purchase([product], request, excluded)

    assert not verified and not result.pending
    (item,) = excluded
    assert item.reason == "purchase:stock"
    assert item.evidence_reasons == {
        "stock": "详情页显示目标规格可购 2 件，少于一次购买所需 3 件",
    }


def test_a_read_sku_stock_count_limits_a_multi_package_order() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="晨光 A4 打印纸 500张", stock_count=2,
    )
    collect_purchase_evidence(product, detail, skus, request)
    excluded = []
    verified, result = classify_purchase([product], request, excluded)

    assert not verified and not result.pending
    (item,) = excluded
    assert item.reason == "purchase:stock"
    assert item.evidence_reasons == {
        "stock": "详情页显示目标规格库存 2 件，少于一次购买所需 3 件",
    }

    product, detail, skus, request = _purchase_probe(
        detail_title="晨光 A4 打印纸 500张", stock_count=3,
    )
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.total) == (3, 30)


def test_multi_package_purchase_verifies_without_a_read_stock_count() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="晨光 A4 打印纸 500张",
    )
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (3, 1500, "张")


def test_low_stock_label_asks_to_confirm_the_remaining_packages() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="晨光 A4 打印纸 500张", stock_label="最后2件",
    )
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["stock"]
    assert pending.checks["stock"].startswith(
        "详情页提示「最后2件」，需确认所选规格库存能否覆盖一次购买所需 3 件"
    )
    assert "可将 purchase.quantity 调整为 1000 张后重新核价" in pending.checks["stock"]


def test_remaining_stock_label_asks_to_confirm_the_remaining_packages() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="晨光 A4 打印纸 500张", stock_label="剩余2件",
    )
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["stock"]
    assert pending.checks["stock"].startswith(
        "详情页提示「剩余2件」，需确认所选规格库存能否覆盖一次购买所需 3 件"
    )
    assert "可将 purchase.quantity 调整为 1000 张后重新核价" in pending.checks["stock"]


def test_stock_warning_is_quoted_when_the_selected_stock_is_unread() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="晨光 A4 打印纸 500张", stock_label="即将售罄",
    )
    skus[0].available = None
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["stock"]
    assert pending.checks["stock"] == "详情页提示「即将售罄」，需在规格面板确认所选规格的实际库存"


def test_low_stock_label_stays_pending_when_the_selected_stock_is_unread() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="晨光 A4 打印纸 500张", stock_label="最后5件",
    )
    skus[0].available = None
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["stock"]
    assert "最后5件" in pending.checks["stock"]


@pytest.mark.parametrize(
    ("label", "unit", "comparable"),
    [
        ("仅剩最后2件", "件", True),
        ("库存只剩 2 个", "个", True),
        ("还剩2套", "套", True),
        ("最后2件！", "件", True),
        ("剩2件", "件", True),
        # 袋、听、坛读不出与 500 张一份规格的换算关系，只引用原提示要求核对。
        ("仅剩2袋", "袋", False),
        ("最后2听", "听", False),
        ("只剩2坛", "坛", False),
    ],
)
def test_combined_low_stock_labels_keep_the_remaining_count(
    label: str, unit: str, comparable: bool
) -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="晨光 A4 打印纸 500张", stock_label=label,
    )
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["stock"]
    if comparable:
        assert pending.checks["stock"].startswith(
            f"详情页提示「{label}」，需确认所选规格库存能否覆盖一次购买所需 3 {unit}"
        )
        assert "可将 purchase.quantity 调整为 1000 张后重新核价" in pending.checks["stock"]
    else:
        assert pending.checks["stock"] == (
            f"详情页提示「{label}」，需在规格面板确认所选规格库存能否覆盖一次购买"
        )


def test_low_stock_hint_in_a_contained_unit_blocks_a_box_order() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _box_low_stock_probe("仅剩5包")
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["stock"]
    assert pending.checks["stock"] == (
        "详情页提示「仅剩5包」，需确认所选规格库存能否覆盖一次购买所需 20 包"
    )


def test_low_stock_hint_in_the_box_unit_covers_the_order() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _box_low_stock_probe("仅剩2箱")
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (1, 1, "箱")
    assert choice.total == 100


@pytest.mark.parametrize(
    ("label", "unit", "needed"),
    [
        ("10片×2板×5盒", "板", 10),
        ("12片×3排×4盒", "排", 12),
    ],
)
def test_low_stock_hint_in_board_units_blocks_the_order(
    label: str, unit: str, needed: int
) -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=3, unit=unit, region="测试地区")
    product = Product(
        platform="taobao", title="医用敷料 10片", product_id="672",
        product_url="https://item.taobao.com/item.htm?id=672",
    )
    detail = ProductDetail(
        platform="taobao", title="医用敷料 10片装", product_id="672",
        product_url="https://item.taobao.com/item.htm?id=672", shipping=0,
        specifications={
            "delivery_region": "测试地区",
            "observed_sku_prices": {"stock_label": f"仅剩5{unit}"},
        },
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="board", attributes={"包装量": label}, selected=True,
        available=True, price=100, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["stock"]
    assert pending.checks["stock"] == (
        f"详情页提示「仅剩5{unit}」，需确认所选规格库存能否覆盖一次购买所需 "
        f"{needed} {unit}"
    )


def _box_low_stock_probe(stock_label: str):
    from models.product import ProductDetail
    from models.sku import SKU

    request = PurchaseRequirements(quantity=1, unit="箱", region="测试地区")
    product = Product(
        platform="taobao", title="晨光 A4 打印纸 500张", product_id="666",
        product_url="https://item.taobao.com/item.htm?id=666",
    )
    detail = ProductDetail(
        platform="taobao", title="晨光 A4 打印纸 500张复印纸", product_id="666",
        product_url="https://item.taobao.com/item.htm?id=666", shipping=0,
        specifications={
            "delivery_region": "测试地区",
            "observed_sku_prices": {"stock_label": stock_label},
        },
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="box", attributes={"包装量": "500张×20包/箱"}, selected=True,
        available=True, price=100, price_verified=True,
    )
    return product, detail, [sku], request


def test_stock_warning_is_quoted_when_the_label_has_extra_text() -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="晨光 A4 打印纸 500张", stock_label="库存告急，即将售完",
    )
    skus[0].available = None
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["stock"]
    assert pending.checks["stock"] == (
        "详情页提示「库存告急，即将售完」，需在规格面板确认所选规格的实际库存"
    )


def test_one_search_call_verifies_a_multi_package_offer() -> None:
    from models.product import ProductDetail
    from models.result import SearchParams
    from models.sku import SKU
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    class PageLabelTitle(FakeAdapter):
        """详情标题只有页签文案，规格面板与列表卡片仍可支撑下单。"""

        def get_product_list(self) -> list[Product]:
            return [Product(
                platform="taobao", title="A4打印纸 70g 500张", product_id="123",
                source_ref="card-123", display_price=19.9,
            )]

        def get_purchase_detail(self) -> ProductDetail:
            return ProductDetail(
                platform="taobao", title="商品详情", product_id="123",
                product_url="https://item.taobao.com/item.htm?id=123", shipping=0,
                specifications={"delivery_region": "测试地区"},
                purchase_evidence={
                    key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
                    for key in ("delivery", "link")
                },
            )

        def get_purchase_skus(self) -> list[SKU]:
            return [SKU(
                sku_id="500张", attributes={"规格": "A4", "数量": "500张"},
                selected=True, available=True, price=10, price_verified=True,
            )]

    adapter = PageLabelTitle(load_fixture("taobao_list.xml"))
    service, _, _ = _service(adapter)
    result = service.search(SearchParams(
        platforms=["taobao"], keyword="A4打印纸", limit=3,
        purchase=PurchaseRequirements(
            sku={"规格": "A4"}, quantity=501, unit="张",
            required_title_terms=["500张"], region="测试地区",
        ),
    ))

    assert result.purchase is not None
    assert result.purchase.status == "verified"
    (choice,) = result.purchase.choices
    assert choice.title == "A4打印纸 70g 500张"
    assert (choice.packages, choice.quantity, choice.unit) == (2, 1000, "张")
    assert (choice.unit_price, choice.shipping, choice.total) == (0.02, 0, 20)


def test_zero_limit_reports_verified_offers_that_were_not_shown() -> None:
    from models.product import ProductDetail
    from models.result import SearchParams
    from models.sku import SKU
    from tests.helpers import load_fixture
    from tests.test_search_service import FakeAdapter, _service

    class VerifiedOffer(FakeAdapter):
        def get_product_list(self) -> list[Product]:
            return [Product(
                platform="taobao", title="A4打印纸 70g 500张", product_id="123",
                source_ref="card-123",
            )]

        def get_purchase_detail(self) -> ProductDetail:
            return ProductDetail(
                platform="taobao", title="A4打印纸 70g 500张", product_id="123",
                product_url="https://item.taobao.com/item.htm?id=123", shipping=0,
                specifications={"delivery_region": "测试地区"},
                purchase_evidence={
                    key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
                    for key in ("delivery", "link")
                },
            )

        def get_purchase_skus(self) -> list[SKU]:
            return [SKU(
                sku_id="a4", attributes={"规格": "A4"}, selected=True,
                available=True, price=10, price_verified=True,
            )]

    service, _, _ = _service(VerifiedOffer(load_fixture("taobao_list.xml")))
    result = service.search(SearchParams(
        platforms=["taobao"], keyword="A4打印纸", limit=0, verify_limit=1,
        purchase=PurchaseRequirements(sku={"规格": "A4"}, region="测试地区"),
    ))

    assert result.purchase is not None
    assert not result.products and not result.purchase.choices
    assert result.purchase.choices_omitted == 1
    assert "已核实 1 个可下单报价" in result.purchase.next_action
    assert "limit" in result.purchase.next_action


@pytest.mark.parametrize(
    "attributes",
    [
        {"规格": "约500张"},
        {"商品规格": "500-600张"},
        {"包装": "每包500张"},
        {"规格": "500张左右"},
        {"规格": "约500张装"},
    ],
)
def test_purchase_approximate_extra_amount_is_not_guessed(
    attributes: dict[str, str],
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="approx", attributes=attributes)
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="张"), None)
    assert reason is not None
    assert "读不出单件数量" in reason


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        # 内层件数带约数时，前面的精确包装量仍可换算，不能整条作废。
        ({"规格": "500g 约20小包"}, "g", "500"),
        ({"规格": "500g 20小包左右"}, "g", "500"),
        ({"规格": "1kg 约10袋"}, "g", "1000"),
        ({"规格": "500g×2袋 约100片"}, "g", "1000"),
        # 约数写成范围（「约5-6个」「8-10个」）时同样只保留精确包装量。
        ({"规格": "2.5kg 约5-6个"}, "g", "2500"),
        ({"规格": "5斤 8-10个"}, "g", "2500"),
        # 只剩约数件数时仍读不出可下单的件数。
        ({"规格": "500g 约20小包"}, "袋", None),
    ],
)
def test_purchase_precise_amount_survives_an_approximate_inner_count(
    attributes: dict[str, str], target_unit: str, expected: str | None
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="approx-tail", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == (Fraction(expected) if expected is not None else None)


@pytest.mark.parametrize(
    "attributes",
    [
        # 页面把所需量词的件数写成约数时，按一份一件会少算或多算件数。
        {"净含量": "2.5kg", "规格": "12个左右"},
        {"净含量": "2.5kg", "备注": "约12个"},
        {"净含量": "2.5kg", "规格": "10-12个"},
        {"包装量": "12个左右"},
        {"净含量": "2.5kg", "规格": "至少12个"},
    ],
)
def test_purchase_approximate_piece_count_of_the_requested_unit_is_not_guessed(
    attributes: dict[str, str],
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="approx-piece", attributes=attributes)
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="个"), None)
    assert reason is not None
    assert "约数" in reason and "确认" in reason


@pytest.mark.parametrize(
    ("attributes", "target_unit"),
    [
        # 约数写的是别的量词时，按件数采购仍是一份规格一件。
        ({"包装量": "500张左右"}, "件"),
        ({"净含量": "2.5kg", "规格": "约12个"}, "件"),
    ],
)
def test_purchase_item_count_ignores_an_approximate_other_unit(
    attributes: dict[str, str], target_unit: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="approx-other", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(1)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        # 同一量词同时写了单份件数与整箱件数，且两者一致时按一整箱读取。
        ({"规格": "200抽×3盒 3盒/箱"}, "抽", "600"),
        ({"规格": "200抽×3盒 3盒/箱"}, "盒", "3"),
        ({"规格": "200抽×3盒 3盒/箱"}, "箱", "1"),
    ],
)
def test_purchase_matching_pack_and_carton_counts_are_one_carton(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="box-match", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


def test_purchase_conflicting_pack_and_carton_counts_explain_the_choice() -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="box-conflict", attributes={"规格": "200抽×3盒 12盒/箱"})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="抽"), None)
    assert reason is not None
    assert "3盒" in reason and "12盒/箱" in reason
    assert "还是整箱12盒" in reason
    assert "确认" in reason


def test_purchase_space_separated_pack_counts_explain_the_conflict() -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="space-conflict", attributes={"规格": "100抽 6包 4包/提"})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="包"), None)
    assert reason is not None
    assert "6包" in reason and "4包/提" in reason
    assert "还是整箱4包" in reason


@pytest.mark.parametrize("label", ["12瓶 500ml 24瓶", "2袋 500g 3袋"])
def test_purchase_same_unit_written_as_two_layers_stays_pending(label: str) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    sku = SKU(sku_id="same-layer", attributes={"包装量": label})
    assert package_in_request_units(sku, PurchaseRequirements(unit="瓶"), None) is None
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="瓶"), None)
    assert reason is not None
    assert "两层" in reason and "确认" in reason


@pytest.mark.parametrize(
    "label",
    ["1kg 4桶 1kg/桶", "10kg 2袋 3kg/袋", "500g 2袋 2kg", "500g×2袋 3kg"],
)
def test_purchase_mismatched_total_and_per_pack_explain_the_numbers(label: str) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="total-conflict", attributes={"包装量": label})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="g"), None)
    assert reason is not None
    assert "对不上" in reason and "确认" in reason


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        # 同一格写两个等价计量时按能换算的那种读取。
        ({"规格": "2.5kg 5斤"}, "g", "2500"),
        ({"规格": "2.5kg 5斤"}, "斤", "5"),
        ({"规格": "1.5L 1500ml"}, "ml", "1500"),
        # 两个计量对不上时保持待确认。
        ({"规格": "2.5kg 4斤"}, "g", None),
        ({"规格": "2.5kg 4斤"}, "件", None),
        ({"规格": "500g 5斤"}, "g", None),
        ({"规格": "1.5L 1000ml"}, "ml", None),
    ],
)
def test_purchase_equivalent_amounts_in_one_cell(
    attributes: dict[str, str], target_unit: str, expected: str | None
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="double-amount", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == (Fraction(expected) if expected is not None else None)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        # 「1段 400g×2」里的段数是奶粉适用阶段，不是件数。
        ({"规格": "1段 400g×2"}, "g", "800"),
        ({"规格": "2段 900g"}, "g", "900"),
        # 「毛重2kg」只是快递重量，商品净重另标时按净重换算。
        ({"规格": "毛重2kg", "净含量": "1.5kg"}, "g", "1500"),
        ({"规格": "毛重2kg", "净含量": "1.5kg"}, "kg", "1.5"),
        # 毛重与净重写在同一格时同样按净重换算。
        ({"规格": "毛重2kg 净重1.5kg"}, "g", "1500"),
        ({"规格": "净重1.5kg，毛重2kg"}, "kg", "1.5"),
        # 括号里的快递毛重不影响标称量。
        ({"规格": "净重10kg（毛重11kg）"}, "kg", "10"),
        ({"规格": "10kg（毛重11kg）"}, "g", "10000"),
        ({"规格": "500g×2袋（毛重1.1kg）"}, "袋", "2"),
    ],
)
def test_purchase_reads_package_amount_behind_a_stage_or_gross_weight_prefix(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="prefix-amount", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        # 「900g 罐装」「750ml 瓶装」里的容器就是一份规格的一件容器。
        ({"规格": "900g", "包装": "罐装"}, "罐", "1"),
        ({"规格": "900g", "包装": "罐装"}, "g", "900"),
        ({"规格": "750ml", "包装": "瓶装"}, "瓶", "1"),
        ({"规格": "750ml", "包装": "单瓶装"}, "ml", "750"),
        # 已写件数时，「袋装」「瓶装」只是重复说明容器，不改变件数。
        ({"规格": "500g×2袋", "包装": "袋装"}, "袋", "2"),
        ({"规格": "500ml×2瓶", "包装": "瓶装"}, "瓶", "2"),
    ],
)
def test_purchase_container_suffix_adds_one_container(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="container-suffix", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        # 容量与「罐装」「瓶装」写在同一格时，容器就是一份规格的一件。
        ({"规格": "900g 罐装"}, "罐", "1"),
        ({"规格": "900g 罐装"}, "g", "900"),
        ({"规格": "750ml 单瓶装"}, "瓶", "1"),
        ({"规格": "750ml 单瓶装"}, "ml", "750"),
        ({"规格": "2.5L 坛装"}, "坛", "1"),
        ({"规格": "2.5L 坛装"}, "L", "2.5"),
        ({"规格": "500g 袋装"}, "袋", "1"),
        ({"规格": "500g 袋装"}, "g", "500"),
        ({"规格": "250ml 杯装"}, "杯", "1"),
        # 容器与件数写在同一格时，单件容量与件数都要保留。
        ({"规格": "750ml 瓶装 6瓶"}, "瓶", "6"),
        ({"规格": "750ml 瓶装 6瓶"}, "ml", "4500"),
        ({"规格": "900g 罐装 3罐"}, "罐", "3"),
        ({"规格": "900g 罐装 3罐"}, "g", "2700"),
        ({"规格": "2.5L 坛装 1坛"}, "坛", "1"),
        ({"规格": "2.5L 坛装 1坛"}, "L", "2.5"),
        # 「双袋装」「双瓶装」是两件装，不能少算成一件。
        ({"规格": "500g 双袋装"}, "袋", "2"),
        ({"规格": "500g 双袋装"}, "g", "1000"),
        ({"规格": "双瓶装 500ml"}, "瓶", "2"),
        ({"规格": "双瓶装 500ml"}, "ml", "1000"),
        # 「一双装」是单独的一双，仍按一件计数。
        ({"规格": "一双装"}, "双", "1"),
    ],
)
def test_purchase_inline_container_suffix_keeps_capacity_and_count(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="inline-container", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        # 「12盒/箱（每盒500g）」括号里补的是每盒内容量。
        ({"规格": "12盒/箱（每盒500g）"}, "盒", "12"),
        ({"规格": "12盒/箱（每盒500g）"}, "g", "6000"),
        ({"规格": "12盒/箱（每盒500g）"}, "箱", "1"),
        ({"规格": "24瓶/箱（每瓶250ml）"}, "ml", "6000"),
        ({"规格": "10袋/盒（每袋50g）"}, "袋", "10"),
        # 「500ml×6瓶」与「整箱装6瓶」箱内件数一致时按一整箱读取。
        ({"规格": "500ml×6瓶", "包装": "整箱装6瓶"}, "箱", "1"),
        ({"规格": "500ml×6瓶", "包装": "整箱装6瓶"}, "ml", "3000"),
        # 括号里复核每瓶容量且与标注一致时按已标注读取。
        ({"规格": "500ml×12瓶/箱（每瓶500ml）"}, "瓶", "12"),
        ({"规格": "500ml×12瓶/箱（每瓶500ml）"}, "ml", "6000"),
        # 箱内件数与容量乘数各写一遍且一致时按整箱读取。
        ({"规格": "6瓶/箱 500ml×6"}, "瓶", "6"),
        ({"规格": "6瓶/箱 500ml×6"}, "ml", "3000"),
        ({"规格": "6瓶/箱 500ml×6"}, "箱", "1"),
        # 净含量与整箱件数拆成两个字段时同样按整箱读取。
        ({"净含量": "500ml", "包装": "整箱12瓶"}, "瓶", "12"),
        ({"净含量": "500ml", "包装": "整箱12瓶"}, "ml", "6000"),
        ({"规格": "1.5L/瓶", "包装": "每箱6瓶"}, "ml", "9000"),
        # 内层是每瓶片数这类内容件数时，外层容器仍按真实层数换算。
        ({"规格": "1.2g×100片×3瓶"}, "片", "300"),
        ({"规格": "1.2g×100片×3瓶"}, "瓶", "3"),
        ({"规格": "1.2g×100片×3瓶"}, "g", "360"),
        # 药品把整条写成外层容器「5盒/条」时按一条五盒读取。
        ({"规格": "0.25g*24粒/盒*5盒/条"}, "粒", "120"),
        ({"规格": "0.25g*24粒/盒*5盒/条"}, "盒", "5"),
        ({"规格": "0.25g*24粒/盒*5盒/条"}, "条", "1"),
    ],
)
def test_purchase_reads_per_container_content_and_matching_carton_count(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="each-container", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


def test_purchase_conflicting_carton_count_keeps_the_offer_pending() -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="carton-conflict", attributes={"规格": "500ml×6瓶", "包装": "整箱装12瓶"})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="箱"), None)
    assert reason is not None and "确认" in reason


def test_purchase_mismatched_per_container_content_keeps_the_offer_pending() -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="each-mismatch", attributes={"规格": "500ml×12瓶/箱（每瓶250ml）"})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="ml"), None)
    assert reason is not None and "确认" in reason


def test_purchase_mismatched_layered_repeat_keeps_the_offer_pending() -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="repeat-mismatch", attributes={"规格": "6瓶/箱 500ml×12"})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="瓶"), None)
    assert reason is not None and "确认" in reason


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        # 捆绑促销把件数与赠品混写时读不出一份规格的实发件数。
        ({"规格": "500ml 买2送1"}, "瓶", None),
        ({"规格": "第2件半价 500ml"}, "瓶", None),
        # 「拍N发M」改变实发件数，同样不能按一份一件猜测。
        ({"规格": "拍2发3"}, "袋", None),
        ({"规格": "500g 拍2发3"}, "袋", None),
        ({"规格": "拍2件发3件 500g"}, "克", None),
        # 促销用汉字数字写时同样不能按一份一件猜测。
        ({"规格": "买一送一 500ml"}, "瓶", None),
        ({"规格": "500ml 第二件半价"}, "瓶", None),
        ({"规格": "拍二发三"}, "袋", None),
        ({"规格": "满两件包邮 500ml"}, "瓶", None),
        # 已标清件数、赠品只写在括号说明里时仍按已标注读取。
        ({"规格": "500ml×12瓶（买一箱送一瓶）"}, "瓶", "12"),
    ],
)
def test_purchase_bundle_promotion_is_not_taken_as_the_pack_count(
    attributes: dict[str, str], target_unit: str, expected: str | None
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    sku = SKU(sku_id="bundle", attributes=attributes)
    req = PurchaseRequirements(unit=target_unit)
    amount = package_in_request_units(sku, req, None)
    assert amount == (Fraction(expected) if expected is not None else None)
    if expected is None:
        reason = quantity_gap_reason(sku, req, None)
        assert reason is not None
        assert "件数与赠品" in reason and "按整份规格购买" in reason


def test_purchase_graphics_spec_is_not_treated_as_an_approximate_amount() -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="gpu", attributes={"规格": "RTX 3060 12G"})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="g"), None)
    assert reason is not None
    assert "未标注单件容量" in reason


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"规格": "1件6瓶"}, "瓶", "6"),
        ({"规格": "1件6瓶"}, "件", "1"),
        ({"数量": "2包500张"}, "张", "1000"),
        ({"包装": "3支装500ml"}, "毫升", "1500"),
        ({"规格": "500张100抽"}, "张", "1"),
    ],
)
def test_purchase_count_and_amount_without_a_separator(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="flat", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "purchasable"),
    [
        ("最后1件左右", 500),
        ("仅剩2件上下", 1000),
        ("最后2件起", 1000),
    ],
)
def test_low_stock_label_with_an_approximate_suffix_keeps_the_count(
    label: str, purchasable: int
) -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="晨光 A4 打印纸 500张", stock_label=label,
    )
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["stock"]
    # 提示里的件数仍是可购包数，换算成采购单位后可直接照着调整。
    assert pending.checks["stock"].startswith(
        f"详情页提示「{label}」，需确认所选规格库存能否覆盖一次购买所需 3 件"
    )
    assert (
        f"可将 purchase.quantity 调整为 {purchasable} 张后重新核价"
        in pending.checks["stock"]
    )


@pytest.mark.parametrize(
    ("label", "count", "unit"),
    [
        ("最后2板", 2, "板"),
        ("仅剩3排", 3, "排"),
        ("余5捆", 5, "捆"),
        ("库存量2筒", 2, "筒"),
        ("最后1副", 1, "副"),
    ],
)
def test_low_stock_label_reads_board_and_roll_units(
    label: str, count: int, unit: str
) -> None:
    from services.recommendation import _low_stock_label

    hint = _low_stock_label({"stock_label": label})
    assert hint == (label, count, unit)


@pytest.mark.parametrize("label", ["库存不足", "仅剩几件", "库存不多，数量有限"])
def test_stock_shortage_warning_is_quoted_when_the_stock_is_unread(label: str) -> None:
    from services.recommendation import classify_purchase, collect_purchase_evidence

    product, detail, skus, request = _purchase_probe(
        detail_title="晨光 A4 打印纸 500张", stock_label=label,
    )
    skus[0].available = None
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])

    assert not verified
    (pending,) = result.pending
    assert pending.missing == ["stock"]
    assert pending.checks["stock"] == (
        f"详情页提示「{label}」，需在规格面板确认所选规格的实际库存"
    )


@pytest.mark.parametrize("target_unit", ["件", "个", "套", "台", "只", "支"])
def test_purchase_item_units_count_one_spec_as_one_item(target_unit: str) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="pack", attributes={"包装量": "500g"})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(1)


@pytest.mark.parametrize(
    "attributes",
    [
        {"数量": "约500张"},
        {"规格": "500-600张"},
        {"包装量": "500g", "包装": "3包"},
    ],
)
def test_purchase_item_units_do_not_depend_on_the_package_label(
    attributes: dict[str, str],
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="pack", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit="件"), None)
    assert amount == Fraction(1)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"规格": "10片装"}, "片", "10"),
        ({"数量": "3件装"}, "件", "3"),
        ({"规格": "500张*3包装"}, "张", "1500"),
        ({"规格": "500g 2袋"}, "g", "1000"),
        ({"规格": "净含量：500g"}, "g", "500"),
        ({"规格": "100抽×3包"}, "包", "3"),
    ],
)
def test_purchase_pack_suffix_labels_are_read(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="suffix", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


def test_purchase_amount_split_over_bags_is_not_guessed() -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="split", attributes={"规格": "500g/2袋"})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="g"), None)
    assert reason is not None
    assert "读不出单件数量" in reason


def test_purchase_by_bag_with_an_amount_first_label_keeps_a_one_shot_order() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=3, unit="袋", region="测试地区")
    product = Product(
        platform="taobao", title="大米 500g", product_id="663",
        product_url="https://item.taobao.com/item.htm?id=663",
    )
    detail = ProductDetail(
        platform="taobao", title="大米 500g 双袋装", product_id="663",
        product_url="https://item.taobao.com/item.htm?id=663", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="double", attributes={"规格": "500g 2袋"}, selected=True,
        available=True, price=25, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 4, "袋")
    assert (choice.unit_price, choice.total) == (12.5, 50)


def test_purchase_item_unit_with_a_package_label_keeps_a_one_shot_order() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=2, unit="件", region="测试地区")
    product = Product(
        platform="taobao", title="洗衣液 500g", product_id="661",
        product_url="https://item.taobao.com/item.htm?id=661",
    )
    detail = ProductDetail(
        platform="taobao", title="洗衣液 500g 家庭装", product_id="661",
        product_url="https://item.taobao.com/item.htm?id=661", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="bag", attributes={"包装量": "500g"}, selected=True,
        available=True, price=20, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 2, "件")
    assert (choice.unit_price, choice.total) == (20, 40)


def test_purchase_flat_combo_label_gives_a_one_shot_order_by_bottle() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=12, unit="瓶", region="测试地区")
    product = Product(
        platform="taobao", title="苏打水 330ml", product_id="662",
        product_url="https://item.taobao.com/item.htm?id=662",
    )
    detail = ProductDetail(
        platform="taobao", title="苏打水 330ml 整箱装", product_id="662",
        product_url="https://item.taobao.com/item.htm?id=662", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="carton", attributes={"规格": "1件6瓶", "净含量": "330ml"},
        selected=True, available=True, price=30, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 12, "瓶")
    assert (choice.unit_price, choice.total) == (5, 60)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"净含量": "500克(g)"}, "克", "500"),
        ({"规格": "1.5L(升)"}, "ml", "1500"),
        ({"规格": "330ml（毫升）"}, "ml", "330"),
    ],
)
def test_purchase_parenthetical_unit_alias_is_read(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="alias", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"规格": "500g(2袋)"}, "袋", "2"),
        ({"规格": "500g（2袋）"}, "g", "1000"),
        ({"净含量": "330ml(6瓶)"}, "瓶", "6"),
        ({"规格": "500g(2袋装)"}, "袋", "2"),
        ({"规格": "3包(500张)"}, "张", "1500"),
    ],
)
def test_purchase_parenthetical_pack_count_is_read(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="paren", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"规格": "10听"}, "听", "10"),
        ({"规格": "2坛"}, "坛", "2"),
        ({"规格": "330ml×10听"}, "听", "10"),
        ({"规格": "12听", "净含量": "500ml"}, "听", "12"),
    ],
)
def test_purchase_can_and_jar_quantifiers_are_read(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="can", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    "attributes", [{"净含量": "500张左右"}, {"数量": "300抽上下"}]
)
def test_purchase_approximate_package_label_is_not_guessed(
    attributes: dict[str, str],
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="approx-label", attributes=attributes)
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="张"), None)
    assert reason is not None
    assert "读不出单件数量" in reason
    assert "不能换算" not in reason


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"规格": "整箱12瓶"}, "瓶", "12"),
        ({"规格": "整箱12瓶"}, "箱", "1"),
        ({"规格": "12瓶整箱"}, "瓶", "12"),
        ({"规格": "12瓶整箱"}, "箱", "1"),
        ({"规格": "整箱500ml×6瓶", "净含量": "500ml"}, "箱", "1"),
    ],
)
def test_purchase_carton_wording_is_read(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="carton", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


def test_purchase_carton_wording_gives_a_one_shot_order() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=12, unit="瓶", region="测试地区")
    product = Product(
        platform="taobao", title="气泡水 500ml", product_id="665",
        product_url="https://item.taobao.com/item.htm?id=665",
    )
    detail = ProductDetail(
        platform="taobao", title="气泡水 500ml 整箱装", product_id="665",
        product_url="https://item.taobao.com/item.htm?id=665", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="whole-carton", attributes={"规格": "整箱12瓶", "净含量": "500ml"},
        selected=True, available=True, price=30, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (1, 12, "瓶")
    assert (choice.unit_price, choice.total) == (2.5, 30)


def test_purchase_parenthetical_pack_count_gives_a_one_shot_order() -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import classify_purchase, collect_purchase_evidence

    request = PurchaseRequirements(quantity=3, unit="袋", region="测试地区")
    product = Product(
        platform="taobao", title="大米 500g", product_id="664",
        product_url="https://item.taobao.com/item.htm?id=664",
    )
    detail = ProductDetail(
        platform="taobao", title="大米 500g 双袋装", product_id="664",
        product_url="https://item.taobao.com/item.htm?id=664", shipping=0,
        specifications={"delivery_region": "测试地区"},
        purchase_evidence={
            "delivery": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
            "link": PurchaseEvidence(status="confirmed", checked_at=now_cn()),
        },
    )
    sku = SKU(
        sku_id="paren-double", attributes={"规格": "500g（2袋）"}, selected=True,
        available=True, price=25, price_verified=True,
    )
    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified and not result.pending
    (choice,) = result.choices
    assert (choice.packages, choice.quantity, choice.unit) == (2, 4, "袋")
    assert (choice.unit_price, choice.total) == (12.5, 50)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"数量": "500g", "容量": "0.5kg"}, "g", "500"),
        ({"规格": "500g", "净含量": "500克"}, "g", "500"),
        ({"规格": "500g×2袋", "净含量": "1kg"}, "g", "1000"),
        ({"规格": "500ml", "容量": "0.5L"}, "ml", "500"),
        # 单件容量、件数与总量拆成三个字段时，总量一致只作复核。
        ({"规格": "500ml/瓶", "容量": "3L", "数量": "6瓶"}, "ml", "3000"),
        ({"规格": "500ml/瓶", "容量": "3L", "数量": "6瓶"}, "瓶", "6"),
        ({"规格": "500g/袋", "净重": "1kg", "数量": "2袋"}, "g", "1000"),
        # 相加组合的件数层不能被另一字段的总量复核覆盖。
        ({"净含量": "80ml", "规格": "50ml×1支+15ml×2支"}, "支", "3"),
    ],
)
def test_purchase_consistent_labels_in_different_units_are_merged(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="same-amount", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("attributes", "unit"),
    [
        ({"规格": "500ml/瓶", "容量": "4L", "数量": "6瓶"}, "ml"),
        ({"规格": "500g/袋", "净重": "1.5kg", "数量": "2袋"}, "g"),
    ],
)
def test_purchase_conflicting_total_in_separate_fields_stays_pending(
    attributes: dict[str, str], unit: str
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    sku = SKU(sku_id="separate-total-conflict", attributes=attributes)
    request = PurchaseRequirements(unit=unit)
    assert package_in_request_units(sku, request, None) is None
    reason = quantity_gap_reason(sku, request, None)
    assert reason is not None and "不同的包装量" in reason


def test_purchase_conflicting_pack_amounts_stay_pending() -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="conflict", attributes={"规格": "500g×2袋", "净含量": "1.2kg"})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="g"), None)
    assert reason is not None
    assert "同时标注了不同的包装量" in reason


@pytest.mark.parametrize(
    ("label", "unit"),
    [
        ("500ml×2瓶", "支"),
        ("500ml×1瓶", "枚"),
        ("500ml×1瓶", "粒"),
        ("500ml×1瓶", "根"),
        ("2.4m×3张", "只"),
        ("50ml×1支+15ml×2支", "条"),
    ],
)
def test_purchase_specific_item_unit_does_not_reuse_another_count_layer(
    label: str, unit: str
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="specific-item-conflict", attributes={"规格": label})
    assert package_in_request_units(sku, PurchaseRequirements(unit=unit), None) is None


@pytest.mark.parametrize("unit", ["件", "个", "套", "台"])
def test_purchase_whole_spec_unit_still_reads_one_package(unit: str) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="whole-spec", attributes={"规格": "500ml×1瓶"})
    assert package_in_request_units(sku, PurchaseRequirements(unit=unit), None) == Fraction(1)


def test_purchase_conflict_reason_names_the_two_pack_labels() -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="conflict", attributes={"规格": "500g×2袋", "净含量": "1.2kg"})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="g"), None)
    assert reason is not None
    assert "「500g×2袋」与「1.2kg」" in reason


def test_purchase_unconvertible_unit_lists_the_page_pack_units() -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="unit", attributes={"规格": "500ml/瓶×12瓶/箱"})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="kg"), None)
    assert reason is not None
    assert "页面另标「ml」「瓶」「箱」" in reason


def test_purchase_dangling_multiplier_is_not_read_as_one_item() -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="dangling", attributes={"规格": "500g*2*12"})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="袋"), None)
    assert reason is not None
    assert "读不出单件数量" in reason


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"规格": "两袋装"}, "袋", "2"),
        ({"规格": "三瓶装"}, "瓶", "3"),
        ({"规格": "十二瓶"}, "瓶", "12"),
        ({"规格": "两袋500g"}, "g", "1000"),
        ({"规格": "十片装"}, "片", "10"),
        ({"规格": "十件套"}, "套", "1"),
        ({"规格": "一百二十抽"}, "抽", "120"),
        ({"规格": "一百二十抽×6包"}, "抽", "720"),
        ({"规格": "两百抽×6包"}, "抽", "1200"),
        ({"规格": "一千零二十张×2包"}, "张", "2040"),
    ],
)
def test_purchase_chinese_count_labels_are_read(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="chinese-count", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"规格": "75%酒精500ml*24瓶"}, "ml", "12000"),
        ({"规格": "75%酒精500ml*24瓶"}, "瓶", "24"),
        ({"包装量": "浓缩洗衣液2kg×3袋"}, "g", "6000"),
        ({"规格": "维达120抽×6包"}, "抽", "720"),
        ({"规格": "3层加厚120抽×6包"}, "抽", "720"),
        # 商品尺寸只说明规格大小，后面的包装量照常读取。
        ({"规格": "45×50cm 100只/卷×20卷"}, "只", "2000"),
        ({"规格": "45×50cm 100只/卷×20卷"}, "卷", "20"),
        ({"规格": "30cm×40cm 50只/卷"}, "只", "50"),
        # 尺寸写在后面时同样不影响前面的包装量。
        ({"规格": "2条装 90×200cm"}, "条", "2"),
        ({"规格": "500g×2袋 40×40cm"}, "g", "1000"),
        # 整段只写长宽高的规格字段只说明尺寸，按件采购仍是一份一件。
        ({"尺寸": "220mm×118mm×40mm"}, "张", "1"),
        ({"规格": "30cm×40cm"}, "件", "1"),
        ({"规格": "1.5m×2m"}, "张", "1"),
        ({"规格": "20cm×15cm×10cm"}, "个", "1"),
        ({"规格": "尺寸：30cm×40cm"}, "张", "1"),
    ],
)
def test_purchase_descriptor_prefix_labels_are_read(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="prefixed", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(("attributes", "target_unit", "reason_text"), [
    # 宽×长混写不同单位时读不出单件容量，不能按一份一件放行。
    ({"规格": "30cm×100m"}, "米", "读不出单件数量"),
    ({"规格": "30cm×100m"}, "卷", "读不出单件数量"),
    # 纯尺寸只说明大小，按长度采购时仍说明页面未标注单件容量。
    ({"规格": "30cm×40cm"}, "米", "页面未标注单件容量"),
    # 显卡型号与显存不参与包装量换算，按质量单位采购时不能拿 12G 当克数。
    ({"规格": "RTX3060 12G"}, "g", "页面未标注单件容量"),
    ({"规格": "12G"}, "张", "不能换算"),
    # 净含量字段与带包装层级的重量仍是数量说明，不能按一份一件放行。
    ({"净含量": "500g"}, "张", "不能换算"),
    ({"重量": "500g×2袋"}, "张", "不能换算"),
    ({"长度": "5m/卷"}, "张", "不能换算"),
])
def test_purchase_size_and_gpu_labels_do_not_become_packaging(
    attributes: dict[str, str], target_unit: str, reason_text: str
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="dimension-only", attributes=attributes)
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit=target_unit), None)
    assert reason_text in reason


@pytest.mark.parametrize(
    ("label", "reason_text"), [
        ("第2代500ml×12瓶", "读不出单件数量"),
        # 前缀里的件数会让后面的数量关系读不出，不按任一侧静默换算。
        ("2支装500ml×12瓶", "读不出单件数量"),
    ]
)
def test_purchase_prefixed_label_without_a_readable_pack_stays_pending(
    label: str, reason_text: str
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="prefixed-pending", attributes={"规格": label})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="ml"), None)
    assert reason is not None
    assert reason_text in reason


@pytest.mark.parametrize(
    ("label", "unit"),
    [
        # 「6对 2双装」先写件数、再写每包双数，读不出 6 对是总量还是每包量。
        ("6对 2双装", "对"),
        ("6对 2双装", "双"),
        ("6对 2双装", "只"),
        ("10双 2双装", "双"),
        ("5双 2双/包", "双"),
    ],
)
def test_purchase_pairs_without_a_readable_layer_stay_pending(
    label: str, unit: str
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="pair-pending", attributes={"规格": label})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit=unit), None)
    assert reason is not None
    assert "读不出单件数量" in reason


@pytest.mark.parametrize("label", ["6副 2副装", "1副 手套", "2副手套", "副装 3包"])
def test_purchase_pair_variant_unit_does_not_collapse_to_one_piece(label: str) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="fu-pending", attributes={"规格": label})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="只"), None)
    assert reason is not None
    assert "不能换算" in reason


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"规格": "2×500g/袋"}, "袋", "2"),
        ({"规格": "2×500g/袋"}, "g", "1000"),
        ({"规格": "500g×2袋（赠品）"}, "袋", "2"),
        ({"规格": "500克×2袋+赠品"}, "袋", "2"),
        ({"规格": "500g*2袋 送1袋"}, "袋", "2"),
        ({"规格": "500g*2袋 送1袋"}, "g", "1000"),
        ({"规格": "500ml*6瓶 赠同款1瓶"}, "瓶", "6"),
        # 赠品写在同一量词的内层（「10片/包 赠2片」）时仍是每包 10 片。
        ({"规格": "10片/包 赠2片"}, "片", "10"),
        ({"规格": "10片/包 赠2片"}, "包", "1"),
        # 赠品量词后面再写「同款」时同样只是额外赠送。
        ({"规格": "500g×2袋 赠1袋同款"}, "袋", "2"),
        ({"规格": "500g×2袋 赠1袋同款"}, "g", "1000"),
        # 赠品只写在括号里时不计入成交件数。
        ({"规格": "500ml×6瓶（赠1瓶）"}, "瓶", "6"),
        ({"规格": "500ml×6瓶（赠1瓶）"}, "毫升", "3000"),
        ({"规格": "500ml×6瓶（赠品随机）"}, "瓶", "6"),
        # 同一字段把两份数量相加时按合计读取。
        ({"规格": "净含量500g+500g"}, "g", "1000"),
        ({"规格": "1kg+500g"}, "g", "1500"),
        ({"规格": "500g×3瓶（新包装）"}, "瓶", "3"),
        ({"规格": "500g(净含量)"}, "g", "500"),
    ],
)
def test_purchase_promo_suffix_labels_are_read(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="promo", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        # 单件容量包在括号里再写件数时，仍是「容量×件数」的一份规格。
        ({"包装量": "(500g)×2"}, "g", "1000"),
        ({"包装量": "（500g）×2"}, "g", "1000"),
        ({"包装量": "(500ml)*6"}, "毫升", "3000"),
        # 括号里重复已标的袋数只是复核，一份规格仍是 2 袋。
        ({"包装量": "500g×2袋（2袋）"}, "g", "1000"),
        ({"包装量": "500g×2袋（2袋）"}, "袋", "2"),
        # 末尾重复箱内件数只是复核，一份规格仍按整箱读取。
        ({"包装量": "500ml×12瓶 1箱 12瓶"}, "瓶", "12"),
        ({"包装量": "500ml×12瓶 1箱 12瓶"}, "毫升", "6000"),
        ({"包装量": "500ml×12瓶 1箱 12瓶"}, "箱", "1"),
        # 先写总量、再写组合件数时，两者一致就按组合件数读取。
        ({"包装量": "2斤 500g×2"}, "g", "1000"),
        ({"包装量": "2斤 500g×2袋"}, "g", "1000"),
        ({"包装量": "2斤 500g×2袋"}, "袋", "2"),
    ],
)
def test_purchase_redundant_annotations_keep_one_size(
    label: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="redundant", attributes=label)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        # 末尾的促销与物流说明不是件数。
        ({"规格": "2件包邮"}, "件", "2"),
        ({"规格": "3件装 现货"}, "件", "3"),
        # 已写清一份规格的件数时，末尾的打折规则不影响件数。
        ({"规格": "500ml×6瓶 2件9折"}, "瓶", "6"),
        ({"规格": "500g 3件8折"}, "g", "500"),
        # 容量与件数中间的状态说明不是数量。
        ({"规格": "500g 真空 2袋"}, "g", "1000"),
        ({"规格": "500g 真空 2袋"}, "袋", "2"),
        ({"规格": "1kg 冷冻 4袋"}, "g", "4000"),
    ],
)
def test_purchase_shipping_note_is_not_a_count(
    label: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="shipping-note", attributes=label)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        # 「500g 两袋」「500ml 六瓶」用汉语数字写件数时同样按容量乘件数换算。
        ({"规格": "500g 两袋"}, "g", "1000"),
        ({"规格": "500g 三袋装"}, "g", "1500"),
        ({"规格": "500ml 六瓶"}, "毫升", "3000"),
        # 汉语件数紧接在容量后面时同样按容量乘件数读取。
        ({"规格": "500g两袋"}, "g", "1000"),
        # 层数紧接在抽数后面的「100抽三层」只是纸张说明。
        ({"规格": "100抽三层"}, "抽", "100"),
        ({"规格": "100抽3层"}, "抽", "100"),
        # 件数写在每件内容量前面时按件数乘内容量读取。
        ({"规格": "两盒 每盒10片"}, "片", "20"),
        ({"规格": "3包 每包100抽"}, "抽", "300"),
        # 开头的鞋码只说明尺码，包装件数仍按后面读取。
        ({"规格": "42码 2双装"}, "只", "4"),
        ({"尺码": "XL 两件装"}, "件", "2"),
        # 空格或乘号后面的汉语件数按阿拉伯数字读取。
        ({"规格": "500g×2袋 两提"}, "袋", "4"),
        ({"规格": "500g×2袋 两提"}, "g", "2000"),
        ({"规格": "0.5g×12片 两板"}, "片", "24"),
        ({"规格": "100抽×6包 两提"}, "包", "12"),
        # 套装内容件数与套数分开写时按套数读取。
        ({"规格": "3件套 两套"}, "套", "2"),
        # 中间一层的件数用汉语数字写时同样按层换算。
        ({"规格": "500g 两袋 12盒/箱"}, "袋", "24"),
        ({"规格": "500g 两袋 12盒/箱"}, "g", "12000"),
        # 汉语数字后面不是件数量词时不能当成件数。
        ({"规格": "500g 十年陈酿"}, "g", "500"),
        # 每层容器前的汉语件数同样按阿拉伯数字读取。
        ({"规格": "每箱十二瓶 每瓶500ml"}, "瓶", "12"),
        ({"规格": "每箱十二瓶 每瓶500ml"}, "毫升", "6000"),
    ],
)
def test_purchase_count_written_in_chinese_or_before_the_content_is_read(
    label: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="count-order", attributes=label)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        # 长度商品的「每张长度×张数」不能把标出的张数当成一份一张。
        ({"规格": "2.4m 3张"}, "张", "3"),
        ({"规格": "2.4m 3张"}, "米", "7.2"),
        ({"规格": "1.2米 2片"}, "片", "2"),
        ({"规格": "1.2米 2片"}, "米", "2.4"),
        # 显式乘号与件数在前的写法同样按每件长度读取，包括明确的一件。
        ({"规格": "2.4m×3张"}, "张", "3"),
        ({"规格": "2.4m×3张"}, "米", "7.2"),
        ({"规格": "3张×2.4m"}, "张", "3"),
        ({"规格": "3张×2.4m"}, "米", "7.2"),
        ({"规格": "500ml×1瓶"}, "瓶", "1"),
        ({"规格": "500ml×1瓶"}, "ml", "500"),
        # 件数在前、斜杠明确每件含量时，不区分质量与长度。
        ({"规格": "3张 2.4m/张"}, "张", "3"),
        ({"规格": "3张 2.4m/张"}, "米", "7.2"),
        # 每件长度、每包张数与购买包数分段写清时，包数不能在内容层合并中丢失。
        ({"规格": "2包 3张/包 2.4m/张"}, "米", "14.4"),
        ({"规格": "2包 3张/包 2.4m/张"}, "张", "6"),
        ({"规格": "2包 3张/包 2.4m/张"}, "包", "2"),
        ({"规格": "3张/包 2包 2.4m/张"}, "米", "14.4"),
        ({"规格": "2包×3张/包×2.4m/张"}, "米", "14.4"),
        ({"规格": "3片 0.25g/片"}, "片", "3"),
        ({"规格": "3片 0.25g/片"}, "g", "0.75"),
        # 末尾重复每件含量只是复核，一致时仍按组合件数换算。
        ({"规格": "500g×2袋 500g/袋"}, "g", "1000"),
        ({"规格": "500g×2袋 500g/袋"}, "袋", "2"),
        ({"规格": "500g×2袋 0.5kg/袋"}, "g", "1000"),
        ({"规格": "500g×2袋 500g/包"}, "g", "1000"),
        ({"规格": "500ml×6瓶 500ml/瓶"}, "毫升", "3000"),
        ({"规格": "500ml×6瓶 500ml/瓶"}, "瓶", "6"),
        ({"规格": "100抽×6包 100抽/包"}, "抽", "600"),
        ({"规格": "100抽×6包 100抽/包"}, "包", "6"),
        # 总量、件数与每件含量的标准三层写法不能被重复标注规则截断。
        ({"规格": "10kg 2袋 5kg/袋"}, "g", "10000"),
        ({"规格": "10kg 2袋 5kg/袋"}, "袋", "2"),
        # 总量、每件量与件数的顺序调换后，核对一致仍按两件读取。
        ({"规格": "1kg 500g/袋 2袋"}, "g", "1000"),
        ({"规格": "1kg 500g/袋 2袋"}, "袋", "2"),
        # 同样三项事实换序书写，只要总量与每件量×件数一致就可换算。
        ({"规格": "500g/袋 2袋 1kg"}, "g", "1000"),
        ({"规格": "500g/袋 2袋 1kg"}, "袋", "2"),
        ({"规格": "2袋 500g/袋 1kg"}, "g", "1000"),
        ({"规格": "2袋 500g/袋 1kg"}, "袋", "2"),
        ({"规格": "2袋 1kg 500g/袋"}, "g", "1000"),
        ({"规格": "2袋 1kg 500g/袋"}, "袋", "2"),
        ({"规格": "500g/袋 1kg 2袋"}, "g", "1000"),
        ({"规格": "500g/袋 1kg 2袋"}, "袋", "2"),
    ],
)
def test_purchase_piece_length_and_repeated_per_unit_amount_are_read(
    label: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="repeated-per-unit", attributes=label)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    "label",
    [
        "1kg 400g/袋 2袋",
        "400g/袋 2袋 1kg",
        "2袋 400g/袋 1kg",
        "2袋 1kg 400g/袋",
        "400g/袋 1kg 2袋",
    ],
)
def test_purchase_total_per_count_conflict_explains_mismatch(label: str) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    sku = SKU(sku_id="total-per-count-conflict", attributes={"规格": label})
    request = PurchaseRequirements(unit="g")
    assert package_in_request_units(sku, request, None) is None
    reason = quantity_gap_reason(sku, request, None)
    assert reason is not None
    assert "1kg" in reason and "2袋×400g" in reason and "对不上" in reason


@pytest.mark.parametrize(
    "label",
    [
        "500g×2袋 600g/袋",
        "500g×2袋 500g/瓶",
        "500g 2袋 600g/袋",
        # 与既有总量冲突规则一致：没有乘号时首段仍可能是总量。
        "500g 2袋 500g/袋",
        # 不能为了读取末尾组合而把前面同为重量的 500g 当作商品名前缀丢掉。
        "500g 2袋 2箱 1kg",
        # 500g 可能是三片合计净重，不能擅自按每片 500g 或一份一片计算。
        "500g 3片",
    ],
)
def test_purchase_conflicting_per_unit_or_ambiguous_piece_count_stays_pending(
    label: str,
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="conflicting-per-unit", attributes={"规格": label})
    unit = "片" if label == "500g 3片" else "g"
    amount = package_in_request_units(sku, PurchaseRequirements(unit=unit), None)
    assert amount is None


@pytest.mark.parametrize(
    ("label", "target_unit", "first", "second"),
    [
        ("500ml/瓶 250ml/瓶", "瓶", "500ml/瓶", "250ml/瓶"),
        ("500ml/瓶 250ml/瓶", "件", "500ml/瓶", "250ml/瓶"),
        ("500ml/瓶 250ml/瓶", "ml", "500ml/瓶", "250ml/瓶"),
        ("500ml/瓶；250ml/瓶", "瓶", "500ml/瓶", "250ml/瓶"),
        ("0.25g/片 0.5g/片", "片", "0.25g/片", "0.5g/片"),
        ("500ml/瓶【250ml/瓶】", "ml", "500ml/瓶", "250ml/瓶"),
        ("500ml/瓶【250ml/瓶】", "瓶", "500ml/瓶", "250ml/瓶"),
        ("500ml/瓶【250ml/瓶】", "件", "500ml/瓶", "250ml/瓶"),
        ("500ml/瓶[250ml/瓶]", "ml", "500ml/瓶", "250ml/瓶"),
        ("500ml/瓶[250ml/瓶]", "瓶", "500ml/瓶", "250ml/瓶"),
        ("0.25g/片【0.5g/片】", "片", "0.25g/片", "0.5g/片"),
    ],
)
def test_purchase_conflicting_per_unit_labels_never_fall_back_to_one(
    label: str, target_unit: str, first: str, second: str
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    sku = SKU(sku_id="conflicting-per-labels", attributes={"规格": label})
    request = PurchaseRequirements(unit=target_unit)
    assert package_in_request_units(sku, request, None) is None
    reason = quantity_gap_reason(sku, request, None)
    assert reason is not None
    assert first in reason and second in reason and "对不上" in reason


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("500ml/瓶【赠250ml/瓶】", "ml", 500),
        ("500ml/瓶【赠250ml/瓶】", "瓶", 1),
        ("500ml/瓶[赠250ml/瓶]", "ml", 500),
        ("500ml/瓶[赠250ml/瓶]", "瓶", 1),
        ("500ml×6瓶【赠2瓶】", "ml", 3000),
        ("500ml×6瓶【赠2瓶】", "瓶", 6),
        ("500ml×6瓶[赠2瓶]", "ml", 3000),
        ("500ml×6瓶[赠2瓶]", "瓶", 6),
        ("【50ml/瓶+15ml/瓶】", "ml", 65),
        ("【50ml/瓶+15ml/瓶】", "瓶", 2),
        ("500ml/瓶【0.5L/瓶】", "ml", 500),
        ("500ml/瓶【0.5L/瓶】", "瓶", 1),
        # 括号重复件数时保留主规格；只写件数或箱数时与主规格互补合并。
        ("500ml×6瓶【6瓶】", "ml", 3000),
        ("500ml×6瓶【6瓶】", "瓶", 6),
        ("500ml【6瓶】", "ml", 3000),
        ("500ml【6瓶】", "瓶", 6),
        ("500ml/瓶【6瓶】", "ml", 3000),
        ("500ml/瓶【6瓶】", "瓶", 6),
        ("500ml×6瓶【1箱】", "ml", 3000),
        ("500ml×6瓶【1箱】", "瓶", 6),
        ("500ml×6瓶【1箱】", "箱", 1),
        ("500ml×6瓶【2箱】", "ml", 6000),
        ("500ml×6瓶【2箱】", "瓶", 12),
        ("500ml×6瓶【2箱】", "箱", 2),
        ("500ml【0.5L】", "ml", 500),
        ("500ml×6瓶【3L】", "ml", 3000),
        ("500ml×6瓶【3L】", "瓶", 6),
        ("500ml×6瓶【6瓶装】", "ml", 3000),
        ("500ml×6瓶【6瓶装】", "瓶", 6),
    ],
)
def test_purchase_square_brackets_preserve_gifts_and_explicit_addition(
    label: str, target_unit: str, expected: int
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="square-bracket", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit"),
    [
        ("500ml×6瓶【12瓶】", "ml"),
        ("500ml×6瓶【12瓶】", "瓶"),
        ("500ml×6瓶【12瓶】", "件"),
        ("500ml【250ml】", "ml"),
        ("500ml【250ml】", "件"),
        ("500ml（250ml）", "ml"),
        ("500ml（250ml）", "件"),
        ("500ml×6瓶【4L】", "ml"),
        ("500ml×6瓶【4L】", "瓶"),
        ("500ml×6瓶【4L】", "件"),
        ("500ml×6瓶【12瓶装】", "瓶"),
    ],
)
def test_purchase_conflicting_bracket_quantities_stay_pending(
    label: str, target_unit: str
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="bracket-conflict", attributes={"规格": label})
    assert package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None) is None


@pytest.mark.parametrize(("target_unit", "expected"), [("ml", 500), ("件", 1)])
def test_purchase_numeric_year_descriptor_keeps_amount(
    target_unit: str, expected: int
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="year-descriptor", attributes={"规格": "500ml（2024新款）"})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    "label",
    ["鸡蛋 30枚 1.5kg", "鸡蛋 1.5kg 30枚", "冻干 3片 500g", "冻干 500g 3片"],
)
def test_purchase_prefixed_total_and_piece_count_stay_pending(label: str) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    unit = "枚" if "枚" in label else "片"
    sku = SKU(sku_id="prefixed-total-pieces", attributes={"规格": label})
    request = PurchaseRequirements(unit=unit)
    assert package_in_request_units(sku, request, None) is None
    reason = quantity_gap_reason(sku, request, None)
    assert reason is not None
    assert "合计计量" in reason and "确认" in reason


@pytest.mark.parametrize("label", ["共1kg 500g 3片", "500g 3片 总1kg"])
@pytest.mark.parametrize("target_unit", ["g", "片", "盒"])
def test_purchase_written_total_with_ambiguous_pieces_stays_pending(
    label: str, target_unit: str
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    sku = SKU(sku_id="written-total-pieces", attributes={"规格": label})
    request = PurchaseRequirements(unit=target_unit)
    assert package_in_request_units(sku, request, None) is None
    reason = quantity_gap_reason(sku, request, None)
    assert reason is not None and "确认" in reason


@pytest.mark.parametrize(
    "label",
    [
        "500g 3片 2盒", "500g 2盒 3片", "3片 500g 2盒", "500g 3片×2盒",
        "500g 3片 共2盒", "500g 3片 总2盒",
    ],
)
@pytest.mark.parametrize("target_unit", ["g", "片"])
def test_purchase_layered_total_and_piece_count_stay_pending(
    label: str, target_unit: str
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    sku = SKU(sku_id="layered-total-pieces", attributes={"规格": label})
    request = PurchaseRequirements(unit=target_unit)
    assert package_in_request_units(sku, request, None) is None
    reason = quantity_gap_reason(sku, request, None)
    assert reason is not None and "合计计量" in reason


@pytest.mark.parametrize("label", ["2件75折", "买2件8折", "3件8.5折", "三件八折"])
def test_purchase_discount_promotion_explains_the_pending_reason(label: str) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="discount", attributes={"规格": label})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="件"), None)
    assert reason is not None
    assert "打折规则" in reason


@pytest.mark.parametrize("label", ["2斤 500g×3", "500g 1kg×2"])
def test_purchase_total_conflicting_with_the_combo_stays_pending(label: str) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="redundant-conflict", attributes={"包装量": label})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="g"), None)
    assert reason is not None


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        # 变体字段（尺码、颜色分类）里写明包装件数时，一份规格就是该件数。
        ({"尺码": "XL 2件装"}, "件", "2"),
        ({"尺码": "5双装 男袜"}, "只", "10"),
        ({"颜色分类": "白色【2件装】"}, "件", "2"),
        ({"颜色分类": "黑色（2件装）"}, "件", "2"),
        ({"规格": "升级款(500ml×2)"}, "ml", "1000"),
        # 「50ml正装+15ml×2」把正装容量与按件数计的小样写在同一格相加。
        ({"规格": "50ml正装+15ml×2"}, "毫升", "80"),
        ({"规格": "1kg+500g×2"}, "g", "2000"),
        # 两侧都写清单件容量与同一容器件数时，同时保留总量和总件数。
        ({"规格": "50ml×1支+15ml×2支"}, "ml", "80"),
        ({"规格": "50ml×1支+15ml×2支"}, "支", "3"),
        ({"规格": "50ml/瓶+15ml/瓶×2瓶"}, "ml", "80"),
        ({"规格": "50ml/瓶+15ml/瓶×2瓶"}, "瓶", "3"),
        ({"规格": "50ml×2支+15ml×2支"}, "ml", "130"),
        ({"规格": "50ml×2支+15ml×2支"}, "支", "4"),
        # 三项及以上同样按每一份明确写出的容量与容器件数求和。
        ({"规格": "50ml+15ml+10ml"}, "ml", "75"),
        ({"规格": "1kg+500g+250g"}, "g", "1750"),
        ({"规格": "50ml×1支+15ml×2支+10ml×1支"}, "ml", "90"),
        ({"规格": "50ml×1支+15ml×2支+10ml×1支"}, "支", "4"),
        ({"规格": "50ml/瓶+15ml/瓶+10ml/瓶"}, "ml", "75"),
        ({"规格": "50ml/瓶+15ml/瓶+10ml/瓶"}, "瓶", "3"),
    ],
)
def test_purchase_variant_pack_and_added_combo_are_read(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="variant-pack", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize("label", ["50ml×1支+0.5g×2支", "50ml/瓶+0.5g/瓶×2瓶"])
def test_purchase_added_combo_with_different_measurement_kinds_stays_pending(
    label: str,
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="mixed-added-combo", attributes={"规格": label})
    assert package_in_request_units(sku, PurchaseRequirements(unit="ml"), None) is None


@pytest.mark.parametrize(
    ("label", "target_unit"),
    [
        ("50ml/瓶+0.5g/瓶+10ml/瓶", "瓶"),
        ("50ml/瓶+15ml/袋+10ml/瓶", "瓶"),
        ("50ml/瓶+15ml/袋+10ml/瓶", "袋"),
        ("50ml+15ml+0.5g", "ml"),
    ],
)
def test_purchase_unreadable_added_quantities_never_fall_back_to_one(
    label: str, target_unit: str
) -> None:
    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    sku = SKU(sku_id="unreadable-added-quantities", attributes={"规格": label})
    request = PurchaseRequirements(unit=target_unit)
    assert package_in_request_units(sku, request, None) is None
    assert quantity_gap_reason(sku, request, None) is not None


@pytest.mark.parametrize("label", ["500g×2袋(含赠品200g)", "500g×2袋+赠品200g"])
def test_purchase_quantity_with_a_gift_amount_is_not_guessed(label: str) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="gift", attributes={"规格": label})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="袋"), None)
    assert reason is not None
    assert "读不出单件数量" in reason


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        # 赠品说明写在「赠」与数量之间（小样、旅行装、另一件商品）时，
        # 成交的仍是前面写的主商品量，不能把赠品量当成本份规格。
        ({"规格": "50ml 送小样10ml"}, "毫升", "50"),
        ({"规格": "正装50ml 赠小样10ml"}, "毫升", "50"),
        ({"规格": "洗发水500ml 赠护发素100ml"}, "毫升", "500"),
        ({"规格": "500ml 赠旅行装100ml"}, "毫升", "500"),
        # 赠品自身再写件数时同样只是赠品。
        ({"规格": "50ml 赠10ml×3"}, "毫升", "50"),
        ({"规格": "正装50ml 赠小样10ml×3"}, "毫升", "50"),
        ({"规格": "500ml 赠100ml×2"}, "毫升", "500"),
        ({"规格": "500g 赠100g×2"}, "g", "500"),
        ({"规格": "50ml×2 赠小样10ml"}, "毫升", "100"),
        # 主商品按组合件数成交，赠品不改变成交件数。
        ({"规格": "500g×2袋 赠1瓶"}, "袋", "2"),
        ({"规格": "500g×2袋 赠1瓶"}, "g", "1000"),
        # 相加写法里只有最后一份是赠品时，成交件仍按前面的量读取。
        ({"规格": "50ml+10ml赠品"}, "毫升", "50"),
        ({"规格": "50ml+10ml小样"}, "毫升", "50"),
        ({"规格": "100抽×3包+1包赠品"}, "包", "3"),
    ],
)
def test_purchase_gift_clause_never_counts_as_the_paid_amount(
    label: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="gift-clause", attributes=label)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


def test_purchase_packaging_word_in_parentheses_keeps_the_item_fallback() -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="bottled", attributes={"规格": "500g(瓶装)"})
    amount = package_in_request_units(sku, PurchaseRequirements(unit="瓶"), None)
    assert amount == Fraction(1)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"规格": "半斤"}, "g", "250"),
        ({"规格": "半斤装"}, "g", "250"),
        ({"规格": "一斤半"}, "g", "750"),
        ({"规格": "两斤半"}, "斤", "2.5"),
        ({"规格": "半斤"}, "两", "5"),
        ({"规格": "十斤半"}, "g", "5250"),
    ],
)
def test_purchase_half_jin_labels_are_read(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="half-jin", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("500g×2包×3箱", "g", "3000"),
        ("500g×2包×3箱", "包", "6"),
        ("500g×2包×3箱", "箱", "3"),
        ("500g*2包*3箱", "kg", "3"),
        ("3箱×2包×500g", "g", "3000"),
        ("3箱×2包×500g", "箱", "3"),
        ("500张×2包×3箱", "张", "3000"),
        ("10片×3包×2盒", "片", "60"),
        ("10片×3包×2盒", "盒", "2"),
        ("500g×0包×3箱", "g", None),
        ("2包×500g×3箱", "g", "3000"),
        ("2包×500g×3箱", "包", "6"),
    ],
)
def test_purchase_three_level_pack_labels_are_read(
    label: str, target_unit: str, expected: str | None
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="chain", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == (Fraction(expected) if expected is not None else None)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        # 已标整箱的字段再用括号写购买箱数，按多整箱换算。
        ("500ml×12瓶/箱（2箱）", "毫升", "12000"),
        ("500ml×12瓶/箱（2箱）", "瓶", "24"),
        ("500ml×12瓶/箱（2箱）", "箱", "2"),
        # 单件容量按斜杠标注后再用「×N箱」补整箱数。
        ("2.5kg/袋*4袋*5箱", "g", "50000"),
        ("2.5kg/袋*4袋*5箱", "袋", "20"),
        ("2.5kg/袋*4袋*5箱", "箱", "5"),
        # 包、袋是相邻两层时把内层件数折进单件量，箱内袋数仍按页面标注。
        ("10片×3包×20袋/箱", "片", "600"),
        ("10片×3包×20袋/箱", "包", "60"),
        ("10片×3包×20袋/箱", "袋", "20"),
        ("10片×3包×20袋/箱", "箱", "1"),
        # 每层都带斜杠时，相邻的「包」「袋」也能按层连乘。
        ("10片/包×3包/袋×20袋/箱", "片", "600"),
        ("10片/包×3包/袋×20袋/箱", "包", "60"),
        ("10片/包×3包/袋×20袋/箱", "袋", "20"),
        ("10片/包 3包/袋 20袋/箱", "片", "600"),
        ("10片/包 3包/袋 20袋/箱", "袋", "20"),
        ("10片/包 3包/袋 20袋/箱", "箱", "1"),
        # 抽纸的层数只是纸张说明，不参与件数换算。
        ("3层×100抽×6包", "抽", "600"),
        ("100抽×3层×6包", "抽", "600"),
        ("3层×100抽×6包", "包", "6"),
        # 层数单独写在中间或末尾时同样只是纸张说明。
        ("20包/箱 3层 100抽", "包", "20"),
        ("20包/箱 3层 100抽", "抽", "2000"),
        ("100抽×24包 3层", "抽", "2400"),
        ("3层 100抽 24包", "包", "24"),
        # 件数在前、斜杠写整箱时，一份规格就是一整箱。
        ("24×500ml/箱", "箱", "1"),
        ("24×500ml/箱", "毫升", "12000"),
        ("2×500g/提", "提", "1"),
        ("2×500g/提", "g", "1000"),
        # 先写箱内件数与整箱、再写单件容量。
        ("12瓶/箱 500ml", "毫升", "6000"),
        ("12瓶/箱 500ml", "瓶", "12"),
        ("12瓶/箱 500ml", "箱", "1"),
        # 多层标注逐层连乘，整箱收尾时按箱内件数与总容量换算。
        ("500g/袋，2袋/盒，12盒/箱", "g", "12000"),
        ("500g/袋，2袋/盒，12盒/箱", "袋", "24"),
        ("500g/袋，2袋/盒，12盒/箱", "箱", "1"),
        ("100抽/包×6包/提×4提/箱", "抽", "2400"),
        ("500g×6袋/提×4提/箱", "g", "12000"),
        ("500g×2袋/盒×12盒/箱", "g", "12000"),
        # 总量写在括号外、包装组成写在括号内且换算一致时按组成读取。
        ("共2kg（500g×2袋×2盒）", "g", "2000"),
        ("共2kg（500g×2袋×2盒）", "袋", "4"),
        # 四层「×」连乘与空格分段的多层标注，整箱收尾时按各层件数换算。
        ("500g×2袋×6提×4箱", "g", "24000"),
        ("500g×2袋×6提×4箱", "袋", "48"),
        ("500g×2袋×6提×4箱", "箱", "4"),
        # 明确用乘号或每片写出含量时按层换算；没有明确关系时只能确认外层盒数。
        ("500g×3片 2盒", "g", "3000"),
        ("500g×3片 2盒", "片", "6"),
        ("500g×3片 2盒", "盒", "2"),
        ("500g 3片 2盒", "盒", "2"),
        ("500g 3片 共2盒", "盒", "2"),
        ("每片500g 3片 共2盒", "g", "3000"),
        ("每片500g 3片 共2盒", "片", "6"),
        ("每片500g 3片 共2盒", "盒", "2"),
        ("共2盒 每片500g 3片", "g", "3000"),
        ("共2盒 每片500g 3片", "片", "6"),
        ("共2盒 每片500g 3片", "盒", "2"),
        ("共3片 每片500g 3片", "g", "1500"),
        ("共3片 每片500g 3片", "片", "3"),
        ("100片/包 3包/盒 6盒/箱", "片", "1800"),
        ("100片/包 3包/盒 6盒/箱", "包", "18"),
        ("500g/袋，2包/盒，12盒/箱", "g", "12000"),
        # 已标箱内件数后再写箱数时，一份规格含该箱数。
        ("12瓶/箱 6箱", "瓶", "72"),
        ("12瓶/箱 6箱", "箱", "6"),
        ("500g/袋 3袋", "g", "1500"),
        # 方头括号、空格隔开的整箱说明以及末尾包装说明不影响数量。
        ("【500g×2袋】", "g", "1000"),
        ("【500g×2袋】", "袋", "2"),
        ("500g×2袋 真空装", "g", "1000"),
        ("12瓶 整箱", "瓶", "12"),
        ("12瓶 整箱", "箱", "1"),
        # 外层写在前面、每层都带斜杠时，按量词大小还原箱内件数。
        ("20包/箱 500张/包", "张", "10000"),
        ("20包/箱 500张/包", "包", "20"),
        ("6提/箱×12卷/提", "卷", "72"),
        ("6提/箱×12卷/提", "提", "6"),
        ("4提/箱 12卷/提", "卷", "48"),
        ("8盒/箱 3袋/盒 500g", "g", "12000"),
        ("2盒/箱×12瓶/盒×500ml", "ml", "12000"),
        # 中间一层也是容器时按包装大小排列，不因「提」属于外层量词就读不出。
        ("500ml×6提×4箱", "ml", "12000"),
        ("500ml×6提×4箱", "提", "24"),
        ("500g×2箱×12袋", "g", "12000"),
        ("500g×2箱×12袋", "袋", "24"),
        # 「整箱装」只是整箱说明，「1箱=…」左侧声明一份规格的容器。
        ("整箱装12瓶500ml", "ml", "6000"),
        ("整箱装 12瓶/箱 500ml", "ml", "6000"),
        ("1件装12瓶500ml", "ml", "6000"),
        ("1箱=500g×2袋", "g", "1000"),
        ("一箱=12瓶×500ml", "ml", "6000"),
        # 末尾直接写外层件数时，即使外层是盒也按该层数连乘；写成分母的盒仍保持待确认。
        ("10片/板 2板/盒 5盒", "片", "100"),
        ("10片/板 2板/盒 5盒", "盒", "5"),
        ("500g/袋 2袋/盒 12盒", "g", "12000"),
        ("500g/袋 2袋/盒 12盒", "盒", "12"),
        # 按多层包装的中间一层采购时，直接取该层在一份规格中的件数。
        ("500g/袋，2袋/盒，12盒/箱", "盒", "12"),
        ("500ml/瓶 12瓶/盒 6盒/箱", "盒", "6"),
        ("500g×2袋×6提×4箱", "提", "24"),
        ("100抽/包×6包/提×4提/箱", "提", "4"),
        ("500g×2袋×12盒×4箱", "盒", "48"),
        # 末尾只写数量时按同一包装层继续相乘。
        ("500g×2袋×12", "g", "12000"),
        ("500g×2袋×12", "袋", "24"),
    ],
)
def test_purchase_multilayer_spec_labels_are_read(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="multilayer", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("12瓶×2箱", "瓶", "24"),
        ("12瓶×2箱", "箱", "2"),
        ("2盒×12瓶", "瓶", "24"),
        ("2盒×12瓶", "盒", "2"),
    ],
)
def test_purchase_item_count_times_outer_box_labels_are_read(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="outer-box", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


def test_purchase_three_level_label_matches_detail_box_count() -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    label = "500g×2包×3箱"
    sku = SKU(sku_id="chain-detail", attributes={"规格": label}, quantity=3)
    amount = package_in_request_units(sku, PurchaseRequirements(unit="g"), "箱")
    assert amount == Fraction(3000)


@pytest.mark.parametrize(
    ("label", "count"),
    [
        ("余3件", 3),
        ("库存余3件", 3),
        ("3件余量", 3),
        ("还剩3件库存", 3),
        ("仅剩3件库存", 3),
        ("剩余库存：3件", 3),
        ("库存紧张，余5件", 5),
        ("库存量3件", 3),
        ("剩余量3件", 3),
        ("余量3件", 3),
        ("仅剩3件+", 3),
    ],
)
def test_low_stock_labels_with_remaining_stock_wording(label: str, count: int) -> None:
    from services.recommendation import _low_stock_label

    assert _low_stock_label({"stock_label": label}) == (label, count, "件")


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("仅剩3包", ("仅剩3包", 3, "包")),
        ("最后2瓶", ("最后2瓶", 2, "瓶")),
        ("只剩5箱", ("只剩5箱", 5, "箱")),
    ],
)
def test_low_stock_labels_keep_the_page_unit(
    label: str, expected: tuple[str, int, str]
) -> None:
    from services.recommendation import _low_stock_label

    assert _low_stock_label({"stock_label": label}) == expected


@pytest.mark.parametrize("label", ["库存充足", "商品编号3件", "3件"])
def test_low_stock_labels_need_stock_wording(label: str) -> None:
    from services.recommendation import _low_stock_label

    assert _low_stock_label({"stock_label": label}) is None


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("一斤二两", "g", "600"),
        ("1斤2两", "斤", "6/5"),
        ("两斤八两", "g", "1400"),
        ("两斤八两", "两", "28"),
        ("一斤二两装", "两", "12"),
        ("一斤十二两", "g", None),
    ],
)
def test_purchase_jin_liang_labels_are_read(
    label: str, target_unit: str, expected: str | None
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="jin-liang", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == (Fraction(expected) if expected is not None else None)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"净含量(ml)": "500"}, "ml", "500"),
        ({"净含量（ml）": "500"}, "ml", "500"),
        ({"重量(kg)": "0.5"}, "g", "500"),
        ({"净重(kg)": "0.5"}, "g", "500"),
        ({"容量(升)": "1.5"}, "ml", "1500"),
        ({"规格(克)": "500"}, "g", "500"),
        ({"净含量(ml)": "500毫升"}, "ml", "500"),
    ],
)
def test_purchase_unit_in_spec_field_name_is_read(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="key-unit", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("500g×2袋(共1kg)", "g", "1000"),
        ("500g×2袋（共1kg）", "袋", "2"),
        ("1.5kg（500g×3袋）", "g", "1500"),
        ("1.5kg（500g×3袋）", "袋", "3"),
        ("3L(500ml×6瓶)", "ml", "3000"),
        ("3L(500ml×6瓶)", "瓶", "6"),
        ("500g/袋 共3袋", "g", "1500"),
        ("500g/袋 共3袋", "袋", "3"),
    ],
)
def test_purchase_parenthesized_total_matches_pack_composition(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="paren-total", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize("label", ["500g×2袋(共1.2kg)", "500g×3袋（共1.1kg）"])
def test_purchase_conflicting_parenthesized_total_stays_pending(label: str) -> None:
    from models.sku import SKU
    from services.purchase_quantity import quantity_gap_reason

    sku = SKU(sku_id="paren-conflict", attributes={"规格": label})
    reason = quantity_gap_reason(sku, PurchaseRequirements(unit="g"), None)
    assert reason is not None
    assert "读不出单件数量" in reason


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("500ml×6/箱", "ml", "3000"),
        ("500ml×6/箱", "箱", "1"),
        ("6瓶×500g/箱", "g", "3000"),
        ("6瓶×500g/箱", "瓶", "6"),
        ("6瓶×500g/箱", "箱", "1"),
        ("500ml*6/箱", "ml", "3000"),
        ("1件=500g×2袋", "g", "1000"),
        ("1件=500g×2袋", "袋", "2"),
        ("1件=500ml×6瓶", "瓶", "6"),
        ("500g×(2袋)", "袋", "2"),
        ("500g(×2袋)", "g", "1000"),
        ("(500g×2袋)", "袋", "2"),
        ("500g×2袋送赠品", "袋", "2"),
        ("500g×2袋 赠品", "g", "1000"),
        ("500g×2袋赠送", "袋", "2"),
    ],
)
def test_purchase_variant_pack_notations_are_read(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="variant", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("2整箱", "箱", "2"),
        ("12瓶整箱×2", "瓶", "24"),
        ("12瓶整箱×2", "箱", "2"),
        ("500g×2袋整箱×3", "g", "3000"),
        ("500g×2袋整箱×3", "箱", "3"),
        ("500g*2包共3箱", "g", "3000"),
        ("500g*2包共3箱", "包", "6"),
        ("500g*2包共3箱", "箱", "3"),
        ("500ml整箱6瓶", "ml", "3000"),
        ("500ml整箱6瓶", "瓶", "6"),
        ("500ml整箱6瓶", "箱", "1"),
    ],
)
def test_purchase_whole_box_notations_are_read(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="whole-box", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"规格": "整箱12瓶", "净含量": "500ml"}, "ml", "6000"),
        ({"规格": "整箱12瓶", "净含量": "500ml"}, "瓶", "12"),
        ({"规格": "整箱12瓶", "净含量": "500ml"}, "箱", "1"),
        ({"规格": "12瓶", "净含量": "500ml"}, "瓶", "12"),
    ],
)
def test_purchase_whole_box_merges_with_the_bottle_size(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="box-and-size", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("2.5㎡/卷 3卷", "卷", "3"),
        ("2.5㎡/卷 3卷", "平方米", "7.5"),
        ("2.5m²/卷 3卷", "卷", "3"),
        ("2.5平方米/卷 2卷", "平方米", "5"),
    ],
)
def test_purchase_area_units_read_roll_coverage(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="area-roll", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("600×600mm 4片 1.44㎡/箱", "片", "4"),
        ("600×600mm 4片 1.44㎡/箱", "箱", "1"),
        ("600×600mm 4片 1.44㎡/箱", "平方米", "1.44"),
        ("800×800mm 3片 1.92m²/箱", "片", "3"),
        ("800×800mm 3片 1.92m²/箱", "片", "3"),
    ],
)
def test_purchase_tile_box_reads_the_piece_count(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="tile", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("100g×10袋 1礼盒", "袋", "10"),
        ("100g×10袋 1礼盒", "克", "1000"),
        ("500ml×6瓶 礼盒装", "瓶", "6"),
    ],
)
def test_purchase_gift_box_is_an_outer_container(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="gift-box", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("20小包 共500g", "包", "20"),
        ("20小包 共500g", "克", "500"),
        ("10小袋", "袋", "10"),
        ("20小包", "包", "20"),
    ],
)
def test_purchase_small_pack_wording_reads_the_piece_count(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="small-pack", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"尺寸": "600×600mm", "规格": "4片", "包装": "1.44㎡/箱"}, "片", "4"),
        ({"尺寸": "600×600mm", "规格": "4片", "包装": "1.44㎡/箱"}, "平方米", "1.44"),
        ({"尺寸": "600×600mm", "规格": "4片", "包装": "1.44㎡/箱"}, "箱", "1"),
    ],
)
def test_purchase_split_tile_fields_keep_the_area(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="split-tile", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"规格": "4片 1.44㎡/箱", "数量": "2箱"}, "片", "8"),
        ({"规格": "4片 1.44㎡/箱", "数量": "2箱"}, "箱", "2"),
        ({"规格": "4片 1.44㎡/箱", "数量": "2箱"}, "平方米", "2.88"),
        ({"净含量": "1.44㎡", "规格": "4片", "装箱": "2箱"}, "片", "8"),
        ({"净含量": "1.44㎡", "规格": "4片", "装箱": "2箱"}, "箱", "2"),
        ({"净含量": "1.44㎡", "规格": "4片", "装箱": "2箱"}, "平方米", "2.88"),
        # 同一格先写每箱面积与片数、再写箱数时，总面积只能乘箱数，不能再乘片数。
        ({"规格": "1.44㎡ 4片 2箱"}, "片", "8"),
        ({"规格": "1.44㎡ 4片 2箱"}, "箱", "2"),
        ({"规格": "1.44㎡ 4片 2箱"}, "平方米", "2.88"),
        ({"规格": "4片 1.44㎡ 2箱"}, "平方米", "2.88"),
    ],
)
def test_purchase_tile_area_fields_merge_with_the_box_count(
    attributes: dict[str, str], target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="tile-fields", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("600×600 4片/箱", "片", "4"),
        ("800*800 3片/箱 1.92㎡", "片", "3"),
        ("800*800 3片/箱 1.92㎡", "平方米", "1.92"),
        ("1.44㎡/箱 4片", "片", "4"),
        ("1.44㎡/箱 4片", "平方米", "1.44"),
        ("600×600mm 1.44㎡/箱 4片", "箱", "1"),
    ],
)
def test_purchase_tile_size_and_area_writing_orders(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="tile-order", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("每箱6瓶 2箱", "瓶", "12"),
        ("每箱6瓶 2箱", "箱", "2"),
        ("每片1.2g 100片", "克", "120"),
        ("每片1.2g 100片", "片", "100"),
        ("每片0.25g 24片 5盒", "克", "30"),
        ("每片0.25g 24片 5盒", "片", "120"),
        ("每片0.25g 24片 5盒", "盒", "5"),
        # 「共」只是总件数说明，明确的每件含量与包装层级仍应完整换算。
        ("每片500g 共6片", "克", "3000"),
        ("每片500g 共6片", "片", "6"),
        ("每片500g 共3片 共2盒", "克", "3000"),
        ("每片500g 共3片 共2盒", "片", "6"),
        ("每片500g 共3片 共2盒", "盒", "2"),
        ("共2盒 每片500g 共3片", "克", "3000"),
        ("共2盒 每片500g 共3片", "片", "6"),
        ("共2盒 每片500g 共3片", "盒", "2"),
        ("每袋500g 共2袋 共3盒", "克", "3000"),
        ("每袋500g 共2袋 共3盒", "袋", "6"),
        ("每袋500g 共2袋 共3盒", "盒", "3"),
        # 总件数前缀和标点不改变明确的每件含量与上下层关系。
        ("每片500g，共6片", "克", "3000"),
        ("每片500g，共6片", "片", "6"),
        ("每片500g 总6片", "克", "3000"),
        ("每片500g 合计6片", "片", "6"),
        ("每片500g 总共6片", "片", "6"),
        ("每提10卷 总6提", "卷", "60"),
        ("每提10卷 总6提", "提", "6"),
        ("每片500g，共3片，共2盒", "克", "3000"),
        ("每片500g，共3片，共2盒", "片", "6"),
        ("每片500g，共3片，共2盒", "盒", "2"),
        ("总2盒 每片500g 总3片", "克", "3000"),
        ("总2盒 每片500g 总3片", "片", "6"),
        ("总2盒 每片500g 总3片", "盒", "2"),
        ("共2盒，每片500g，共3片", "克", "3000"),
        ("共2盒，每片500g，共3片", "片", "6"),
        ("共2盒，每片500g，共3片", "盒", "2"),
        ("每袋500g，共2袋，共3盒", "克", "3000"),
        ("每袋500g，共2袋，共3盒", "袋", "6"),
        ("每袋500g，共2袋，共3盒", "盒", "3"),
    ],
)
def test_purchase_each_layer_followed_by_the_same_container_count(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="each-count", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


def test_purchase_layered_spec_parsing_stays_within_one_parse_budget() -> None:
    """多层矛盾规格此前会因反复回退重解析放大到数百毫秒，拖住一次核价。"""
    import time

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units, quantity_gap_reason

    label = "每袋2盒 每盒2箱 每箱2提 每提2包 每包2件 每件2箱"
    sku = SKU(sku_id="layered-budget", attributes={"规格": label})
    started = time.perf_counter()
    for unit in ("克", "袋", "盒", "箱", "提", "包", "件"):
        request = PurchaseRequirements(unit=unit)
        assert package_in_request_units(sku, request, None) is None
        assert quantity_gap_reason(sku, request, None) is not None
    # 修复前单次规格单位解析约 0.77 秒，这里七种单位合计会超过 10 秒。
    assert time.perf_counter() - started < 2.0


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("50只装 3包", "只", "150"),
        ("50只装 3包", "包", "3"),
        ("12支装 2盒", "支", "24"),
        ("6罐装 2提", "罐", "12"),
        ("10双装×3包", "双", "30"),
        ("10双装×3包", "只", "60"),
    ],
)
def test_purchase_packaged_count_keeps_the_pieces_per_pack(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="packaged-count", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("8袋/盒 3盒 共24袋", "袋", "24"),
        ("8袋/盒 3盒 共24袋", "盒", "3"),
        ("5卷/提 3提 共15卷", "卷", "15"),
        ("5卷/提 3提 共15卷", "提", "3"),
        ("3包/提 4提 共12包", "包", "12"),
        ("10片/盒 3盒/箱 2箱 共60片", "片", "60"),
        ("10片/盒 3盒/箱 2箱 共60片", "箱", "2"),
        ("10片/盒 3盒/箱 2箱 共2箱", "箱", "2"),
        ("10片/盒 3盒/箱 2箱 共6盒", "盒", "6"),
        ("10片/盒 3盒/箱 2箱 共120片", "片", None),
        ("10片/盒 3盒/箱 2箱 共12盒", "盒", None),
        ("10片/盒 3盒/箱 2箱 共4箱", "箱", None),
        ("8袋/盒 3盒 共20袋", "袋", None),
        ("每片500g 共6片", "袋", None),
        ("每片500g，共6片", "袋", None),
        ("每片500g 总6片", "袋", None),
        ("每片500g，共2片，共3片", "片", None),
        ("每片500g 总2片 总3片", "片", None),
        ("每片500g 共2片 共3片", "片", None),
        ("共3片 每片500g 共2片", "片", None),
        ("每片500g 3片 共2片", "片", None),
        ("每片500g 3片 共2片", "袋", None),
        ("500g×3片 共2片", "片", None),
    ],
)
def test_purchase_total_count_matches_the_stated_layers(
    label: str, target_unit: str, expected: str | None
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="total-count", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == (None if expected is None else Fraction(expected))


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("20片/包 10包/盒 6盒/箱 2箱", "片", "2400"),
        ("20片/包 10包/盒 6盒/箱 2箱", "包", "120"),
        ("20片/包 10包/盒 6盒/箱 2箱", "盒", "12"),
        ("20片/包 10包/盒 6盒/箱 2箱", "箱", "2"),
        ("100只/包×6包/提×4提/箱 2箱", "提", "8"),
        ("100只/包×6包/提×4提/箱 2箱", "包", "48"),
        ("500g×2袋 12盒/箱 2箱", "盒", "24"),
        ("500g×2袋 12盒/箱 2箱", "袋", "48"),
    ],
)
def test_purchase_trailing_carton_count_keeps_the_middle_layers(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="trailing-carton", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("attributes", "target_unit", "expected"),
    [
        ({"净含量": "250ml×24", "包装": "整箱"}, "箱", "1"),
        ({"净含量": "250ml×24", "包装": "整箱"}, "ml", "6000"),
        ({"净含量": "250ml×24", "包装": "整箱"}, "瓶", None),
    ],
)
def test_purchase_whole_box_flag_keeps_the_written_piece_count(
    attributes: dict[str, str], target_unit: str, expected: str | None
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="whole-box-flag", attributes=attributes)
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == (None if expected is None else Fraction(expected))


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("200ml 24盒/箱 共2箱", "盒", "48"),
        ("200ml 24盒/箱 共2箱", "箱", "2"),
        ("20片/包 10包/盒 6盒/箱 共2箱", "盒", "12"),
        ("20片/包 10包/盒 6盒/箱 共2箱", "包", "120"),
    ],
)
def test_purchase_stated_total_boxes_scale_the_whole_specification(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="total-boxes", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("2提×3包×100只", "只", "600"),
        ("2提×3包×100只", "包", "6"),
        ("2提×3包×100只", "提", "2"),
        # 「3包×100只」是 3 包、每包 100 只，包数要计入总件数。
        ("3包×100只", "只", "300"),
        ("3包×100只", "包", "3"),
    ],
)
def test_purchase_content_count_at_the_end_of_a_container_chain(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="content-tail-chain", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("100只 3包/提 2提", "只", "600"),
        ("100只 3包/提 2提", "包", "6"),
        ("100只 3包/提 2提", "提", "2"),
        ("500张 3包/提 2提", "张", "3000"),
        ("12支 4盒/箱 2箱", "支", "96"),
        ("12支 4盒/箱 2箱", "盒", "8"),
        ("12只 3包", "只", "36"),
        ("12只 3包", "包", "3"),
        ("100只 5包", "只", "500"),
        ("12支 4盒", "支", "48"),
        ("12支 4盒", "盒", "4"),
    ],
)
def test_purchase_content_count_followed_by_a_slash_chain(
    label: str, target_unit: str, expected: str | None
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="content-then-chain", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == (None if expected is None else Fraction(expected))


@pytest.mark.parametrize(
    ("label", "target_unit", "expected"),
    [
        ("12片装×4盒", "片", "48"),
        ("12片装×4盒", "盒", "4"),
        ("80抽装×3包", "抽", "240"),
        ("4册/套 2套", "本", "8"),
        ("500ml×12瓶+开瓶器", "瓶", "12"),
        ("500ml×12瓶+开瓶器", "ml", "6000"),
        ("4片/箱 1.44㎡", "片", "4"),
        ("4片/箱 1.44㎡/箱", "片", "4"),
        ("4片/箱 1.44㎡", "平方米", "1.44"),
        ("共500g 20小包", "包", "20"),
        ("共500g 20小包", "克", "500"),
    ],
)
def test_purchase_packaging_suffix_before_a_multiplier_is_read(
    label: str, target_unit: str, expected: str
) -> None:
    from fractions import Fraction

    from models.sku import SKU
    from services.purchase_quantity import package_in_request_units

    sku = SKU(sku_id="suffix-times", attributes={"规格": label})
    amount = package_in_request_units(sku, PurchaseRequirements(unit=target_unit), None)
    assert amount == Fraction(expected)


@pytest.mark.parametrize(("observed", "sku_id", "expected"), [
    ("已选中RTX3060 12G 黑金至尊", "RTX3060 12G 黑金至尊", "RTX3060 12G 黑金至尊"),
    (
        "映众RTX3060 12G 黑金至尊 ¥2639",
        "映众RTX3060 12G 黑金至尊 ¥2639",
        "映众RTX3060 12G 黑金至尊",
    ),
    ("已选：索泰 RTX3060 TRB 12G，12GB", "已选：索泰 RTX3060 TRB 12G，12GB",
     "索泰 RTX3060 TRB 12G，12GB"),
    ("已选中RTX3060Ti 8G", "RTX3060 12G", None),
    ("", "RTX3060 12G", None),
])
def test_verified_sku_option_echoes_only_the_matching_page_label(
    observed: str, sku_id: str, expected: str | None,
) -> None:
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import _observed_sku_option

    detail = ProductDetail(
        platform="taobao", title="RTX3060 显卡",
        specifications={"observed_sku_prices": {"selected_sku": observed}},
    )
    assert _observed_sku_option(detail, SKU(sku_id=sku_id)) == expected


def test_jd_delivery_row_names_the_page_region_when_it_differs_from_the_request():
    from adapters.jd import JDAdapter
    from core.device import DeviceController
    from services.recommendation import classify_purchase, collect_purchase_evidence
    from tests.helpers import FakeDriver

    prefix = "com.jd.lib.productdetail.feature:id/"
    fields = {"a9o": "已选中RTX3060 12G", "ae5": "¥2699", "ae9": "京东价",
              "b5p": "上海市 浦东新区，有货，包邮", "b60": "有货"}
    nodes = "".join(
        f'<node resource-id="{prefix}{key}" text="{value}" bounds="[0,0][10,10]" />'
        for key, value in fields.items()
    )
    adapter = JDAdapter(DeviceController(FakeDriver(f"<hierarchy>{nodes}</hierarchy>")))
    adapter.set_purchase_region("杭州市西湖区")
    detail, skus = adapter.read_purchase_offer()
    assert detail.specifications["delivery_region"] == "上海市 浦东新区"
    assert "delivery" not in detail.purchase_evidence

    product = Product(platform="jd", title="RTX3060 12G")
    request = PurchaseRequirements(
        sku={"型号": "RTX 3060", "显存": "12GB"}, region="杭州市西湖区",
    )
    collect_purchase_evidence(product, detail, skus, request)
    _, result = classify_purchase([product], request, [])
    (pending,) = result.pending
    assert "上海市 浦东新区" in pending.checks["delivery"]
    assert "杭州市西湖区" in pending.checks["delivery"]


@pytest.mark.parametrize(("requested", "observed", "covered"), [
    ("杭州市西湖区", "浙江省杭州市西湖区", True),
    ("上海市浦东新区", "上海市 浦东新区", True),
    ("上海", "上海市浦东新区", True),
    ("杭州市西湖区", "上海市 浦东新区", False),
    ("杭州市", "杭州市西湖区", True),
])
def test_region_covers_accepts_a_province_prefix(requested, observed, covered):
    from services.recommendation import region_covers

    assert region_covers(requested, observed) is covered


@pytest.mark.parametrize(("requested", "observed", "covered"), [
    ("杭州", "浙江省杭州市", True),
    ("西湖", "浙江省杭州市西湖区", True),
    ("西湖区", "浙江省杭州市西湖区", True),
    ("杭州市", "浙江省杭州市", True),
    ("杭州", "江苏省苏州市", False),
    ("南山区", "苏州市姑苏区", False),
])
def test_region_covers_a_city_name_without_the_admin_suffix(requested, observed, covered):
    """请求只写「杭州」这类城市或区县名时，页面带省市前缀的同一地区仍算覆盖。"""
    from services.recommendation import region_covers

    assert region_covers(requested, observed) is covered


@pytest.mark.parametrize(("requested", "observed", "covered"), [
    # 页面把省市连写又不带「市」时，请求写全称仍应算同一城市。
    ("浙江省杭州市", "浙江 杭州 西湖区", True),
    ("杭州市", "浙江 杭州 西湖区", True),
    # 同省不同市不能因为去掉行政区划后缀后都有「浙」就当作同一地区。
    ("浙江省宁波市", "浙江 杭州 西湖区", False),
    ("江苏省南京市", "浙江 杭州 西湖区", False),
])
def test_region_covers_a_page_region_written_without_the_admin_suffix(
    requested, observed, covered,
):
    from services.recommendation import region_covers

    assert region_covers(requested, observed) is covered


@pytest.mark.parametrize(("requested", "address", "matched"), [
    # 京东方地址行常写成「浙江 杭州 西湖区 …」，请求带省名时仍要能核对上。
    ("浙江省杭州市", "浙江 杭州 西湖区 文三路88号", True),
    ("浙江省杭州市西湖区", "浙江 杭州 西湖区 文三路88号", True),
    ("浙江省宁波市", "浙江 杭州 西湖区 文三路88号", False),
    ("上海市浦东新区", "上海市浦东新区 文三路88号", True),
])
def test_region_in_address_matches_a_province_qualified_request(
    requested, address, matched,
):
    from services.recommendation import region_in_address

    assert region_in_address(requested, address) is matched


@pytest.mark.parametrize(("requested", "address", "matched"), [
    # 请求只写到区县时，完整地址行里的同一区县仍要能核对上。
    ("西湖区", "浙江省杭州市西湖区 文三路88号", True),
    ("西湖区", "浙江 杭州 西湖区 文三路88号", True),
    ("浦东新区", "上海市 浦东新区 文三路88号", True),
    # 别的区县、或只是同名的路名，不能当作目标地区。
    ("余杭区", "浙江省杭州市西湖区 文三路88号", False),
    ("西湖区", "浙江省杭州市西湖大道88号", False),
])
def test_region_in_address_matches_a_district_level_request(requested, address, matched):
    """收货地区只写到区县时，京东地址行里带省市前缀的同一区县也要核对成功。"""
    from services.recommendation import region_in_address

    assert region_in_address(requested, address) is matched



def _taobao_scripted_gpu_page(script, highlights):
    """按截图序号返回对应高亮面板，模拟默认选中 8G 后改选 12G。"""
    import io

    from PIL import Image

    from adapters.taobao import TaobaoAdapter
    from core.device import DeviceController
    from tests.helpers import FakeDriver

    pngs = []
    for box in highlights:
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
    adapter = TaobaoAdapter(
        DeviceController(driver), sleep=lambda _: None, perception=Perception(),
    )
    adapter._open_sku_panel = lambda: True
    adapter.back_to_list = lambda: None
    return adapter, driver


def _gpu_panel(header_model: str, price: str, rows):
    from perception.ocr import OcrText

    return [
        OcrText(text=text, confidence=0.99, bounds=bounds)
        for text, bounds in [
            (header_model, [40, 560, 700, 640]),
            (price, [120, 700, 420, 780]),
            ("有货", [60, 800, 200, 860]),
            ("商品规格（29）", [20, 900, 400, 960]),
            *rows,
            ("文三路测试街道88号 ⋯1 包邮 预计5小时内发货", [760, 400, 1070, 470]),
            ("立即购买", [400, 2250, 700, 2320]),
        ]
    ]


def _address_lines():
    from perception.ocr import OcrText

    return [
        OcrText(text=text, confidence=0.99, bounds=bounds)
        for text, bounds in [
            ("收货地址", [430, 570, 650, 631]),
            ("杭州市 西湖区", [44, 830, 450, 873]),
            ("文三路测试街道88号", [44, 893, 730, 942]),
        ]
    ]


def _taobao_gpu_adapter(adapter):
    from core.adb import ActivityIntent
    from models.product import ProductDetail, now_cn
    from models.recommendation import PurchaseEvidence

    adapter.device.foreground_intent = lambda: ActivityIntent(
        "detail", "com.taobao.taobao", "com.taobao.taobao.TTDetailActivity",
        "http://item.taobao.com/item.htm?id=123",
    )
    adapter.get_purchase_detail = lambda: ProductDetail(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id="123",
        product_url="https://item.taobao.com/item.htm?id=123",
        purchase_evidence={"link": PurchaseEvidence(status="confirmed", checked_at=now_cn())},
    )
    return adapter


def test_taobao_selects_the_requested_memory_when_the_page_defaults_elsewhere():
    from services.recommendation import classify_purchase, collect_purchase_evidence

    rows = [
        ("映众RTX3060 8G 曜夜 ¥2499", [30, 1000, 780, 1080]),
        ("映众RTX3060 12G 黑金至尊随机发货 ¥2639", [30, 1120, 780, 1200]),
    ]
    script = [
        _gpu_panel("映众RTX3060 8G 曜夜", "¥2499", rows),
        _gpu_panel("映众RTX3060 12G 黑金至尊", "¥2639", rows),
        _address_lines(),
        _gpu_panel("映众RTX3060 12G 黑金至尊", "¥2639", rows),
    ]
    adapter, driver = _taobao_scripted_gpu_page(
        script, [(30, 1000, 260, 1080), (30, 1120, 260, 1200), (30, 1120, 260, 1200)]
    )
    adapter = _taobao_gpu_adapter(adapter)
    adapter.set_purchase_region("杭州市西湖区")
    adapter.set_purchase_sku({"型号": "RTX 3060", "显存": "12GB"})

    detail, skus = adapter.read_purchase_offer()
    # 先点目标规格行，再点配送摘要核对地区。
    assert len(driver.clicks) == 2
    (sku,) = skus
    assert sku.attributes == {"型号": "RTX 3060", "显存": "12GB"}
    assert sku.sku_id == "映众RTX3060 12G 黑金至尊随机发货 ¥2639"
    assert detail.specifications["delivery_region"] == "杭州市 西湖区"

    product = Product(platform="taobao", product_id="123", title="映众RTX3060 12G 黑金至尊 显卡")
    request = PurchaseRequirements(
        sku={"型号": "RTX 3060", "显存": "12GB"}, region="杭州市西湖区",
    )
    collect_purchase_evidence(product, detail, skus, request)
    verified, result = classify_purchase([product], request, [])
    assert verified
    assert result.choices[0].sku_option == "映众RTX3060 12G 黑金至尊随机发货"


@pytest.mark.parametrize("rows", [
    # 两行都标注 12G：无法判断该点哪一行，保持页面默认选项。
    [
        ("映众RTX3060 8G 曜夜 ¥2499", [30, 1000, 780, 1080]),
        ("映众RTX3060 12G 黑金至尊随机发货 ¥2639", [30, 1120, 780, 1200]),
        ("微星RTX3060 12G 万图师 ¥2699", [30, 1240, 780, 1320]),
    ],
    # 页面没有 12G 行：不点击，保留默认的 8G 供调用方说明冲突。
    [
        ("映众RTX3060 8G 曜夜 ¥2499", [30, 1000, 780, 1080]),
        ("微星RTX3060Ti 8G 万图师 ¥2699", [30, 1120, 780, 1200]),
    ],
])
def test_taobao_does_not_click_when_the_target_option_is_not_unique(rows):
    adapter, driver = _taobao_scripted_gpu_page(
        [_gpu_panel("映众RTX3060 8G 曜夜", "¥2499", rows)], [(30, 1000, 260, 1080)]
    )
    adapter = _taobao_gpu_adapter(adapter)
    adapter.set_purchase_sku({"型号": "RTX 3060", "显存": "12GB"})

    _, skus = adapter.read_purchase_offer()
    assert driver.clicks == []
    (sku,) = skus
    assert sku.attributes["型号"] == "RTX 3060"
    assert sku.attributes["显存"] == "8GB"


def test_pending_candidates_rank_by_price_after_the_evidence_gap_count():
    """同缺口数的待确认项按价格升序，limit 截断时不会只剩更贵的选择。"""
    from services.recommendation import classify_purchase

    def pending_link_only(product_id: str, actual: float, display: float) -> Product:
        # 只缺链接回验的候选：总价已核实，排序应优先用已核实总价而不是页面价。
        evidence = {
            key: PurchaseEvidence(status="confirmed", checked_at=now_cn())
            for key in ("identity", "sku", "stock", "delivery", "total")
        }
        return Product(
            platform="taobao",
            product_id=product_id,
            source_ref=product_id,
            title=f"映众RTX3060 12G 黑金至尊 显卡 {product_id}",
            shop_name="映众官方旗舰店",
            display_price=display,
            actual_price=actual,
            purchase_evidence=evidence,
            specifications={"verified_sku_attributes": {"显存": "12GB"}},
        )

    # 页面价更低但已核实总价更高的一条排在后面，避免只按展示价排序。
    expensive = pending_link_only("aaa", actual=2800, display=2500)
    cheaper = pending_link_only("zzz", actual=2600, display=2600)
    request = PurchaseRequirements(region="杭州市西湖区")

    _, result = classify_purchase([expensive, cheaper], request, [])

    assert [item.product.product_id for item in result.pending] == ["zzz", "aaa"]
    assert [item.missing for item in result.pending] == [["link"], ["link"]]


def _conditional_delivery_offer(
    price: float, condition: str, *, quantity: int = 1, unit: str | None = None,
):
    """构造一张写有条件免邮的详情：地区已匹配，运费取决于订单是否满足该条件。"""
    from models.product import ProductDetail
    from models.sku import SKU
    from services.recommendation import collect_purchase_evidence

    when = now_cn()
    product = Product(
        platform="taobao", title="A4打印纸 80g 500张/包", product_id="1",
        product_url="https://item.taobao.com/item.htm?id=1",
    )
    detail = ProductDetail(
        platform="taobao", title="A4打印纸 80g 500张/包", product_id="1",
        product_url="https://item.taobao.com/item.htm?id=1",
        specifications={"delivery_region": "测试地区", "delivery_condition": condition},
        purchase_evidence={
            "identity": PurchaseEvidence(status="confirmed", checked_at=when),
            "link": PurchaseEvidence(status="confirmed", checked_at=when),
            "delivery": PurchaseEvidence(
                status="unknown", checked_at=when,
                reason=(
                    f"页面配送摘要写「{condition}」，属有条件免邮；"
                    "地址摘要唯一匹配测试地区，需确认所选规格与件数是否满足该条件"
                ),
            ),
        },
    )
    sku = SKU(
        sku_id="sku1", attributes={"规格": "A4"}, price=price,
        available=True, stock_count=10, selected=True, price_verified=True,
    )
    request = PurchaseRequirements(region="测试地区", quantity=quantity, unit=unit)
    collect_purchase_evidence(product, detail, [sku], request)
    return product, request


def test_conditional_free_shipping_is_confirmed_when_the_order_meets_the_amount():
    """「满99元包邮」在订单金额已达标时按包邮核价，一次核价即可下单。"""
    from services.recommendation import classify_purchase

    product, request = _conditional_delivery_offer(120, "满99元包邮")

    verified, result = classify_purchase([product], request, [])

    assert verified == [product]
    (choice,) = result.choices
    assert (choice.shipping, choice.total) == (0.0, 120.0)
    assert choice.delivery_region == "测试地区"


def test_conditional_free_shipping_reports_the_missing_amount():
    """「满99元包邮」金额不足时写明还差多少，保持待确认而不是当作包邮。"""
    from services.recommendation import classify_purchase

    product, request = _conditional_delivery_offer(50, "满99元包邮")

    verified, result = classify_purchase([product], request, [])

    assert not verified
    (item,) = result.pending
    assert {"delivery", "total"} <= set(item.missing)
    assert "还差 ¥49.00" in item.checks["delivery"]
    assert "还差 ¥49.00" in result.next_action


def test_conditional_free_shipping_counts_the_packages_bought():
    """「满2件包邮」按本次购买件数判定，买够 2 件按包邮核价，只买 1 件写明还差几件。"""
    from services.recommendation import classify_purchase

    enough, request = _conditional_delivery_offer(
        10, "满2件包邮", quantity=2, unit="件",
    )
    verified, result = classify_purchase([enough], request, [])
    assert verified == [enough]
    (choice,) = result.choices
    assert (choice.packages, choice.shipping, choice.total) == (2, 0.0, 20.0)

    short, request = _conditional_delivery_offer(10, "满2件包邮", quantity=1, unit="件")
    verified, result = classify_purchase([short], request, [])
    assert not verified
    (item,) = result.pending
    assert "还差 1 件" in item.checks["delivery"]


def test_purchase_conditional_delivery_panel_reaches_the_one_shot_order():
    """配送字段写「满99元包邮」时，解析层保留条件并由核价按订单金额核成包邮。"""
    from adapters.taobao import TaobaoAdapter
    from core.ui_tree import parse_ui_tree
    from models.sku import SKU
    from services.product_parser import ProductParser
    from services.recommendation import classify_purchase, collect_purchase_evidence
    from tests.helpers import load_fixture

    panel = (
        '<node resource-id="com.taobao.taobao:id/delivery_panel" bounds="[0,930][100,990]">'
        '<node resource-id="com.taobao.taobao:id/delivery_region" text="测试地区"'
        ' bounds="[0,930][90,940]" />'
        '<node resource-id="com.taobao.taobao:id/delivery_status" text="可配送"'
        ' bounds="[0,940][90,950]" />'
        '<node resource-id="com.taobao.taobao:id/shipping_fee" text="满99元包邮"'
        ' bounds="[0,950][90,960]" /></node>'
    )
    xml = load_fixture("taobao_detail.xml").replace("</hierarchy>", panel + "</hierarchy>")
    detail = ProductParser(TaobaoAdapter.profile).parse_purchase_detail(parse_ui_tree(xml))

    assert detail.specifications["delivery_condition"] == "满99元包邮"
    assert detail.purchase_evidence["delivery"].status == "unknown"
    assert detail.shipping is None

    when = now_cn()
    detail.product_id = "1"
    detail.product_url = "https://item.taobao.com/item.htm?id=1"
    detail.purchase_evidence["identity"] = PurchaseEvidence(status="confirmed", checked_at=when)
    detail.purchase_evidence["link"] = PurchaseEvidence(status="confirmed", checked_at=when)
    product = Product(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡", product_id="1",
        product_url="https://item.taobao.com/item.htm?id=1",
    )
    request = PurchaseRequirements(region="测试地区", unit="张")
    sku = SKU(
        sku_id="rtx3060", attributes={"型号": "RTX 3060", "显存": "12GB"}, price=2639,
        available=True, stock_count=5, selected=True, price_verified=True,
    )

    collect_purchase_evidence(product, detail, [sku], request)
    verified, result = classify_purchase([product], request, [])

    assert verified == [product]
    (choice,) = result.choices
    assert (choice.shipping, choice.total) == (0.0, 2639.0)
    assert choice.delivery_region == "测试地区"


def test_rejected_note_counts_candidates_for_each_reason():
    """多种排除原因同时出现时写明各自候选数，单一原因保持原有措辞。"""
    from models.result import ExcludedItem, PurchaseCandidate
    from services.recommendation import result_next_action

    candidate = PurchaseCandidate(product=Product(platform="taobao", title="候选"))
    mixed = result_next_action(
        "pending",
        [candidate],
        [
            ExcludedItem(reason="purchase:stock"),
            ExcludedItem(reason="purchase:stock"),
            ExcludedItem(reason="purchase:budget"),
            ExcludedItem(reason="purchase:service:七天无理由"),
        ],
    )
    assert "库存不足（2 个）" in mixed
    assert "超出预算（1 个）" in mixed
    assert "不支持「七天无理由」（1 个）" in mixed

    single = result_next_action(
        "pending", [candidate],
        [ExcludedItem(reason="purchase:sku"), ExcludedItem(reason="purchase:sku")],
    )
    assert "另有 2 个候选已排除：规格不符" in single


def test_verified_advice_names_the_runner_up_sku_to_select():
    """次低报价也要写清点哪一项规格，用户不翻 choices 也能直接下单。"""
    from models.result import PurchaseChoice
    from services.recommendation import verified_next_action

    first = PurchaseChoice(
        rank=1, role="lowest_verified_price", total=2639, platform="taobao",
        shop_name="映众官方旗舰店", packages=1, quantity=1.0, unit="张",
        sku_option="映众RTX3060 12G 黑金至尊随机发货",
    )
    second = PurchaseChoice(
        rank=2, role="verified_alternative", total=2799, platform="jd",
        shop_name="京东自营旗舰店", packages=1, quantity=1.0, unit="张",
        sku_option="微星RTX3060 12G 万图师",
    )

    action = verified_next_action([first, second], None)
    assert "选择「微星RTX3060 12G 万图师」" in action

    attributes = second.model_copy(update={
        "sku_option": None, "sku": {"型号": "RTX 3060", "显存": "12GB"},
    })
    action = verified_next_action([first, attributes], None)
    assert "选择「RTX 3060」、「12GB」" in action


def test_verified_advice_flags_a_cheaper_pending_verified_total():
    """只缺链接回验的待确认候选已有已核实总价时，按下单总价比较并写明口径。"""
    from models.result import PurchaseCandidate
    from services.recommendation import result_next_action

    pending = PurchaseCandidate(product=Product(
        platform="taobao", title="映众RTX3060 12G 黑金至尊 显卡",
        shop_name="耕升专卖店", actual_price=2600,
    ))

    action = result_next_action(
        "verified", [pending], [], chosen_total=2639, chosen_platform="taobao",
    )

    assert "「耕升专卖店」已核实总价 ¥2600.00，低于该报价" in action
    assert "页面价" not in action
