from __future__ import annotations

from adapters.base import BaseShoppingAdapter
from core.selector import Selector
from services.product_parser import PlatformProfile

_POPUP_CLOSE = ["关闭", "跳过", "以后再说", "我知道了"]


class TaobaoAdapter(BaseShoppingAdapter):
    platform = "taobao"
    profile = PlatformProfile(
        platform="taobao",
        package_name="com.taobao.taobao",
        search_entry=(
            Selector(labels=("搜索栏",), clickable=True),
            Selector(resource_id="com.taobao.taobao:id/search_bar_wrapper", clickable=True),
            Selector(labels=("搜索",), clickable=True),
        ),
        search_confirm=Selector(labels=("搜索",), clickable=True),
        sku_entry=Selector(description_regex=r"^共\d+款$", clickable=True),
        share_button=Selector(description_contains="分享", clickable=True),
        popup_close_texts=_POPUP_CLOSE,
    )
