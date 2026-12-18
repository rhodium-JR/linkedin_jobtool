import json

import pytest

from jobtool.services.jsonl_protocol import ProtocolError, validate_jsonl_message

SUMMARY = {"searches_selected": 1, "searches_started": 0, "searches_completed": 0,
           "searches_failed": 0, "jobs_discovered": 0, "new_jobs": 0,
           "updated_jobs": 0, "unchanged_jobs": 0, "repeated_observations": 0,
           "extraction_failures": 0, "warnings": 0,
           "cancellation_requested": False, "cancellation_completed": False,
           "browser_cleanup": "unknown"}


@pytest.mark.parametrize("message", [
    '{"type":"progress","stage":"scan","current":1,"total":3}',
    b'{"type":"progress","stage":"scan","total":null}',
    {"type": "progress", "stage": "job_persistence", "jobs_discovered": 3, "new_jobs": 2},
    {"type": "succeeded", "result": {"summary": SUMMARY}},
    {"type": "failed", "error": {"type": "ValueError", "message": "bad"}, "summary": SUMMARY},
    {"type": "cancelled", "request_id": "abc", "message": "stopped", "summary": {**SUMMARY, "cancellation_requested": True, "cancellation_completed": True}},
    {"type": "status", "status": "login_required", "message": "Complete sign-in in Chrome"},
    {"type": "issue", "issue": {"severity": "warning", "category": "search", "message": "A warning"}},
    {"type": "cancel_request", "request_id": "abc", "action": "cancel"},
])
def test_valid_protocol_messages(message):
    assert validate_jsonl_message(message)["type"]


@pytest.mark.parametrize("line", [
    "ordinary console output",
    "[]",
    '{"type":"progress","stage":"scan","current":true}',
    '{"type":"progress","stage":"scan","current":3,"total":2}',
    '{"type":"progress","stage":"job_persistence","jobs_discovered":true}',
    '{"type":"succeeded","surprise":true}',
    '{"type":"failed","error":{"type":4,"message":"bad"},"summary":' + json.dumps(SUMMARY) + '}',
    '{"type":"failed","error":{"type":"ValueError","message":"bad"}}',
    '{"type":"failed","error":{"type":"ValueError","message":"bad"},"summary":{}}',
    '{"type":"cancelled","message":"stopped"}',
    '{"type":"status","status":"unknown"}',
    '{"type":"unknown"}',
    b"\xff",
])
def test_invalid_protocol_messages(line):
    with pytest.raises(ProtocolError):
        validate_jsonl_message(line)
