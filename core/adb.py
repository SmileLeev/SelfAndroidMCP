from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import dataclass

_SCREEN_RE = re.compile(r"(\d+)x(\d+)")
_DISCONNECT_HINTS = (
    "device offline",
    "device not found",
    "no devices",
    "cannot connect",
    "connection reset",
)


class AdbError(RuntimeError):
    pass


@dataclass(frozen=True)
class ActivityIntent:
    record: str
    package: str
    activity: str
    uri: str | None = None


_ACTIVITY_RECORD = r"ActivityRecord\{(\w+)\s+u\d+\s+([^/\s]+)/([^\s}]+)"


def parse_foreground_intent(output: str) -> ActivityIntent | None:
    resumed = re.search(r"topResumedActivity=" + _ACTIVITY_RECORD, output)
    if resumed is None:
        resumed = re.search(r"mResumedActivity:\s*" + _ACTIVITY_RECORD, output)
    if resumed is None:
        return None
    record, package, activity = resumed.groups()
    for block in re.split(r"(?m)^\s*\* Hist\s+#\d+:\s*", output)[1:]:
        entry = re.match(_ACTIVITY_RECORD, block)
        if entry is not None and entry.groups() == resumed.groups():
            intent = re.search(r"(?m)^\s*Intent \{[^\n}]*?\bdat=([^\s}]+)", block)
            return ActivityIntent(record, package, activity, intent[1] if intent else None)
    return ActivityIntent(record, package, activity)


