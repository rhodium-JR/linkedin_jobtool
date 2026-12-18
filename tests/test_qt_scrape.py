from __future__ import annotations

import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from jobtool.data import initialize
from jobtool.qt_scrape import ScrapeProcess
from jobtool.services.job_domain import SQLiteJobDomainService
from jobtool.services.scraping import SearchDefinition


SEARCH = SearchDefinition("Synthetic", "DE", "https://www.linkedin.com/jobs/search/", 2)
SUMMARY = {"searches_selected": 1, "searches_started": 1, "searches_completed": 1,
           "searches_failed": 0, "jobs_discovered": 0, "new_jobs": 0,
           "updated_jobs": 0, "unchanged_jobs": 0, "repeated_observations": 0,
           "extraction_failures": 0, "warnings": 0,
           "cancellation_requested": False, "cancellation_completed": False,
           "browser_cleanup": "succeeded"}


def runner(tmp_path, code, *, grace=500):
    app = QApplication.instance() or QApplication([])
    db = tmp_path / "canonical.sqlite3"
    initialize(db)
    command = (sys.executable, ["-c", code])
    proc = ScrapeProcess(db, tmp_path, tmp_path / "profile", grace_ms=grace, command=command)
    outcomes = []
    diagnostics = []
    proc.completed.connect(outcomes.append)
    proc.diagnostic.connect(diagnostics.append)
    proc.start((SEARCH,))
    loop = QEventLoop()
    proc.completed.connect(loop.quit)
    QTimer.singleShot(6000, loop.quit)
    loop.exec()
    app.processEvents()
    assert outcomes, "child process did not finish in time"
    row = SQLiteJobDomainService(db).get_scrape_run(proc.run_id)
    return outcomes[0], row, proc, diagnostics


def test_qprocess_success_progress_and_stderr(tmp_path):
    terminal = json.dumps({"type": "succeeded", "result": {"summary": SUMMARY}})
    code = ("import sys,json; req=sys.stdin.readline(); "
            "print('synthetic diagnostic',file=sys.stderr,flush=True); "
            f"print(json.dumps({{'type':'progress','stage':'search_started','current':1,'total':1,'search_name':'Synthetic'}}),flush=True); "
            f"print(json.dumps({{'type':'progress','stage':'search_completed','current':1,'total':1,'search_name':'Synthetic'}}),flush=True); "
            f"print({terminal!r},flush=True)")
    outcome, run, proc, diagnostics = runner(tmp_path, code)
    assert outcome["status"] == "succeeded", (outcome, bytes(proc.stderr_buffer), proc.protocol_error)
    assert run["status"] == "succeeded"
    assert proc.started == 1
    assert any("synthetic diagnostic" in line for line in diagnostics)


def test_malformed_and_missing_terminal_output_fail_run(tmp_path):
    for folder, code in (("malformed", "import sys; sys.stdin.readline(); print('not json',flush=True)"),
                         ("missing", "import sys; sys.stdin.readline()")):
        case = tmp_path / folder
        case.mkdir()
        outcome, run, _, _ = runner(case, code)
        assert outcome["status"] == "failed"
        assert run["status"] == "failed" and run["error_message"]


def test_nonzero_exit_overrides_success_message(tmp_path):
    terminal = json.dumps({"type": "succeeded", "result": {"summary": SUMMARY}})
    code = ("import sys; sys.stdin.readline(); "
            f"print({terminal!r},flush=True); "
            "sys.exit(4)")
    outcome, run, _, _ = runner(tmp_path, code)
    assert outcome["status"] == "failed" and run["status"] == "failed"


def test_cancel_request_and_acknowledgement_finalize_cancelled_run(tmp_path):
    summary = {**SUMMARY, "searches_started": 0, "searches_completed": 0,
               "cancellation_requested": True, "cancellation_completed": True}
    code = ("import sys,json; sys.stdin.readline(); cancel=json.loads(sys.stdin.readline()); "
            "print(json.dumps({'type':'cancelled','request_id':cancel['request_id'],'summary':" + repr(summary) + "}),flush=True)")
    app = QApplication.instance() or QApplication([])
    db = tmp_path / "app.sqlite3"
    initialize(db)
    proc = ScrapeProcess(db, tmp_path, tmp_path / "profile", command=(sys.executable, ["-c", code]))
    outcomes = []
    proc.completed.connect(outcomes.append)
    proc.start((SEARCH,))
    loop = QEventLoop()
    proc.completed.connect(loop.quit)
    QTimer.singleShot(100, proc.request_cancel)
    QTimer.singleShot(5000, loop.quit)
    loop.exec()
    assert outcomes and outcomes[0]["status"] == "cancelled"
    run = SQLiteJobDomainService(db).get_scrape_run(proc.run_id)
    assert run["status"] == "cancelled" and run["cancellation_requested"] == 1


