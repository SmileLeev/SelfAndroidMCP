from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class DeviceConfig(BaseModel):
    driver: str = "adb"
    serial: str | None = None
    reconnect_attempts: int = Field(default=1, ge=0, le=5)


class StorageConfig(BaseModel):
    database: str = "data/shopping.db"
    cache_ttl_seconds: int = 300


class SearchConfig(BaseModel):
    limit: int = 50
    max_pages: int = 10
    page_interval: float = 1.0
    verify_sku: bool = True
    verify_limit: int = 10


class LoggingConfig(BaseModel):
    level: str = "INFO"
    file: str | None = "logs/shopping.log"


class PlatformConfig(BaseModel):
    enabled: list[str] = Field(
        default_factory=lambda: ["taobao", "jd", "pdd", "xianyu", "douyin", "1688"]
    )


class PerceptionConfig(BaseModel):
    enabled: bool = False
    ocr_lang: str = "ch"
    # auto：macOS 使用系统 Vision，其他平台使用 PaddleOCR
    ocr_engine: str = "auto"


class SafetyConfig(BaseModel):
    read_only: bool = True
    min_action_interval: float = Field(default=0.2, ge=0.0)
    allowed_packages: list[str] = Field(
        default_factory=lambda: [
            "com.taobao.taobao",
            "com.tmall.wireless",
            "com.jingdong.app.mall",
            "com.xunmeng.pinduoduo",
            "com.taobao.idlefish",
            "com.ss.android.ugc.aweme",
            "com.alibaba.wireless",
        ]
    )


class Config(BaseModel):
    device: DeviceConfig = Field(default_factory=DeviceConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    platforms: PlatformConfig = Field(default_factory=PlatformConfig)
    perception: PerceptionConfig = Field(default_factory=PerceptionConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)


def load_config(path: str | Path | None = None) -> Config:
    """加载配置：显式路径优先，否则 config.yaml + config.local.yaml，最后退回示例配置。"""
    if path is not None:
        return _read_config(Path(path))

    base = Path("config.yaml")
    if not base.is_file():
        base = Path("config.example.yaml")
    data: dict[str, Any] = {}
    if base.is_file():
        data = yaml.safe_load(base.read_text("utf-8")) or {}
    local = Path("config.local.yaml")
    if local.is_file():
        overlay = yaml.safe_load(local.read_text("utf-8")) or {}
        data = {**data, **overlay}
    return Config.model_validate(data)


def _read_config(path: Path) -> Config:
    if not path.is_file():
        return Config()
    data: dict[str, Any] = yaml.safe_load(path.read_text("utf-8")) or {}
    return Config.model_validate(data)
