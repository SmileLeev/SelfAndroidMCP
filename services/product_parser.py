from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Protocol

from core.selector import Selector
from core.ui_tree import UiNode, UiTree
from models.product import Product, ProductDetail, now_cn

DEFAULT_PRICE_REGEX = r"[¥￥]\s*(\d+(?:\.\d{1,2})?)"
DEFAULT_SALES_REGEX = (
    r"(?:已售|销量|月销|付款人数)\s*[:：]?\s*(\d+(?:\.\d+)?)\s*(万)?"
    r"|(\d+(?:\.\d+)?)\s*(万)?\s*(?:\+|人付款|人已买|人已购|人收货|件已售)"
)
class TextLineLike(Protocol):
    """OCR / 视觉文本行的最小结构，避免业务层反向依赖感知层实现。"""

    text: str
    confidence: float
    bounds: list[int] | None


_SHIPPING_FEE_RE = re.compile(
    r"(?:运费|快递费|配送费)\s*[:：]?\s*[¥￥]?\s*(\d+(?:\.\d{1,2})?)"
)

_TITLE_EXCLUDE = (
    "包邮",
    "优惠券",
    "分期",
    "免息",
    "退货",
    "保障",
    "运费险",
    "已售",
    "人付款",
    "原价",
    "划线价",
    "http://",
    "https://",
)


class PlatformProfile:
    """平台页面差异配置。真实控件 ID 需按真机控件树校准后补充。"""

    def __init__(
        self,
        platform: str,
        package_name: str,
        *,
        search_entry: Selector | tuple[Selector, ...] | None = None,
        search_input: Selector | None = None,
        search_confirm: Selector | None = None,
        product_card: Selector | None = None,
        price_resource_ids: Iterable[str] = (),
        title_resource_ids: Iterable[str] = (),
        sales_resource_ids: Iterable[str] = (),
        shop_resource_ids: Iterable[str] = (),
        original_price_resource_ids: Iterable[str] = (),
        sku_group_resource_ids: Iterable[str] = (),
        sku_option_resource_ids: Iterable[str] = (),
        popup_close_texts: Iterable[str] = (),
        price_regex: str = DEFAULT_PRICE_REGEX,
        sales_regex: str = DEFAULT_SALES_REGEX,
    ) -> None:
        self.platform = platform
        self.package_name = package_name
        entry = search_entry or Selector(text="搜索", clickable=True)
        self.search_entry = (entry,) if isinstance(entry, Selector) else entry
        self.search_input = search_input or Selector(class_name="android.widget.EditText")
        self.search_confirm = search_confirm or Selector(text="搜索", clickable=True)
        self.product_card = product_card
        self.price_resource_ids = list(price_resource_ids)
        self.title_resource_ids = list(title_resource_ids)
        self.sales_resource_ids = list(sales_resource_ids)
        self.shop_resource_ids = list(shop_resource_ids)
        self.original_price_resource_ids = list(original_price_resource_ids)
        self.sku_group_resource_ids = list(sku_group_resource_ids)
        self.sku_option_resource_ids = list(sku_option_resource_ids)
        self.popup_close_texts = list(popup_close_texts)
        self.price_regex = price_regex
        self.sales_regex = sales_regex


def extract_price(text: str, pattern: str = DEFAULT_PRICE_REGEX) -> float | None:
    match = re.search(pattern, text)
    if not match:
        return None
    try:
        return round(float(match.group(1)), 2)
    except (TypeError, ValueError):
        return None


def parse_sales(text: str, pattern: str = DEFAULT_SALES_REGEX) -> int | None:
    match = re.search(pattern, text)
    if not match:
        return None
    groups = match.groups()
    number = next(
        (group for group in (groups[0], groups[2] if len(groups) > 2 else None) if group),
        None,
    )
    if number is None:
        return None
    unit = next(
        (
            group
            for group in (
                groups[1] if len(groups) > 1 else None,
                groups[3] if len(groups) > 3 else None,
            )
            if group
        ),
        None,
    )
    value = float(number)
    if unit == "万":
        value *= 10000
    return int(value)


