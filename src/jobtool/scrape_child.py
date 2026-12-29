"""JSONL child entry point for isolated Selenium scraping."""
from __future__ import annotations

import json
import sys
import threading
from dataclasses import asdict
from pathlib import Path

from .integrations.linkedin import LinkedInBrowserSession
from .services.contracts import TaskContext
from .services.job_domain import SQLiteJobDomainService, ScrapeRunStatus
from .services.scraping import ScrapingSummary, SearchDefinition
from .services.scraping_engine import ScrapingEngine
from .services.jsonl_protocol import validate_jsonl_message


def _wire(value):
    if hasattr(value, "value"):
        return value.value
    raise TypeError(f"Not JSON serializable: {type(value).__name__}")


def run_child(source_in=None, source_out=None) -> int:
    parent_pipe = source_in is None
    source_in = source_in or sys.stdin
    source_out = source_out or sys.stdout
    summary = ScrapingSummary()
    lock = threading.Lock()

    def send(message):
        with lock:
            source_out.write(json.dumps(message, ensure_ascii=False, default=_wire) + "\n")
            source_out.flush()

    try:
        request = validate_jsonl_message(source_in.readline())
        if request.get("type") != "start":
            raise ValueError("First child input message must be a start request")
        database_path = Path(request["database_path"])
        profile_dir = Path(request["profile_dir"])
        run_id = request["run_id"]
        searches = tuple(SearchDefinition(**item) for item in request["searches"])
        if not searches:
            raise ValueError("At least one search is required")
        summary = ScrapingSummary(searches_selected=len(searches))
        cancellation = threading.Event()
        cancel_request_id = {"value": None}

        def listen_for_cancel():
            for line in source_in:
                try:
                    message = validate_jsonl_message(line)
                    if message.get("type") == "cancel_request":
                        cancel_request_id["value"] = cancel_request_id["value"] or message["request_id"]
                        cancellation.set()
                except Exception as exc:
                    print(f"Ignoring invalid stdin protocol message: {exc}", file=sys.stderr, flush=True)

            if parent_pipe:
                cancellation.set()  # Parent exited; stop and attempt cleanup.

        reader = threading.Thread(target=listen_for_cancel, name="scrape-cancel-reader", daemon=True)
        reader.start()
        domain = SQLiteJobDomainService(database_path)
        if domain.get_scrape_run(run_id) is None:
            raise ValueError("Parent-created scrape run does not exist")

        def progress(event):
            send({"type": "progress", "stage": event.stage, "current": event.current,
                  "total": event.total, "message": event.message,
                  "search_name": event.search_name,
                  **{field: getattr(event, field) for field in
                     ("jobs_discovered", "new_jobs", "updated_jobs", "unchanged_jobs",
                      "repeated_observations") if getattr(event, field) is not None}})

        def status(value):
            status_value = "login_required" if value == "login_waiting" else value
            if status_value in {"login_required", "login_resumed", "browser_started", "results_loading"}:
                send({"type": "status", "status": status_value,
                      "message": "Complete sign-in in the visible Chrome window" if status_value == "login_required" else None})

        engine = ScrapingEngine(session_factory=lambda: LinkedInBrowserSession(
            profile_dir=profile_dir, cancellation_check=cancellation.is_set,
            status_callback=status))
        with _redirect_stdout_to_stderr():
            result = engine.run(searches, run_id=run_id,
                                context=TaskContext(cancellation_check=cancellation.is_set),
                                domain=domain,
                                progress=progress,
                                issue_callback=lambda issue: send({"type": "issue", "issue": asdict(issue)}))
        summary = result.summary
        if result.status is ScrapeRunStatus.CANCELLED:
            send({"type": "cancelled", "request_id": cancel_request_id["value"],
                  "message": "Browser cleanup was attempted",
                  "summary": asdict(summary)})
            return 0
        if result.status is ScrapeRunStatus.FAILED:
            send({"type": "failed", "error": {"type": result.error_type or "ScrapingError",
                                                   "message": result.error_message or "Scrape failed"},
                  "summary": asdict(summary)})
            return 1
        send({"type": "succeeded", "result": {"summary": asdict(summary)}})
        return 0
    except Exception as exc:
        print(f"Scrape child failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        try:
            send({"type": "failed", "error": {"type": type(exc).__name__, "message": str(exc) or type(exc).__name__},
                  "summary": asdict(summary)})
        except Exception:
            pass
        return 1


class _redirect_stdout_to_stderr:
    def __enter__(self):
        self.original = sys.stdout
        sys.stdout = sys.stderr

    def __exit__(self, *_):
        sys.stdout = self.original


def main():
    from .workspace_lock import WorkspaceLock, WorkspaceBusy
    # Frozen console worker retains real redirected standard streams.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    try:
        with WorkspaceLock(worker=True):
            return run_child()
    except WorkspaceBusy as exc:
        # The supervisor still receives a terminal protocol message when the
        # process cannot acquire or authenticate the cooperative workspace lock.
        print(json.dumps({'type': 'failed', 'error': {'type': 'WorkspaceBusy', 'message': str(exc)},
                          'summary': asdict(ScrapingSummary())}, default=_wire), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
