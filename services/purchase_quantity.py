from __future__ import annotations

import re
from fractions import Fraction

from models.recommendation import PurchaseRequirements
from models.sku import SKU

_QUANTITY_LABEL = re.compile(r"\s*([0-9]{1,9}(?:\.[0-9]{1,3})?)\s*([a-zA-Z\u4e00-\u9fff]+)\s*")

_UNITS: dict[str, tuple[str, int]] = {
    "mg": ("mass", 1),
    "毫克": ("mass", 1),
    "g": ("mass", 1000),
    "克": ("mass", 1000),
    "kg": ("mass", 1_000_000),
    "千克": ("mass", 1_000_000),
    "公斤": ("mass", 1_000_000),
    "ml": ("volume", 1),
    "毫升": ("volume", 1),
    "l": ("volume", 1000),
    "升": ("volume", 1000),
}


def _unit(value: str) -> tuple[str, int]:
    normalized = value.strip().casefold()
    return _UNITS.get(normalized, (normalized, 1))


_COUNT_UNITS = {"件", "个", "台", "套", "只"}


def package_in_request_units(
    sku: SKU, request: PurchaseRequirements, detail_unit: str | None
) -> Fraction | None:
    """优先采用有明确单位的包装量，避免把多件套和商品规格作单位换算。"""
    if request.unit is None:
        return Fraction(1)

    labels = {
        match.groups()
        for key in ("数量", "包装量", "净含量")
        if (label := sku.attributes.get(key)) and (match := _QUANTITY_LABEL.fullmatch(label))
    }
    if len(labels) > 1:
        return None
    if sku.quantity is not None and detail_unit:
        amount, unit = Fraction(sku.quantity), detail_unit
        if labels:
            label_amount, label_unit = next(iter(labels))
            kind, scale = _unit(unit)
            label_kind, label_scale = _unit(label_unit)
            if kind != label_kind or amount * scale != Fraction(label_amount) * label_scale:
                return None
    elif labels:
        label_amount, unit = next(iter(labels))
        amount = Fraction(label_amount)
    elif _unit(request.unit)[0] in _COUNT_UNITS:
        # 按件计数的商品，一份规格本身就是一件，无需页面另标包装量。
        return Fraction(1)
    else:
        return None

    source, source_scale = _unit(unit)
    target, target_scale = _unit(request.unit)
    if source != target or amount <= 0:
        return None
    return amount * source_scale / target_scale
