from __future__ import annotations

from pathlib import Path

from core.device import DeviceDriver

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text("utf-8")


class FakeDriver(DeviceDriver):
    """测试用设备驱动：返回固定控件树并记录操作。"""

    def __init__(self, xml: str, screen_size: tuple[int, int] = (1080, 2400)) -> None:
        self.xml = xml
        self.screen_size = screen_size
        self.on_swipe = None
        self.clicks: list[tuple[int, int]] = []
        self.inputs: list[str] = []
        self.swipes: list[tuple[int, int, int, int]] = []
        self.packages: list[str] = []
        self.back_count = 0

    def dump_hierarchy(self) -> str:
        return self.xml

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))

    def input_text(self, text: str) -> None:
        self.inputs.append(text)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        self.swipes.append((x1, y1, x2, y2))
        if self.on_swipe is not None:
            self.on_swipe(self)

    def press_back(self) -> None:
        self.back_count += 1

    def app_start(self, package_name: str) -> None:
        self.packages.append(package_name)

    def screenshot(self, path: str | None = None) -> bytes:
        return b"fake-png"

    def get_screen_size(self) -> tuple[int, int] | None:
        return self.screen_size
