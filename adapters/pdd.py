from __future__ import annotations

from adapters.base import BaseShoppingAdapter
from services.product_parser import PlatformProfile


class PDDAdapter(BaseShoppingAdapter):
    platform = "pdd"
    profile = PlatformProfile(
        platform="pdd",
        package_name="com.xunmeng.pinduoduo",
        popup_close_texts=["关闭", "以后再说", "我知道了", "暂不"],
    )
