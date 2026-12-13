from __future__ import annotations

import io
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable

from core.action import Action, ActionResult, ActionType
from core.adb import ActivityIntent, AdbClient, AdbError
from core.image import crop_png
from core.recovery import RecoveryManager
from core.safety import find_forbidden_action
from core.selector import Selector
from core.ui_diff import UiDiff, diff_ui_trees
from core.ui_tree import UiNode, UiTree, parse_ui_tree

logger = logging.getLogger(__name__)


class DeviceError(RuntimeError):
    pass


class DeviceDriver(ABC):
    """设备驱动抽象，屏蔽 ADB 与 uiautomator2 的差异。"""

    @abstractmethod
    def dump_hierarchy(self) -> str: ...

    @abstractmethod
    def click(self, x: int, y: int) -> None: ...

    @abstractmethod
    def input_text(self, text: str) -> None: ...

    def replace_text(self, text: str) -> None:
        self.input_text(text)

    @abstractmethod
    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None: ...

    @abstractmethod
    def press_back(self) -> None: ...

    def press_enter(self) -> None:
        raise DeviceError("设备驱动不支持键盘提交")

    @abstractmethod
    def app_start(self, package_name: str) -> None: ...

    @abstractmethod
    def screenshot(self, path: str | None = None) -> bytes: ...

    def get_screen_size(self) -> tuple[int, int] | None:
        return None

    def is_screen_on(self) -> bool | None:
        """返回屏幕状态；驱动不支持时返回 None，由上层决定是否继续。"""
        return None

    def current_package(self) -> str | None:
        """返回当前前台包名；驱动不支持时返回 None。"""
        return None

    def clipboard_text(self) -> str | None:
        """读取系统剪贴板；驱动不支持时返回 None。"""
        return None

    def set_clipboard_text(self, text: str) -> bool:
        return False

    def foreground_intent(self) -> ActivityIntent | None:
        return None

    def view_uri(self, package_name: str, uri: str) -> bool:
        return False


class AdbDriver(DeviceDriver):
    def __init__(
        self,
        serial: str | None = None,
        adb_path: str = "adb",
        timeout: float = 30.0,
        reconnect_attempts: int = 1,
    ) -> None:
        self.client = AdbClient(
            serial=serial,
            adb_path=adb_path,
            timeout=timeout,
            reconnect_attempts=reconnect_attempts,
        )

    @staticmethod
    def list_devices(adb_path: str = "adb") -> list[dict[str, str]]:
        return AdbClient.list_devices(adb_path=adb_path)

    def dump_hierarchy(self) -> str:
        return self.client.dump_hierarchy()

    def click(self, x: int, y: int) -> None:
        self.client.click(x, y)

    def input_text(self, text: str) -> None:
        self.client.input_text(text)

    def replace_text(self, text: str) -> None:
        self.client.input_text(text, replace=True)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        self.client.swipe(x1, y1, x2, y2, duration_ms)

    def press_back(self) -> None:
        self.client.press_back()

    def press_enter(self) -> None:
        self.client.press_enter()

    def app_start(self, package_name: str) -> None:
        self.client.app_start(package_name)

    def screenshot(self, path: str | None = None) -> bytes:
        return self.client.screenshot(path)

    def get_screen_size(self) -> tuple[int, int] | None:
        return self.client.get_screen_size()

    def is_screen_on(self) -> bool | None:
        return self.client.is_screen_on()

    def current_package(self) -> str | None:
        return self.client.current_package()

    def foreground_intent(self) -> ActivityIntent | None:
        return self.client.foreground_intent()

    def view_uri(self, package_name: str, uri: str) -> bool:
        return self.client.view_uri(package_name, uri)


