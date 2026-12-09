from __future__ import annotations

from core.recovery import (
    ErrorKind,
    RecoveryExhausted,
    RecoveryManager,
    RetryPolicy,
    classify_error,
)
from core.state import InvalidTransition, TaskStateMachine
from models.task import TaskStatus


def test_valid_state_transitions() -> None:
    machine = TaskStateMachine()
    for status in [
        TaskStatus.LAUNCHING,
        TaskStatus.SEARCHING,
        TaskStatus.COLLECTING,
        TaskStatus.VERIFYING,
        TaskStatus.COMPLETED,
    ]:
        machine.transition(status)

    assert machine.status is TaskStatus.COMPLETED
    assert machine.history[0] is TaskStatus.IDLE


def test_invalid_state_transition_raises() -> None:
    machine = TaskStateMachine()
    try:
        machine.transition(TaskStatus.COMPLETED)
    except InvalidTransition:
        pass
    else:  # pragma: no cover - 明确失败信息
        raise AssertionError("invalid transition should raise")


def test_classify_error() -> None:
    assert classify_error(RuntimeError("adb devices failed")) is ErrorKind.ADB_DISCONNECT
    assert classify_error(RuntimeError("操作超时")) is ErrorKind.TIMEOUT
    assert classify_error(RuntimeError("检测到验证码")) is ErrorKind.MANUAL_REQUIRED
    assert classify_error(RuntimeError("感知失败，需要人工接管")) is ErrorKind.MANUAL_REQUIRED
    assert classify_error(RuntimeError("node not found")) is ErrorKind.NODE_MISSING
    assert classify_error(RuntimeError("unknown")) is ErrorKind.UNKNOWN


def test_recovery_retries_then_succeeds() -> None:
    delays: list[float] = []
    attempts = {"count": 0}

    def flaky() -> str:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise RuntimeError("timeout")
        return "ok"

    manager = RecoveryManager(RetryPolicy(max_attempts=3, base_delay=0.1), sleep=delays.append)

    assert manager.run(flaky) == "ok"
    assert attempts["count"] == 3
    assert delays == [0.1, 0.2]


def test_recovery_exhausted() -> None:
    manager = RecoveryManager(RetryPolicy(max_attempts=2, base_delay=0), sleep=lambda _: None)

    def always_fail() -> None:
        raise RuntimeError("node not found")

    try:
        manager.run(always_fail)
    except RecoveryExhausted as exc:
        assert exc.kind is ErrorKind.NODE_MISSING
        assert exc.attempts == 2
    else:  # pragma: no cover
        raise AssertionError("should exhaust retries")


def test_manual_required_can_restart_after_takeover() -> None:
    machine = TaskStateMachine(TaskStatus.MANUAL_REQUIRED)

    assert machine.transition(TaskStatus.LAUNCHING) is TaskStatus.LAUNCHING
    assert machine.history == [TaskStatus.MANUAL_REQUIRED, TaskStatus.LAUNCHING]


def test_manual_required_is_not_retried() -> None:
    attempts = {"count": 0}
    manager = RecoveryManager(RetryPolicy(max_attempts=5), sleep=lambda _: None)

    def captcha() -> None:
        attempts["count"] += 1
        raise RuntimeError("安全验证")

    try:
        manager.run(captcha)
    except RecoveryExhausted as exc:
        assert exc.kind is ErrorKind.MANUAL_REQUIRED
    assert attempts["count"] == 1
