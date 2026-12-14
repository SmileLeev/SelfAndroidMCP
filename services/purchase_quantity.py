from __future__ import annotations

import re
from fractions import Fraction

from models.recommendation import PurchaseRequirements
from models.sku import SKU

_QUANTITY_LABEL = re.compile(
    r"\s*([0-9]{1,9}(?:\.[0-9]{1,3})?)\s*([a-zA-Z\u4e00-\u9fff]+)"
    r"(?:\s*[/／]\s*[a-zA-Z\u4e00-\u9fff]+)?\s*"
)
_LABEL_KEYS = ("数量", "包装量", "净含量")

_UNITS: dict[str, tuple[str, int]] = {
    "mg": ("mass", 1),
    "毫克": ("mass", 1),
    "g": ("mass", 1000),
    "克": ("mass", 1000),
    "kg": ("mass", 1_000_000),
    "千克": ("mass", 1_000_000),
    "公斤": ("mass", 1_000_000),
    "斤": ("mass", 500_000),
    "两": ("mass", 50_000),
    "ml": ("volume", 1),
    "毫升": ("volume", 1),
    "l": ("volume", 1000),
    "升": ("volume", 1000),
}

# 一件商品按一个计量单位出售的量词：规格未标包装量时，一份规格就是一件。
_COUNT_UNITS = {
    "件", "个", "台", "套", "只", "张", "块", "条", "根", "支", "颗", "枚",
    "片", "瓶", "罐", "本", "袋", "盒", "包", "卷",
}


def _unit(value: str) -> tuple[str, int]:
    normalized = value.strip().casefold()
    return _UNITS.get(normalized, (normalized, 1))


def _labels(sku: SKU) -> set[tuple[str, str]]:
    return {
        match.groups()
        for key in _LABEL_KEYS
        if (label := sku.attributes.get(key)) and (match := _QUANTITY_LABEL.fullmatch(label))
    }


def _unreadable_labels(sku: SKU) -> list[str]:
    """有包装量字段但读不出单件数量时不能按一份一件猜测，例如「500张×3包」。"""
    return sorted(
        label.strip()
        for key in _LABEL_KEYS
        if (label := sku.attributes.get(key))
        and label.strip()
        and not _QUANTITY_LABEL.fullmatch(label)
    )


def _package_amount(
    sku: SKU, request: PurchaseRequirements, detail_unit: str | None
) -> tuple[Fraction | None, str | None]:
    """优先采用有明确单位的包装量，避免把多件套和商品规格作单位换算。"""
    if request.unit is None:
        return Fraction(1), None

    labels = _labels(sku)
    if len(labels) > 1:
        return None, "规格面板同时标注了不同的包装量，需在规格面板确认单件数量"
    if sku.quantity is not None and detail_unit:
        amount, unit = Fraction(sku.quantity), detail_unit
        if labels:
            label_amount, label_unit = next(iter(labels))
            kind, scale = _unit(unit)
            label_kind, label_scale = _unit(label_unit)
            if kind != label_kind or amount * scale != Fraction(label_amount) * label_scale:
                return None, (
                    f"详情页单件数量「{sku.quantity}{unit}」与规格面板"
                    f"「{label_amount}{label_unit}」不一致，需确认单件数量"
                )
    elif labels:
        label_amount, unit = next(iter(labels))
        amount = Fraction(label_amount)
    elif unreadable := _unreadable_labels(sku):
        return None, (
            f"规格面板包装量「{unreadable[0]}」读不出单件数量，需在规格面板确认"
        )
    elif _unit(request.unit)[0] in _COUNT_UNITS:
        # 按件计数的商品，一份规格本身就是一件，无需页面另标包装量。
        return Fraction(1), None
    else:
        return None, (
            f"页面未标注单件容量，无法换算为「{request.unit}」；"
            "可改用按件计数的单位，或在规格面板确认单件数量"
        )

    source, source_scale = _unit(unit)
    target, target_scale = _unit(request.unit)
    if source != target:
        return None, (
            f"页面包装单位为「{unit}」，与 purchase.unit「{request.unit}」不能换算；"
            "可改用页面标注的单位"
        )
    if amount <= 0:
        return None, "页面标注的包装量不是正数，需在规格面板重新确认单件数量"
    return amount * source_scale / target_scale, None


def package_in_request_units(
    sku: SKU, request: PurchaseRequirements, detail_unit: str | None
) -> Fraction | None:
    amount, _ = _package_amount(sku, request, detail_unit)
    return amount


def quantity_gap_reason(
    sku: SKU, request: PurchaseRequirements, detail_unit: str | None
) -> str | None:
    """无法换算包装量时说明缺的是页面标注还是可换算单位，供复核项直接转述。"""
    amount, reason = _package_amount(sku, request, detail_unit)
    return None if amount is not None else reason
