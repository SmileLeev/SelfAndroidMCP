from __future__ import annotations

from adapters.base import BaseShoppingAdapter
from services.product_parser import PlatformProfile


class Ali1688Adapter(BaseShoppingAdapter):
    platform = "1688"
    profile = PlatformProfile(
        platform="1688",
        package_name="com.alibaba.wireless",
        popup_close_texts=["关闭", "我知道了", "以后再说"],
    )
