from __future__ import annotations

from adapters.base import BaseShoppingAdapter
from services.product_parser import PlatformProfile


class XianyuAdapter(BaseShoppingAdapter):
    platform = "xianyu"
    profile = PlatformProfile(
        platform="xianyu",
        package_name="com.taobao.idlefish",
        popup_close_texts=["关闭", "我知道了"],
    )
