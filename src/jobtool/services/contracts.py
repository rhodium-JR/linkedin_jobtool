"""Small GUI-independent contracts for cooperative background services."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


class TaskCancelled(Exception):
    """Raised when a service observes a cancellation request."""


@dataclass(frozen=True)
class ProgressEvent:
    """One progress update; counts are optional when a total is unknown."""

    stage: str
    current: int | None = None
    total: int | None = None
    message: str | None = None

    def __post_init__(self) -> None:
        if not self.stage.strip():
            raise ValueError("Progress stage must not be empty")
        if self.current is not None and self.current < 0:
            raise ValueError("Progress current count must be non-negative")
        if self.total is not None and self.total < 0:
            raise ValueError("Progress total must be non-negative")
        if self.current is not None and self.total is not None and self.current > self.total:
            raise ValueError("Progress current count cannot exceed total")


ProgressCallback = Callable[[ProgressEvent], None]
CancellationCheck = Callable[[], bool]


@dataclass(frozen=True)
class TaskContext:
    """Per-operation progress and cooperative cancellation hooks.

    A context has no global state. With no callback or cancellation predicate,
    progress is a no-op and cancellation remains false.
    """

    progress_callback: ProgressCallback | None = None
    cancellation_check: CancellationCheck | None = None

    def report_progress(
        self,
        stage: str,
        current: int | None = None,
        total: int | None = None,
        message: str | None = None,
    ) -> ProgressEvent:
        event = ProgressEvent(stage, current, total, message)
        if self.progress_callback is not None:
            self.progress_callback(event)
        return event

    @property
    def cancellation_requested(self) -> bool:
        return bool(self.cancellation_check and self.cancellation_check())

    def raise_if_cancelled(self) -> None:
        """Raise at a safe checkpoint when the caller requests cancellation."""
        if self.cancellation_requested:
            raise TaskCancelled("Task cancellation requested")
