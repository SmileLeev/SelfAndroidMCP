from __future__ import annotations

from adapters.base import BaseShoppingAdapter
from core.selector import Selector
from services.product_parser import PlatformProfile


class DouyinAdapter(BaseShoppingAdapter):
    platform = "douyin"
    profile = PlatformProfile(
        platform="douyin",
        package_name="com.ss.android.ugc.aweme",
        search_steps=(Selector(labels=("商城，按钮", "已选中，商城，按钮"), clickable=True),),
        search_entry=Selector(description="搜索", clickable=True),
        search_confirm=Selector(text="搜索"),
        result_tab=Selector(text="商品"),
        popup_close_texts=["关闭", "以后再说", "我知道了", "跳过"],
    )
