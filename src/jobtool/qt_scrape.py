"""QProcess supervisor and canonical run finalizer for desktop scraping."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from .runtime_paths import frozen, programme_root, scrape_command
from .workspace_lock import WORKER_AUTH_ENV, worker_authorisation
from .services.job_domain import ScrapeRunStatus, SQLiteJobDomainService
from .services.jsonl_protocol import ProtocolError, validate_jsonl_message
from .services.scraping import BrowserCleanupOutcome, ScrapingSummary, SearchDefinition


class ScrapeProcess(QObject):
    message = Signal(object)
    diagnostic = Signal(str)
    completed = Signal(object)

    def __init__(self, database_path: Path, project_root: Path, profile_dir: Path,
                 grace_ms: int = 20_000, command: tuple[str, list[str]] | None = None):
        super().__init__()
        self.database_path = Path(database_path)
        self.project_root = Path(project_root)
        self.profile_dir = Path(profile_dir)
        self.grace_ms = grace_ms
        self.command = command or scrape_command()
        self.process: QProcess | None = None
        self.domain: SQLiteJobDomainService | None = None
        self.run_id: str | None = None
        self.searches: tuple[SearchDefinition, ...] = ()
        self.buffer = bytearray()
        self.stderr_buffer = bytearray()
        self.terminal: dict | None = None
        self.protocol_error: str | None = None
        self.cancel_requested = False
        self.cancel_request_id: str | None = None
        self.started = self.finished_searches = self.failed_searches = 0
        self.warning_count = self.extraction_failures = 0
        self.unresolved_identities = 0
        self._finalized = False
        self._kill_timer = QTimer(self)
        self._kill_timer.setSingleShot(True)
        self._kill_timer.timeout.connect(self._force_kill)
        self._grace_timer = QTimer(self)
        self._grace_timer.setSingleShot(True)
        self._grace_timer.timeout.connect(self._terminate)

    def start(self, searches: tuple[SearchDefinition, ...]) -> str:
        if self.process is not None:
            raise RuntimeError("Scrape process has already been started")
        self.searches = tuple(searches)
        if not self.searches:
            raise ValueError("Select at least one search")
        self.domain = SQLiteJobDomainService(self.database_path)
        self.run_id = self.domain.start_scrape_run(self.searches)
        child = QProcess(self)
        self.process = child
        child.setWorkingDirectory(str(self.project_root))
        env = QProcessEnvironment.systemEnvironment()
        # Never pass a stale or externally supplied worker capability.
        env.remove(WORKER_AUTH_ENV)
        capability = worker_authorisation()
        if capability is not None:
            env.insert(WORKER_AUTH_ENV, capability)
        if not frozen():
            existing = env.value("PYTHONPATH", "")
            src_path = str(programme_root() / "src")
            env.insert("PYTHONPATH", src_path + (os.pathsep + existing if existing else ""))
        env.insert("PYTHONIOENCODING", "utf-8")
        child.setProcessEnvironment(env)
        child.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        child.started.connect(self._send_start_request)
        child.readyReadStandardOutput.connect(self._read_stdout)
        child.readyReadStandardError.connect(self._read_stderr)
        child.errorOccurred.connect(self._process_error)
        child.finished.connect(self._process_finished)
        child.start(self.command[0], self.command[1])
        return self.run_id

    def _send_start_request(self) -> None:
        assert self.process is not None and self.run_id is not None
        request = {"type": "start", "database_path": str(self.database_path),
                   "profile_dir": str(self.profile_dir), "run_id": self.run_id,
                   "searches": [{"name": s.name, "country": s.country, "url": s.url,
                                 "result_limit": s.result_limit} for s in self.searches]}
        self.process.write((json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"))

    def request_cancel(self) -> bool:
        if self.process is None or self.process.state() == QProcess.ProcessState.NotRunning or self.cancel_requested:
            return False
        self.cancel_requested = True
        self.cancel_request_id = uuid4().hex
        request = {"type": "cancel_request", "request_id": self.cancel_request_id, "action": "cancel"}
        self.process.write((json.dumps(request) + "\n").encode("utf-8"))
        self._grace_timer.start(self.grace_ms)
        return True

    def _terminate(self) -> None:
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            self.diagnostic.emit("Cancellation grace period elapsed; requesting process termination.")
            self.process.terminate()
            self._kill_timer.start(1500)

    def _force_kill(self) -> None:
        if self.process and self.process.state() != QProcess.ProcessState.NotRunning:
            self.diagnostic.emit("Graceful process termination did not complete; forcing process stop.")
            self.process.kill()

    def _read_stdout(self) -> None:
        assert self.process is not None
        self.buffer.extend(bytes(self.process.readAllStandardOutput()))
        while b"\n" in self.buffer:
            raw, _, rest = self.buffer.partition(b"\n")
            self.buffer = bytearray(rest)
            if not raw.strip():
                continue
            try:
                message = validate_jsonl_message(bytes(raw))
            except ProtocolError as exc:
                self.protocol_error = str(exc)
                self.diagnostic.emit(f"Invalid child protocol output: {exc}")
                continue
            kind = message["type"]
            if kind in {"succeeded", "failed", "cancelled"}:
                if self.terminal is not None:
                    self.protocol_error = "Child emitted more than one terminal message"
                else:
                    self.terminal = message
                    if kind == "cancelled" and message.get("request_id") != self.cancel_request_id:
                        self.protocol_error = "Cancellation acknowledgement request_id did not match"
            elif kind == "progress":
                if message["stage"] == "search_started":
                    self.started = max(self.started, int(message.get("current") or 0))
                elif message["stage"] == "search_completed":
                    self.finished_searches = max(self.finished_searches, int(message.get("current") or 0))
            elif kind == "issue":
                issue = message["issue"]
                self.warning_count += issue.get("severity") == "warning"
                self.extraction_failures += (issue.get("category") == "extraction"
                                             and issue.get("extraction_failed") is True)
                self.unresolved_identities += issue.get("category") == "identity"
                if issue.get("category") == "search" and issue.get("severity") == "error":
                    self.failed_searches += 1
            self.message.emit(message)

    def _read_stderr(self) -> None:
        assert self.process is not None
        self.stderr_buffer.extend(bytes(self.process.readAllStandardError()))
        while b"\n" in self.stderr_buffer:
            raw, _, rest = self.stderr_buffer.partition(b"\n")
            self.stderr_buffer = bytearray(rest)
            if raw:
                self.diagnostic.emit(raw.decode("utf-8", errors="replace"))

    def _process_error(self, error) -> None:
        if self.process and error == QProcess.ProcessError.FailedToStart:
            self.protocol_error = self.process.errorString()
            self._finalize(exit_code=-1)

    def _process_finished(self, exit_code, exit_status) -> None:
        self._read_stdout()
        self._read_stderr()
        if self.buffer.strip():
            try:
                message = validate_jsonl_message(bytes(self.buffer))
                if message["type"] in {"succeeded", "failed", "cancelled"} and self.terminal is None:
                    self.terminal = message
            except ProtocolError as exc:
                self.protocol_error = str(exc)
        self.buffer.clear()
        self._grace_timer.stop()
        self._kill_timer.stop()
        self._finalize(exit_code=exit_code, crashed=exit_status != QProcess.ExitStatus.NormalExit)

    def _summary(self) -> ScrapingSummary:
        assert self.domain is not None and self.run_id is not None
        run = self.domain.get_scrape_run(self.run_id)
        assert run is not None
        child_summary = {}
        terminal_kind = self.terminal.get("type") if self.terminal else None
        if terminal_kind == "succeeded":
            child_summary = self.terminal.get("result", {}).get("summary", {})
        elif terminal_kind == "failed":
            child_summary = self.terminal.get("summary", {})
        elif terminal_kind == "cancelled":
            child_summary = self.terminal.get("summary", {})
        persisted_observations = len(self.domain.get_observations(run_id=self.run_id))
        unresolved = max(0, int(run["jobs_discovered"]) - persisted_observations)
        self.unresolved_identities = max(self.unresolved_identities, unresolved)
        if child_summary:
            if child_summary["searches_selected"] != len(self.searches):
                self.protocol_error = self.protocol_error or "Child summary selected-search count did not match request"
            persisted_counts = {
                "jobs_discovered": int(run["jobs_discovered"]), "new_jobs": int(run["new_jobs"]),
                "updated_jobs": int(run["updated_jobs"]), "unchanged_jobs": int(run["unchanged_jobs"]),
                "repeated_observations": int(run["repeated_observations"]),
            }
            if any(child_summary.get(name) != value for name, value in persisted_counts.items()):
                self.protocol_error = self.protocol_error or "Child summary persistence counts did not match canonical run"
            started = child_summary["searches_started"]
            completed = child_summary["searches_completed"]
            failed = child_summary["searches_failed"]
            extraction_failures = child_summary["extraction_failures"]
            warnings = child_summary["warnings"]
        else:
            started = min(self.started, len(self.searches))
            completed = min(self.finished_searches, started)
            failed = min(self.failed_searches, started - completed)
            extraction_failures = self.extraction_failures
            warnings = self.warning_count
            if (started != self.started or completed != self.finished_searches
                    or failed != self.failed_searches):
                self.protocol_error = self.protocol_error or "Child search progress counters are inconsistent"
        try:
            cleanup = BrowserCleanupOutcome(child_summary.get(
                "browser_cleanup", BrowserCleanupOutcome.UNKNOWN.value))
        except ValueError:
            cleanup = BrowserCleanupOutcome.UNKNOWN
        if self.protocol_error:
            cleanup = BrowserCleanupOutcome.UNKNOWN
        return ScrapingSummary(
            searches_selected=len(self.searches),
            searches_started=started,
            searches_completed=completed,
            searches_failed=failed,
            jobs_discovered=int(run["jobs_discovered"]), new_jobs=int(run["new_jobs"]),
            updated_jobs=int(run["updated_jobs"]), unchanged_jobs=int(run["unchanged_jobs"]),
            repeated_observations=int(run["repeated_observations"]),
            extraction_failures=extraction_failures,
            warnings=warnings,
            cancellation_requested=self.cancel_requested,
            cancellation_completed=(self.cancel_requested and terminal_kind == "cancelled"
                                    and self.protocol_error is None),
            browser_cleanup=cleanup,
        )

    def _finalize(self, *, exit_code: int, crashed: bool = False) -> None:
        if self._finalized or self.domain is None or self.run_id is None:
            return
        self._finalized = True
        try:
            summary = self._summary()
            if self.protocol_error:
                status = ScrapeRunStatus.CANCELLED if self.cancel_requested else ScrapeRunStatus.FAILED
                message = f"Child protocol failure: {self.protocol_error}"
            elif self.cancel_requested and self.terminal is None:
                status = ScrapeRunStatus.CANCELLED
                message = "Child did not confirm cancellation before the process was stopped"
            elif self.terminal and self.terminal["type"] == "cancelled":
                if self.cancel_requested:
                    status = ScrapeRunStatus.CANCELLED
                    message = None
                else:
                    status = ScrapeRunStatus.FAILED
                    message = "Child acknowledged an unrequested cancellation"
            elif self.terminal and self.terminal["type"] == "failed":
                status = ScrapeRunStatus.FAILED
                error = self.terminal["error"]
                message = error["message"]
            elif (exit_code == 0 and not crashed and self.terminal
                  and self.terminal["type"] == "succeeded"):
                status = ScrapeRunStatus.SUCCEEDED
                message = None
            else:
                status = ScrapeRunStatus.FAILED
                message = ("Child exited without a valid success message" if self.terminal is None
                           else "Child crashed unexpectedly" if crashed else f"Child exited with code {exit_code}")
            error = (self.terminal or {}).get("error", {})
            self.domain.finish_scrape_run(
                self.run_id, status, summary,
                error_type=(error.get("type") if error else "ProcessFailure") if status is ScrapeRunStatus.FAILED else None,
                error_message=message if status is ScrapeRunStatus.FAILED else None,
            )
            self.completed.emit({"run_id": self.run_id, "status": status.value,
                                 "summary": summary, "terminal": self.terminal,
                                 "unresolved_identities": self.unresolved_identities,
                                 "error_message": message, "cleanup_confirmed": summary.browser_cleanup is BrowserCleanupOutcome.SUCCEEDED})
        except Exception as exc:
            self.completed.emit({"run_id": self.run_id, "status": "finalization_error",
                                 "error_message": f"{type(exc).__name__}: {exc}"})