class AdbClient:
    """ADB 命令封装，仅负责通信层，不包含业务逻辑。"""

    def __init__(
        self,
        serial: str | None = None,
        adb_path: str = "adb",
        timeout: float = 30.0,
        reconnect_attempts: int = 1,
    ) -> None:
        self.serial = serial
        self.adb_path = adb_path
        self.timeout = timeout
        self.reconnect_attempts = reconnect_attempts

    def _base_args(self) -> list[str]:
        return ["-s", self.serial] if self.serial else []

    def _execute(self, command: list[str], timeout: float):
        return subprocess.run(command, capture_output=True, timeout=timeout, check=False)

    def _run(
        self,
        args: list[str],
        *,
        timeout: float | None = None,
        binary: bool = False,
        allow_reconnect: bool = True,
    ):
        command = [self.adb_path, *self._base_args(), *args]
        try:
            process = self._execute(
                command, timeout if timeout is not None else self.timeout
            )
        except FileNotFoundError as exc:
            raise AdbError(f"adb not found: {self.adb_path}") from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"adb timeout: {' '.join(command)}") from exc

        if process.returncode != 0:
            stderr = process.stderr.decode("utf-8", errors="replace").strip()
            if allow_reconnect and self._is_disconnected(stderr):
                for _ in range(max(0, self.reconnect_attempts)):
                    if self.reconnect():
                        return self._run(
                            args,
                            timeout=timeout,
                            binary=binary,
                            allow_reconnect=False,
                        )
            raise AdbError(
                f"adb command failed ({process.returncode}): {stderr or command}"
            )
        if binary:
            return process.stdout
        return process.stdout.decode("utf-8", errors="replace")

    @staticmethod
    def _is_disconnected(message: str) -> bool:
        lowered = message.lower()
        return any(hint in lowered for hint in _DISCONNECT_HINTS)

    def reconnect(self) -> bool:
        """断开后执行有限次数重连，并确认设备重新在线。"""
        command = [self.adb_path]
        if self.serial:
            command.extend(["-s", self.serial])
        command.append("reconnect")
        try:
            subprocess.run(command, capture_output=True, timeout=10, check=False)
            devices = self.list_devices(self.adb_path)
        except (FileNotFoundError, subprocess.TimeoutExpired, AdbError):
            return False
        if self.serial:
            return any(
                device["serial"] == self.serial and device["state"] == "device"
                for device in devices
            )
        return any(device["state"] == "device" for device in devices)

    @staticmethod
    def list_devices(adb_path: str = "adb") -> list[dict[str, str]]:
        try:
            process = subprocess.run(
                [adb_path, "devices"], capture_output=True, timeout=10, check=False
            )
        except FileNotFoundError as exc:
            raise AdbError(f"adb not found: {adb_path}") from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError("adb devices timeout") from exc

        devices: list[dict[str, str]] = []
        for line in process.stdout.decode("utf-8", errors="replace").splitlines()[1:]:
            line = line.strip()
            if not line or "\t" not in line:
                continue
            serial, state = line.split("\t", 1)
            devices.append({"serial": serial.strip(), "state": state.strip()})
        return devices

    def shell(self, *args: str) -> str:
        return self._run(["shell", *args])

    def dump_hierarchy(self) -> str:
        remote = "/sdcard/window_dump.xml"
        self.shell("uiautomator", "dump", remote)
        xml = self._run(["exec-out", "cat", remote], binary=True).decode(
            "utf-8", errors="replace"
        )
        if not xml.lstrip().startswith("<"):
            raise AdbError("failed to dump ui hierarchy")
        return xml

    def screenshot(self, path: str | None = None) -> bytes:
        data = self._run(["exec-out", "screencap", "-p"], binary=True)
        if path:
            with open(path, "wb") as handle:
                handle.write(data)
        return data

    def click(self, x: int, y: int) -> None:
        self.shell("input", "tap", str(x), str(y))

    def input_text(self, text: str, *, replace: bool = False) -> None:
        if any(ord(char) > 127 for char in text):
            raise AdbError("adb input 不支持中文输入，请切换 uiautomator2 驱动")
        if replace:
            self.shell("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_A")
            self.shell("input", "keyevent", "KEYCODE_DEL")
        escaped = text.replace(" ", "%s")
        self.shell("input", "text", shlex.quote(escaped))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        self.shell(
            "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms)
        )

    def press_back(self) -> None:
        self.shell("input", "keyevent", "4")

    def press_enter(self) -> None:
        self.shell("input", "keyevent", "KEYCODE_ENTER")

    def app_start(self, package_name: str) -> None:
        self.shell(
            "monkey", "-p", package_name, "-c", "android.intent.category.LAUNCHER", "1"
        )

    def foreground_intent(self) -> ActivityIntent | None:
        return parse_foreground_intent(self.shell("dumpsys", "activity", "activities"))

    def view_uri(self, package_name: str, uri: str) -> bool:
        try:
            output = self._run(
                ["shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
                 "-d", shlex.quote(uri), "-p", shlex.quote(package_name)],
                timeout=12,
                allow_reconnect=False,
            )
        except AdbError:
            # 错误命令可能包含分享参数，不回传原始链接。
            return False
        return "Status: ok" in output

    def get_screen_size(self) -> tuple[int, int] | None:
        output = self.shell("wm", "size")
        matches = _SCREEN_RE.findall(output)
        if not matches:
            return None
        width, height = matches[-1]
        return int(width), int(height)

    def is_screen_on(self) -> bool | None:
        """通过 dumpsys power 判断亮屏状态，用于锁屏暂停；无法判断返回 None。"""
        try:
            output = self.shell("dumpsys", "power")
        except AdbError:
            return None
        for line in output.splitlines():
            if "mWakefulness=" in line:
                state = line.split("mWakefulness=", 1)[1].split()[0]
                return state in ("Awake", "ON")
            if "Display Power: state=" in line:
                return "state=ON" in line
        return None

    def current_package(self) -> str | None:
        """解析当前前台包名，用于 App 意外退出后的恢复。"""
        try:
            output = self.shell("dumpsys", "window")
        except AdbError:
            return None
        match = re.search(r"mCurrentFocus=.*?([A-Za-z][A-Za-z0-9_.]*)/", output)
        return match.group(1) if match else None
