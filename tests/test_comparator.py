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


def test_limit_and_unsupported_sort() -> None:
    products = [_product("taobao", 0.03), _product("jd", 0.02)]

    assert len(Comparator().compare(products, limit=1).products) == 1
    with pytest.raises(ValueError):
        Comparator().compare(products, sort_by="unknown")
