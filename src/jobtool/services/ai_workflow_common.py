"""Shared terminal status and bounded retry scheduling for AI workflows."""
from dataclasses import dataclass
from enum import Enum
from typing import Callable

from .ai_screening_config import AIRequestSettings
from .ai_provider import AIProviderError
from .contracts import TaskContext


class AIWorkflowStatus(str, Enum):
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    LIMIT_REACHED = "limit_reached"
    FAILED = "failed"


@dataclass(frozen=True)
class AIWorkflowIssue:
    job_id: int | None
    category: str
    message: str


def retry_delay(settings: AIRequestSettings, error: AIProviderError, attempt_index: int) -> float | None:
    """Return bounded retry delay, declining guidance beyond the configured bound."""
    if error.fatal or not error.retryable or attempt_index + 1 >= settings.max_attempts:
        return None
    delay = min(settings.initial_backoff_seconds * (2 ** attempt_index), settings.max_backoff_seconds)
    if error.retry_after is not None:
        if error.retry_after > settings.max_backoff_seconds:
            return None
        delay = max(delay, error.retry_after)
    return delay


def wait_for_retry(seconds: float, context: TaskContext, sleep: Callable[[float], None]) -> bool:
    remaining = seconds
    while remaining > 0:
        if context.cancellation_requested:
            return False
        interval = min(0.1, remaining)
        sleep(interval)
        remaining -= interval
    return not context.cancellation_requested
