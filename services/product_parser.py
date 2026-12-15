from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Protocol
from urllib.parse import parse_qs, urlsplit

from core.selector import Selector
from core.ui_tree import UiNode, UiTree
from models.product import Product, ProductDetail, now_cn
from models.recommendation import PurchaseEvidence

DEFAULT_PRICE_REGEX = r"[¥￥]\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)"
DEFAULT_SALES_REGEX = (
    r"(?:已售|销量|月销|付款人数|已拼|已抢|总售|疯抢|热销)"
    r"\s*[:：]?\s*(\d+(?:\.\d+)?)\s*(万)?"
    r"|(\d+(?:\.\d+)?)\s*(万)?\s*(?:\+|人付款|人已买|人已购|人收货|人想要|件已售)"
)


class TextLineLike(Protocol):
    """OCR / 视觉文本行的最小结构，避免业务层反向依赖感知层实现。"""

    text: str
    confidence: float
    bounds: list[int] | None


_SHIPPING_FEE_RE = re.compile(
    r"(?:运费|快递费|配送费)\s*[:：]?\s*[¥￥]?\s*"
    r"((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)"
)

# 配送字段里的条件免邮原文，交给核价按本次订单金额或件数核对。
_CONDITIONAL_FREE_SHIPPING = re.compile(
    r"(?:满|限时|新客|首单)[^，,、；;｜|\s]{0,10}包邮"
)

_TITLE_EXCLUDE = (
    "热销榜",
    "人浏览",
    "人加购",
    "种草",
    "来逛",
    "好评",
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
    "搜索热度",
    "补贴后",
    "直降",
    "秒杀",
    "回头客",
    "复购",
    "近30天",
    "拼过",
    "已拼",
    "已抢",
    "总售",
    "预计",
    "送达",
    "送货",
    "按钮",
    "回到列表",
    "进店",
    "店铺订阅",
    "本月上新",
    "发布",
)

_SPEC_SEPARATORS = ("|", "｜")

# 价格上方标题的最大垂直距离（像素），超出后回退到行序推断
_TITLE_BLOCK_GAP = 180
# 相邻标题行之间允许的空隙；促销信息行与标题之间通常更大
_TITLE_LINE_GAP = 14

_DETAIL_TITLE_EXCLUDE = (
    "点结束",
    "优惠前",
    "已售",
    "退货",
    "立减",
    "加补",
    "包邮",
    "回头客",
)


