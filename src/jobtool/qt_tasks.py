"""Thin Qt worker around the GUI-independent backend task coordinator."""
from __future__ import annotations

from typing import Generic, TypeVar
from threading import Event
from dataclasses import dataclass, field
from typing import Callable
from hashlib import sha256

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


class QueuePlanChanged(ValueError):
    """An approved plan is no longer applicable; fresh approval is needed."""


@dataclass(eq=False)
class QueuedExecution:
    title: str
    mode: str
    database_generation: int
    work: Callable | None = field(repr=False)
    done: Callable | None = field(default=None, repr=False)
    detail_callback: Callable | None = field(default=None, repr=False)
    application_id: int | None = None
    job_ids: frozenset[int] = frozenset()
    kind: str = "application"
    status: str = "Queued"
    reason: str = ""
    result_callback: Callable | None = field(default=None, repr=False)
    external_start: Callable | None = field(default=None, repr=False)


def job_snapshot_guard(database, ids, *, matching=False):
    """Fingerprint canonical bulk snapshots without retaining vacancy text."""
    if matching:
        from .services.matching import MatchingService
        rows=MatchingService(database).list_job_views(tuple(ids),allow_missing=True)
        values=tuple((row.job.snapshot,row.job.state,row.state) for row in rows)
    else:
        from .data import connect
        from .services.screening import ScreeningService
        with connect(database,require_existing=True) as db:
            db.execute("BEGIN")
            rows=ScreeningService.read_job_views(db,tuple(ids))
        values=tuple((row.snapshot,row.state) for row in rows)
    return sha256(repr(values).encode("utf-8")).hexdigest()


class ReviewQueue:
    """Serial, session-only authorised work and unapproved follow-up reviews."""
    def __init__(self):
        self.items = []
        self.running = None
        self.history = []

    def add(self, item):
        rows = self.items + ([self.running] if self.running else [])
        if any(item.application_id is not None and row.application_id == item.application_id
               for row in rows):
            return False
        if isinstance(item, QueuedExecution) and item.application_id is None and any(
                isinstance(row, QueuedExecution) and row.kind == item.kind and
                (not item.job_ids or not row.job_ids or item.job_ids & row.job_ids) for row in rows):
            return False
        self.items.append(item)
        return True

    def cancel(self, item):
        if item in self.items:
            self.items.remove(item)
            if isinstance(item, QueuedExecution): self._retain(item, "Cancelled")

    def next(self):
        return next((row for row in self.items if isinstance(row, QueuedReview)), None)

    def move(self, item, offset):
        if item not in self.items:return
        index=self.items.index(item); target=index+offset
        if 0 <= target < len(self.items):
            self.items[index],self.items[target]=self.items[target],self.items[index]

    def start_next(self):
        if self.running:return None
        item=next((row for row in self.items if isinstance(row, QueuedExecution)),None)
        if item:
            self.items.remove(item); self.running=item; item.status="Running"
        return item

    def finish(self, status, reason=""):
        if self.running:
            item,self.running=self.running,None
            self._retain(item,status,reason)

    def _retain(self,item,status,reason=""):
        item.status=status;item.reason=reason
        # Terminal records retain labels only, not private plans or callbacks.
        item.work=item.done=item.detail_callback=item.result_callback=item.external_start=None
        self.history.append(item)
        del self.history[:-50]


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
