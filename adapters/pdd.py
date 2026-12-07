from __future__ import annotations

from adapters.base import BaseShoppingAdapter
from core.selector import Selector
from services.product_parser import PlatformProfile


class PDDAdapter(BaseShoppingAdapter):
    platform = "pdd"
    profile = PlatformProfile(
        platform="pdd",
        package_name="com.xunmeng.pinduoduo",
        search_entry=Selector(description="搜索"),
        search_confirm=Selector(text="搜索", clickable=True),
        popup_close_texts=["关闭", "以后再说", "我知道了", "暂不"],
    )