def _matches_any(value: str, hints: Iterable[str]) -> bool:
    return any(hint and hint in value for hint in hints)


class ProductParser:
    """把控件树转换为结构化商品数据，只做确定性解析，不调用大模型。"""

    def __init__(self, profile: PlatformProfile) -> None:
        self.profile = profile

    # ---------- 列表页 ----------
    def parse_list(self, tree: UiTree) -> tuple[list[Product], list[str]]:
        products: list[Product] = []
        notes: list[str] = []
        seen: set[tuple[str, float]] = set()

        for node in tree.iter_nodes():
            if not node.text:
                continue
            if self.profile.price_resource_ids and not _matches_any(
                node.resource_id, self.profile.price_resource_ids
            ) and not re.match(r"^[¥￥]", node.text.strip()):
                continue
            price = extract_price(node.text, self.profile.price_regex)
            if price is None:
                continue

            card = self._find_card(tree, node)
            title_node = self._find_title(tree, card)
            if title_node is None:
                notes.append(f"价格节点 {node.short_id} 未找到对应标题")
                continue
            key = (title_node.text, price)
            if key in seen:
                continue
            seen.add(key)

            sales_node = self._find_by_resource_or_regex(
                tree, card, self.profile.sales_resource_ids, self.profile.sales_regex
            )
            shop_node = self._find_shop(tree, card)
            url = self._find_url(tree, card)
            confidence = 0.55
            if title_node:
                confidence += 0.2
            if _matches_any(node.resource_id, self.profile.price_resource_ids):
                confidence += 0.15
            if sales_node:
                confidence += 0.05

            products.append(
                Product(
                    platform=self.profile.platform,
                    product_id=self._extract_product_id(card),
                    title=title_node.text.strip(),
                    shop_name=shop_node.text.strip() if shop_node else None,
                    display_price=price,
                    sales=(
                        parse_sales(sales_node.text, self.profile.sales_regex)
                        if sales_node
                        else None
                    ),
                    sales_text=sales_node.text.strip() if sales_node else None,
                    shipping=self._shipping_from(tree.subtree(card.short_id)),
                    product_url=url,
                    data_source="accessibility",
                    confidence=min(round(confidence, 2), 0.98),
                    collected_at=now_cn(),
                    source_ref=card.short_id,
                )
            )
        return products, notes

    # ---------- 详情页 ----------
    def parse_detail(self, tree: UiTree) -> ProductDetail:
        title_node = self._pick_detail_title(tree)
        price_node = self._pick_detail_price(tree)
        original_node = self._find_original_price(tree)
        shop_node = self._find_shop(tree, tree.get(tree.root_ids[0]) if tree.root_ids else None)
        url = self._find_url(tree, None)
        return ProductDetail(
            platform=self.profile.platform,
            title=title_node.text.strip() if title_node else "",
            shop_name=shop_node.text.strip() if shop_node else None,
            display_price=(
                extract_price(price_node.text, self.profile.price_regex)
                if price_node
                else None
            ),
            original_price=(
                extract_price(original_node.text, self.profile.price_regex)
                if original_node
                else None
            ),
            shipping=self._shipping_from(tree.iter_nodes()),
            product_url=url,
            data_source="accessibility",
            confidence=0.7 if title_node else 0.4,
            source_ref=tree.root_ids[0] if tree.root_ids else None,
        )

    def find_product_url(self, tree: UiTree) -> str | None:
        return self._find_url(tree, None)

    # ---------- OCR / 视觉文本 ----------
    def parse_text_lines(
        self, lines: Iterable[TextLineLike]
    ) -> tuple[list[Product], list[str]]:
        """从 OCR 或视觉模型返回的文本行构造商品，只使用行内已有信息。"""
        items = [line for line in lines if line.text and line.text.strip()]
        products: list[Product] = []
        notes: list[str] = []
        seen: set[tuple[str, float]] = set()

        for index, line in enumerate(items):
            price = extract_price(line.text, self.profile.price_regex)
            if price is None:
                continue
            title_line = self._nearest_title(items, index)
            if title_line is None:
                notes.append(f"文本价格行 {line.text.strip()!r} 未找到标题")
                continue
            title = title_line.text.strip()
            key = (title, price)
            if key in seen:
                continue
            seen.add(key)

            sales_line = self._nearest_sales(items, index)
            products.append(
                Product(
                    platform=self.profile.platform,
                    title=title,
                    display_price=price,
                    sales=(
                        parse_sales(sales_line.text, self.profile.sales_regex)
                        if sales_line is not None
                        else None
                    ),
                    sales_text=sales_line.text.strip() if sales_line is not None else None,
                    data_source="ocr",
                    confidence=self._text_confidence(title_line, line),
                    collected_at=now_cn(),
                )
            )
        return products, notes

    @staticmethod
    def _line_bounds(line: TextLineLike) -> tuple[int, int, int, int] | None:
        bounds = line.bounds
        if bounds and len(bounds) == 4:
            return (int(bounds[0]), int(bounds[1]), int(bounds[2]), int(bounds[3]))
        return None

    def _nearest_title(
        self, lines: list[TextLineLike], price_index: int
    ) -> TextLineLike | None:
        price_bounds = self._line_bounds(lines[price_index])
        candidates = [
            (index, line)
            for index, line in enumerate(lines[:price_index])
            if self._is_title(line.text)
        ]
        if price_bounds is not None:
            scored: list[tuple[int, int, TextLineLike]] = []
            for index, line in candidates:
                bounds = self._line_bounds(line)
                if bounds is None:
                    continue
                overlap = min(bounds[2], price_bounds[2]) - max(bounds[0], price_bounds[0])
                if overlap <= 0:
                    continue
                vertical = price_bounds[1] - bounds[3]
                if vertical < -40:
                    continue
                scored.append((max(vertical, 0), index, line))
            if scored:
                scored.sort(key=lambda item: (item[0], -item[1]))
                return scored[0][2]
        for index, line in reversed(candidates):
            if price_index - index <= 4:
                return line
        return None

    def _nearest_sales(
        self, lines: list[TextLineLike], price_index: int
    ) -> TextLineLike | None:
        price_line = lines[price_index]
        if re.search(self.profile.sales_regex, price_line.text):
            return price_line
        next_price = next(
            (
                index
                for index in range(price_index + 1, len(lines))
                if extract_price(lines[index].text, self.profile.price_regex) is not None
            ),
            len(lines),
        )
        for index in range(price_index + 1, min(next_price, price_index + 4)):
            if re.search(self.profile.sales_regex, lines[index].text):
                return lines[index]
        return None

    @staticmethod
    def _text_confidence(*lines: TextLineLike) -> float:
        values = [line.confidence for line in lines if line.confidence > 0]
        if not values:
            return 0.5
        return min(round(min(values) * 0.9 + 0.05, 2), 0.85)

    def extract_first_price(self, tree: UiTree) -> float | None:
        node = self._pick_detail_price(tree)
        return extract_price(node.text, self.profile.price_regex) if node else None

    def extract_shipping(self, tree: UiTree) -> float | None:
        return self._shipping_from(tree.iter_nodes())

    def _shipping_from(self, nodes: Iterable[UiNode]) -> float | None:
        """从可见文字提取运费：明确包邮为 0，明确金额取数值，其余保持 None。"""
        items = list(nodes)
        for node in items:
            text = node.text.strip()
            if not text or "不包邮" in text:
                continue
            if "包邮" in text and "满" not in text:
                return 0.0
        for node in items:
            match = _SHIPPING_FEE_RE.search(node.text or "")
            if not match:
                continue
            try:
                return round(float(match.group(1)), 2)
            except ValueError:
                continue
        return None

    # ---------- 内部工具 ----------
    def _find_card(self, tree: UiTree, price_node: UiNode) -> UiNode:
        if self.profile.product_card is not None:
            matched = tree.ancestor(price_node.short_id, self.profile.product_card.matches)
            if matched is not None:
                return matched

        current = tree.get(price_node.parent) if price_node.parent else None
        fallback = current or price_node
        while current is not None:
            if any(self._is_title(candidate.text) for candidate in tree.subtree(current.short_id)):
                return current
            if current.clickable:
                fallback = current
                break
            fallback = current
            current = tree.get(current.parent) if current.parent else None
        return fallback

    def _find_title(self, tree: UiTree, card: UiNode) -> UiNode | None:
        candidates = tree.subtree(card.short_id)
        for node in candidates:
            if _matches_any(node.resource_id, self.profile.title_resource_ids) and node.text:
                return node
        titles = [node for node in candidates if self._is_title(node.text)]
        if not titles:
            return None
        titles.sort(key=lambda node: (node.bounds.top, node.bounds.left))
        return titles[0]

    def _is_title(self, text: str) -> bool:
        text = text.strip()
        if len(text) < 6 or len(text) > 120:
            return False
        if re.match(r"^[¥￥]", text) or re.search(r"\d+(?:\.\d+)?\s*元$", text):
            return False
        if re.search(self.profile.sales_regex, text):
            return False
        return not any(keyword in text for keyword in _TITLE_EXCLUDE)

    def _find_by_resource_or_regex(
        self, tree: UiTree, card: UiNode, resource_ids: Iterable[str], pattern: str
    ) -> UiNode | None:
        nodes = tree.subtree(card.short_id)
        if resource_ids:
            for node in nodes:
                if node.text and _matches_any(node.resource_id, resource_ids):
                    return node
        for node in nodes:
            if node.text and re.search(pattern, node.text):
                return node
        return None

    def _find_shop(self, tree: UiTree, card: UiNode | None) -> UiNode | None:
        nodes = tree.subtree(card.short_id) if card else tree.iter_nodes()
        for node in nodes:
            if node.text and _matches_any(node.resource_id, self.profile.shop_resource_ids):
                return node
        for node in nodes:
            text = node.text.strip()
            if text and len(text) <= 20 and text.endswith(("店", "旗舰店", "专营店", "专卖店")):
                return node
        return None

    def _find_url(self, tree: UiTree, card: UiNode | None) -> str | None:
        nodes = tree.subtree(card.short_id) if card else tree.iter_nodes()
        for node in nodes:
            for value in (node.text, node.description):
                if value and value.strip().startswith(("http://", "https://")):
                    return value.strip()
        return None

    def _extract_product_id(self, card: UiNode) -> str | None:
        match = re.search(r"(\d{5,})$", card.resource_id)
        return match.group(1) if match else None

    def _pick_detail_title(self, tree: UiTree) -> UiNode | None:
        for node in tree.iter_nodes():
            if node.text and _matches_any(node.resource_id, self.profile.title_resource_ids):
                return node
        titles = [node for node in tree.iter_nodes() if self._is_title(node.text)]
        titles.sort(key=lambda node: (node.bounds.top, node.bounds.left))
        return titles[0] if titles else None

    def _pick_detail_price(self, tree: UiTree) -> UiNode | None:
        for node in tree.iter_nodes():
            if node.text and _matches_any(node.resource_id, self.profile.price_resource_ids):
                return node
        for node in tree.iter_nodes():
            if node.text and "原价" not in node.text and "划线价" not in node.text:
                if extract_price(node.text, self.profile.price_regex) is not None:
                    return node
        return None

    def _find_original_price(self, tree: UiTree) -> UiNode | None:
        for node in tree.iter_nodes():
            if node.text and _matches_any(
                node.resource_id, self.profile.original_price_resource_ids
            ):
                return node
        for node in tree.iter_nodes():
            if node.text and ("原价" in node.text or "划线价" in node.text):
                return node
        return None
