from __future__ import annotations

import io
from types import SimpleNamespace

import pytest

from core.action import Action, ActionType
from core.adb import AdbClient, AdbError
from core.device import DeviceController, DeviceError
from core.selector import Selector
from mcp_server.device_tools import tool_specs
from tests.helpers import FakeDriver, load_fixture


def make_controller(xml: str) -> tuple[DeviceController, FakeDriver]:
    driver = FakeDriver(xml)
    return DeviceController(driver, sleep=lambda _: None), driver


FORBIDDEN_XML = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
    <node index="0" class="android.widget.FrameLayout" package="com.taobao.taobao"
          clickable="false" bounds="[0,0][1080,2400]">
        <node index="0" text="加入购物车" class="android.widget.Button"
              clickable="true" bounds="[100,2000][500,2100]" />
    </node>
</hierarchy>"""


def test_screen_size_and_scroll_direction() -> None:
    controller, driver = make_controller(load_fixture("taobao_list.xml"))

    assert controller.screen_size == (1080, 2400)
    controller.scroll("up")

    assert driver.swipes == [(540, 1920, 540, 960)]


def test_wait_for_found_and_timeout() -> None:
    controller, _ = make_controller(load_fixture("taobao_list.xml"))

    node = controller.wait_for(Selector(text="¥79.9"), timeout=0.1, interval=0)
    assert node is not None
    assert node.text == "¥79.9"

    assert controller.wait_for(Selector(text="不存在的控件"), timeout=0, interval=0) is None


def test_click_missing_node_raises() -> None:
    controller, _ = make_controller(load_fixture("taobao_list.xml"))

    with pytest.raises(DeviceError):
        controller.click_node("n999")


def test_click_with_page_version_rejects_stale_reference() -> None:
    controller, driver = make_controller(load_fixture("taobao_list.xml"))
    tree = controller.get_ui_tree()
    node = tree.find(Selector(text="¥79.9"))
    assert node is not None

    with pytest.raises(DeviceError, match="stale"):
        controller.click_node(node.short_id, page_version=tree.page_version + 1)
    assert driver.clicks == []

    controller.click_node(node.short_id, page_version=tree.page_version)
    assert driver.clicks

    controller.invalidate()
    with pytest.raises(DeviceError, match="stale"):
        controller.click_node(node.short_id, page_version=tree.page_version)


def test_read_only_blocks_transaction_click() -> None:
    driver = FakeDriver(FORBIDDEN_XML)
    controller = DeviceController(driver, sleep=lambda _: None)
    node = controller.get_ui_tree().find(Selector(text="加入购物车"))
    assert node is not None

    with pytest.raises(DeviceError, match="只读"):
        controller.click_node(node.short_id)
    assert driver.clicks == []

    writable = DeviceController(
        FakeDriver(FORBIDDEN_XML), read_only=False, sleep=lambda _: None
    )
    target = writable.get_ui_tree().find(Selector(text="加入购物车"))
    assert target is not None
    writable.click_node(target.short_id)


def test_batch_execute_stops_on_error() -> None:
    controller, driver = make_controller(load_fixture("taobao_list.xml"))
    tree = controller.get_ui_tree()
    price = tree.find(Selector(text="¥79.9"))
    assert price is not None

    results = controller.batch_execute(
        [
            Action(type=ActionType.CLICK, node_id=price.short_id),
            Action(type=ActionType.INPUT, text="A4"),
            Action(type=ActionType.CLICK, node_id="missing"),
            Action(type=ActionType.BACK),
        ]
    )

    assert [result.ok for result in results] == [True, True, False]
    assert len(results) == 3
    assert driver.inputs == ["A4"]
    assert driver.back_count == 0


def test_diff_marks_page_change() -> None:
    controller, driver = make_controller(load_fixture("taobao_list.xml"))
    controller.get_ui_tree()

    driver.xml = load_fixture("taobao_list.xml").replace("¥79.9", "¥69.9")
    diff = controller.get_ui_diff()

    assert diff.changed is True
    assert diff.changed_nodes


def test_screenshot_region_crops_png() -> None:
    Image = pytest.importorskip("PIL.Image")
    buffer = io.BytesIO()
    Image.new("RGB", (100, 80), "white").save(buffer, format="PNG")
    png = buffer.getvalue()

    class PngDriver(FakeDriver):
        def screenshot(self, path: str | None = None) -> bytes:
            return png

    controller = DeviceController(
        PngDriver(load_fixture("taobao_list.xml")), sleep=lambda _: None
    )

    cropped = controller.screenshot(region=(10, 20, 60, 70))
    with Image.open(io.BytesIO(cropped)) as image:
        assert image.size == (50, 50)

    assert controller.screenshot(region=(10, 10, 5, 5)) == png


def test_screenshot_tool_accepts_region() -> None:
    class StubController:
        def __init__(self) -> None:
            self.calls: list[tuple[int, int, int, int] | None] = []

        def screenshot(self, path=None, region=None):
            self.calls.append(region)
            return b"0123456789"

    stub = StubController()
    specs = {spec["name"]: spec for spec in tool_specs(lambda: stub)}

    result = specs["screenshot"]["handler"](
        {"region": {"x": 1, "y": 2, "width": 3, "height": 4}}
    )

    assert result["bytes"] == 10
    assert stub.calls == [(1, 2, 4, 6)]

    with pytest.raises(DeviceError):
        specs["screenshot"]["handler"]({"region": {"x": 0, "y": 0, "width": 0, "height": 1}})


class _FlakyAdbClient(AdbClient):
    def __init__(
        self, stderr: bytes = b"error: device offline", reconnect_ok: bool = True
    ) -> None:
        super().__init__()
        self.stderr = stderr
        self.reconnect_ok = reconnect_ok
        self.executions = 0
        self.reconnects = 0

    def _execute(self, command, timeout):
        self.executions += 1
        failed = self.executions == 1
        return SimpleNamespace(
            returncode=1 if failed else 0,
            stdout=b"ok",
            stderr=self.stderr if failed else b"",
        )

    def reconnect(self) -> bool:
        self.reconnects += 1
        return self.reconnect_ok


def test_adb_reconnects_once_after_disconnect() -> None:
    client = _FlakyAdbClient()

    assert client.shell("wm", "size") == "ok"
    assert client.executions == 2
    assert client.reconnects == 1


def test_adb_raises_when_reconnect_fails() -> None:
    client = _FlakyAdbClient(reconnect_ok=False)

    with pytest.raises(AdbError):
        client.shell("wm", "size")
    assert client.executions == 1
    assert client.reconnects == 1


def test_adb_does_not_reconnect_for_other_errors() -> None:
    client = _FlakyAdbClient(stderr=b"permission denied")

    with pytest.raises(AdbError):
        client.shell("wm", "size")
    assert client.executions == 1
    assert client.reconnects == 0


def test_adb_screen_state_and_foreground_parsing() -> None:
    client = AdbClient()
    client._run = lambda *args, **kwargs: "mWakefulness=Awake\n"  # type: ignore[method-assign]
    assert client.is_screen_on() is True

    client._run = lambda *args, **kwargs: "mWakefulness=Asleep\n"  # type: ignore[method-assign]
    assert client.is_screen_on() is False

    client._run = lambda *args, **kwargs: (  # type: ignore[method-assign]
        "mCurrentFocus=Window{25d3 u0 com.taobao.taobao/com.taobao.taobao.MainActivity}\n"
    )
    assert client.current_package() == "com.taobao.taobao"

    def fail(*args, **kwargs):
        raise AdbError("dumpsys failed")

    client._run = fail  # type: ignore[method-assign]
    assert client.is_screen_on() is None
    assert client.current_package() is None
