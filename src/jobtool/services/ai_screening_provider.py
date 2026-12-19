"""Screening adapter over the shared one-request OpenAI Responses transport."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from .ai_screening_config import AIScreeningConfig
from .ai_screening_response import response_schema
from .ai_provider import AIProviderError, AIProviderResponse, OpenAIResponsesTransport, ProviderErrorKind


@dataclass(frozen=True)
class AIScreeningRequest:
    config: AIScreeningConfig
    vacancy_json: str = field(repr=False)


class AIProvider(Protocol):
    def request(self, request: AIScreeningRequest) -> AIProviderResponse: ...


class OpenAIScreeningProvider(OpenAIResponsesTransport):
    def request(self, request: AIScreeningRequest) -> AIProviderResponse:
        return self.request_response(request.config, request.vacancy_json,
                                     {"type": "json_schema", "name": "job_screening", "strict": True,
                                      "schema": response_schema()})
