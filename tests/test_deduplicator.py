from __future__ import annotations

from models.product import Product
from services.deduplicator import Deduplicator, normalize_title, normalize_url


def _product(**kwargs) -> Product:
    data = {"platform": "taobao", "title": "A4打印纸 80g 2500张"}
    data.update(kwargs)
    return Product(**data)


def test_duplicate_by_product_id() -> None:
    dedup = Deduplicator()
    assert dedup.add(_product(product_id="123456")) is None
    assert dedup.add(_product(product_id="123456", title="另一个标题")) == "duplicate_product_id"


def test_duplicate_by_normalized_url() -> None:
    dedup = Deduplicator()
    assert dedup.add(_product(product_url="https://item.taobao.com/item.htm?id=1")) is None
    assert (
        dedup.add(_product(title="不同标题", product_url="https://item.taobao.com/item.htm?id=2"))
        == "duplicate_url"
    )


def test_duplicate_by_title_fingerprint_and_specs() -> None:
    dedup = Deduplicator()
    assert dedup.add(_product(title="A4 打印纸 80g", specifications={"数量": 2500})) is None
    assert (
        dedup.add(_product(title="a4打印纸80g", specifications={"数量": 2500}))
        == "duplicate_fingerprint"
    )
    assert dedup.add(_product(title="A4 打印纸 80g", specifications={"数量": 500})) is None


def test_duplicate_by_title_variant_with_same_price() -> None:
    dedup = Deduplicator()
    full = _product(title="晨光A4打印纸单包a4纸整箱500张复印纸", display_price=9.6)
    fragment = _product(title="包a4纸整箱500张复印纸", display_price=9.6)
    assert dedup.add(full) is None
    assert dedup.add(fragment) == "duplicate_title_variant"
    assert dedup.add(_product(title="整箱500张复印纸", display_price=12.6)) is None


def test_duplicate_title_variant_with_leading_ocr_noise() -> None:
    dedup = Deduplicator()
    full = _product(title="晨光A4打印纸70g 300张 双面去静电", display_price=11.8)
    noisy = _product(title="］晨光A4打印纸70g 300张", display_price=11.8)
    assert dedup.add(full) is None
    assert dedup.add(noisy) == "duplicate_title_variant"


def test_exact_offer_without_id_url_or_shop_dedupes_by_title_and_price() -> None:
    """京东卡片常不带编号、链接和店铺名；同标题同价的重复卡片不能算成第二个报价。"""
    dedup = Deduplicator(exact_offers=True)
    title = "技嘉RTX3060 WINDFORCE OC 12G 风魔 台式电脑显卡"
    assert dedup.add(_product(platform="jd", title=title, display_price=2699.0)) is None
    assert (
        dedup.add(_product(platform="jd", title=title, display_price=2699.0))
        == "duplicate_fingerprint"
    )
    assert dedup.add(_product(platform="jd", title=title, display_price=2799.0)) is None


def test_disabled_deduplicator_accepts_everything() -> None:
    dedup = Deduplicator(enabled=False)
    assert dedup.add(_product(product_id="1")) is None
    assert dedup.add(_product(product_id="1")) is None


def test_normalization_helpers() -> None:
    assert normalize_title("A4 打印纸，80g！") == "a4打印纸80g"
    assert normalize_url("HTTPS://Item.Taobao.com/item.htm?id=1") == "https://item.taobao.com/item.htm"
