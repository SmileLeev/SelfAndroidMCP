from __future__ import annotations

import pytest

from adapters.taobao import TaobaoAdapter
from core.device import DeviceController
from core.ui_tree import parse_ui_tree
from perception.ocr import OcrFallback, OcrText
from perception.pipeline import PerceptionLevel, PerceptionPipeline
from perception.template_match import TemplateMatcher
from services.product_parser import PlatformProfile, ProductParser
from tests.helpers import FakeDriver, load_fixture

PROFILE = PlatformProfile(platform="taobao", package_name="com.taobao.taobao")

EMPTY_LIST_XML = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
    <node index="0" class="android.widget.FrameLayout" package="com.taobao.taobao"
          clickable="false" bounds="[0,0][1080,2400]">
        <node index="0" text="搜索结果" class="android.widget.TextView"
              clickable="false" bounds="[0,100][300,160]" />
    </node>
</hierarchy>"""

MANUAL_XML = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
    <node index="0" class="android.widget.FrameLayout" package="com.taobao.taobao"
          clickable="false" bounds="[0,0][1080,2400]">
        <node index="0" text="请输入验证码" class="android.widget.TextView"
              clickable="false" bounds="[200,1000][880,1100]" />
    </node>
</hierarchy>"""

EMPTY_RESULT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
    <node index="0" class="android.widget.FrameLayout" package="com.taobao.taobao"
          clickable="false" bounds="[0,0][1080,2400]">
        <node index="0" text="没有找到相关商品" class="android.widget.TextView"
              clickable="false" bounds="[300,1000][780,1100]" />
    </node>
</hierarchy>"""

LOADING_XML = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
    <node index="0" class="android.widget.FrameLayout" package="com.taobao.taobao"
          clickable="false" bounds="[0,0][1080,2400]">
        <node index="0" text="正在加载..." class="android.widget.TextView"
              clickable="false" bounds="[300,1000][780,1100]" />
    </node>
</hierarchy>"""

OCR_LINES = [
    OcrText(text="A4打印纸 80g 2500张 整箱办公用纸", confidence=0.95, bounds=[10, 240, 530, 340]),
    OcrText(text="¥79.9", confidence=0.98, bounds=[10, 600, 200, 660]),
    OcrText(text="2000+人付款", confidence=0.9, bounds=[210, 600, 450, 660]),
    OcrText(text="A4打印纸 70g 500张", confidence=0.93, bounds=[550, 240, 1070, 340]),
    OcrText(text="¥19.9", confidence=0.97, bounds=[550, 600, 740, 660]),
    OcrText(text="1000+人付款", confidence=0.92, bounds=[750, 600, 990, 660]),
]


class FakeOcrEngine:
    def __init__(self, lines: list[OcrText]) -> None:
        self.lines = lines

    def recognize(self, image: bytes) -> list[OcrText]:
        return self.lines


class FakeVisionClient:
    def __init__(self, text: str) -> None:
        self.text = text

    def describe(self, image: bytes, prompt: str) -> str:
        return self.text


def test_purchase_relocates_ocr_cards_and_rejects_duplicate_matches() -> None:
    class TaobaoDriver(FakeDriver):
        def current_package(self) -> str:
            return "com.taobao.taobao"

    driver = TaobaoDriver(EMPTY_LIST_XML)
    device = DeviceController(driver)
    adapter = TaobaoAdapter(device, sleep=lambda _: None)
    engine = FakeOcrEngine(OCR_LINES[:2])
    adapter.perception = PerceptionPipeline(adapter.parser, device, ocr=OcrFallback(engine))
    (product,) = adapter.get_product_list()

    def move(line: OcrText, dx: int, dy: int) -> OcrText:
        assert line.bounds is not None
        left, top, right, bottom = line.bounds
        return line.model_copy(update={"bounds": [left + dx, top + dy, right + dx, bottom + dy]})

    engine.lines = [move(line, 0, 100) for line in OCR_LINES[:2]]
    assert adapter.open_purchase_product(product)
    assert driver.clicks == [(270, 390)]

    engine.lines += [move(line, 530, 100) for line in OCR_LINES[:2]]
    assert not adapter.open_purchase_product(product)
    engine.lines = []
    assert not adapter.open_purchase_product(product)
    assert driver.clicks == [(270, 390)]


def test_ocr_without_engine_returns_reason() -> None:
    texts, reason = OcrFallback().extract(b"image")

    assert texts == []
    assert reason == "ocr engine not configured"


