"""Strict JSON Lines contract shared by scrape child and desktop parent."""
from __future__ import annotations

import json
from typing import Any, Mapping

from .contracts import ProgressEvent


class ProtocolError(ValueError):
    """Raised when a child-process protocol line is malformed or unsupported."""


def validate_jsonl_message(line: str | bytes | Mapping[str, Any]) -> dict[str, Any]:
    """Parse one stdout JSONL record and validate its message-specific fields."""
    if isinstance(line, bytes):
        try:
            line = line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError("Protocol line must be UTF-8") from exc
    if isinstance(line, str):
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ProtocolError(f"Invalid JSONL record: {exc.msg}") from exc
    elif isinstance(line, Mapping):
        message = dict(line)
    else:
        raise ProtocolError("Protocol record must be a JSON object")
    if not isinstance(message, dict):
        raise ProtocolError("Protocol record must be a JSON object")
    kind = message.get("type")
    if kind == "progress":
        count_fields = {"jobs_discovered", "new_jobs", "updated_jobs", "unchanged_jobs", "repeated_observations"}
        _fields(message, required={"type", "stage"}, allowed={"type", "stage", "current", "total", "message", "search_name"} | count_fields)
        if not isinstance(message["stage"], str):
            raise ProtocolError("Progress stage must be a string")
        for field in ("current", "total"):
            value = message.get(field)
            if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
                raise ProtocolError(f"Progress {field} must be an integer or null")
        for field in count_fields:
            value = message.get(field)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise ProtocolError(f"Progress {field} must be a non-negative integer")
        for field in ("message", "search_name"):
            if message.get(field) is not None and not isinstance(message[field], str):
                raise ProtocolError(f"Progress {field} must be a string or null")
        try:
            ProgressEvent(message["stage"], message.get("current"), message.get("total"), message.get("message"))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ProtocolError(f"Invalid progress message: {exc}") from exc
    elif kind == "succeeded":
        _fields(message, required={"type", "result"}, allowed={"type", "result"})
        if not isinstance(message["result"], dict) or not isinstance(message["result"].get("summary"), dict):
            raise ProtocolError("Success result must contain a summary object")
        _validate_summary(message["result"]["summary"])
    elif kind == "failed":
        _fields(message, required={"type", "error", "summary"}, allowed={"type", "error", "summary"})
        error = message["error"]
        if (not isinstance(error, dict) or not isinstance(error.get("type"), str)
                or not error["type"].strip() or not isinstance(error.get("message"), str)
                or not error["message"].strip()):
            raise ProtocolError("Failure error must contain string 'type' and 'message'")
        if not isinstance(message["summary"], dict):
            raise ProtocolError("Failure summary must be an object")
        _validate_summary(message["summary"])
    elif kind == "cancelled":
        _fields(message, required={"type", "summary", "request_id"}, allowed={"type", "message", "summary", "request_id"})
        if "message" in message and not isinstance(message["message"], str):
            raise ProtocolError("Cancellation message must be a string")
        if not isinstance(message["request_id"], str) or not message["request_id"].strip():
            raise ProtocolError("Cancellation acknowledgement needs a request_id")
        if not isinstance(message["summary"], dict):
            raise ProtocolError("Cancellation summary must be an object")
        _validate_summary(message["summary"])
    elif kind == "issue":
        _fields(message, required={"type", "issue"}, allowed={"type", "issue"})
        issue = message["issue"]
        if not isinstance(issue, dict) or not isinstance(issue.get("severity"), str) or not isinstance(issue.get("category"), str) or not isinstance(issue.get("message"), str):
            raise ProtocolError("Issue must contain string severity, category, and message fields")
        if issue["severity"] not in {"warning", "error"} or not issue["message"].strip():
            raise ProtocolError("Issue severity or message is invalid")
        if "extraction_failed" in issue and issue["extraction_failed"] is not None and not isinstance(issue["extraction_failed"], bool):
            raise ProtocolError("Issue extraction_failed must be a boolean or null")
    elif kind == "status":
        _fields(message, required={"type", "status"}, allowed={"type", "status", "message", "search_name"})
        if message["status"] not in {"login_required", "login_resumed", "browser_started", "results_loading"}:
            raise ProtocolError("Unsupported status value")
        for field in ("message", "search_name"):
            if field in message and message[field] is not None and not isinstance(message[field], str):
                raise ProtocolError(f"Status {field} must be a string or null")
    elif kind == "cancel_request":
        _fields(message, required={"type", "request_id", "action"}, allowed={"type", "request_id", "action"})
        if not isinstance(message["request_id"], str) or not message["request_id"].strip() or message["action"] != "cancel":
            raise ProtocolError("Cancel request needs a non-empty request_id and cancel action")
    elif kind == "start":
        _fields(message, required={"type", "database_path", "profile_dir", "run_id", "searches"},
                allowed={"type", "database_path", "profile_dir", "run_id", "searches"})
        for field in ("database_path", "profile_dir", "run_id"):
            if not isinstance(message[field], str) or not message[field].strip():
                raise ProtocolError(f"Start {field} must be a non-empty string")
        if not isinstance(message["searches"], list) or not message["searches"]:
            raise ProtocolError("Start searches must be a non-empty array")
        for search in message["searches"]:
            if (not isinstance(search, dict) or not isinstance(search.get("name"), str)
                    or not isinstance(search.get("country"), str) or not isinstance(search.get("url"), str)):
                raise ProtocolError("Each start search must contain name, country, and url strings")
            limit = search.get("result_limit")
            if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
                raise ProtocolError("Search result_limit must be a positive integer or null")
    else:
        raise ProtocolError(f"Unsupported protocol message type: {kind!r}")
    return message


def _fields(message: dict[str, Any], *, required: set[str], allowed: set[str]) -> None:
    missing = required - message.keys()
    unknown = message.keys() - allowed
    if missing:
        raise ProtocolError(f"Missing fields: {sorted(missing)}")
    if unknown:
        raise ProtocolError(f"Unexpected fields: {sorted(unknown)}")


def _validate_summary(summary: dict[str, Any]) -> None:
    counts = {"searches_selected", "searches_started", "searches_completed", "searches_failed",
              "jobs_discovered", "new_jobs", "updated_jobs", "unchanged_jobs",
              "repeated_observations", "extraction_failures", "warnings"}
    required = counts | {"cancellation_requested", "cancellation_completed", "browser_cleanup"}
    if required - summary.keys():
        raise ProtocolError(f"Summary is missing fields: {sorted(required - summary.keys())}")
    for field in counts:
        value = summary[field]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ProtocolError(f"Summary {field} must be a non-negative integer")
    if summary["searches_started"] > summary["searches_selected"]:
        raise ProtocolError("Summary started searches exceed selected searches")
    if summary["searches_completed"] + summary["searches_failed"] > summary["searches_started"]:
        raise ProtocolError("Summary completed and failed searches exceed started searches")
    if not isinstance(summary["cancellation_requested"], bool) or not isinstance(summary["cancellation_completed"], bool):
        raise ProtocolError("Summary cancellation outcomes must be booleans")
    if summary["cancellation_completed"] and not summary["cancellation_requested"]:
        raise ProtocolError("Summary cancellation cannot complete unless requested")
    if summary["browser_cleanup"] not in {"not_started", "succeeded", "failed", "unknown"}:
        raise ProtocolError("Summary browser_cleanup value is invalid")
