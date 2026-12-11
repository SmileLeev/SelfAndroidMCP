from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from models.result import PriceResult


def compute_unit_price(price: float | None, quantity: int | None) -> float | None:
    if price is None or quantity is None or quantity <= 0:
        return None
    return round(price / quantity, 4)


def calculate_actual_price(
    display_price: float | None = None,
    sku_price: float | None = None,
    coupon: float | None = None,
    conditional_discount: float | None = None,
    member_price: float | None = None,
    shipping: float | None = None,
    quantity: int | None = None,
) -> PriceResult:
    """按确定规则计算到手价；缺少 SKU 价格时返回未验证，不做推测。"""
    notes: list[str] = []
    candidates: list[float] = []

    sku = sku_price
    if sku is None:
        notes.append("缺少指定 SKU 价格，无法确认到手价")
    else:
        candidates.append(sku)

    coupon_price = None
    if sku is not None and coupon is not None:
        coupon_price = round(sku - coupon, 2)
        if coupon_price < 0:
            coupon_price = 0.0
            notes.append("优惠券金额大于 SKU 价格，按 0 处理")
        candidates.append(coupon_price)

    conditional_price = None
    base_for_conditional = coupon_price if coupon_price is not None else sku
    if base_for_conditional is not None and conditional_discount is not None:
        conditional_price = round(base_for_conditional - conditional_discount, 2)
        if conditional_price < 0:
            conditional_price = 0.0
            notes.append("条件优惠金额大于当前价格，按 0 处理")
        candidates.append(conditional_price)

    if member_price is not None:
        candidates.append(member_price)
        if candidates and member_price > min(candidates):
            notes.append("会员价高于当前最低价，未采用会员价")

    final_price = round(min(candidates), 2) if candidates else None
    if final_price is not None and shipping is not None:
        final_price = round(final_price + shipping, 2)

    verified = sku is not None and final_price is not None
    if display_price is not None and sku is not None and display_price != sku:
        notes.append("搜索展示价与 SKU 价不一致，以 SKU 价为准")

    return PriceResult(
        display_price=display_price,
        sku_price=sku,
        coupon_price=coupon_price,
        conditional_price=conditional_price,
        member_price=member_price,
        shipping=shipping,
        final_price=final_price,
        unit_price=compute_unit_price(final_price, quantity),
        verified=verified,
        notes=notes,
    )


def calculate_purchase_total(
    *,
    package_price: Decimal | None,
    shipping: Decimal | None,
    requested_quantity: int,
    package_quantity: int | None,
) -> tuple[int, Decimal] | None:
    """计算已知包装与运费的无条件总价，运费按整笔采购计。"""
    if requested_quantity <= 0:
        raise ValueError("requested_quantity must be positive")
    if package_price is None or shipping is None or package_quantity is None:
        return None
    if package_quantity <= 0:
        raise ValueError("package_quantity must be positive")
    for amount in (package_price, shipping):
        if not amount.is_finite() or amount < 0:
            raise ValueError("amount must be finite and non-negative")
    packages = (requested_quantity + package_quantity - 1) // package_quantity
    total = (package_price * packages + shipping).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return packages, total
