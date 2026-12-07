from __future__ import annotations

from core.device import DeviceController
from core.ui_tree import UiNode, UiTree


class AccessibilitySource:
    """L1 数据源：通过控件树获取界面文本、节点与操作能力。"""

    def __init__(self, device: DeviceController) -> None:
        self.device = device

    def read(self, refresh: bool = True) -> UiTree:
        return self.device.get_ui_tree(refresh=refresh)

    def interactive_nodes(self, tree: UiTree | None = None) -> list[UiNode]:
        tree = tree or self.read()
        return [node for node in tree.iter_nodes() if node.clickable or node.scrollable]
