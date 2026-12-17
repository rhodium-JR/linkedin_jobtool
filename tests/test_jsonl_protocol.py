import pytest

from jobtool.services.jsonl_protocol import ProtocolError, validate_jsonl_message


@pytest.mark.parametrize("message", [
    '{"type":"progress","stage":"scan","current":1,"total":3}',
    b'{"type":"progress","stage":"scan","total":null}',
    {"type": "succeeded", "result": {"count": 2}},
    {"type": "failed", "error": {"type": "ValueError", "message": "bad"}},
    {"type": "cancelled", "message": "stopped"},
])
def test_valid_protocol_messages(message):
    assert validate_jsonl_message(message)["type"]


@pytest.mark.parametrize("line", [
    "ordinary console output",
    "[]",
    '{"type":"progress","stage":"scan","current":true}',
    '{"type":"progress","stage":"scan","current":3,"total":2}',
    '{"type":"succeeded","surprise":true}',
    '{"type":"failed","error":{"type":4,"message":"bad"}}',
    '{"type":"unknown"}',
    b"\xff",
])
def test_invalid_protocol_messages(line):
    with pytest.raises(ProtocolError):
        validate_jsonl_message(line)
