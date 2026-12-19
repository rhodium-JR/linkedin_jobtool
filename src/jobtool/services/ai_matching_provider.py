"""Injectable matching provider backed by the shared OpenAI Responses transport."""
from typing import Callable, Protocol

from .ai_matching_response import MATCHING_RESPONSE_CONTRACT_VERSION
from .ai_provider import AIProviderError, AIProviderResponse, OpenAIResponsesTransport, ProviderErrorKind
from .matching_config import MatchingConfigError, PreparedMatchingRequest, _contains_key


class MatchingProvider(Protocol):
    def request(self, request: PreparedMatchingRequest) -> AIProviderResponse: ...
    def close(self) -> None: ...


class OpenAIMatchingProvider(OpenAIResponsesTransport):
    def __init__(self, key_resolver: Callable[[], str], *, client_factory: Callable | None = None):
        def resolve() -> str:
            try:
                return key_resolver()
            except MatchingConfigError:
                raise AIProviderError(ProviderErrorKind.AUTHENTICATION, request_sent=False) from None

        super().__init__(resolve, client_factory=client_factory)

    def request(self, request: PreparedMatchingRequest) -> AIProviderResponse:
        if (not isinstance(request, PreparedMatchingRequest)
                or request.config.response_contract_version != MATCHING_RESPONSE_CONTRACT_VERSION):
            raise AIProviderError(ProviderErrorKind.CONFIGURATION, request_sent=False)
        config = request.config

        def check_key(key: str) -> None:
            # The lazily resolved key may differ from the key present at configuration
            # inspection. Check the actual frozen inputs without changing them.
            if any(_contains_key(key, value) for value in (
                    request.instructions, request.input_json, request.title, request.description,
                    config.applicant_guidance, config.model, config.connection.base_url,
                    config.connection.organization, config.connection.project,
                    *(doc.text for doc in config.evidence.documents))):
                raise AIProviderError(ProviderErrorKind.CONFIGURATION, request_sent=False)

        return self.request_response(config, request.input_json, config.response_format,
                                     key_check=check_key, count_http_response=True,
                                     failed_kind=ProviderErrorKind.REQUEST_FAILED)
