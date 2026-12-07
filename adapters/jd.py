from __future__ import annotations

from adapters.base import BaseShoppingAdapter
from core.selector import Selector
from services.product_parser import PlatformProfile

_POPUP_CLOSE = ["关闭", "跳过", "以后再说", "我知道了"]


class JDAdapter(BaseShoppingAdapter):
    platform = "jd"
    profile = PlatformProfile(
        platform="jd",
        package_name="com.jingdong.app.mall",
        search_entry=Selector(description="搜索栏", clickable=True),
        search_confirm=Selector(text="搜索"),
        popup_close_texts=_POPUP_CLOSE,
    )
