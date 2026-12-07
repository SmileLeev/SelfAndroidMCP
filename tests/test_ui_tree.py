from __future__ import annotations

from core.selector import Selector
from core.ui_diff import diff_ui_trees
from core.ui_tree import parse_ui_tree
from tests.helpers import load_fixture


def test_parse_prunes_empty_nodes_and_assigns_short_ids() -> None:
    tree = parse_ui_tree(load_fixture("taobao_list.xml"), page_version=1)

    assert tree.page_version == 1
    assert tree.nodes
    assert list(tree.nodes)[0] == "n0"
    assert all(not node.bounds.is_empty for node in tree.iter_nodes())
    assert tree.find(Selector(text="¥79.9")) is not None
    assert len(tree.find_all(Selector(resource_id_contains="tv_price"))) == 2


def test_fingerprint_is_stable_for_same_ui() -> None:
    xml = load_fixture("taobao_list.xml")
    first = parse_ui_tree(xml, page_version=1)
    second = parse_ui_tree(xml, page_version=2)

    assert first.fingerprint == second.fingerprint
    assert first.page_version != second.page_version


def test_compact_output_omits_empty_fields() -> None:
    tree = parse_ui_tree(load_fixture("taobao_list.xml"))
    compact = tree.to_compact()

    assert compact["page_version"] == 1
    assert compact["node_count"] == len(tree.nodes)
    price_node = next(node for node in compact["nodes"] if node.get("text") == "¥79.9")
    assert "desc" not in price_node
    assert price_node["rid"].endswith("tv_price")


def test_diff_reports_changed_text_only() -> None:
    old = parse_ui_tree(load_fixture("taobao_list.xml"), page_version=1)
    new = parse_ui_tree(
        load_fixture("taobao_list.xml").replace("¥79.9", "¥69.9"), page_version=2
    )

    diff = diff_ui_trees(old, new)

    assert diff.changed is True
    assert diff.added == []
    assert diff.removed == []
    assert len(diff.changed_nodes) == 1
    assert "text" in diff.changed_nodes[0]["fields"]


def test_diff_same_ui_is_unchanged() -> None:
    old = parse_ui_tree(load_fixture("taobao_list.xml"), page_version=1)
    new = parse_ui_tree(load_fixture("taobao_list.xml"), page_version=2)

    diff = diff_ui_trees(old, new)

    assert diff.changed is False
    assert diff.unchanged == len(new.nodes)
