from __future__ import annotations

from adapters.base import BaseShoppingAdapter
from services.product_parser import PlatformProfile


class DouyinAdapter(BaseShoppingAdapter):
    platform = "douyin"
    profile = PlatformProfile(
        platform="douyin",
        package_name="com.ss.android.ugc.aweme",
        popup_close_texts=["关闭", "以后再说", "我知道了", "跳过"],
    )
