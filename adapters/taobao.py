from __future__ import annotations

from adapters.base import BaseShoppingAdapter
from services.product_parser import PlatformProfile

_POPUP_CLOSE = ["关闭", "跳过", "以后再说", "我知道了"]


class TaobaoAdapter(BaseShoppingAdapter):
    platform = "taobao"
    profile = PlatformProfile(
        platform="taobao",
        package_name="com.taobao.taobao",
        popup_close_texts=_POPUP_CLOSE,
    )
