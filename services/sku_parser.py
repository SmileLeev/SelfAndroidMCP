from __future__ import annotations

import hashlib
import json

from core.ui_tree import UiNode, UiTree
from models.sku import SKU
from services.product_parser import PlatformProfile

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


class SkuParser:
    """解析当前选中的规格组合；完整 SKU 枚举需逐项点击后验证。"""

    def __init__(self, profile: PlatformProfile) -> None:
        self.profile = profile

    def parse(self, tree: UiTree, price: float | None = None) -> tuple[list[SKU], list[str]]:
        notes: list[str] = []
        groups = self._find_groups(tree)
        if not groups:
            return [], ["未识别到规格选项，需人工确认页面结构"]

        attributes: dict[str, str] = {}
        for index, (group, options) in enumerate(groups):
            label = self._group_label(tree, group, options) or f"规格{index + 1}"
            selected = next((option for option in options if option.selected), options[0])
            attributes[label] = selected.text.strip()

        sku_id = "sku_" + hashlib.sha1(
            json.dumps(attributes, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:8]
        notes.append("仅解析当前选中规格组合，其余组合需逐项点击验证")
        return (
            [
                SKU(
                    sku_id=sku_id,
                    attributes=attributes,
                    price=price,
                    available=True,
                    selected=True,
                    price_verified=price is not None,
                )
            ],
            notes,
        )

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
