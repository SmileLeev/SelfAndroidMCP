from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from xml.etree import ElementTree as ET

from core.selector import Selector
from models.product import now_cn

_BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


class UiTreeParseError(RuntimeError):
    pass


@dataclass(frozen=True)
class Bounds:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def is_empty(self) -> bool:
        return self.width == 0 or self.height == 0

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.width // 2, self.top + self.height // 2)

    def as_list(self) -> list[int]:
        return [self.left, self.top, self.right, self.bottom]


@dataclass
class UiNode:
    short_id: str
    class_name: str = ""
    text: str = ""
    description: str = ""
    resource_id: str = ""
    package: str = ""
    bounds: Bounds = Bounds(0, 0, 0, 0)
    clickable: bool = False
    scrollable: bool = False
    enabled: bool = True
    selected: bool = False
    depth: int = 0
    parent: str | None = None
    children: list[str] = field(default_factory=list)

    @property
    def center(self) -> tuple[int, int]:
        return self.bounds.center

    def is_semantic(self) -> bool:
        return bool(
            self.text or self.description or self.resource_id or self.clickable or self.scrollable
        )

    def signature(self) -> tuple:
        """用于指纹与增量比较的节点签名。"""
        return (
            self.class_name,
            self.resource_id,
            self.text,
            self.description,
            self.bounds.as_list(),
            self.clickable,
            self.selected,
        )

    def to_dict(self) -> dict:
        """输出紧凑结构，省略空属性以降低 Token 消耗。"""
        data: dict = {"id": self.short_id, "cls": self.class_name}
        if self.text:
            data["text"] = self.text
        if self.description:
            data["desc"] = self.description
        if self.resource_id:
            data["rid"] = self.resource_id
        data["bounds"] = self.bounds.as_list()
        if self.clickable:
            data["click"] = True
        if self.scrollable:
            data["scroll"] = True
        if self.selected:
            data["sel"] = True
        if not self.enabled:
            data["disabled"] = True
        if self.children:
            data["children"] = list(self.children)
        return data


@dataclass
class UiTree:
    nodes: dict[str, UiNode]
    order: list[str]
    root_ids: list[str]
    page_version: int
    fingerprint: str
    screen_size: tuple[int, int] | None = None
    captured_at: datetime = field(default_factory=now_cn)
    raw_xml: str | None = field(default=None, repr=False)

    def iter_nodes(self) -> list[UiNode]:
        return [self.nodes[node_id] for node_id in self.order if node_id in self.nodes]

    def get(self, node_id: str) -> UiNode | None:
        return self.nodes.get(node_id)

    def find(self, selector: Selector) -> UiNode | None:
        for node in self.iter_nodes():
            if selector.matches(node):
                return node
        return None

    def find_all(self, selector: Selector) -> list[UiNode]:
        return [node for node in self.iter_nodes() if selector.matches(node)]

    def subtree(self, node_id: str) -> list[UiNode]:
        """按 DFS 顺序返回节点及其全部后代。"""
        result: list[UiNode] = []
        stack = [node_id]
        while stack:
            current = self.nodes.get(stack.pop())
            if current is None:
                continue
            result.append(current)
            stack.extend(reversed(current.children))
        return result

    def ancestor(self, node_id: str, predicate) -> UiNode | None:
        current = self.nodes.get(node_id)
        while current is not None and current.parent is not None:
            current = self.nodes.get(current.parent)
            if current is not None and predicate(current):
                return current
        return None

    def to_compact(self) -> dict:
        return {
            "page_version": self.page_version,
            "fingerprint": self.fingerprint,
            "screen": list(self.screen_size) if self.screen_size else None,
            "node_count": len(self.nodes),
            "nodes": [node.to_dict() for node in self.iter_nodes()],
        }


class _Raw:
    __slots__ = (
        "attrs",
        "class_name",
        "text",
        "description",
        "resource_id",
        "package",
        "bounds",
        "clickable",
        "scrollable",
        "enabled",
        "selected",
        "children",
    )

    def __init__(self, element: ET.Element) -> None:
        attrs = element.attrib
        self.attrs = attrs
        self.class_name = attrs.get("class", "")
        self.text = attrs.get("text", "")
        self.description = attrs.get("content-desc", "")
        self.resource_id = attrs.get("resource-id", "")
        self.package = attrs.get("package", "")
        match = _BOUNDS_RE.search(attrs.get("bounds", ""))
        self.bounds = (
            Bounds(*(int(match.group(i)) for i in range(1, 5)))
            if match
            else Bounds(0, 0, 0, 0)
        )
        self.clickable = _as_bool(attrs.get("clickable"))
        self.scrollable = _as_bool(attrs.get("scrollable"))
        self.enabled = _as_bool(attrs.get("enabled"), default=True)
        self.selected = _as_bool(attrs.get("selected"))
        self.children: list[_Raw] = []

    def is_semantic(self) -> bool:
        return bool(
            self.text or self.description or self.resource_id or self.clickable or self.scrollable
        )


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"true", "1", "yes"}


def _build(element: ET.Element) -> list[_Raw]:
    children: list[_Raw] = []
    for child in list(element):
        children.extend(_build(child))

    raw = _Raw(element)
    raw.children = children
    if not children:
        return [raw] if raw.is_semantic() and not raw.bounds.is_empty else []
    # 删除无有效语义且仅有一个子节点的布局节点
    if not raw.is_semantic() and len(children) == 1:
        return children
    return [raw]


def parse_ui_tree(
    xml: str,
    page_version: int = 1,
    screen_size: tuple[int, int] | None = None,
) -> UiTree:
    """解析 uiautomator XML，裁剪无语义节点并生成短 ID 与状态指纹。"""
    if not xml or not xml.strip():
        raise UiTreeParseError("empty ui tree xml")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise UiTreeParseError(f"invalid ui tree xml: {exc}") from exc

    top_level = [root] if root.tag != "hierarchy" else list(root)
    roots: list[_Raw] = []
    for element in top_level:
        roots.extend(_build(element))

    nodes: dict[str, UiNode] = {}
    order: list[str] = []
    root_ids: list[str] = []

    def emit(raw: _Raw, parent: str | None, depth: int) -> str:
        node_id = f"n{len(nodes)}"
        node = UiNode(
            short_id=node_id,
            class_name=raw.class_name,
            text=raw.text,
            description=raw.description,
            resource_id=raw.resource_id,
            package=raw.package,
            bounds=raw.bounds,
            clickable=raw.clickable,
            scrollable=raw.scrollable,
            enabled=raw.enabled,
            selected=raw.selected,
            depth=depth,
            parent=parent,
        )
        nodes[node_id] = node
        order.append(node_id)
        for child in raw.children:
            node.children.append(emit(child, node_id, depth + 1))
        return node_id

    for raw_root in roots:
        root_ids.append(emit(raw_root, None, 0))

    fingerprint = _fingerprint(nodes, order, root_ids)
    return UiTree(
        nodes=nodes,
        order=order,
        root_ids=root_ids,
        page_version=page_version,
        fingerprint=fingerprint,
        screen_size=screen_size,
        raw_xml=xml,
    )


def _fingerprint(nodes: dict[str, UiNode], order: list[str], root_ids: list[str]) -> str:
    digest = hashlib.sha256()
    for node_id in order:
        node = nodes[node_id]
        digest.update(repr(node.signature()).encode("utf-8"))
        digest.update(b"\x1f")
    digest.update(repr(root_ids).encode("utf-8"))
    return digest.hexdigest()
