from __future__ import annotations

import re

from adapters.base import BaseShoppingAdapter
from core.device import DeviceError
from core.selector import Selector
from core.ui_tree import UiTree
from services.product_parser import PlatformProfile

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")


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
        tree = self.device.get_ui_tree(refresh=True)
        if self._results_ready(tree, keyword):
            # 用户已手动输入并搜索，直接复用结果页继续采集
            return True
        raise DeviceError(
            "闲鱼搜索框为自绘控件，中文输入需人工接管："
            f"请手动搜索「{keyword}」并停留在结果页后调用 resumeSearch"
        )

    @staticmethod
    def _results_ready(tree: UiTree, keyword: str) -> bool:
        expected = _ZERO_WIDTH_RE.sub("", keyword).strip()
        if not expected:
            return False
        for node in tree.iter_nodes():
            if "keyword_text" not in node.resource_id:
                continue
            text = _ZERO_WIDTH_RE.sub("", node.text or "").strip()
            if text == expected:
                return True
        return False
