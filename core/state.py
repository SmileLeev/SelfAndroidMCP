from __future__ import annotations

from models.task import TaskStatus


class InvalidTransition(RuntimeError):
    pass


# 状态机允许的流转，对应 README 13.1
_ALLOWED: dict[TaskStatus, set[TaskStatus]] = {
    TaskStatus.IDLE: {TaskStatus.LAUNCHING, TaskStatus.CANCELLED, TaskStatus.FAILED},
    TaskStatus.LAUNCHING: {
        TaskStatus.SEARCHING,
        TaskStatus.RECOVERING,
        TaskStatus.PAUSED,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.SEARCHING: {
        TaskStatus.COLLECTING,
        TaskStatus.RECOVERING,
        TaskStatus.PAUSED,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.COLLECTING: {
        TaskStatus.COLLECTING,
        TaskStatus.VERIFYING,
        TaskStatus.RECOVERING,
        TaskStatus.PAUSED,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.VERIFYING: {
        TaskStatus.COMPLETED,
        TaskStatus.COLLECTING,
        TaskStatus.RECOVERING,
        TaskStatus.PAUSED,
        TaskStatus.MANUAL_REQUIRED,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.RECOVERING: {
        TaskStatus.LAUNCHING,
        TaskStatus.SEARCHING,
        TaskStatus.COLLECTING,
        TaskStatus.VERIFYING,
        TaskStatus.PAUSED,
        TaskStatus.MANUAL_REQUIRED,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.PAUSED: {
        TaskStatus.LAUNCHING,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.MANUAL_REQUIRED: {
        TaskStatus.LAUNCHING,
        TaskStatus.RECOVERING,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.COMPLETED: set(),
    TaskStatus.FAILED: set(),
    TaskStatus.CANCELLED: set(),
}


class TaskStateMachine:
    """任务状态机，禁止非法跳转，保留流转历史用于恢复与审计。"""

    def __init__(self, status: TaskStatus = TaskStatus.IDLE) -> None:
        self._status = status
        self.history: list[TaskStatus] = [status]

    @property
    def status(self) -> TaskStatus:
        return self._status

    def can(self, target: TaskStatus) -> bool:
        return target in _ALLOWED[self._status]

    def transition(self, target: TaskStatus) -> TaskStatus:
        if not self.can(target):
            raise InvalidTransition(f"cannot transition {self._status.value} -> {target.value}")
        self._status = target
        self.history.append(target)
        return target

    def reset(self) -> None:
        self._status = TaskStatus.IDLE
        self.history = [TaskStatus.IDLE]