def test_invalid_protocol_record_fails_the_run(tmp_path):
    code = 'import sys; sys.stdin.readline(); print("{\\"type\\":\\"surprise\\"}",flush=True)'
    outcome, run, _, _ = runner(tmp_path, code)
    assert outcome["status"] == "failed"
    assert "protocol" in outcome["error_message"].lower()
    assert run["status"] == "failed"


def test_failed_terminal_message_is_recorded(tmp_path):
    failed_summary = {**SUMMARY, "searches_started": 1, "searches_completed": 0, "searches_failed": 1}
    code = ("import sys,json; sys.stdin.readline(); "
            "print(json.dumps({'type':'progress','stage':'search_started','current':1,'total':1}),flush=True); "
            "print(json.dumps({'type':'issue','issue':{'severity':'error','category':'login','message':'synthetic login timeout'}}),flush=True); "
            "print(json.dumps({'type':'failed','error':{'type':'BrowserError','message':'synthetic startup failure'},'summary':" + repr(failed_summary) + "}),flush=True); "
            "sys.exit(1)")
    outcome, run, _, _ = runner(tmp_path, code)
    assert outcome["status"] == "failed"
    assert run["error_type"] == "BrowserError"
    assert run["error_message"] == "synthetic startup failure"
    assert outcome["summary"].searches_failed == 1
    assert run["searches_failed"] == 1


def test_extraction_warnings_and_failures_use_structured_summary(tmp_path):
    summary = {**SUMMARY, "warnings": 3, "extraction_failures": 1}
    issues = [
        {"severity": "warning", "category": "extraction", "message": "No cards", "extraction_failed": False},
        {"severity": "warning", "category": "extraction", "message": "Card failed", "extraction_failed": True},
        {"severity": "warning", "category": "identity", "message": "Unresolved identity"},
        {"severity": "error", "category": "search", "message": "Search warning"},
    ]
    code = ("import sys,json; sys.stdin.readline(); "
            + "\n".join("print(json.dumps({'type':'issue','issue':" + repr(issue) + "}),flush=True)" for issue in issues)
            + "; print(json.dumps({'type':'succeeded','result':{'summary':" + repr(summary) + "}}),flush=True)")
    outcome, run, _, _ = runner(tmp_path, code)
    assert outcome["status"] == "succeeded"
    assert outcome["summary"].extraction_failures == 1
    assert outcome["summary"].warnings == 3
    assert run["extraction_failures"] == 1
    assert run["warnings"] == 3


def test_startup_failure_is_not_reported_as_success(tmp_path):
    app = QApplication.instance() or QApplication([])
    db = tmp_path / "canonical.sqlite3"
    initialize(db)
    proc = ScrapeProcess(db, tmp_path, tmp_path / "profile",
                         command=(str(tmp_path / "missing-executable"), []))
    outcomes = []
    proc.completed.connect(outcomes.append)
    proc.start((SEARCH,))
    loop = QEventLoop()
    proc.completed.connect(loop.quit)
    QTimer.singleShot(5000, loop.quit)
    loop.exec()
    assert outcomes and outcomes[0]["status"] == "failed"
    assert SQLiteJobDomainService(db).get_scrape_run(proc.run_id)["status"] == "failed"


def test_cancellation_grace_timeout_records_unconfirmed_cleanup(tmp_path):
    app = QApplication.instance() or QApplication([])
    db = tmp_path / "canonical.sqlite3"
    initialize(db)
    proc = ScrapeProcess(db, tmp_path, tmp_path / "profile", grace_ms=100,
                         command=(sys.executable, ["-c", "import sys,time; sys.stdin.readline(); time.sleep(20)"]))
    outcomes = []
    proc.completed.connect(outcomes.append)
    proc.start((SEARCH,))
    loop = QEventLoop()
    proc.completed.connect(loop.quit)
    QTimer.singleShot(100, proc.request_cancel)
    QTimer.singleShot(5000, loop.quit)
    loop.exec()
    assert outcomes and outcomes[0]["status"] == "cancelled"
    summary = outcomes[0]["summary"]
    assert summary.cancellation_requested and not summary.cancellation_completed
    assert summary.browser_cleanup.value == "unknown"
    assert SQLiteJobDomainService(db).get_scrape_run(proc.run_id)["status"] == "cancelled"
