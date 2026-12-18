"""Single-active-task backend coordinator, independent of Qt and Tkinter."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from threading import Event, Lock
from typing import Callable, Generic, TypeVar
from uuid import uuid4

from .contracts import ProgressEvent, TaskCancelled, TaskContext

T = TypeVar("T")
TaskOperation = Callable[[TaskContext], T]


class TaskState(str, Enum):
    RUNNING = "running"
    CANCELLATION_REQUESTED = "cancellation_requested"
    SUCCEEDED = "succeeded"
    CANCELLED = "cancelled"
    FAILED = "failed"


class TaskAlreadyRunning(RuntimeError):
    """Raised when another long-running operation already owns the coordinator."""


@dataclass(frozen=True)
class TaskSnapshot:
    task_id: str
    name: str
    state: TaskState
    progress: ProgressEvent | None = None


@dataclass(frozen=True)
class TaskResult(Generic[T]):
    task_id: str
    name: str
    state: TaskState
    value: T | None = None
    error_type: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class TaskOutcome(Generic[T]):
    """A returned terminal outcome that retains a useful partial result."""

    state: TaskState
    value: T
    error_type: str | None = None
    error_message: str | None = None

    def __post_init__(self) -> None:
        if self.state not in {TaskState.SUCCEEDED, TaskState.CANCELLED, TaskState.FAILED}:
            raise ValueError("Task outcome must be terminal")


class TaskCoordinator:
    """Run one operation at a time and retain its last snapshot/result."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._active_id: str | None = None
        self._cancel_event: Event | None = None
        self._snapshot: TaskSnapshot | None = None
        self._last_result: TaskResult[object] | None = None

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active_id is not None

    @property
    def current(self) -> TaskSnapshot | None:
        with self._lock:
            return self._snapshot

    @property
    def last_result(self) -> TaskResult[object] | None:
        with self._lock:
            return self._last_result

    def request_cancellation(self, task_id: str | None = None) -> bool:
        """Set the active task's cooperative cancellation flag, if one exists."""
        with self._lock:
            if self._active_id is None or self._cancel_event is None:
                return False
            if task_id is not None and task_id != self._active_id:
                return False
            self._cancel_event.set()
            assert self._snapshot is not None
            self._snapshot = TaskSnapshot(
                self._snapshot.task_id,
                self._snapshot.name,
                TaskState.CANCELLATION_REQUESTED,
                self._snapshot.progress,
            )
            return True

    def reserve_external(self, name: str) -> str:
        """Reserve the single-task gate for work supervised outside this process."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Task name must not be empty")
        task_id = uuid4().hex
        with self._lock:
            if self._active_id is not None:
                raise TaskAlreadyRunning(f"Task already active: {self._snapshot.name if self._snapshot else self._active_id}")
            self._active_id = task_id
            self._cancel_event = Event()
            self._snapshot = TaskSnapshot(task_id, name, TaskState.RUNNING)
        return task_id

    def report_external_progress(self, task_id: str, event: ProgressEvent) -> bool:
        if not isinstance(event, ProgressEvent):
            raise TypeError("event must be a ProgressEvent")
        with self._lock:
            if self._active_id != task_id or self._snapshot is None:
                return False
            state = TaskState.CANCELLATION_REQUESTED if self._cancel_event and self._cancel_event.is_set() else TaskState.RUNNING
            self._snapshot = TaskSnapshot(task_id, self._snapshot.name, state, event)
            return True

    def finish_external(self, task_id: str, state: TaskState, *, value: object = None,
                        error_type: str | None = None, error_message: str | None = None) -> TaskResult[object]:
        if state not in {TaskState.SUCCEEDED, TaskState.CANCELLED, TaskState.FAILED}:
            raise ValueError("External task must finish in a terminal state")
        with self._lock:
            if self._active_id != task_id or self._snapshot is None:
                raise TaskAlreadyRunning("External task does not own the active task slot")
            name = self._snapshot.name
            result = TaskResult(task_id, name, state, value, error_type, error_message)
            self._snapshot = TaskSnapshot(task_id, name, state, self._snapshot.progress)
            self._last_result = result
            self._active_id = None
            self._cancel_event = None
            return result

    def run(
        self,
        name: str,
        operation: TaskOperation[T],
        progress_callback: Callable[[ProgressEvent], None] | None = None,
        *, retain_result: bool = True,
    ) -> TaskResult[T]:
        """Execute a task synchronously; callers may put this call on a worker."""
        if not name.strip():
            raise ValueError("Task name must not be empty")
        task_id = uuid4().hex
        cancel_event = Event()
        with self._lock:
            if self._active_id is not None:
                raise TaskAlreadyRunning(f"Task already active: {self._snapshot.name if self._snapshot else self._active_id}")
            previous_snapshot = self._snapshot
            self._active_id = task_id
            self._cancel_event = cancel_event
            self._snapshot = TaskSnapshot(task_id, name, TaskState.RUNNING)

        def report(event: ProgressEvent) -> None:
            with self._lock:
                if self._active_id == task_id and self._snapshot is not None:
                    state = (TaskState.CANCELLATION_REQUESTED if cancel_event.is_set()
                             else TaskState.RUNNING)
                    self._snapshot = TaskSnapshot(task_id, name, state, event)
            if progress_callback is not None:
                progress_callback(event)

        context = TaskContext(report, cancel_event.is_set)
        try:
            value = operation(context)
            if isinstance(value, TaskOutcome):
                result: TaskResult[T] = TaskResult(task_id, name, value.state, value.value,
                                                  value.error_type, value.error_message)
            else:
                result = TaskResult(task_id, name, TaskState.SUCCEEDED, value=value)
        except TaskCancelled as exc:
            result = TaskResult(task_id, name, TaskState.CANCELLED, error_type=type(exc).__name__, error_message=str(exc))
        except Exception as exc:
            result = TaskResult(task_id, name, TaskState.FAILED, error_type=type(exc).__name__, error_message=str(exc))
        with self._lock:
            if retain_result:
                self._snapshot = TaskSnapshot(task_id, name, result.state, self._snapshot.progress if self._snapshot else None)
                self._last_result = result  # type: ignore[assignment]
            else:
                self._snapshot = previous_snapshot
            self._active_id = None
            self._cancel_event = None
        return result
