from __future__ import annotations

import logging
import re
from enum import Enum

from pydantic import BaseModel, Field

from core.device import DeviceController
from core.image import crop_png
from core.recovery import MANUAL_KEYWORDS
from core.ui_tree import UiTree
from models.product import Product
from perception.ocr import OcrFallback, OcrText
from perception.template_match import TemplateMatcher, TemplateMatchResult
from perception.vision import VisionClient, VisionUnavailable
from services.product_parser import ProductParser, extract_price

logger = logging.getLogger(__name__)

_PRICE_GLYPH_RE = re.compile(r"[¥￥]")

EMPTY_RESULT_KEYWORDS = ("没有找到", "暂无相关", "无搜索结果", "未找到相关", "换个关键词")
LOADING_KEYWORDS = ("加载中", "正在加载", "请稍候", "正在为你加载", "正在搜索")

VISION_PROMPT = (
    "识别界面中的商品标题、价格和销量，每行一个字段；"
    "只输出界面可见文字，不要推测缺失信息"
)


class PerceptionLevel(str, Enum):
    """README 5.1 定义的降级层级。L0 需要平台授权，当前未接入。"""

    API = "L0"
    ACCESSIBILITY = "L1"
    OCR = "L2"
    TEMPLATE = "L3"
    VISION = "L4"
    MANUAL = "L5"


class PipelineResult(BaseModel):
    level: PerceptionLevel
    data_source: str
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    products: list[Product] = Field(default_factory=list)
    template_hits: list[TemplateMatchResult] = Field(default_factory=list)
    vision_text: str | None = None
    reasons: list[str] = Field(default_factory=list)
    manual_required: bool = False


