from __future__ import annotations

import threading


class TaskInterrupted(RuntimeError):
    """任务被外部请求暂停或取消。"""

    def __init__(self, task_id: str, message: str) -> None:
        super().__init__(message)
        self.task_id = task_id


class TaskPaused(TaskInterrupted):
    def __init__(self, task_id: str) -> None:
        super().__init__(task_id, "任务已暂停，确认后调用 resumeSearch 继续")


class TaskCancelled(TaskInterrupted):
    def __init__(self, task_id: str) -> None:
        super().__init__(task_id, "任务已取消")


class TaskControl:
    """记录暂停/取消请求，检索在页边界与核价循环中检查后退出。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._paused: set[str] = set()
        self._cancelled: set[str] = set()

    def request_pause(self, task_id: str) -> None:
        with self._lock:
            if task_id in self._cancelled:
                raise ValueError(f"task already cancelled: {task_id}")
            self._paused.add(task_id)

    def request_cancel(self, task_id: str) -> None:
        with self._lock:
            self._paused.discard(task_id)
            self._cancelled.add(task_id)

    def is_paused(self, task_id: str) -> bool:
        with self._lock:
            return task_id in self._paused

    def is_cancelled(self, task_id: str) -> bool:
        with self._lock:
            return task_id in self._cancelled

    def clear_pause(self, task_id: str) -> None:
        with self._lock:
            self._paused.discard(task_id)

    def clear(self, task_id: str) -> None:
        with self._lock:
            self._paused.discard(task_id)
            self._cancelled.discard(task_id)