class Uiautomator2Driver(DeviceDriver):
    """推荐驱动：支持中文输入，需要设备安装 ATX 及 app 服务。"""

    def __init__(self, serial: str | None = None) -> None:
        try:
            import uiautomator2 as u2
        except ImportError as exc:
            raise DeviceError("uiautomator2 未安装，请执行 pip install uiautomator2") from exc
        try:
            self._device = u2.connect(serial) if serial else u2.connect()
        except Exception as exc:  # noqa: BLE001 - 底层连接异常统一包装
            raise DeviceError(f"uiautomator2 连接设备失败: {exc}") from exc
        self._adb = AdbClient(serial=self._device.serial)

    def dump_hierarchy(self) -> str:
        return self._device.dump_hierarchy(compressed=True)

    def click(self, x: int, y: int) -> None:
        self._device.click(x, y)

    def input_text(self, text: str) -> None:
        self._device.send_keys(text)

    def replace_text(self, text: str) -> None:
        self._device.send_keys(text, clear=True)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        self._device.swipe(x1, y1, x2, y2, duration=duration_ms / 1000)

    def press_back(self) -> None:
        self._device.press("back")

    def press_enter(self) -> None:
        self._device.press("enter")

    def app_start(self, package_name: str) -> None:
        self._device.app_start(package_name)

    def screenshot(self, path: str | None = None) -> bytes:
        image = self._device.screenshot()
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        data = buffer.getvalue()
        if path:
            with open(path, "wb") as handle:
                handle.write(data)
        return data

    def get_screen_size(self) -> tuple[int, int] | None:
        info = self._device.info or {}
        width, height = info.get("displayWidth"), info.get("displayHeight")
        if width and height:
            return int(width), int(height)
        return None

    def is_screen_on(self) -> bool | None:
        try:
            info = self._device.info or {}
        except Exception:  # noqa: BLE001 - 状态读取失败不阻断主流程
            return None
        value = info.get("screenOn")
        return bool(value) if value is not None else None

    def current_package(self) -> str | None:
        try:
            package = (self._device.app_current() or {}).get("package")
        except Exception:  # noqa: BLE001 - 前台包名仅用于恢复判断
            return None
        return str(package) if package else None

    def clipboard_text(self) -> str | None:
        try:
            value = self._device.clipboard
        except Exception:  # noqa: BLE001 - 剪贴板读取失败不影响主流程
            return None
        return str(value) if value else None

    def set_clipboard_text(self, text: str) -> bool:
        self._device.set_clipboard(text)
        return True

    def foreground_intent(self) -> ActivityIntent | None:
        return self._adb.foreground_intent()

    def view_uri(self, package_name: str, uri: str) -> bool:
        return self._adb.view_uri(package_name, uri)


