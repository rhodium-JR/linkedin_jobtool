"""Reported provider usage, preserving unknown values and partial totals."""
from __future__ import annotations

from dataclasses import dataclass, fields


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cached_input_tokens: int | None = None
    reasoning_tokens: int | None = None

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError(f"{field.name} must be a non-negative integer or None")


@dataclass(frozen=True)
class AIRequestUsage:
    response_received: bool
    tokens: TokenUsage = TokenUsage()
    error_code: str | None = None

    def __post_init__(self) -> None:
        if type(self.response_received) is not bool or not isinstance(self.tokens, TokenUsage):
            raise TypeError("Invalid request usage")
        if self.error_code is not None and (not isinstance(self.error_code, str) or not self.error_code):
            raise ValueError("Invalid request usage error code")


@dataclass(frozen=True)
class TokenTally:
    total: int | None = None
    reported_requests: int = 0

    def add(self, value: int | None) -> TokenTally:
        if value is None:
            return self
        return TokenTally((self.total or 0) + value, self.reported_requests + 1)


@dataclass(frozen=True)
class AIUsageTotals:
    request_attempts: int = 0
    responses_received: int = 0
    successful_responses: int = 0
    input_tokens: TokenTally = TokenTally()
    output_tokens: TokenTally = TokenTally()
    total_tokens: TokenTally = TokenTally()
    cached_input_tokens: TokenTally = TokenTally()
    reasoning_tokens: TokenTally = TokenTally()

    @property
    def failed_requests(self) -> int:
        return self.request_attempts - self.successful_responses

    def add(self, attempt: AIRequestUsage) -> AIUsageTotals:
        return AIUsageTotals(
            self.request_attempts + 1,
            self.responses_received + int(attempt.response_received),
            self.successful_responses + int(attempt.response_received and attempt.error_code is None),
            **{field.name: getattr(self, field.name).add(getattr(attempt.tokens, field.name))
               for field in fields(TokenUsage)},
        )
