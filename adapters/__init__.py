from __future__ import annotations

from adapters.ali1688 import Ali1688Adapter
from adapters.base import BaseShoppingAdapter
from adapters.douyin import DouyinAdapter
from adapters.jd import JDAdapter
from adapters.pdd import PDDAdapter
from adapters.taobao import TaobaoAdapter
from adapters.xianyu import XianyuAdapter
from core.device import DeviceController

ADAPTER_REGISTRY: dict[str, type[BaseShoppingAdapter]] = {
    "taobao": TaobaoAdapter,
    "jd": JDAdapter,
    "pdd": PDDAdapter,
    "xianyu": XianyuAdapter,
    "douyin": DouyinAdapter,
    "1688": Ali1688Adapter,
}


def build_adapter(platform: str, device: DeviceController) -> BaseShoppingAdapter:
    try:
        adapter_cls = ADAPTER_REGISTRY[platform]
    except KeyError as exc:
        raise ValueError(f"unsupported platform: {platform}") from exc
    return adapter_cls(device)
