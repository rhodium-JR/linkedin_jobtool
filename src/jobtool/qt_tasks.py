"""Thin Qt worker around the GUI-independent backend task coordinator."""
from __future__ import annotations

from typing import Generic, TypeVar
from threading import Event
from dataclasses import dataclass

from PySide6.QtCore import QThread, Signal

from .services.tasks import TaskCoordinator, TaskOperation, TaskResult
from .services.contracts import TaskContext

T = TypeVar("T")


@dataclass(frozen=True)
class QueuedReview:
    application_id: int
    title: str
    mode: str
    database_generation: int


class ReviewQueue:
    """In-memory follow-up reviews, deliberately not paid authorisations."""
    def __init__(self):
        self.items = []

    def add(self, item):
        if any(row.application_id == item.application_id for row in self.items):
            return False
        self.items.append(item)
        return True

    def cancel(self, item):
        if item in self.items:self.items.remove(item)

    def next(self):
        return self.items[0] if self.items else None


class TaskWorker(QThread, Generic[T]):
    progress = Signal(object)
    detail_progress = Signal(object)
    completed = Signal(object, object)

    def __init__(self, coordinator: TaskCoordinator, name: str, operation: TaskOperation[T], *, with_details=False, retain_result=True):
        super().__init__()
        self.coordinator = coordinator
        self.name = name
        self.operation = operation
        self.with_details = with_details
        self.retain_result = retain_result
        self._cancel_requested = Event()

    def request_cancel(self) -> None:
        self._cancel_requested.set()
        self.coordinator.request_cancellation()

    def run(self) -> None:
        result: TaskResult[T] | None = None
        try:
            def operation(base_context):
                if self._cancel_requested.is_set():
                    self.coordinator.request_cancellation()
                context = TaskContext(base_context.progress_callback,
                                      lambda: self._cancel_requested.is_set() or base_context.cancellation_requested)
                if self.with_details:
                    return self.operation(context, self.detail_progress.emit)
                return self.operation(context)

            result = self.coordinator.run(self.name, operation, self.progress.emit, retain_result=self.retain_result)
        except Exception as exc:
            # Coordinator startup errors (e.g. overlapping work) are represented
            # as a normal failed outcome for the UI, not lost on the worker thread.
            result = TaskResult("", self.name, self._failed_state(), error_type=type(exc).__name__, error_message=str(exc))
        self.completed.emit(self, result)

    @staticmethod
    def _failed_state():
        from .services.tasks import TaskState
        return TaskState.FAILED
