from __future__ import annotations

from collections.abc import Callable

from core.action import Action
from core.device import AdbDriver, DeviceController, DeviceError, Uiautomator2Driver
from core.selector import Selector


def build_controller(
    driver: str = "adb",
    serial: str | None = None,
    reconnect_attempts: int = 1,
    read_only: bool = True,
) -> DeviceController:
    if driver == "uiautomator2":
        return DeviceController(Uiautomator2Driver(serial=serial), read_only=read_only)
    return DeviceController(
        AdbDriver(serial=serial, reconnect_attempts=reconnect_attempts),
        read_only=read_only,
    )


def _lazy_controller(factory: Callable[[], DeviceController]) -> Callable[[], DeviceController]:
    holder: dict[str, DeviceController] = {}

    def get() -> DeviceController:
        if "controller" not in holder:
            holder["controller"] = factory()
        return holder["controller"]

    return get


def tool_specs(
    controller_factory: Callable[[], DeviceController],
    allowed_packages: list[str] | None = None,
) -> list[dict]:
    """设备级 MCP 工具，对应 README 9.1。"""
    get_controller = _lazy_controller(controller_factory)

    def list_devices(_: dict) -> list[dict]:
        return AdbDriver.list_devices()

    def launch_app(arguments: dict) -> dict:
        package = arguments.get("packageName")
        if not package:
            raise DeviceError("packageName is required")
        if allowed_packages and package not in allowed_packages:
            raise DeviceError(f"package {package} is not in the allowed list")
        get_controller().launch_app(package)
        return {"ok": True, "package": package}

    def get_ui_tree(arguments: dict) -> dict:
        refresh = bool(arguments.get("refresh", True))
        return get_controller().get_ui_tree(refresh=refresh).to_compact()

    def get_ui_diff(_: dict) -> dict:
        return get_controller().get_ui_diff().to_compact()

    def click(arguments: dict) -> dict:
        node_id = arguments.get("nodeId")
        if not node_id:
            raise DeviceError("nodeId is required")
        page_version = arguments.get("pageVersion")
        if page_version is not None:
            try:
                page_version = int(page_version)
            except (TypeError, ValueError) as exc:
                raise DeviceError("pageVersion must be an integer") from exc
        get_controller().click_node(node_id, page_version=page_version)
        return {"ok": True, "nodeId": node_id}

    def input_text(arguments: dict) -> dict:
        text = arguments.get("text")
        if text is None:
            raise DeviceError("text is required")
        get_controller().input_text(str(text))
        return {"ok": True}

    def scroll(arguments: dict) -> dict:
        direction = arguments.get("direction", "up")
        get_controller().scroll(direction)
        return {"ok": True, "direction": direction}

    def back(_: dict) -> dict:
        get_controller().back()
        return {"ok": True}

    def wait_for(arguments: dict) -> dict:
        selector = Selector.model_validate(arguments.get("selector") or {})
        timeout = float(arguments.get("timeout", 10))
        node = get_controller().wait_for(selector, timeout=timeout)
        return {"found": node is not None, "node": node.to_dict() if node else None}

    def screenshot(arguments: dict) -> dict:
        region = arguments.get("region")
        box: tuple[int, int, int, int] | None = None
        if region is not None:
            if not isinstance(region, dict):
                raise DeviceError("region must be an object with x, y, width, height")
            try:
                x = int(region["x"])
                y = int(region["y"])
                width = int(region["width"])
                height = int(region["height"])
            except (KeyError, TypeError, ValueError) as exc:
                raise DeviceError("region requires x, y, width, height") from exc
            if width <= 0 or height <= 0:
                raise DeviceError("region width and height must be positive")
            box = (x, y, x + width, y + height)
        data = get_controller().screenshot(arguments.get("path"), region=box)
        return {"ok": True, "bytes": len(data)}

    def batch_execute(arguments: dict) -> dict:
        raw_actions = arguments.get("actions") or []
        actions = [Action.model_validate(action) for action in raw_actions]
        results = get_controller().batch_execute(actions)
        return {"results": [result.model_dump(mode="json") for result in results]}

    return [
        {
            "name": "listDevices",
            "description": "列出已连接的 Android 设备",
            "inputSchema": {"type": "object", "properties": {}},
            "handler": list_devices,
        },
        {
            "name": "launchApp",
            "description": "启动白名单内的 App",
            "inputSchema": {
                "type": "object",
                "properties": {"packageName": {"type": "string"}},
                "required": ["packageName"],
            },
            "handler": launch_app,
        },
        {
            "name": "getUiTree",
            "description": "获取裁剪后的结构化控件树",
            "inputSchema": {
                "type": "object",
                "properties": {"refresh": {"type": "boolean"}},
            },
            "handler": get_ui_tree,
        },
        {
            "name": "getUiDiff",
            "description": "获取相对上一次快照的增量控件数据",
            "inputSchema": {"type": "object", "properties": {}},
            "handler": get_ui_diff,
        },
        {
            "name": "click",
            "description": "点击控件树中的节点短 ID，建议回传 pageVersion 防止过期引用",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "nodeId": {"type": "string"},
                    "pageVersion": {"type": "integer"},
                },
                "required": ["nodeId"],
            },
            "handler": click,
        },
        {
            "name": "input",
            "description": "向当前输入框输入文本",
            "inputSchema": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
            "handler": input_text,
        },
        {
            "name": "scroll",
            "description": "按方向滚动页面",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "direction": {"type": "string", "enum": ["up", "down", "left", "right"]}
                },
            },
            "handler": scroll,
        },
        {
            "name": "back",
            "description": "返回上一页",
            "inputSchema": {"type": "object", "properties": {}},
            "handler": back,
        },
        {
            "name": "waitFor",
            "description": "等待指定控件出现",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "selector": {"type": "object"},
                    "timeout": {"type": "number"},
                },
                "required": ["selector"],
            },
            "handler": wait_for,
        },
        {
            "name": "screenshot",
            "description": "截取屏幕，可按 region 裁剪，默认仅返回字节数",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "region": {"type": "object"},
                },
            },
            "handler": screenshot,
        },
        {
            "name": "batchExecute",
            "description": "一次调用执行多个连续操作",
            "inputSchema": {
                "type": "object",
                "properties": {"actions": {"type": "array"}},
                "required": ["actions"],
            },
            "handler": batch_execute,
        },
    ]
