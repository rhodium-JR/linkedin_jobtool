"""Thin Qt worker around the GUI-independent backend task coordinator."""
from __future__ import annotations

from typing import Generic, TypeVar

from PySide6.QtCore import QThread, Signal

from .services.tasks import TaskCoordinator, TaskOperation, TaskResult

T = TypeVar("T")


class TaskWorker(QThread, Generic[T]):
    progress = Signal(object)
    completed = Signal(object, object)

    def __init__(self, coordinator: TaskCoordinator, name: str, operation: TaskOperation[T]):
        super().__init__()
        self.coordinator = coordinator
        self.name = name
        self.operation = operation

    def run(self) -> None:
        result: TaskResult[T] | None = None
        try:
            result = self.coordinator.run(self.name, self.operation, self.progress.emit)
        except Exception as exc:
            # Coordinator startup errors (e.g. overlapping work) are represented
            # as a normal failed outcome for the UI, not lost on the worker thread.
            result = TaskResult("", self.name, self._failed_state(), error_type=type(exc).__name__, error_message=str(exc))
        self.completed.emit(self, result)

    @staticmethod
    def _failed_state():
        from .services.tasks import TaskState
        return TaskState.FAILED
