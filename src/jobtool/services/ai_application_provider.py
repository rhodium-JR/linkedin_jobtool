"""Application stage provider; transport and error policy shared with matching."""
from typing import Protocol
import json

from .ai_application_response import response_format
from .ai_provider import AIProviderError, AIProviderResponse, OpenAIResponsesTransport, ProviderErrorKind
from .application_config import ApplicationGenerationConfigSnapshot, PreparedApplicationStageInput
from .matching_config import _contains_key


class ApplicationProvider(Protocol):
    def request(self, config: ApplicationGenerationConfigSnapshot,
                prepared: PreparedApplicationStageInput) -> AIProviderResponse: ...
    def close(self) -> None: ...


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


class OpenAIApplicationProvider(OpenAIResponsesTransport):
    def request(self, config, prepared):
        if not isinstance(config, ApplicationGenerationConfigSnapshot) or not isinstance(prepared, PreparedApplicationStageInput):
            raise AIProviderError(ProviderErrorKind.CONFIGURATION, request_sent=False)

        def check_key(key):
            if any(_contains_key(key, value) for value in (
                prepared.instructions, prepared.input_json, config.model, config.connection.base_url,
                config.connection.organization, config.connection.project,
                *_strings(json.loads(prepared.input_json)),
            )):
                raise AIProviderError(ProviderErrorKind.CONFIGURATION, request_sent=False)

        return self.request_response(config, prepared.input_json, response_format(prepared.stage),
                                     key_check=check_key, count_http_response=True,
                                     failed_kind=ProviderErrorKind.REQUEST_FAILED,
                                     instructions=prepared.instructions)
