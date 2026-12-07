from __future__ import annotations

from dataclasses import dataclass, field

from core.ui_tree import UiNode, UiTree


@dataclass
class UiDiff:
    old_version: int
    new_version: int
    fingerprint: str
    changed: bool
    added: list[dict] = field(default_factory=list)
    removed: list[dict] = field(default_factory=list)
    changed_nodes: list[dict] = field(default_factory=list)
    unchanged: int = 0

    def to_compact(self) -> dict:
        return {
            "old_version": self.old_version,
            "new_version": self.new_version,
            "fingerprint": self.fingerprint,
            "changed": self.changed,
            "added": self.added,
            "removed": self.removed,
            "changed_nodes": self.changed_nodes,
            "unchanged": self.unchanged,
        }


def _brief(node: UiNode) -> dict:
    data = {"id": node.short_id}
    if node.text:
        data["text"] = node.text
    if node.description:
        data["desc"] = node.description
    if node.resource_id:
        data["rid"] = node.resource_id
    data["bounds"] = node.bounds.as_list()
    return data


def diff_ui_trees(old: UiTree | None, new: UiTree) -> UiDiff:
    """比较两次控件树快照，仅返回新增、删除和变化的数据。"""
    if old is None:
        return UiDiff(
            old_version=0,
            new_version=new.page_version,
            fingerprint=new.fingerprint,
            changed=True,
            added=[_brief(node) for node in new.iter_nodes()],
            unchanged=0,
        )

    if old.fingerprint == new.fingerprint:
        return UiDiff(
            old_version=old.page_version,
            new_version=new.page_version,
            fingerprint=new.fingerprint,
            changed=False,
            unchanged=len(new.nodes),
        )

    buckets: dict[tuple, list[UiNode]] = {}
    for node in old.iter_nodes():
        key = (node.class_name, node.resource_id, tuple(node.bounds.as_list()))
        buckets.setdefault(key, []).append(node)

    added: list[dict] = []
    changed_nodes: list[dict] = []
    matched_old: set[str] = set()

    for node in new.iter_nodes():
        key = (node.class_name, node.resource_id, tuple(node.bounds.as_list()))
        candidates = buckets.get(key)
        if not candidates:
            added.append(_brief(node))
            continue
        previous = candidates.pop(0)
        matched_old.add(previous.short_id)
        if previous.signature() == node.signature():
            continue
        before = {
            "text": previous.text,
            "description": previous.description,
            "selected": previous.selected,
            "clickable": previous.clickable,
            "enabled": previous.enabled,
        }
        after = {
            "text": node.text,
            "description": node.description,
            "selected": node.selected,
            "clickable": node.clickable,
            "enabled": node.enabled,
        }
        changed_fields = [name for name in before if before[name] != after[name]]
        changed_nodes.append(
            {
                "id": node.short_id,
                "previous_id": previous.short_id,
                "fields": changed_fields,
                "before": {name: before[name] for name in changed_fields},
                "after": {name: after[name] for name in changed_fields},
            }
        )

    removed = [_brief(node) for node in old.iter_nodes() if node.short_id not in matched_old]
    unchanged = len(new.nodes) - len(added) - len(changed_nodes)

    return UiDiff(
        old_version=old.page_version,
        new_version=new.page_version,
        fingerprint=new.fingerprint,
        changed=bool(added or removed or changed_nodes),
        added=added,
        removed=removed,
        changed_nodes=changed_nodes,
        unchanged=max(0, unchanged),
    )
