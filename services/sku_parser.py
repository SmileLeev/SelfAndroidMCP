from __future__ import annotations

import hashlib
import json
import re

from core.ui_tree import UiNode, UiTree
from models.sku import SKU
from services.product_parser import PlatformProfile, TextLineLike, extract_price

_ACTION_KEYWORDS = (
    "加入购物车",
    "立即购买",
    "立即抢购",
    "领券",
    "客服",
    "收藏",
    "分享",
    "店铺",
    "购物车",
    "确定",
    "取消",
)
_GPU_BOARD_BRAND = re.compile(
    r"^(?:[vV]+\s*)?(索泰|铭瑄|耕升|盈通|精粤|技嘉|七彩虹|华硕|微星|映众)"
)


def gpu_board_brand(label: str) -> str | None:
    """Read an explicit leading vendor, without inferring a brand from the product title."""
    if any(word in label for word in ("随机发货", "多品牌", "随机品牌")):
        return None
    match = _GPU_BOARD_BRAND.match(label.strip())
    return match[1] if match else None


class SkuParser:
    """解析当前选中的规格组合；完整 SKU 枚举需逐项点击后验证。"""

    def __init__(self, profile: PlatformProfile) -> None:
        self.profile = profile

    def parse(
        self,
        tree: UiTree,
        price: float | None = None,
        *,
        strict: bool = False,
    ) -> tuple[list[SKU], list[str]]:
        notes: list[str] = []
        groups = self._find_groups(tree)
        if not groups:
            return [], ["未识别到规格选项，需人工确认页面结构"]

        attributes: dict[str, str] = {}
        for index, (group, options) in enumerate(groups):
            label = self._group_label(tree, group, options) or f"规格{index + 1}"
            selected_options = [option for option in options if option.selected]
            if strict and len(selected_options) != 1:
                return [], ["规格组选中状态缺失或冲突"]
            if strict and label in attributes:
                return [], ["规格组名称重复"]
            selected = selected_options[0] if selected_options else options[0]
            attributes[label] = selected.text.strip()

        sku_id = "sku_" + hashlib.sha1(
            json.dumps(attributes, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:8]
        notes.append("仅解析当前选中规格组合，其余组合需逐项点击验证")
        available, stock_count = self._purchase_stock(tree) if strict else (True, None)
        return (
            [
                SKU(
                    sku_id=sku_id,
                    attributes=attributes,
                    price=price,
                    available=available,
                    stock_count=stock_count,
                    selected=True,
                    price_verified=price is not None,
                )
            ],
            notes,
        )

    def _purchase_stock(self, tree: UiTree) -> tuple[bool | None, int | None]:
        """仅接受明确的规格库存字段，排除页面宣传中的库存文字。"""
        availability = set()
        counts = set()
        for node in tree.iter_nodes():
            if node.resource_id != f"{self.profile.package_name}:id/sku_stock":
                continue
            text = (node.text or node.description).strip()
            match = re.fullmatch(r"库存[：:]?\s*(\d+)\s*件?", text)
            if match:
                counts.add(int(match.group(1)))
                availability.add(int(match.group(1)) > 0)
            elif text in {"有货", "无货", "缺货", "售罄"}:
                availability.add(text == "有货")
        available = next(iter(availability)) if len(availability) == 1 else None
        count = next(iter(counts)) if len(counts) == 1 else None
        return available, count

    def parse_text_lines(
        self, lines: list[TextLineLike], price: float | None = None
    ) -> tuple[list[SKU], list[str]]:
        """从 OCR 文本行解析规格面板：标题行与右侧价格行按垂直重叠配对。"""
        items = [line for line in lines if line.text and line.text.strip()]
        header = next((line for line in items if "分类" in line.text), None)
        label = "规格"
        header_top: int | None = None
        if header is not None:
            label = re.sub(r"[（(].*?[)）]", "", header.text).strip().rstrip("：:") or "规格"
            header_bounds = self._bounds(header)
            if header_bounds is not None:
                header_top = header_bounds[3]

        options: list[tuple[str, float]] = []
        seen: set[tuple[str, float]] = set()
        for line in items:
            bounds = self._bounds(line)
            if header_top is not None and bounds is not None and bounds[1] < header_top:
                continue
            option_price = extract_price(line.text)
            if option_price is None:
                continue
            prefix = re.split(r"[¥￥]", line.text, maxsplit=1)[0].strip()
            if (
                len(prefix) >= 4
                and not any(keyword in prefix for keyword in _ACTION_KEYWORDS)
                and not re.fullmatch(r"[\d\s.]+", prefix)
            ):
                title = prefix
            else:
                title = self._option_title(items, line, min_top=header_top)
            if title is None:
                continue
            key = (title, option_price)
            if key in seen:
                continue
            seen.add(key)
            options.append(key)
        if not options:
            return [], ["未从 OCR 文本识别到规格选项"]

        skus = [
            SKU(
                sku_id="sku_"
                + hashlib.sha1(
                    json.dumps(
                        {label: title}, ensure_ascii=False, sort_keys=True
                    ).encode("utf-8")
                ).hexdigest()[:8],
                attributes={label: title},
                price=option_price,
                available=True,
                selected=price is not None and abs(option_price - price) < 0.01,
                price_verified=True,
            )
            for title, option_price in options
        ]
        return skus, [f"OCR 识别 {len(skus)} 个规格选项"]

    def _option_title(
        self,
        lines: list[TextLineLike],
        price_line: TextLineLike,
        min_top: int | None = None,
    ) -> str | None:
        price_bounds = self._bounds(price_line)
        if price_bounds is None:
            return None
        best: tuple[int, str] | None = None
        for line in lines:
            if line is price_line or extract_price(line.text) is not None:
                continue
            text = line.text.strip()
            if len(text) < 4 or any(keyword in text for keyword in _ACTION_KEYWORDS):
                continue
            bounds = self._bounds(line)
            if bounds is None:
                continue
            if min_top is not None and bounds[1] < min_top:
                continue
            overlap = min(bounds[3], price_bounds[3]) - max(bounds[1], price_bounds[1])
            if overlap <= 0:
                continue
            if bounds[2] > price_bounds[0] + 10:
                continue
            gap = price_bounds[0] - bounds[2]
            if best is None or gap < best[0]:
                best = (gap, text)
        return best[1] if best else None

    @staticmethod
    def _bounds(line: TextLineLike) -> tuple[int, int, int, int] | None:
        bounds = line.bounds
        if bounds and len(bounds) == 4:
            return (int(bounds[0]), int(bounds[1]), int(bounds[2]), int(bounds[3]))
        return None

    def _find_groups(self, tree: UiTree) -> list[tuple[UiNode, list[UiNode]]]:
        groups: list[tuple[UiNode, list[UiNode]]] = []
        for node in tree.iter_nodes():
            children = [tree.get(child_id) for child_id in node.children]
            options = [
                child
                for child in children
                if child is not None
                and child.text
                and child.clickable
                and 1 <= len(child.text.strip()) <= 12
                and not any(keyword in child.text for keyword in _ACTION_KEYWORDS)
                and (
                    not self.profile.sku_option_resource_ids
                    or any(
                        hint in child.resource_id
                        for hint in self.profile.sku_option_resource_ids
                    )
                )
            ]
            if len(options) < 2:
                continue
            if self.profile.sku_group_resource_ids and not any(
                hint in node.resource_id for hint in self.profile.sku_group_resource_ids
            ):
                continue
            if not any(child.text and not child.clickable for child in children if child):
                continue
            groups.append((node, options))
        return groups

    def _group_label(self, tree: UiTree, group: UiNode, options: list[UiNode]) -> str | None:
        option_ids = {option.short_id for option in options}
        for node in tree.subtree(group.short_id):
            if node.short_id in option_ids or not node.text:
                continue
            if node.clickable:
                continue
            label = node.text.strip().rstrip("：:")
            if 1 <= len(label) <= 10:
                return label
        return None
