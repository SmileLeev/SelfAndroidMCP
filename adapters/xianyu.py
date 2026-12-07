from __future__ import annotations

from adapters.base import BaseShoppingAdapter
from core.device import DeviceError
from core.selector import Selector
from services.product_parser import PlatformProfile


class XianyuAdapter(BaseShoppingAdapter):
    platform = "xianyu"
    profile = PlatformProfile(
        platform="xianyu",
        package_name="com.taobao.idlefish",
        search_entry=(
            Selector(resource_id_contains="search_btn"),
            Selector(resource_id_contains="search_bar_layout"),
        ),
        popup_close_texts=["关闭", "我知道了"],
    )

    def search(self, keyword: str) -> bool:
        # 闲鱼搜索框为自绘控件，控件树中没有 EditText；当前设备 MIUI 禁止安装
        # ADBKeyboard，系统剪贴板注入也不被该控件接收，中文关键词无法自动输入。
        raise DeviceError(
            "闲鱼搜索框为自绘控件，中文输入需人工接管：请手动输入关键词后调用 resumeSearch"
        )
