from __future__ import annotations

import re
import shlex
import subprocess

_SCREEN_RE = re.compile(r"(\d+)x(\d+)")


class AdbError(RuntimeError):
    pass


class AdbClient:
    """ADB 命令封装，仅负责通信层，不包含业务逻辑。"""

    def __init__(
        self, serial: str | None = None, adb_path: str = "adb", timeout: float = 30.0
    ) -> None:
        self.serial = serial
        self.adb_path = adb_path
        self.timeout = timeout

    def _base_args(self) -> list[str]:
        return ["-s", self.serial] if self.serial else []

    def _run(self, args: list[str], *, timeout: float | None = None, binary: bool = False):
        command = [self.adb_path, *self._base_args(), *args]
        try:
            process = subprocess.run(
                command,
                capture_output=True,
                timeout=timeout if timeout is not None else self.timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise AdbError(f"adb not found: {self.adb_path}") from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"adb timeout: {' '.join(command)}") from exc

        if process.returncode != 0:
            stderr = process.stderr.decode("utf-8", errors="replace").strip()
            raise AdbError(f"adb command failed ({process.returncode}): {stderr or command}")
        if binary:
            return process.stdout
        return process.stdout.decode("utf-8", errors="replace")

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

    def input_text(self, text: str) -> None:
        if any(ord(char) > 127 for char in text):
            raise AdbError("adb input 不支持中文输入，请切换 uiautomator2 驱动")
        escaped = text.replace(" ", "%s")
        self.shell("input", "text", shlex.quote(escaped))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        self.shell(
            "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms)
        )

    def press_back(self) -> None:
        self.shell("input", "keyevent", "4")

    def app_start(self, package_name: str) -> None:
        self.shell(
            "monkey", "-p", package_name, "-c", "android.intent.category.LAUNCHER", "1"
        )

    def get_screen_size(self) -> tuple[int, int] | None:
        output = self.shell("wm", "size")
        matches = _SCREEN_RE.findall(output)
        if not matches:
            return None
        width, height = matches[-1]
        return int(width), int(height)
