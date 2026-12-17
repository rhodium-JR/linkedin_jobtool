import os
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from jobtool.qt_tasks import TaskWorker
from jobtool.services.tasks import TaskCoordinator, TaskState


def test_qt_worker_delivers_progress_and_structured_result():
    app = QApplication.instance() or QApplication([])
    coordinator = TaskCoordinator()
    worker = TaskWorker(coordinator, "qt sample", lambda context: context.report_progress("stage", 1, 1) and 7)
    progress = []
    completed = []
    loop = QEventLoop()
    worker.progress.connect(progress.append)
    worker.completed.connect(lambda _worker, result: (completed.append(result), loop.quit()))
    worker.start()
    QTimer.singleShot(3000, loop.quit)
    loop.exec()
    worker.wait()
    assert progress and progress[0].stage == "stage"
    assert completed and completed[0].state is TaskState.SUCCEEDED
    assert completed[0].value == 7
    assert not coordinator.is_active