class DeviceController:
    """统一设备操作层：控件树缓存、版本管理、节点点击与批量执行。"""

    def __init__(
        self,
        driver: DeviceDriver,
        screen_size: tuple[int, int] | None = None,
        recovery: RecoveryManager | None = None,
        sleep: Callable[[float], None] = time.sleep,
        read_only: bool = True,
    ) -> None:
        self.driver = driver
        self.recovery = recovery or RecoveryManager()
        self._sleep = sleep
        self._screen_size = screen_size or driver.get_screen_size()
        self._tree: UiTree | None = None
        self._version = 0
        self.read_only = read_only

    @property
    def screen_size(self) -> tuple[int, int] | None:
        return self._screen_size

    def is_screen_on(self) -> bool | None:
        try:
            return self.driver.is_screen_on()
        except Exception:  # noqa: BLE001 - 屏幕状态仅用于暂停判断
            return None

    def current_package(self) -> str | None:
        try:
            return self.driver.current_package()
        except Exception:  # noqa: BLE001 - 前台包名仅用于恢复判断
            return None

    def refresh_tree(self) -> UiTree:
        try:
            xml = self.driver.dump_hierarchy()
        except AdbError as exc:
            raise DeviceError(str(exc)) from exc
        self._version += 1
        tree = parse_ui_tree(xml, page_version=self._version, screen_size=self._screen_size)
        self._tree = tree
        return tree

    def get_ui_tree(self, refresh: bool = True) -> UiTree:
        if refresh or self._tree is None:
            return self.refresh_tree()
        return self._tree

    def get_ui_diff(self) -> UiDiff:
        previous = self._tree
        return diff_ui_trees(previous, self.refresh_tree())

    def invalidate(self) -> None:
        self._tree = None

    def click_node(self, node_id: str, page_version: int | None = None) -> None:
        if page_version is None:
            tree = self.get_ui_tree()
        else:
            tree = self.get_ui_tree(refresh=False)
            if tree.page_version != page_version:
                raise DeviceError(
                    f"stale node reference: version {page_version} != {tree.page_version}"
                )
        node = tree.get(node_id)
        if node is None:
            raise DeviceError(f"node {node_id} not found or stale, please refresh ui tree")
        if self.read_only:
            labels = [node.text, node.description]
            if node.clickable:
                # Some purchase buttons expose only a price on the clickable wrapper.
                for child_id in node.children:
                    child = tree.get(child_id)
                    if child is not None and not child.clickable and not child.children:
                        labels.extend((child.text, child.description))
            forbidden = find_forbidden_action(" ".join(labels))
            if forbidden is not None:
                raise DeviceError(f"只读模式禁止点击包含“{forbidden}”的控件")
        x, y = node.center
        self.driver.click(x, y)

    def click_point(self, x: int, y: int) -> None:
        """按坐标点击，用于 OCR 识别出的商品卡片。"""
        self.driver.click(int(x), int(y))
        self.invalidate()

    def clipboard_text(self) -> str | None:
        try:
            return self.driver.clipboard_text()
        except Exception:  # noqa: BLE001 - 剪贴板仅用于分享链接提取
            return None

    def set_clipboard_text(self, text: str) -> bool:
        try:
            return self.driver.set_clipboard_text(text)
        except Exception:  # noqa: BLE001 - 不支持写入时继续使用变化检测
            return False

    def input_text(self, text: str, *, replace: bool = False) -> None:
        try:
            if replace:
                self.driver.replace_text(text)
            else:
                self.driver.input_text(text)
        except AdbError as exc:
            raise DeviceError(str(exc)) from exc

    def scroll(self, direction: str = "up", scale: float = 0.8) -> None:
        if self._screen_size is None:
            raise DeviceError("screen size unknown, cannot scroll")
        width, height = self._screen_size
        distance = 0.5 * scale
        if direction == "up":
            x1, y1 = width // 2, int(height * 0.8)
            x2, y2 = width // 2, int(height * (0.8 - distance))
        elif direction == "down":
            x1, y1 = width // 2, int(height * 0.3)
            x2, y2 = width // 2, int(height * (0.3 + distance))
        elif direction == "left":
            x1, y1 = int(width * 0.8), height // 2
            x2, y2 = int(width * (0.8 - distance)), height // 2
        elif direction == "right":
            x1, y1 = int(width * 0.2), height // 2
            x2, y2 = int(width * (0.2 + distance)), height // 2
        else:
            raise DeviceError(f"unsupported scroll direction: {direction}")
        self.driver.swipe(x1, y1, x2, y2, 300)

    def back(self) -> None:
        self.driver.press_back()

    def press_enter(self) -> None:
        self.driver.press_enter()
        self.invalidate()

    def launch_app(self, package_name: str) -> None:
        try:
            self.driver.app_start(package_name)
        except AdbError as exc:
            raise DeviceError(str(exc)) from exc

    def foreground_intent(self) -> ActivityIntent | None:
        try:
            return self.driver.foreground_intent()
        except AdbError:
            return None

    def view_uri(self, package_name: str, uri: str) -> bool:
        self.invalidate()
        return self.driver.view_uri(package_name, uri)

    def screenshot(
        self,
        path: str | None = None,
        region: tuple[int, int, int, int] | None = None,
    ) -> bytes:
        data = self.driver.screenshot(path)
        if region is None:
            return data
        return crop_png(data, region) or data

    def wait_for(
        self,
        selector: Selector | tuple[Selector, ...],
        timeout: float = 10.0,
        interval: float = 0.5,
    ) -> UiNode | None:
        deadline = time.monotonic() + timeout
        selectors = (selector,) if isinstance(selector, Selector) else selector
        while True:
            tree = self.get_ui_tree(refresh=True)
            for candidate in selectors:
                node = tree.find(candidate)
                if node is not None:
                    return node
            if time.monotonic() >= deadline:
                return None
            self._sleep(interval)

    def batch_execute(
        self, actions: list[Action], stop_on_error: bool = True
    ) -> list[ActionResult]:
        results: list[ActionResult] = []
        mutating = {
            ActionType.CLICK,
            ActionType.INPUT,
            ActionType.SCROLL,
            ActionType.BACK,
            ActionType.LAUNCH_APP,
        }
        for index, action in enumerate(actions):
            try:
                if action.type is ActionType.CLICK:
                    if not action.node_id:
                        raise DeviceError("click action requires node_id")
                    self.click_node(action.node_id)
                elif action.type is ActionType.INPUT:
                    self.input_text(action.text or "")
                elif action.type is ActionType.SCROLL:
                    self.scroll(action.direction or "up")
                elif action.type is ActionType.BACK:
                    self.back()
                elif action.type is ActionType.WAIT:
                    if action.text:
                        self.wait_for(Selector(text=action.text), timeout=action.timeout)
                    else:
                        self._sleep(action.timeout)
                elif action.type is ActionType.LAUNCH_APP:
                    if not action.package:
                        raise DeviceError("launch_app action requires package")
                    self.launch_app(action.package)
                elif action.type is ActionType.SCREENSHOT:
                    self.screenshot()
                results.append(ActionResult(index=index, type=action.type, ok=True))
                if action.type in mutating:
                    self.invalidate()
            except Exception as exc:  # noqa: BLE001 - 批量执行需要逐条返回错误
                logger.warning("batch action %s failed: %s", index, exc)
                results.append(
                    ActionResult(index=index, type=action.type, ok=False, message=str(exc))
                )
                if stop_on_error:
                    break
        return results