class PlatformProfile:
    """平台页面差异配置。真实控件 ID 需按真机控件树校准后补充。"""

    def __init__(
        self,
        platform: str,
        package_name: str,
        *,
        search_entry: Selector | tuple[Selector, ...] | None = None,
        search_steps: Iterable[Selector] = (),
        search_input: Selector | None = None,
        search_confirm: Selector | None = None,
        sku_entry: Selector | None = None,
        result_tab: Selector | None = None,
        share_button: Selector | None = None,
        prefer_ocr: bool = False,
        copy_link_text: str = "复制链接",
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
        self.search_steps = list(search_steps)
        self.search_input = search_input or Selector(class_name="android.widget.EditText")
        self.search_confirm = search_confirm or Selector(text="搜索", clickable=True)
        self.sku_entry = sku_entry
        self.result_tab = result_tab
        self.share_button = share_button
        self.prefer_ocr = prefer_ocr
        self.copy_link_text = copy_link_text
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
        return round(float(match.group(1).replace(",", "")), 2)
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


def product_id_from_url(platform: str, value: str | None) -> str | None:
    if not value:
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if platform == "jd" and url.scheme == "https" and url.netloc in {
        "item.jd.com", "item.m.jd.com",
    }:
        match = re.fullmatch(r"/(\d+)\.html|/product/([A-Za-z0-9_-]{10,80})\.html", url.path)
        return (match[1] or match[2]) if match else None
    if (
        platform == "pdd" and url.scheme == "https"
        and url.netloc == "mobile.yangkeduo.com"
        and url.path in {"/goods.html", "/goods1.html", "/goods2.html"}
    ):
        ids = parse_qs(url.query).get("goods_id", [])
        return ids[0] if len(ids) == 1 and re.fullmatch(r"[0-9]{1,30}", ids[0]) else None
    if (
        platform != "taobao" or url.scheme != "https"
        or url.netloc not in {"item.taobao.com", "detail.tmall.com"}
        or url.path != "/item.htm"
    ):
        return None
    ids = parse_qs(url.query).get("id", [])
    if len(ids) == 1 and re.fullmatch(r"[0-9]+", ids[0]):
        return ids[0]
    return None


class ProductParser:
    """把控件树转换为结构化商品数据，只做确定性解析，不调用大模型。"""

    def __init__(self, profile: PlatformProfile) -> None:
        self.profile = profile

    # ---------- 列表页 ----------
    def parse_list(self, tree: UiTree) -> tuple[list[Product], list[str]]:
        products: list[Product] = []
        notes: list[str] = []
        seen: set[tuple[str, float]] = set()
        seen_cards: set[str] = set()

        for node in tree.iter_nodes():
            # 抖音等列表把完整价格放在 contentDescription，text 只拆出「¥」「2」「.9」
            text = self._node_text(node)
            if not text:
                continue
            if (
                self.profile.price_resource_ids
                and not _matches_any(node.resource_id, self.profile.price_resource_ids)
                and not re.match(r"^[¥￥]", text.strip())
            ):
                continue
            price = extract_price(text, self.profile.price_regex)
            if price is None:
                continue

            card = self._find_card(tree, node)
            if card.short_id in seen_cards:
                continue
            title_node = self._find_title(tree, card, node)
            if title_node is None:
                notes.append(f"价格节点 {node.short_id} 未找到对应标题")
                continue
            key = (self._clean_text(self._node_text(title_node)), price)
            if key in seen:
                continue
            seen.add(key)

            sales_node = self._find_sales(tree, card)
            shop_node = self._find_shop(tree, card)
            url = self._find_url(tree, card)
            confidence = 0.55
            if title_node:
                confidence += 0.2
            if _matches_any(node.resource_id, self.profile.price_resource_ids):
                confidence += 0.15
            if sales_node:
                confidence += 0.05

            seen_cards.add(card.short_id)
            products.append(
                Product(
                    platform=self.profile.platform,
                    product_id=self._extract_product_id(card),
                    title=self._clean_text(self._node_text(title_node)),
                    shop_name=self._clean_shop(shop_node.text if shop_node else None),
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
        price_text = self._node_text(price_node)
        original_text = self._node_text(original_node)
        return ProductDetail(
            platform=self.profile.platform,
            product_id=self._detail_product_id(tree),
            title=self._clean_text(self._node_text(title_node)),
            shop_name=self._clean_shop(shop_node.text if shop_node else None),
            display_price=extract_price(price_text, self.profile.price_regex),
            original_price=self._price_after_markers(original_text),
            shipping=self._shipping_from(tree.iter_nodes()),
            product_url=url,
            data_source="accessibility",
            confidence=0.7 if title_node else 0.4,
            source_ref=tree.root_ids[0] if tree.root_ids else None,
        )

    def parse_purchase_detail(self, tree: UiTree) -> ProductDetail:
        """仅从同一配送模块的明确字段提取该地区的运费与配送状态。"""
        detail = self.parse_detail(tree)
        detail.shipping = None
        self._read_purchase_terms(tree, detail)
        prefix = f"{self.profile.package_name}:id/"
        observations: set[tuple[str, bool, float | None, str | None]] = set()
        for node in tree.iter_nodes():
            if node.resource_id != prefix + "delivery_panel":
                continue
            fields: dict[str, set[str]] = {}
            for child in tree.subtree(node.short_id):
                if child.resource_id.startswith(prefix):
                    key = child.resource_id.removeprefix(prefix)
                    fields.setdefault(key, set()).add(self._node_text(child))
            regions = fields.get("delivery_region", set())
            statuses = fields.get("delivery_status", set())
            if len(regions) != 1 or len(statuses) != 1:
                continue
            region = next(iter(regions))
            status = next(iter(statuses))
            if not region or status not in {"可配送", "不配送", "该地区不配送"}:
                continue
            fee = None
            terms: str | None = None
            fees = fields.get("shipping_fee", set())
            if status == "可配送" and len(fees) == 1:
                text = next(iter(fees))
                if text in {"包邮", "免运费"}:
                    fee = 0.0
                else:
                    match = re.fullmatch(r"(?:运费[：:]?\s*)?[¥￥]?\s*(\d+(?:\.\d{1,2})?)元?", text)
                    if match:
                        fee = float(match.group(1))
                    elif _CONDITIONAL_FREE_SHIPPING.search(text):
                        # 条件原文留给核价按本次订单金额或件数判定是否已满足。
                        terms = text.strip()
            observations.add((region, status == "可配送", fee, terms))

        if len(observations) == 1:
            region, available, detail.shipping, terms = next(iter(observations))
            detail.specifications["delivery_region"] = region
            if available and terms:
                # 有条件免邮不是零运费：地区已核对，运费仍取决于是否满足该条件。
                detail.specifications["delivery_condition"] = terms
                detail.purchase_evidence["delivery"] = PurchaseEvidence(
                    status="unknown",
                    source="accessibility",
                    checked_at=detail.collected_at,
                    reason=(
                        f"页面配送信息写「{terms}」，属有条件免邮；"
                        f"页面地区已匹配{region}，需确认所选规格与件数是否满足该条件"
                    ),
                )
            else:
                detail.purchase_evidence["delivery"] = PurchaseEvidence(
                    status="confirmed" if available else "rejected",
                    source="accessibility",
                    checked_at=detail.collected_at,
                )
        return detail

    def _read_purchase_terms(self, tree: UiTree, detail: ProductDetail) -> None:
        prefix = f"{self.profile.package_name}:id/"
        conditions = set()
        services: dict[str, set[bool]] = {}
        listing_status = set()
        for node in tree.iter_nodes():
            if not node.resource_id.startswith(prefix):
                continue
            field = node.resource_id.removeprefix(prefix)
            text = self._node_text(node)
            if field == "product_condition" and text in {"全新", "二手"}:
                conditions.add("new" if text == "全新" else "used")
            elif field == "product_status":
                if text in {"商品已下架", "商品不存在", "链接已失效"}:
                    listing_status.add(False)
                elif text == "商品在售":
                    listing_status.add(True)
            elif field == "service_tag":
                match = re.fullmatch(r"(支持|不支持)[：:]?\s*(.{1,24})", text)
                if match:
                    services.setdefault(match.group(2).strip(), set()).add(match.group(1) == "支持")

        def evidence(available: bool) -> PurchaseEvidence:
            return PurchaseEvidence(
                status="confirmed" if available else "rejected",
                source="accessibility",
                checked_at=detail.collected_at,
            )

        if len(conditions) == 1:
            detail.specifications["condition"] = next(iter(conditions))
            detail.purchase_evidence["condition"] = evidence(True)
        if listing_status == {False}:
            detail.purchase_evidence["link"] = evidence(False)

        for tag, values in services.items():
            if tag and len(values) == 1:
                available = next(iter(values))
                detail.purchase_evidence[f"service:{tag}"] = evidence(available)
                if available:
                    detail.service_tags.append(tag)

    def find_product_url(self, tree: UiTree) -> str | None:
        return self._find_url(tree, None)

    # ---------- OCR / 视觉文本 ----------
    def parse_text_lines(
        self, lines: Iterable[TextLineLike], *, deduplicate: bool = True
    ) -> tuple[list[Product], list[str]]:
        """从 OCR 或视觉模型返回的文本行构造商品，只使用行内已有信息。"""
        items = [line for line in lines if line.text and line.text.strip()]
        if self.profile.platform == "pdd":
            # The subsidy badge is a separate OCR box immediately before the title.
            items = [
                line for line in items
                if not re.fullmatch(r"百(?:亿补|[1lI丨])贴\s*", line.text.strip())
            ]
        products: list[Product] = []
        notes: list[str] = []
        seen: set[tuple[str, float]] = set()

        for index, line in enumerate(items):
            price = extract_price(line.text, self.profile.price_regex)
            if price is None:
                continue
            block = self._title_block(items, index)
            if not block:
                notes.append(f"文本价格行 {line.text.strip()!r} 未找到标题")
                continue
            title = self._clean_text("".join(part.text.strip() for part in block))
            key = (title, price)
            if deduplicate and key in seen:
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
                    confidence=self._text_confidence(*block, line),
                    collected_at=now_cn(),
                    source_ref=self._ocr_ref(block[0]),
                )
            )
        return products, notes

    @staticmethod
    def _line_bounds(line: TextLineLike) -> tuple[int, int, int, int] | None:
        bounds = line.bounds
        if bounds and len(bounds) == 4:
            return (int(bounds[0]), int(bounds[1]), int(bounds[2]), int(bounds[3]))
        return None

    def _nearest_title(self, lines: list[TextLineLike], price_index: int) -> TextLineLike | None:
        price_bounds = self._line_bounds(lines[price_index])
        candidates = [
            (index, line)
            for index, line in enumerate(lines[:price_index])
            if self._is_ocr_title(line.text)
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

    def _title_block(self, lines: list[TextLineLike], price_index: int) -> list[TextLineLike]:
        """把价格上方同列的标题行合并成完整标题，同一行的分栏文本按 x 拼接。"""
        price_bounds = self._line_bounds(lines[price_index])
        if price_bounds is None:
            fallback = self._nearest_title(lines, price_index)
            return [fallback] if fallback else []
        candidates: list[tuple[tuple[int, int, int, int], int, TextLineLike]] = []
        for index, line in enumerate(lines):
            if index == price_index or not self._is_title_piece(line.text):
                continue
            bounds = self._line_bounds(line)
            if bounds is None or bounds[3] > price_bounds[1]:
                continue
            if price_bounds[1] - bounds[3] > _TITLE_BLOCK_GAP:
                continue
            overlap = min(bounds[2], price_bounds[2]) - max(bounds[0], price_bounds[0])
            if overlap <= 0:
                continue
            candidates.append((bounds, index, line))
        if not candidates:
            fallback = self._nearest_title(lines, price_index)
            return [fallback] if fallback else []
        rows = self._group_title_rows(candidates)
        block = rows[-1]
        for row in reversed(rows[:-1]):
            row_bottom = max(item[0][3] for item in row)
            if block[0][0][1] - row_bottom > _TITLE_LINE_GAP:
                break
            block = row + block
        if not any(self._is_ocr_title(item[2].text) for item in block):
            fallback = self._nearest_title(lines, price_index)
            return [fallback] if fallback else []
        return [item[2] for item in block]

    @staticmethod
    def _group_title_rows(
        candidates: list[tuple[tuple[int, int, int, int], int, TextLineLike]],
    ) -> list[list[tuple[tuple[int, int, int, int], int, TextLineLike]]]:
        """按垂直重叠把标题候选分成行，行内按 x 排序。"""
        ordered = sorted(candidates, key=lambda item: (item[0][1], item[0][0]))
        rows: list[list[tuple[tuple[int, int, int, int], int, TextLineLike]]] = []
        for item in ordered:
            bounds = item[0]
            if rows:
                row = rows[-1]
                row_top = min(entry[0][1] for entry in row)
                row_bottom = max(entry[0][3] for entry in row)
                overlap = min(row_bottom, bounds[3]) - max(row_top, bounds[1])
                smaller = min(row_bottom - row_top, bounds[3] - bounds[1])
                if smaller > 0 and overlap >= smaller * 0.5:
                    row.append(item)
                    continue
            rows.append([item])
        for row in rows:
            row.sort(key=lambda entry: entry[0][0])
        return rows

    @staticmethod
    def _ocr_ref(line: TextLineLike) -> str | None:
        bounds = line.bounds
        if not bounds or len(bounds) != 4:
            return None
        x = (int(bounds[0]) + int(bounds[2])) // 2
        y = (int(bounds[1]) + int(bounds[3])) // 2
        return f"ocr:{x},{y}"

    def _nearest_sales(self, lines: list[TextLineLike], price_index: int) -> TextLineLike | None:
        price_line = lines[price_index]
        if re.search(self.profile.sales_regex, price_line.text):
            return price_line
        price_bounds = self._line_bounds(price_line)
        next_price = next(
            (
                index
                for index in range(price_index + 1, len(lines))
                if extract_price(lines[index].text, self.profile.price_regex) is not None
            ),
            len(lines),
        )
        for index in range(price_index + 1, min(next_price, price_index + 4)):
            if price_bounds is not None:
                bounds = self._line_bounds(lines[index])
                if bounds is None:
                    continue
                same_row = min(bounds[3], price_bounds[3]) - max(bounds[1], price_bounds[1]) > 0
                gap = max(bounds[0] - price_bounds[2], price_bounds[0] - bounds[2], 0)
                if same_row and gap <= 60:
                    # 同一行的销量通常在价格右侧
                    pass
                elif bounds[1] - price_bounds[3] <= 90 and gap == 0:
                    # 价格下方同列的销量
                    pass
                else:
                    continue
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
        return extract_price(self._node_text(node), self.profile.price_regex) if node else None

    def extract_purchase_sku_price(self, tree: UiTree) -> float | None:
        prices: set[float] = set()
        for node in tree.iter_nodes():
            if node.resource_id != f"{self.profile.package_name}:id/sku_price":
                continue
            for value in (node.text, node.description):
                text = value.strip()
                if not text:
                    continue
                if not re.fullmatch(r"[¥￥]?\s*\d+(?:\.\d{1,2})?", text):
                    return None
                prices.add(float(text.lstrip("¥￥").strip()))
        return next(iter(prices)) if len(prices) == 1 else None

    def extract_shipping(self, tree: UiTree) -> float | None:
        return self._shipping_from(tree.iter_nodes())

    def _shipping_from(self, nodes: Iterable[UiNode]) -> float | None:
        """从可见文字提取运费：明确包邮为 0，明确金额取数值，其余保持 None。"""
        texts = [self._node_text(node) for node in nodes]
        for text in texts:
            if not text or "不包邮" in text:
                continue
            if "包邮" in text and "满" not in text:
                return 0.0
        for text in texts:
            match = _SHIPPING_FEE_RE.search(text)
            if not match:
                continue
            try:
                return round(float(match.group(1).replace(",", "")), 2)
            except ValueError:
                continue
        return None

    @staticmethod
    def _node_text(node: UiNode | None) -> str:
        """淘宝等页面把长文本放在 contentDescription，需与 text 同时读取。"""
        if node is None:
            return ""
        return (node.text or node.description or "").strip()

    def _price_after_markers(self, text: str) -> float | None:
        match = re.search(r"(?:优惠前|原价|划线价)[^\d¥￥]{0,4}[¥￥]?\s*(\d+(?:\.\d{1,2})?)", text)
        if match:
            try:
                return round(float(match.group(1)), 2)
            except ValueError:
                return None
        return extract_price(text, self.profile.price_regex) if text else None

    # ---------- 内部工具 ----------
    def _find_card(self, tree: UiTree, price_node: UiNode) -> UiNode:
        if self.profile.product_card is not None:
            matched = tree.ancestor(price_node.short_id, self.profile.product_card.matches)
            if matched is not None:
                return matched

        chain: list[UiNode] = []
        current = tree.get(price_node.parent) if price_node.parent else None
        while current is not None:
            chain.append(current)
            current = tree.get(current.parent) if current.parent else None

        def has_title_above(card: UiNode) -> bool:
            return any(
                self._is_card_title(tree, candidate)
                and candidate.bounds.bottom <= price_node.bounds.top + 4
                for candidate in tree.subtree(card.short_id)
            )

        # 京东等列表的卡片是可点击容器，优先取最近的可点击祖先，避免停在价格行内
        for card in chain:
            if card.clickable and has_title_above(card):
                return card

        fallback = chain[0] if chain else price_node
        for current in chain:
            if any(
                self._is_card_title(tree, candidate)
                for candidate in tree.subtree(current.short_id)
            ):
                return current
            if current.clickable:
                fallback = current
                break
            fallback = current
            current = tree.get(current.parent) if current.parent else None
        return fallback

    def _find_title(
        self, tree: UiTree, card: UiNode, price_node: UiNode | None = None
    ) -> UiNode | None:
        candidates = tree.subtree(card.short_id)
        for node in candidates:
            if _matches_any(node.resource_id, self.profile.title_resource_ids) and self._node_text(
                node
            ):
                return node
        titles = [
            node
            for node in candidates
            if self._is_card_title(tree, node)
        ]
        if not titles:
            return None
        if price_node is not None:
            above = [node for node in titles if node.bounds.bottom <= price_node.bounds.top + 4]
            if above:
                # 取价格上方最近的标题节点，避免跨卡片误取顶部标题
                above.sort(key=lambda node: node.bounds.bottom, reverse=True)
                return above[0]
        titles.sort(key=lambda node: (node.bounds.top, node.bounds.left))
        return titles[0]

    def _is_card_title(self, tree: UiTree, node: UiNode) -> bool:
        text = self._node_text(node)
        if not self._is_title(text) or self._is_shop_name(text):
            return False
        parent = tree.get(node.parent) if node.parent else None
        for group in (node, parent):
            if group is not None:
                labels = {self._node_text(tree.get(child)) for child in group.children}
                if {"“", "”"} <= labels:
                    return False
        return True

    @staticmethod
    def _is_shop_name(text: str) -> bool:
        value = text.strip()
        return len(value) <= 20 and value.endswith(("旗舰店", "专营店", "专卖店", "店"))

    @staticmethod
    def _clean_text(text: str) -> str:
        """去掉零宽字符、京东卡片前缀标签并压缩空白。"""
        # 抖音标题前的角标图标在控件树里表现为「I」+零宽字符或直接接中文
        value = re.sub(r"^I\u200b+(?=\S)", "", text)
        value = re.sub(r"^I(?=[\u4e00-\u9fff【「『])", "", value)
        value = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", value)
        value = re.sub(r"^(?:自营|广告|买过的店|京东自营)[,，]\s*", "", value)
        # OCR 列表标题会带促销角标前缀，如「双12」「12.12」「品牌直供」「天猫」
        value = re.sub(
            r"^(?:(?:品牌直供|品牌|天猫|大猫|淘宝|百亿补贴|官方|旗舰店|双\s*1[12]"
            r"|取\s*\d{1,2}(?:\.\d{1,2})?|\d{1,2}\.\d{1,2})\s*)+",
            "",
            value,
        )
        return re.sub(r"\s+", " ", value).strip()

    @staticmethod
    def _clean_shop(text: str | None) -> str | None:
        """去掉店铺名前的「官方正品」等角标文字。"""
        value = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text or "").strip()
        value = re.sub(r"^(?:官方正品|品牌|自营)\s*", "", value)
        return value or None

    def _is_title(self, text: str, min_len: int = 6) -> bool:
        text = text.strip()
        if len(text) < min_len or len(text) > 120:
            return False
        if re.match(r"^[\"“”].*[\"“”]$", text):
            # 抖音卡片里的用户评价短句，如「"双面还不透超赞"」
            return False
        if re.match(r"^[¥￥]", text) or re.search(r"\d+(?:\.\d+)?\s*元$", text):
            return False
        if re.search(self.profile.sales_regex, text):
            return False
        if re.search(r"\d+\s*[-~至]?\s*\d*\s*元", text):
            return False
        if re.search(r"榜[·•]?\s*第?\s*\d*\s*名", text):
            return False
        if re.search(r"满\s*\d+(?:\.\d+)?\s*减\s*\d+", text):
            # 抖音商品卡里的「平台券·满36减18」等促销角标
            return False
        return not any(keyword in text for keyword in _TITLE_EXCLUDE)

    def _is_ocr_title(self, text: str) -> bool:
        """OCR 规格行形如「1x500张|木浆|纸盒」，可点击标题自身允许包含竖线。"""
        return self._is_title(text) and not any(separator in text for separator in _SPEC_SEPARATORS)

    def _is_title_piece(self, text: str) -> bool:
        """标题续行可能只有两三个字，拼接时仍纳入候选，最终要求至少一行完整标题。"""
        return self._is_title(text, min_len=2) and not any(
            separator in text for separator in _SPEC_SEPARATORS
        )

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

    def _find_sales(self, tree: UiTree, card: UiNode) -> UiNode | None:
        """销量优先取「已售/销量」，排除浏览、加购等非成交口径。"""
        nodes = tree.subtree(card.short_id)
        for node in nodes:
            if node.text and _matches_any(node.resource_id, self.profile.sales_resource_ids):
                return node
        texts = [
            node for node in nodes if node.text and re.search(self.profile.sales_regex, node.text)
        ]
        keyword_nodes = [node for node in texts if re.search(r"已售|销量|月销|付款人数", node.text)]
        if keyword_nodes:
            # 抖音的销量会和价格合并在同一描述里，优先取以销量词开头的短文本
            keyword_nodes.sort(
                key=lambda node: (node.text.strip().startswith(("¥", "￥")), len(node.text))
            )
            return keyword_nodes[0]
        skip = ("浏览", "加购", "种草", "来逛")
        for node in texts:
            if not any(keyword in node.text for keyword in skip):
                return node
        return None

    def _find_shop(self, tree: UiTree, card: UiNode | None) -> UiNode | None:
        nodes = tree.subtree(card.short_id) if card else tree.iter_nodes()
        for node in nodes:
            if node.text and _matches_any(node.resource_id, self.profile.shop_resource_ids):
                return node
        skip = {"买过的店", "进店", "店铺", "关注店铺", "逛店铺"}
        for node in nodes:
            text = node.text.strip()
            if text in skip:
                continue
            if any(keyword in text for keyword in ("回头客", "已售", "复购", "进店", "年老店")):
                # 抖音把「回头客xx+店铺名+进店」合并成一条描述，不能当作店铺名
                continue
            if (
                text
                and len(text) <= 20
                and text.endswith(("店", "旗舰店", "专营店", "专卖店", "铺"))
            ):
                return node
        return None

    def _find_url(self, tree: UiTree, card: UiNode | None) -> str | None:
        nodes = tree.subtree(card.short_id) if card else tree.iter_nodes()
        for node in nodes:
            for value in (node.text, node.description):
                if value and value.strip().startswith(("http://", "https://")):
                    return value.strip()
        return None

    def _detail_product_id(self, tree: UiTree) -> str | None:
        link_id = f"{self.profile.package_name}:id/tv_link"
        ids = {
            product_id_from_url(self.profile.platform, self._node_text(node))
            for node in tree.iter_nodes()
            if node.resource_id == link_id
        }
        return next(iter(ids)) if len(ids) == 1 else None

    def _extract_product_id(self, card: UiNode) -> str | None:
        match = re.search(r"(\d{5,})$", card.resource_id)
        return match.group(1) if match else None

    def _pick_detail_title(self, tree: UiTree) -> UiNode | None:
        for node in tree.iter_nodes():
            if _matches_any(node.resource_id, self.profile.title_resource_ids):
                if self._node_text(node):
                    return node
        titles: list[tuple[int, int, UiNode]] = []
        for node in tree.iter_nodes():
            value = self._node_text(node)
            if not value or not self._is_title(value):
                continue
            if any(keyword in value for keyword in _DETAIL_TITLE_EXCLUDE):
                continue
            if re.search(r"[¥￥]\s*\d", value):
                continue
            titles.append((len(value), -node.bounds.top, node))
        if not titles:
            return None
        titles.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return titles[0][2]

    def _pick_detail_price(self, tree: UiTree) -> UiNode | None:
        for node in tree.iter_nodes():
            if _matches_any(node.resource_id, self.profile.price_resource_ids):
                if extract_price(self._node_text(node), self.profile.price_regex) is not None:
                    return node
        for node in tree.iter_nodes():
            value = self._node_text(node)
            if not value or "原价" in value or "划线价" in value:
                continue
            if extract_price(value, self.profile.price_regex) is not None:
                return node
        return None

    def _find_original_price(self, tree: UiTree) -> UiNode | None:
        for node in tree.iter_nodes():
            if _matches_any(node.resource_id, self.profile.original_price_resource_ids):
                return node
        for node in tree.iter_nodes():
            value = self._node_text(node)
            if "原价" in value or "划线价" in value or "优惠前" in value:
                return node
        return None