class PerceptionPipeline:
    """按 README 5.1 的顺序逐级降级：控件树 → OCR → 图像匹配 → 视觉模型 → 人工接管。

    默认只读：识别到弹窗或验证码时只报告结果，不代替业务层执行点击。
    """

    def __init__(
        self,
        parser: ProductParser,
        device: DeviceController | None = None,
        ocr: OcrFallback | None = None,
        matcher: TemplateMatcher | None = None,
        vision: VisionClient | None = None,
        popup_templates: dict[str, bytes] | None = None,
        vision_prompt: str = VISION_PROMPT,
    ) -> None:
        self.parser = parser
        self.device = device
        self.ocr = ocr or OcrFallback()
        self.matcher = matcher
        self.vision = vision
        self.popup_templates = popup_templates or {}
        self.vision_prompt = vision_prompt

    def collect_products(
        self,
        tree: UiTree | None = None,
        screenshot: bytes | None = None,
        allow_vision: bool = True,
        ocr_region: tuple[int, int, int, int] | None = None,
    ) -> PipelineResult:
        reasons: list[str] = []

        tree = tree if tree is not None else self._read_tree(reasons)
        if tree is not None:
            manual_hint = self._manual_hint(tree)
            if manual_hint is not None:
                return PipelineResult(
                    level=PerceptionLevel.MANUAL,
                    data_source="manual",
                    reasons=[manual_hint],
                    manual_required=True,
                )
            result = self._from_accessibility(tree, reasons)
            if result is not None:
                return result

        image = screenshot if screenshot is not None else self._read_screenshot(reasons)
        if image is not None:
            result = self._from_ocr(image, reasons, ocr_region)
            if result is not None:
                return result

        template_hits = self._match_templates(image, reasons)
        if image is not None and allow_vision:
            result = self._from_vision(image, template_hits, reasons)
            if result is not None:
                return result

        if template_hits:
            return PipelineResult(
                level=PerceptionLevel.TEMPLATE,
                data_source="template",
                confidence=round(max(hit.score for hit in template_hits), 2),
                template_hits=template_hits,
                reasons=reasons + ["检测到固定图标或弹窗，需上层处理关闭后重试"],
            )

        return PipelineResult(
            level=PerceptionLevel.MANUAL,
            data_source="manual",
            reasons=reasons + ["所有自动感知层均未获得可用商品数据，需要人工接管"],
            manual_required=True,
        )

    # ---------- 各层 ----------
    def _from_accessibility(
        self, tree: UiTree, reasons: list[str]
    ) -> PipelineResult | None:
        if self.parser.profile.prefer_ocr:
            reasons.append("该平台控件树字段不完整，按配置优先 OCR")
            return None
        try:
            products, notes = self.parser.parse_list(tree)
        except Exception as exc:  # noqa: BLE001 - 降级流程需继续尝试下一层
            reasons.append(f"L1 控件树解析失败: {exc}")
            return None
        reasons.extend(notes)
        if not products:
            if self._is_loading(tree):
                reasons.append("页面仍在加载，暂未解析到商品")
                return PipelineResult(
                    level=PerceptionLevel.ACCESSIBILITY,
                    data_source="accessibility",
                    confidence=0.3,
                    products=[],
                    reasons=reasons,
                )
            if self._is_empty_result(tree):
                reasons.append("L1 控件树确认页面无搜索结果")
                return PipelineResult(
                    level=PerceptionLevel.ACCESSIBILITY,
                    data_source="accessibility",
                    confidence=0.5,
                    products=[],
                    reasons=reasons,
                )
            reasons.append("L1 控件树未解析到商品")
            return None
        return PipelineResult(
            level=PerceptionLevel.ACCESSIBILITY,
            data_source="accessibility",
            confidence=max(product.confidence for product in products),
            products=products,
            reasons=reasons,
        )

    def _from_ocr(
        self,
        image: bytes,
        reasons: list[str],
        region: tuple[int, int, int, int] | None = None,
        *,
        deduplicate: bool = True,
    ) -> PipelineResult | None:
        # 先裁剪到目标区域，保证后续按行裁剪复识别时的坐标与图像一致
        if region is not None:
            image = crop_png(image, region) or image
        lines, error = self.ocr.extract(image)
        if error is not None:
            reasons.append(f"L2 OCR 不可用: {error}")
            return None
        if not lines:
            reasons.append("L2 OCR 未识别到文本")
            return None
        lines = self._refine_price_lines(image, lines)
        products, notes = self.parser.parse_text_lines(lines, deduplicate=deduplicate)
        reasons.extend(notes)
        if not products:
            reasons.append("L2 OCR 未解析到商品")
            return None
        return PipelineResult(
            level=PerceptionLevel.OCR,
            data_source="ocr",
            confidence=max(product.confidence for product in products),
            products=products,
            reasons=reasons,
        )

    def locate_ocr_products(self, screenshot: bytes) -> list[Product]:
        """保留同屏相同报价，定位时由调用方拒绝有歧义的匹配。"""
        result = self._from_ocr(screenshot, [], deduplicate=False)
        return result.products if result is not None else []

    def _match_templates(
        self, image: bytes | None, reasons: list[str]
    ) -> list[TemplateMatchResult]:
        if image is None or self.matcher is None or not self.popup_templates:
            return []
        hits: list[TemplateMatchResult] = []
        for label, template in self.popup_templates.items():
            for hit in self.matcher.match(image, template):
                hits.append(hit.model_copy(update={"label": label}))
        if hits:
            labels = sorted({hit.label or "unknown" for hit in hits})
            reasons.append(f"L3 匹配到固定图标/弹窗: {', '.join(labels)}")
        return hits

    def _from_vision(
        self, image: bytes, template_hits: list[TemplateMatchResult], reasons: list[str]
    ) -> PipelineResult | None:
        if self.vision is None:
            return None
        try:
            text = self.vision.describe(image, self.vision_prompt)
        except VisionUnavailable as exc:
            reasons.append(f"L4 视觉模型不可用: {exc}")
            return None
        except Exception as exc:  # noqa: BLE001 - 视觉兜底失败转人工接管
            reasons.append(f"L4 视觉模型调用失败: {exc}")
            return None
        if not text or not text.strip():
            reasons.append("L4 视觉模型未返回内容")
            return None

        lines = [
            OcrText(text=line.strip(), confidence=0.4)
            for line in text.splitlines()
            if line.strip()
        ]
        products, notes = self.parser.parse_text_lines(lines)
        reasons.extend(notes)
        if products:
            products = [
                product.model_copy(update={"data_source": "vision"}) for product in products
            ]
            return PipelineResult(
                level=PerceptionLevel.VISION,
                data_source="vision",
                confidence=max(product.confidence for product in products),
                products=products,
                template_hits=template_hits,
                vision_text=text,
                reasons=reasons,
            )
        reasons.append("L4 视觉描述未解析出结构化商品")
        return None

    # ---------- 数据源读取 ----------
    def _refine_price_lines(self, image: bytes, lines: list[OcrText]) -> list[OcrText]:
        """价格小数点在整图中易被合并，按价格行裁剪放大后重识别。"""
        refined: list[OcrText] = []
        for line in lines:
            if (
                not line.bounds
                or len(line.bounds) != 4
                or not _PRICE_GLYPH_RE.search(line.text)
            ):
                refined.append(line)
                continue
            refined.append(self._refine_price_line(image, line))
        return refined

    def _refine_price_line(self, image: bytes, line: OcrText) -> OcrText:
        bounds = line.bounds or []
        left, top, right, bottom = (int(value) for value in bounds)
        pad = 8
        crop = crop_png(
            image,
            (max(left - pad, 0), max(top - pad, 0), right + pad, bottom + pad),
            scale=2,
        )
        if crop is None:
            return line
        sub_lines, error = self.ocr.extract(crop)
        if error is not None or not sub_lines:
            return line
        pattern = self.parser.profile.price_regex
        best = next(
            (
                sub
                for sub in sub_lines
                if sub.text and extract_price(sub.text, pattern) is not None
            ),
            None,
        )
        if best is None or best.text == line.text:
            return line
        return line.model_copy(
            update={"text": best.text, "confidence": best.confidence}
        )

    def _read_tree(self, reasons: list[str]) -> UiTree | None:
        if self.device is None:
            return None
        try:
            return self.device.get_ui_tree(refresh=True)
        except Exception as exc:  # noqa: BLE001 - 控件树失败时降级到截图识别
            reasons.append(f"L1 控件树读取失败: {exc}")
            return None

    def _read_screenshot(self, reasons: list[str]) -> bytes | None:
        if self.device is None:
            return None
        try:
            return self.device.screenshot()
        except Exception as exc:  # noqa: BLE001 - 截图失败时继续尝试其他层级
            reasons.append(f"截图获取失败: {exc}")
            return None

    @staticmethod
    def _is_loading(tree: UiTree) -> bool:
        for node in tree.iter_nodes():
            content = f"{node.text} {node.description}"
            if any(keyword in content for keyword in LOADING_KEYWORDS):
                return True
        return False

    @staticmethod
    def _is_empty_result(tree: UiTree) -> bool:
        for node in tree.iter_nodes():
            content = f"{node.text} {node.description}"
            if any(keyword in content for keyword in EMPTY_RESULT_KEYWORDS):
                return True
        return False

    @staticmethod
    def _manual_hint(tree: UiTree) -> str | None:
        for node in tree.iter_nodes():
            content = f"{node.text} {node.description}"
            for keyword in MANUAL_KEYWORDS:
                if keyword in content:
                    return f"检测到{keyword}，需要人工接管"
        return None