def test_ocr_extract_crops_region() -> None:
    Image = pytest.importorskip("PIL.Image")
    import io

    buffer = io.BytesIO()
    Image.new("RGB", (100, 80), "white").save(buffer, format="PNG")
    png = buffer.getvalue()

    class SizeEngine:
        def __init__(self) -> None:
            self.size: tuple[int, int] | None = None

        def recognize(self, image: bytes) -> list[OcrText]:
            with Image.open(io.BytesIO(image)) as opened:
                self.size = opened.size
            return [OcrText(text="ok", confidence=0.9)]

    engine = SizeEngine()
    lines, error = OcrFallback(engine).extract(png, region=(10, 20, 60, 70))

    assert error is None
    assert len(lines) == 1
    assert engine.size == (50, 50)


def test_template_match_finds_patch() -> None:
    matcher = TemplateMatcher(threshold=0.9)
    if not matcher.available():
        pytest.skip("opencv not installed")

    import cv2
    import numpy as np

    rng = np.random.default_rng(42)
    screen = rng.integers(0, 256, (120, 160), dtype=np.uint8)
    template = screen[30:60, 40:80].copy()
    screen_png = cv2.imencode(".png", screen)[1].tobytes()
    template_png = cv2.imencode(".png", template)[1].tobytes()

    matches = matcher.match(screen_png, template_png)

    assert matches
    assert matches[0].x == 40
    assert matches[0].y == 30


def test_parse_text_lines_builds_products() -> None:
    products, notes = ProductParser(PROFILE).parse_text_lines(OCR_LINES)

    assert notes == []
    assert len(products) == 2
    first = products[0]
    assert first.title == "A4打印纸 80g 2500张 整箱办公用纸"
    assert first.display_price == 79.9
    assert first.sales == 2000
    assert first.data_source == "ocr"
    assert first.source_ref == "ocr:270,290"
    assert 0.0 < first.confidence <= 0.85
    assert products[1].display_price == 19.9


def test_parse_text_lines_skips_price_without_title() -> None:
    products, notes = ProductParser(PROFILE).parse_text_lines(
        [OcrText(text="¥9.9", confidence=0.9)]
    )

    assert products == []
    assert len(notes) == 1


def test_parse_text_lines_merges_short_title_continuation() -> None:
    lines = [
        OcrText(text="天猫双12晨光A4打印纸复", confidence=0.6, bounds=[567, 975, 1029, 1020]),
        OcrText(text="印纸整箱", confidence=0.6, bounds=[563, 1030, 730, 1075]),
        OcrText(
            text="搜索热度超2.2万同类商品", confidence=0.9, bounds=[560, 1081, 940, 1122]
        ),
        OcrText(
            text="¥90补贴后6000+人付款", confidence=0.5, bounds=[560, 1152, 954, 1197]
        ),
    ]
    products, _ = ProductParser(PROFILE).parse_text_lines(lines)

    assert len(products) == 1
    assert products[0].title == "晨光A4打印纸复印纸整箱"
    assert products[0].display_price == 90.0
    assert products[0].sales == 6000


def test_parse_text_lines_ignores_sales_in_other_column() -> None:
    lines = [
        OcrText(text="晨光A4复印纸500张", confidence=0.9, bounds=[20, 900, 500, 940]),
        OcrText(text="券后¥11.86", confidence=0.5, bounds=[20, 1000, 200, 1040]),
        OcrText(text="品牌热销199.9万+件", confidence=0.9, bounds=[560, 1045, 1000, 1085]),
    ]
    products, _ = ProductParser(PROFILE).parse_text_lines(lines)

    assert len(products) == 1
    assert products[0].display_price == 11.86
    # 相邻卡片（右列）的销量不能被借用
    assert products[0].sales is None


def test_pipeline_refines_price_with_cropped_ocr() -> None:
    Image = pytest.importorskip("PIL.Image")
    import io

    buffer = io.BytesIO()
    Image.new("RGB", (300, 220), "white").save(buffer, format="PNG")
    png = buffer.getvalue()

    class TwoPassEngine:
        def __init__(self) -> None:
            self.calls = 0

        def recognize(self, image: bytes) -> list[OcrText]:
            self.calls += 1
            if self.calls == 1:
                return [
                    OcrText(
                        text="晨光A4复印纸500张",
                        confidence=0.9,
                        bounds=[10, 40, 280, 80],
                    ),
                    OcrText(
                        text="券后¥189已抢5.3万+件",
                        confidence=0.5,
                        bounds=[10, 120, 290, 160],
                    ),
                ]
            return [OcrText(text="券后¥18.9已抢5.3万+件", confidence=0.6)]

    pipeline = PerceptionPipeline(
        ProductParser(PROFILE), ocr=OcrFallback(TwoPassEngine())
    )
    result = pipeline.collect_products(screenshot=png)

    assert result.level is PerceptionLevel.OCR
    assert len(result.products) == 1
    product = result.products[0]
    assert product.title == "晨光A4复印纸500张"
    assert product.display_price == 18.9
    assert product.sales == 53000


