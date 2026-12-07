from __future__ import annotations

from enum import Enum

from pydantic import BaseModel


class ActionType(str, Enum):
    CLICK = "click"
    INPUT = "input"
    SCROLL = "scroll"
    BACK = "back"
    WAIT = "wait"
    LAUNCH_APP = "launch_app"
    SCREENSHOT = "screenshot"


class Action(BaseModel):
    type: ActionType
    node_id: str | None = None
    text: str | None = None
    direction: str | None = None
    package: str | None = None
    timeout: float = 5.0


class ActionResult(BaseModel):
    index: int
    type: ActionType
    ok: bool
    message: str | None = None
