from __future__ import annotations

import re
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from core.ui_tree import UiNode, UiTree


class Selector(BaseModel):
    """控件查找条件，所有非空条件按“与”组合。"""

    text: str | None = None
    text_contains: str | None = None
    resource_id: str | None = None
    resource_id_contains: str | None = None
    class_name: str | None = None
    description: str | None = None
    description_contains: str | None = None
    description_regex: str | None = None
    clickable: bool | None = None
    index: int | None = None
    labels: tuple[str, ...] | None = None

    def matches(self, node: UiNode) -> bool:
        if self.text is not None and node.text != self.text:
            return False
        if self.text_contains is not None and self.text_contains not in node.text:
            return False
        if self.resource_id is not None and node.resource_id != self.resource_id:
            return False
        if (
            self.resource_id_contains is not None
            and self.resource_id_contains not in node.resource_id
        ):
            return False
        if self.class_name is not None and node.class_name != self.class_name:
            return False
        if self.description is not None and node.description != self.description:
            return False
        if (
            self.description_contains is not None
            and self.description_contains not in node.description
        ):
            return False
        if self.description_regex is not None and not re.search(
            self.description_regex, node.description
        ):
            return False
        if (
            self.labels is not None
            and node.text not in self.labels
            and node.description not in self.labels
        ):
            return False
        if self.clickable is not None and node.clickable != self.clickable:
            return False
        return True

    def describe(self) -> str:
        parts = [
            f"{name}={value!r}"
            for name, value in self.model_dump().items()
            if value is not None and name != "index"
        ]
        return "Selector(" + ", ".join(parts) + ")"


def find_all(tree: UiTree, selector: Selector) -> list[UiNode]:
    matches = [node for node in tree.iter_nodes() if selector.matches(node)]
    if selector.index is not None:
        matches = matches[selector.index : selector.index + 1]
    return matches


def find(tree: UiTree, selector: Selector) -> UiNode | None:
    for node in tree.iter_nodes():
        if selector.matches(node):
            return node
    return None