def test_pipeline_prefers_accessibility() -> None:
    tree = parse_ui_tree(load_fixture("taobao_list.xml"))
    result = PerceptionPipeline(ProductParser(PROFILE)).collect_products(tree=tree)

    assert result.level is PerceptionLevel.ACCESSIBILITY
    assert result.data_source == "accessibility"
    assert len(result.products) == 2
    assert result.manual_required is False


def test_pipeline_degrades_to_ocr() -> None:
    tree = parse_ui_tree(EMPTY_LIST_XML)
    pipeline = PerceptionPipeline(
        ProductParser(PROFILE), ocr=OcrFallback(FakeOcrEngine(OCR_LINES))
    )

    result = pipeline.collect_products(tree=tree, screenshot=b"fake-png")

    assert result.level is PerceptionLevel.OCR
    assert result.data_source == "ocr"
    assert len(result.products) == 2
    assert "L1 控件树未解析到商品" in result.reasons


def test_pipeline_degrades_to_vision_without_ocr_engine() -> None:
    tree = parse_ui_tree(EMPTY_LIST_XML)
    pipeline = PerceptionPipeline(
        ProductParser(PROFILE),
        ocr=OcrFallback(FakeOcrEngine([])),
        vision=FakeVisionClient(
            "A4打印纸 80g 2500张 整箱办公用纸\n¥79.9\n2000+人付款"
        ),
    )

    result = pipeline.collect_products(tree=tree, screenshot=b"fake-png")

    assert result.level is PerceptionLevel.VISION
    assert result.products[0].data_source == "vision"
    assert result.products[0].display_price == 79.9
    assert result.vision_text is not None


def test_pipeline_reports_template_hits_when_vision_missing() -> None:
    matcher = TemplateMatcher(threshold=0.9)
    if not matcher.available():
        pytest.skip("opencv not installed")

    import cv2
    import numpy as np

    rng = np.random.default_rng(7)
    screen = rng.integers(0, 256, (120, 160), dtype=np.uint8)
    template = screen[20:50, 30:70].copy()
    screen_png = cv2.imencode(".png", screen)[1].tobytes()
    template_png = cv2.imencode(".png", template)[1].tobytes()

    pipeline = PerceptionPipeline(
        ProductParser(PROFILE),
        ocr=OcrFallback(FakeOcrEngine([])),
        matcher=matcher,
        popup_templates={"close": template_png},
    )

    result = pipeline.collect_products(tree=parse_ui_tree(EMPTY_LIST_XML), screenshot=screen_png)

    assert result.level is PerceptionLevel.TEMPLATE
    assert result.template_hits
    assert result.template_hits[0].label == "close"


def test_pipeline_returns_empty_accessibility_for_no_results() -> None:
    result = PerceptionPipeline(ProductParser(PROFILE)).collect_products(
        tree=parse_ui_tree(EMPTY_RESULT_XML)
    )

    assert result.level is PerceptionLevel.ACCESSIBILITY
    assert result.products == []
    assert result.manual_required is False
    assert any("无搜索结果" in reason for reason in result.reasons)


def test_pipeline_reports_loading_page() -> None:
    result = PerceptionPipeline(ProductParser(PROFILE)).collect_products(
        tree=parse_ui_tree(LOADING_XML)
    )

    assert result.level is PerceptionLevel.ACCESSIBILITY
    assert result.products == []
    assert result.manual_required is False
    assert any("加载" in reason for reason in result.reasons)


def test_pipeline_requires_manual_on_captcha() -> None:
    result = PerceptionPipeline(ProductParser(PROFILE)).collect_products(
        tree=parse_ui_tree(MANUAL_XML)
    )

    assert result.level is PerceptionLevel.MANUAL
    assert result.manual_required is True
    assert "验证码" in result.reasons[0]


def test_adapter_uses_injected_pipeline() -> None:
    driver = FakeDriver(EMPTY_LIST_XML)
    device = DeviceController(driver)
    parser = ProductParser(PROFILE)
    pipeline = PerceptionPipeline(
        parser, device=device, ocr=OcrFallback(FakeOcrEngine(OCR_LINES))
    )
    adapter = TaobaoAdapter(
        device, parser=parser, perception=pipeline, sleep=lambda _: None
    )

    products = adapter.get_product_list()

    assert len(products) == 2
    assert products[0].data_source == "ocr"
