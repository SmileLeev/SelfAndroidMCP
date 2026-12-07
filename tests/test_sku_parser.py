from __future__ import annotations

from core.ui_tree import parse_ui_tree
from services.product_parser import PlatformProfile
from services.sku_parser import SkuParser
from tests.helpers import load_fixture

PROFILE = PlatformProfile(platform="taobao", package_name="com.taobao.taobao")


def test_parse_selected_sku_combination() -> None:
    tree = parse_ui_tree(load_fixture("taobao_detail.xml"))
    skus, notes = SkuParser(PROFILE).parse(tree, price=79.9)

    assert len(skus) == 1
    sku = skus[0]
    assert sku.attributes == {"规格": "A4", "数量": "2500张"}
    assert sku.price == 79.9
    assert sku.selected is True
    assert sku.price_verified is True
    assert notes


def test_no_sku_group_returns_empty() -> None:
    tree = parse_ui_tree(load_fixture("taobao_list.xml"))
    skus, notes = SkuParser(PROFILE).parse(tree, price=79.9)

    assert skus == []
    assert notes
