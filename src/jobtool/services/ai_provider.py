"""One OpenAI Responses request at a time; retries belong to the workflow."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import Enum
import math
from typing import Callable, Mapping

from .ai_screening_config import AIScreeningConfigError
from .ai_usage import TokenUsage


@dataclass(frozen=True)
class AIProviderResponse:
    text: str = field(repr=False)
    usage: TokenUsage = TokenUsage()


class ProviderErrorKind(str, Enum):
    AUTHENTICATION = "authentication"
    BILLING = "billing"
    CONFIGURATION = "configuration"
    CONNECTION = "connection"
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    SERVER = "server"
    INPUT_TOO_LARGE = "input_too_large"
    REFUSAL = "refusal"
    INCOMPLETE = "incomplete"
    INVALID_RESPONSE = "invalid_response"
    REQUEST_FAILED = "request_failed"


_MESSAGES = {
    ProviderErrorKind.AUTHENTICATION: "OpenAI authentication or permission failed",
    ProviderErrorKind.BILLING: "OpenAI account quota or billing is unavailable",
    ProviderErrorKind.CONFIGURATION: "OpenAI configuration, model, or structured response contract is unsupported",
    ProviderErrorKind.CONNECTION: "Temporary OpenAI connection failure",
    ProviderErrorKind.TIMEOUT: "OpenAI request timed out",
    ProviderErrorKind.RATE_LIMIT: "OpenAI temporarily rate limited the request",
    ProviderErrorKind.SERVER: "Temporary OpenAI server failure",
    ProviderErrorKind.INPUT_TOO_LARGE: "Assessment input exceeds the model's supported context limit",
    ProviderErrorKind.REFUSAL: "Model refused the assessment request",
    ProviderErrorKind.INCOMPLETE: "Model returned an incomplete assessment response",
    ProviderErrorKind.INVALID_RESPONSE: "Provider returned an unexpected response structure",
    ProviderErrorKind.REQUEST_FAILED: "OpenAI request failed",
}


class AIProviderError(Exception):
    """Sanitised provider failure, optionally carrying reported usage and retry guidance."""

    def __init__(self, kind: ProviderErrorKind, *, usage: TokenUsage = TokenUsage(),
                 retry_after: float | None = None, request_sent: bool = True, response_received: bool = False,
                 retry_allowed: bool = True):
        if not isinstance(kind, ProviderErrorKind) or not isinstance(usage, TokenUsage):
            raise TypeError("Invalid provider error contract")
        if (type(request_sent) is not bool or type(response_received) is not bool or type(retry_allowed) is not bool
                or (response_received and not request_sent)):
            raise ValueError("Invalid provider request status")
        if retry_after is not None and (type(retry_after) not in (int, float) or not math.isfinite(retry_after) or retry_after < 0):
            raise ValueError("Invalid retry guidance")
        super().__init__(_MESSAGES[kind])
        self.kind = kind
        self.usage = usage
        self.retry_after = retry_after
        self.request_sent = request_sent
        self.response_received = response_received
        self.retry_allowed = retry_allowed

    @property
    def retryable(self) -> bool:
        return self.retry_allowed and self.kind in {ProviderErrorKind.CONNECTION, ProviderErrorKind.TIMEOUT,
                                                    ProviderErrorKind.RATE_LIMIT, ProviderErrorKind.SERVER}

    @property
    def fatal(self) -> bool:
        return self.kind in {ProviderErrorKind.AUTHENTICATION, ProviderErrorKind.BILLING, ProviderErrorKind.CONFIGURATION}


def _value(obj, name: str):
    return obj.get(name) if isinstance(obj, Mapping) else getattr(obj, name, None)


def _usage(raw) -> TokenUsage:
    def count(obj, name):
        value = _value(obj, name)
        return value if type(value) is int and value >= 0 else None

    return TokenUsage(count(raw, "input_tokens"), count(raw, "output_tokens"), count(raw, "total_tokens"),
                      count(_value(raw, "input_tokens_details"), "cached_tokens"),
                      count(_value(raw, "output_tokens_details"), "reasoning_tokens"))


def _retry_after(exc) -> float | None:
    headers = _value(_value(exc, "response"), "headers")
    if headers is None:
        return None
    for key, divisor in (("retry-after-ms", 1000), ("retry-after", 1)):
        raw = headers.get(key)
        try:
            seconds = float(raw) / divisor
            if math.isfinite(seconds) and seconds >= 0:
                return seconds
        except (TypeError, ValueError):
            pass
    try:
        date = parsedate_to_datetime(headers.get("retry-after", ""))
        return max(0.0, (date - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def _classify_sdk_error(exc, openai, *, count_http_response: bool = False) -> AIProviderError:
    body = _value(exc, "body")
    error = _value(body, "error") or body
    code = str(_value(exc, "code") or _value(error, "code") or _value(error, "type") or "").lower()
    status = _value(exc, "status_code")
    raw_usage = _value(exc, "usage") or _value(body, "usage") or _value(error, "usage")
    usage = _usage(raw_usage)
    if isinstance(exc, openai.APITimeoutError):
        kind = ProviderErrorKind.TIMEOUT
    elif isinstance(exc, openai.APIConnectionError):
        kind = ProviderErrorKind.CONNECTION
    elif status in {401, 403}:
        kind = ProviderErrorKind.AUTHENTICATION
    elif status == 402 or "quota" in code or "billing" in code:
        kind = ProviderErrorKind.BILLING
    elif status == 429:
        kind = ProviderErrorKind.RATE_LIMIT
    elif status == 408:
        kind = ProviderErrorKind.TIMEOUT
    elif status == 409 or (type(status) is int and 500 <= status <= 599):
        kind = ProviderErrorKind.SERVER
    elif code in {"context_length_exceeded", "input_too_large", "max_context_length_exceeded"} or status == 413:
        kind = ProviderErrorKind.INPUT_TOO_LARGE
    elif status in {400, 404, 422}:
        kind = ProviderErrorKind.CONFIGURATION
    else:
        kind = ProviderErrorKind.REQUEST_FAILED
    headers = _value(_value(exc, "response"), "headers")
    retry_allowed = headers is None or headers.get("x-should-retry", "").lower() != "false"
    return AIProviderError(kind, usage=usage, retry_after=_retry_after(exc), retry_allowed=retry_allowed,
                           response_received=count_http_response and _value(exc, "response") is not None)


class OpenAIResponsesTransport:
    """Lazily construct the SDK client for a configuration snapshot."""

    def __init__(self, key_resolver: Callable[[], str], *, client_factory: Callable | None = None):
        self._key_resolver = key_resolver
        self._client_factory = client_factory
        self._client = None
        self._config = None
        self._key = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self) -> None:
        client = self._client
        self._client = self._config = self._key = None
        if client is not None:
            closer = getattr(client, "close", None)
            if callable(closer):
                closer()

    def request_response(self, config, input_json: str, response_format: dict, *,
                         key_check: Callable[[str], None] | None = None,
                         count_http_response: bool = False,
                         failed_kind: ProviderErrorKind = ProviderErrorKind.INCOMPLETE,
                         instructions: str | None = None) -> AIProviderResponse:
        try:
            import openai
        except ImportError:
            raise AIProviderError(ProviderErrorKind.CONFIGURATION, request_sent=False) from None

        if self._client is None or self._config is not config:
            try:
                self.close()
                key = self._key_resolver()
                if not isinstance(key, str) or not key.strip():
                    raise AIScreeningConfigError("Missing key")
            except AIProviderError:
                raise
            except AIScreeningConfigError:
                raise AIProviderError(ProviderErrorKind.AUTHENTICATION, request_sent=False) from None
            except Exception:
                raise AIProviderError(ProviderErrorKind.CONFIGURATION, request_sent=False) from None
            if key_check is not None:
                key_check(key)
            try:
                factory = self._client_factory or openai.OpenAI
                self._client = factory(api_key=key, timeout=config.settings.timeout_seconds, max_retries=0,
                                       base_url=config.connection.base_url or "https://api.openai.com/v1",
                                       organization=config.connection.organization, project=config.connection.project)
                self._config = config
                self._key = key if key_check is not None else None
            except Exception:
                raise AIProviderError(ProviderErrorKind.CONFIGURATION, request_sent=False) from None
        elif key_check is not None:
            key_check(self._key)
        try:
            create = self._client.responses.create
        except AttributeError:
            raise AIProviderError(ProviderErrorKind.CONFIGURATION, request_sent=False) from None
        try:
            # An absent org/project in the resolved snapshot must stay absent
            # even if the SDK independently falls back to environment values.
            headers = {"OpenAI-Organization": config.connection.organization or openai.Omit(),
                       "OpenAI-Project": config.connection.project or openai.Omit()}
            response = create(model=config.model, instructions=config.instructions if instructions is None else instructions, input=input_json,
                              text={"format": response_format},
                              timeout=config.settings.timeout_seconds, extra_headers=headers,
                              **config.settings.response_parameters())
        except openai.APIError as exc:
            raise _classify_sdk_error(exc, openai, count_http_response=count_http_response) from None
        except (TypeError, ValueError, openai.OpenAIError):
            # The SDK invocation may have reached the transport. Its usage is unknown.
            raise AIProviderError(ProviderErrorKind.CONFIGURATION) from None
        return self._response(response, failed_kind=failed_kind)

    @staticmethod
    def _response(response, *, failed_kind: ProviderErrorKind = ProviderErrorKind.INCOMPLETE) -> AIProviderResponse:
        usage = _usage(_value(response, "usage"))

        def error(kind):
            return AIProviderError(kind, usage=usage, response_received=True)

        if _value(response, "status") == "failed":
            if failed_kind is ProviderErrorKind.REQUEST_FAILED:
                # Structured failed responses may carry an explicit error code even
                # when the HTTP request itself succeeded. Never expose its message.
                code = _value(_value(response, "error"), "code")
                if isinstance(code, str):
                    failed_kind = {
                        "server_error": ProviderErrorKind.SERVER,
                        "rate_limit_exceeded": ProviderErrorKind.RATE_LIMIT,
                        "insufficient_quota": ProviderErrorKind.BILLING,
                        "billing_hard_limit_reached": ProviderErrorKind.BILLING,
                        "invalid_api_key": ProviderErrorKind.AUTHENTICATION,
                        "permission_denied": ProviderErrorKind.AUTHENTICATION,
                        "model_not_found": ProviderErrorKind.CONFIGURATION,
                        "invalid_json_schema": ProviderErrorKind.CONFIGURATION,
                        "unsupported_parameter": ProviderErrorKind.CONFIGURATION,
                        "context_length_exceeded": ProviderErrorKind.INPUT_TOO_LARGE,
                    }.get(code, failed_kind)
            raise error(failed_kind)
        if _value(response, "status") != "completed":
            raise error(ProviderErrorKind.INCOMPLETE)
        output = _value(response, "output")
        if not isinstance(output, (list, tuple)):
            raise error(ProviderErrorKind.INVALID_RESPONSE)
        messages = []
        for item in output:
            kind = _value(item, "type")
            if kind == "reasoning":
                continue
            if kind != "message" or _value(item, "role") != "assistant" or _value(item, "status") != "completed":
                raise error(ProviderErrorKind.INVALID_RESPONSE)
            messages.append(item)
        if len(messages) != 1:
            raise error(ProviderErrorKind.INVALID_RESPONSE)
        content = _value(messages[0], "content")
        if not isinstance(content, (list, tuple)):
            raise error(ProviderErrorKind.INVALID_RESPONSE)
        if any(_value(item, "type") == "refusal" for item in content):
            raise error(ProviderErrorKind.REFUSAL)
        if len(content) != 1 or _value(content[0], "type") != "output_text" or not isinstance(_value(content[0], "text"), str):
            raise error(ProviderErrorKind.INVALID_RESPONSE)
        return AIProviderResponse(_value(content[0], "text"), usage)
