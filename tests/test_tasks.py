import threading

import pytest

from jobtool.services.contracts import TaskCancelled
from jobtool.services.tasks import TaskAlreadyRunning, TaskCoordinator, TaskOutcome, TaskState


def test_task_reports_progress_and_succeeds():
    coordinator = TaskCoordinator()
    events = []

    def work(context):
        events.append(context.report_progress("work", 1, 2))
        return "done"

    result = coordinator.run("sample", work, events.append)
    assert result.state is TaskState.SUCCEEDED
    assert result.value == "done"
    assert coordinator.current.state is TaskState.SUCCEEDED
    assert coordinator.last_result == result
    assert len(events) == 2


def test_failure_cleans_active_state():
    coordinator = TaskCoordinator()
    result = coordinator.run("failure", lambda _ctx: (_ for _ in ()).throw(ValueError("bad")))
    assert result.state is TaskState.FAILED
    assert result.error_type == "ValueError"
    assert result.error_message == "bad"
    assert not coordinator.is_active


@pytest.mark.parametrize("state", [TaskState.CANCELLED, TaskState.FAILED, TaskState.SUCCEEDED])
def test_terminal_outcome_preserves_value_and_silent_read_does_not_replace_it(state):
    coordinator = TaskCoordinator()
    partial = {"usage": 12, "processed": 1}
    result = coordinator.run("screening", lambda _: TaskOutcome(state, partial, "Failure" if state is TaskState.FAILED else None))
    assert result.state is state and result.value is partial
    assert coordinator.current.state is state and coordinator.last_result is result
    assert coordinator.run("refresh", lambda _: 5, retain_result=False).value == 5
    assert coordinator.current.state is state and coordinator.last_result is result
    assert not coordinator.is_active


def test_cooperative_cancel_and_second_task_rejection():
    coordinator = TaskCoordinator()
    started = threading.Event()
    release = threading.Event()
    outcomes = []

    def work(context):
        started.set()
        release.wait(2)
        context.raise_if_cancelled()

    thread = threading.Thread(target=lambda: outcomes.append(coordinator.run("blocking", work)))
    thread.start()
    assert started.wait(1)
    assert coordinator.is_active
    with pytest.raises(TaskAlreadyRunning):
        coordinator.run("overlap", lambda _ctx: None)
    snapshot = coordinator.current
    assert coordinator.request_cancellation(snapshot.task_id)
    release.set()
    thread.join(2)
    assert not thread.is_alive()
    assert outcomes[0].state is TaskState.CANCELLED
    assert not coordinator.is_active


def test_task_cancelled_exception_is_structured():
    coordinator = TaskCoordinator()
    result = coordinator.run("cancel", lambda _ctx: (_ for _ in ()).throw(TaskCancelled("stop")))
    assert result.state is TaskState.CANCELLED


def test_external_process_reserves_the_same_single_task_gate():
    coordinator = TaskCoordinator()
    task_id = coordinator.reserve_external("child process")
    assert coordinator.is_active
    with pytest.raises(TaskAlreadyRunning):
        coordinator.run("overlap", lambda _ctx: None)
    assert coordinator.request_cancellation(task_id)
    result = coordinator.finish_external(task_id, TaskState.CANCELLED)
    assert result.state is TaskState.CANCELLED
    assert not coordinator.is_active
