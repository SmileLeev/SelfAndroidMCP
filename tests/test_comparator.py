from __future__ import annotations

import pytest

from models.product import Product
from services.comparator import Comparator


def _product(platform: str, price: float | None, sales: int = 0) -> Product:
    return Product(
        platform=platform,
        title=f"{platform} 商品",
        unit_price=price,
        actual_price=price,
        sales=sales,
    )


def test_sort_by_unit_price_puts_none_last() -> None:
    products = [
        _product("taobao", 0.03),
        _product("jd", None),
        _product("pdd", 0.02),
    ]

    result = Comparator().compare(products, sort_by="unit_price")

    assert [product.platform for product in result.products] == ["pdd", "taobao", "jd"]
    assert result.platform_counts == {"pdd": 1, "taobao": 1, "jd": 1}


def test_sort_by_sales_descending() -> None:
    products = [
        _product("taobao", 0.03, sales=100),
        _product("jd", 0.03, sales=2000),
        _product("pdd", 0.03, sales=500),
    ]

    result = Comparator().compare(products, sort_by="sales")

    assert [product.platform for product in result.products] == ["jd", "pdd", "taobao"]


def test_price_sort_prefers_verified_products() -> None:
    products = [
        Product(
            platform="taobao",
            title="未核价低价",
            product_id="unverified",
            unit_price=1,
        ),
        Product(
            platform="jd",
            title="已核价高价",
            product_id="verified",
            unit_price=5,
            price_verified=True,
        ),
    ]

    result = Comparator().compare(products, sort_by="unit_price")

    assert [product.product_id for product in result.products] == ["verified", "unverified"]


def test_compare_is_deterministic_for_ties() -> None:
    products = [
        Product(
            platform="taobao",
            title="并列商品 C",
            product_id="c",
            unit_price=10,
            sales=100,
            confidence=0.5,
        ),
        Product(
            platform="taobao",
            title="并列商品 A",
            product_id="a",
            unit_price=10,
            sales=100,
            confidence=0.5,
        ),
        Product(
            platform="taobao",
            title="并列商品 B",
            product_id="b",
            unit_price=10,
            sales=100,
            confidence=0.5,
        ),
    ]

    forward = Comparator().compare(products, sort_by="unit_price")
    backward = Comparator().compare(list(reversed(products)), sort_by="unit_price")

    assert [product.product_id for product in forward.products] == ["a", "b", "c"]
    assert [product.product_id for product in backward.products] == ["a", "b", "c"]


def test_none_prices_stay_last() -> None:
    products = [
        Product(
            platform="taobao",
            title="缺价商品",
            product_id="missing",
            price_verified=True,
        ),
        Product(
            platform="jd",
            title="未核价商品",
            product_id="unverified",
            unit_price=1,
        ),
        Product(
            platform="pdd",
            title="已核价商品",
            product_id="verified",
            unit_price=2,
            price_verified=True,
        ),
    ]

    result = Comparator().compare(products, sort_by="unit_price")

    assert [product.product_id for product in result.products] == [
        "verified",
        "unverified",
        "missing",
    ]


def test_limit_and_unsupported_sort() -> None:
    products = [_product("taobao", 0.03), _product("jd", 0.02)]

    assert len(Comparator().compare(products, limit=1).products) == 1
    with pytest.raises(ValueError):
        Comparator().compare(products, sort_by="unknown")
