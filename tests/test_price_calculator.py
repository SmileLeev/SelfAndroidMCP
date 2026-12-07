from __future__ import annotations

from services.price_calculator import calculate_actual_price, compute_unit_price


def test_missing_sku_price_is_not_verified() -> None:
    result = calculate_actual_price(display_price=59.9)

    assert result.final_price is None
    assert result.verified is False
    assert any("SKU" in note for note in result.notes)


def test_coupon_and_shipping() -> None:
    result = calculate_actual_price(
        display_price=109.9, sku_price=100.0, coupon=10.0, shipping=5.0, quantity=2500
    )

    assert result.coupon_price == 90.0
    assert result.final_price == 95.0
    assert result.unit_price == 0.038
    assert result.verified is True


def test_conditional_discount_applies_after_coupon() -> None:
    result = calculate_actual_price(
        sku_price=100.0, coupon=10.0, conditional_discount=5.0
    )

    assert result.conditional_price == 85.0
    assert result.final_price == 85.0


def test_member_price_uses_lower_value() -> None:
    result = calculate_actual_price(sku_price=100.0, member_price=90.0)

    assert result.final_price == 90.0


def test_discount_larger_than_price_is_clamped() -> None:
    result = calculate_actual_price(sku_price=50.0, coupon=80.0)

    assert result.coupon_price == 0.0
    assert result.final_price == 0.0
    assert any("按 0 处理" in note for note in result.notes)


def test_compute_unit_price() -> None:
    assert compute_unit_price(100.0, 2500) == 0.04
    assert compute_unit_price(100.0, None) is None
    assert compute_unit_price(None, 2500) is None
