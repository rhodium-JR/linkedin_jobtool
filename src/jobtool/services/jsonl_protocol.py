"""Strict JSON Lines message validation for a future child-process worker."""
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
        _fields(message, required={"type", "stage"}, allowed={"type", "stage", "current", "total", "message"})
        if not isinstance(message["stage"], str):
            raise ProtocolError("Progress stage must be a string")
        for field in ("current", "total"):
            value = message.get(field)
            if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
                raise ProtocolError(f"Progress {field} must be an integer or null")
        if message.get("message") is not None and not isinstance(message["message"], str):
            raise ProtocolError("Progress message must be a string or null")
        try:
            ProgressEvent(message["stage"], message.get("current"), message.get("total"), message.get("message"))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ProtocolError(f"Invalid progress message: {exc}") from exc
    elif kind == "succeeded":
        _fields(message, required={"type"}, allowed={"type", "result"})
    elif kind == "failed":
        _fields(message, required={"type", "error"}, allowed={"type", "error"})
        error = message["error"]
        if not isinstance(error, dict) or not isinstance(error.get("type"), str) or not isinstance(error.get("message"), str):
            raise ProtocolError("Failure error must contain string 'type' and 'message'")
    elif kind == "cancelled":
        _fields(message, required={"type"}, allowed={"type", "message"})
        if "message" in message and not isinstance(message["message"], str):
            raise ProtocolError("Cancellation message must be a string")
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
