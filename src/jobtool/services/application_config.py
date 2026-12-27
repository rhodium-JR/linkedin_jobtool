"""Read-only application preparation and dependency provenance for Phase 6D."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
import json
from pathlib import Path
import re
from typing import Mapping

from .ai_screening_config import (AIRequestSettings, AIScreeningConfigError,
                                  OpenAIConfigurationSource, OpenAIConnectionSettings)
from .application_generation import GenerationMode, identifier
from .application_materials import (
    ApplicationMaterialOptions, ApplicationMaterialService, ApplicationMaterialSnapshot,
    ApplicationPreparationError, MaterialRole, PreparationCheck, ReadinessStatus,
    MAX_TOTAL_BYTES, LARGE_INPUT_CHARACTERS, validated_text,
)
from .application_prompts import (
    ApplicationPromptSnapshot, FULL_STAGES, QUICK_STAGES, FINALISE_STAGES, PROMPT_CONTRACTS, inspect_prompts,
)
from .application_templates import ApplicationTemplateSnapshot, TemplateError, inspect_template, has_body_comments
from .applications import ApplicationError, ApplicationRecord, VacancySnapshot, json_text, fingerprint
from .candidate_evidence import canonical_json, text_fingerprint
from .matching import MatchingAttempt, MatchingResult, ImportedMatchingResult


GENERATION_CONTRACT_VERSION = 1
DEFAULT_APPLICATION_MODEL = "gpt-6.1-terra"
DEFAULT_APPLICATION_SETTINGS = AIRequestSettings(timeout_seconds=900)


class ApplicationOperation(str, Enum):
    FULL = "full"
    QUICK = "quick"
    FINALISE = "finalise"
    MATERIAL_INSPECTION = "material_inspection"
    TEMPLATE_INSPECTION = "template_inspection"

    @property
    def stages(self):
        return {self.FULL: FULL_STAGES, self.QUICK: QUICK_STAGES, self.FINALISE: FINALISE_STAGES}.get(self, ())

    @property
    def mode(self):
        return GenerationMode(self.value) if self.stages else None


@dataclass(frozen=True)
class ApplicationGenerationOptions:
    operation: ApplicationOperation = ApplicationOperation.FULL
    materials: ApplicationMaterialOptions = ApplicationMaterialOptions()
    include_matching_advisory: bool = True
    model: str | None = None
    provider: str = "openai"
    settings: AIRequestSettings = DEFAULT_APPLICATION_SETTINGS

    def __post_init__(self):
        if not isinstance(self.operation, ApplicationOperation) or not isinstance(self.materials, ApplicationMaterialOptions):
            raise ApplicationPreparationError("Invalid application operation or material options")
        if type(self.include_matching_advisory) is not bool:
            raise ApplicationPreparationError("Matching advisory inclusion must be explicit")


@dataclass(frozen=True)
class ApplicationGenerationConfigSnapshot:
    model: str
    settings: AIRequestSettings
    connection: OpenAIConnectionSettings
    provider: str = "openai"
    configuration_hash: str = field(init=False)

    def __post_init__(self):
        if (self.provider != "openai" or not isinstance(self.model, str)
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}", self.model) is None
                or self.model.lower().startswith(("sk-", "api-key"))):
            raise ApplicationPreparationError("Select a valid OpenAI application model and provider")
        if not isinstance(self.settings, AIRequestSettings) or not isinstance(self.connection, OpenAIConnectionSettings):
            raise ApplicationPreparationError("Invalid request or connection settings")
        if self.settings.timeout_seconds > 900 or self.settings.max_backoff_seconds > 300:
            raise ApplicationPreparationError("Application timeout/backoff exceeds supported bounds (900/300 seconds)")
        # Retry and timeout settings affect operational policy, not content.
        payload = {"provider": self.provider, "model": self.model,
                   "base_url": self.connection.base_url or "https://api.openai.com/v1",
                   "organisation": self.connection.organization, "project": self.connection.project,
                   "response_parameters": self.settings.response_parameters()}
        object.__setattr__(self, "configuration_hash", text_fingerprint(canonical_json(payload)))

    def manifest(self):
        return {"provider": self.provider, "model": self.model, "configuration_hash": self.configuration_hash}


def vacancy_context(application: ApplicationRecord) -> dict:
    v = application.vacancy
    return {"application_id": application.id, "original_job_id": v.original_job_id, "version_id": v.version_id,
            "title": v.title, "company": v.company, "location": v.location, "country": v.country,
            "description": v.description, "url": v.url, "origin": v.origin, "captured_at": v.captured_at}


def vacancy_snapshot_hash(v: VacancySnapshot) -> str:
    """Exact Phase 6B context-hash representation, including historical provenance."""
    return text_fingerprint(json_text({
        "company_snapshot": v.company, "title_snapshot": v.title, "source_url_snapshot": v.url,
        "location_snapshot": v.location, "country_snapshot": v.country, "description_snapshot": v.description,
        "snapshot_job_id": v.original_job_id, "snapshot_version_id": v.version_id, "snapshot_origin": v.origin,
    }))


def _matching_context(application, attempt):
    if application.preparation_match_json is None:
        if attempt is not None:
            raise ApplicationPreparationError("Matching details require a previously selected assessment")
        return None, "missing"
    try:
        value = json.loads(application.preparation_match_json)
        if not isinstance(value, dict) or type(value.get("assessment_id")) is not int:
            raise ValueError
        if attempt is not None:
            if (not isinstance(attempt, MatchingAttempt) or attempt.attempt_id != value["assessment_id"]
                    or attempt.job_id != value.get("job_id") or not isinstance(attempt.result, (MatchingResult, ImportedMatchingResult))):
                raise ApplicationPreparationError("Matching details must belong to the selected assessment")
            value.update({name: getattr(attempt.result, name) for name in ("strengths", "skill_gaps", "match_reason")})
        freshness = value.get("freshness") or {}
        if value.get("applicability") in {"historical", "superseded"}:
            label = "historical"
        elif value.get("origin") == "legacy_import":
            label = "imported_unverified"
        elif "outdated" in freshness.values():
            label = "outdated_native"
        elif value.get("applicability") in {"effective", "current_version"} and freshness and all(
                item == "current" for item in freshness.values()):
            label = "current_native_at_selection"
        else:
            label = "native_freshness_unverified"
        value["advisory_status"] = label
        encoded = canonical_json(value)
        validated_text(encoded)
        return encoded, label
    except ApplicationPreparationError:
        raise
    except (ValueError, TypeError, AttributeError, RecursionError):
        raise ApplicationPreparationError("Selected matching snapshot is invalid") from None


@dataclass(frozen=True)
class ValidatedStageArtifact:
    """Caller-attested validated output. Strict response validation belongs to 6D.1.

    Artifact identities must be stable, non-private identifiers; content hash is
    rechecked before accepting the artifact as an upstream dependency.
    """
    stage: str
    artifact_id: str
    content: str = field(repr=False)
    output_hash: str
    contract_version: int = 1

    def __post_init__(self):
        if self.stage not in PROMPT_CONTRACTS:
            raise ApplicationPreparationError("Unknown upstream stage")
        try:
            identifier(self.artifact_id, "artifact identity")
            fingerprint(self.output_hash, optional=False)
        except ApplicationError:
            raise ApplicationPreparationError("Invalid upstream artifact identity or hash") from None
        if (validated_text(self.content) != self.content or text_fingerprint(self.content) != self.output_hash
                or type(self.contract_version) is not int
                or self.contract_version != PROMPT_CONTRACTS[self.stage].version):
            raise ApplicationPreparationError("Upstream artifact content or contract does not match provenance")

    def manifest(self):
        return {"stage": self.stage, "artifact_id": self.artifact_id,
                "output_hash": self.output_hash, "contract_version": self.contract_version}


@dataclass(frozen=True)
class PreparedApplicationStageInput:
    stage: str
    contract_version: int
    instructions: str = field(repr=False)
    input_json: str = field(repr=False)
    dependency_json: str = field(repr=False)
    input_hash: str
    output_category: str
    warnings: tuple[str, ...] = ()

    @property
    def dependency_manifest(self):
        return json.loads(self.dependency_json)


@dataclass(frozen=True)
class ApplicationInputSnapshot:
    application_id: int
    storage_key: str
    operation: ApplicationOperation
    materials: ApplicationMaterialSnapshot = field(repr=False)
    prompts: tuple[ApplicationPromptSnapshot, ...] = field(repr=False)
    cv: ApplicationTemplateSnapshot | None = field(repr=False)
    cover_template: ApplicationTemplateSnapshot | None = field(repr=False)
    annotated_letter: ApplicationTemplateSnapshot | None = field(repr=False)
    vacancy_json: str | None = field(repr=False)
    vacancy_hash: str | None
    matching_json: str | None = field(repr=False)
    matching_status: str
    configuration: ApplicationGenerationConfigSnapshot
    provenance_json: str = field(init=False, repr=False)

    def __post_init__(self):
        dimensions = {role.value: self.materials.dimension_hash(role) for role in MaterialRole if role is not MaterialRole.PROMPT}
        dimensions.update({
            "vacancy": self.vacancy_hash,
            "matching_advisory": text_fingerprint(self.matching_json) if self.matching_json else None,
            "prepared_cv": self.cv.prepared_hash if self.cv else None,
            "provider_configuration": self.configuration.configuration_hash,
        })
        manifest = {"generation_contract_version": GENERATION_CONTRACT_VERSION,
                    "application_id": self.application_id, "storage_key": self.storage_key,
                    "mode": self.operation.value, "dimensions": dimensions,
                    "materials": [s.manifest() for s in self.materials.sources],
                    "prompts": [p.manifest() for p in self.prompts],
                    "cv": self.cv.manifest() if self.cv else None,
                    "cover_template": self.cover_template.manifest() if self.cover_template else None,
                    "annotated_letter": self.annotated_letter.manifest() if self.annotated_letter else None,
                    "matching_status": self.matching_status, "configuration": self.configuration.manifest()}
        object.__setattr__(self, "provenance_json", canonical_json(manifest))

    @property
    def provenance_manifest(self):
        """Fresh compact dictionary compatible with Phase 6B's plan metadata."""
        return json.loads(self.provenance_json)

    @property
    def meaningful_feedback(self):
        return self.materials.meaningful_feedback

    @property
    def has_style_references(self):
        return bool(self.materials.for_roles(MaterialRole.STYLE))

    def stage_requirements(self, stage: str):
        if stage not in self.operation.stages:
            raise ApplicationPreparationError("Stage is outside the selected operation")
        return PROMPT_CONTRACTS[stage]

    def _role_value(self, role):
        if role == "vacancy":
            return json.loads(self.vacancy_json) if self.vacancy_json else None
        if role == "matching_advisory":
            return json.loads(self.matching_json) if self.matching_json else None
        if role == "prepared_cv":
            return self.cv.prepared_text if self.cv else None
        sources = self.materials.for_roles(MaterialRole(role))
        if role == "master_cv":
            return sources[0].input_value() if sources else None
        if role in {"cover_template", "annotated_letter", "guidance", "feedback", "candidate_preferences"}:
            return sources[0].text if sources else None
        return [s.input_value() for s in sources]

    def prepare_stage(self, stage: str, artifacts: tuple[ValidatedStageArtifact, ...] = ()) -> PreparedApplicationStageInput:
        """Prepare local input only; no runtime artifact is inferred from configuration.

        P05/P06 fallback profiles from quick mode or absent style are explicit
        caller-attested local artifacts, not fabricated here. Phase 6D owns their
        generation/skipping policy and will enforce artifact lineage and validation.
        """
        contract = self.stage_requirements(stage)
        if not isinstance(artifacts, tuple) or any(not isinstance(a, ValidatedStageArtifact) for a in artifacts):
            raise ApplicationPreparationError("Provide validated immutable upstream artifacts")
        supplied = {a.stage: a for a in artifacts}
        if len(supplied) != len(artifacts) or set(supplied) != set(contract.upstream):
            raise ApplicationPreparationError(f"{stage}: runtime dependencies must match the stage contract")
        prompt = next((p for p in self.prompts if p.contract.stage == stage), None)
        if prompt is None:
            raise ApplicationPreparationError(f"{stage}: prompt configuration unavailable")
        roles = {role: self._role_value(role) for role in contract.required_roles + contract.optional_roles}
        if any(not roles[role] for role in contract.required_roles):
            raise ApplicationPreparationError(f"{stage}: required material unavailable")
        # Use the exact input payload plus independent dependency dimensions.
        # This captures both content and upstream identity, never source paths.
        payload = {"materials": roles, "upstream_artifacts": {
            name: supplied[name].content for name in contract.upstream}}
        input_json = canonical_json(payload)
        if len(input_json.encode("utf-8")) > MAX_TOTAL_BYTES:
            raise ApplicationPreparationError(f"{stage}: aggregate stage input exceeds 8 MiB")
        inputs = {role: text_fingerprint(canonical_json(value)) for role, value in roles.items()}
        dependencies = {"generation_contract_version": GENERATION_CONTRACT_VERSION,
                        "stage": stage, "contract_version": contract.version,
                        "instruction_hash": prompt.instruction_hash,
                        "configuration_hash": self.configuration.configuration_hash,
                        "output_category": contract.output.value,
                        "role_hashes": inputs, "artifacts": [supplied[s].manifest() for s in contract.upstream]}
        dependency_json = canonical_json(dependencies)
        warnings = ("Stage input and instructions exceed 100,000 characters; review request size",) if (
            len(input_json) + len(prompt.instructions) > LARGE_INPUT_CHARACTERS) else ()
        return PreparedApplicationStageInput(stage, contract.version, prompt.instructions, input_json, dependency_json,
                                             text_fingerprint(dependency_json), contract.output.value, warnings)


@dataclass(frozen=True)
class ApplicationGenerationReadiness:
    operation: ApplicationOperation
    checks: tuple[PreparationCheck, ...]
    materials: ApplicationMaterialSnapshot = field(repr=False)
    prompts: tuple[ApplicationPromptSnapshot, ...] = field(repr=False)
    cv: ApplicationTemplateSnapshot | None = field(repr=False)
    cover_template: ApplicationTemplateSnapshot | None = field(repr=False)
    annotated_letter: ApplicationTemplateSnapshot | None = field(repr=False)
    snapshot: ApplicationInputSnapshot | None = field(repr=False)

    @property
    def local_ready(self):
        return not any(c.blocking for c in self.checks if c.component != "credentials")

    @property
    def paid_ready(self):
        return self.snapshot is not None and not any(c.blocking for c in self.checks)


class ApplicationConfigurationService:
    def __init__(self, project_root: Path, *, environ: Mapping[str, str] | None = None):
        self.root = Path(project_root)
        self.material_service = ApplicationMaterialService(self.root)
        self.provider = OpenAIConfigurationSource(self.root, environ=environ)

    def default_options(self):
        """Resolve private default material paths and request settings, not opt-in evidence."""
        from .settings_config import MATERIAL_KEYS
        values = self.provider.read_dotenv()
        materials = ApplicationMaterialOptions()
        paths = {}
        for attr, key in MATERIAL_KEYS.items():
            value = self.provider.setting(values, key)
            if value is not None:
                paths[attr] = Path(value) if value.strip() else None if attr == "feedback" else getattr(materials, attr)
        return ApplicationGenerationOptions(materials=replace(materials, **paths),
            settings=self.provider.request_settings(values, "APPLICATION", DEFAULT_APPLICATION_SETTINGS))

    def resolve_api_key(self):
        """Only for a deliberately authorised future provider invocation."""
        return self.provider.resolve_api_key()

    def inspect(self, application: ApplicationRecord | None = None,
                options: ApplicationGenerationOptions = ApplicationGenerationOptions(), *,
                selected_matching_attempt: MatchingAttempt | None = None,
                current_vacancy: VacancySnapshot | None = None) -> ApplicationGenerationReadiness:
        op = options.operation
        generation = bool(op.stages)
        finalise = op is ApplicationOperation.FINALISE
        inspect_templates = op is ApplicationOperation.TEMPLATE_INSPECTION
        materials_only = op is ApplicationOperation.MATERIAL_INSPECTION
        report = self.material_service.inspect(options.materials, master=not finalise,
            style=op in {ApplicationOperation.FULL, ApplicationOperation.MATERIAL_INSPECTION},
            feedback=op in {ApplicationOperation.FULL, ApplicationOperation.MATERIAL_INSPECTION},
            template=not materials_only, annotated=finalise, guidance=not inspect_templates,
            supplementary=not inspect_templates, preferences=not finalise and not inspect_templates)
        checks = list(report.checks)
        prompts, prompt_checks = inspect_prompts(self.root, op.stages)
        checks.extend(prompt_checks)
        cv = cover = annotated = None

        def template_for(role, component, **kwargs):
            sources = report.snapshot.for_roles(role)
            if not sources:
                return None
            try:
                template = inspect_template(sources[0], **kwargs)
                checks.append(PreparationCheck(component, ReadinessStatus.READY,
                                               "Structure checked; compilation not verified"))
                checks.extend(PreparationCheck(component, ReadinessStatus.WARNING, message) for message in template.warnings)
                return template
            except TemplateError as exc:
                checks.append(PreparationCheck(component, ReadinessStatus.INVALID, str(exc), True))
                return None

        if not materials_only:
            cv = template_for(MaterialRole.MASTER_CV, "cv_structure", cv=True)
            cover = template_for(MaterialRole.TEMPLATE, "letter_structure")
            annotated = template_for(MaterialRole.ANNOTATED, "annotated_structure", annotated=True)
            if finalise and annotated and not (has_body_comments(annotated.source)
                                                or report.snapshot.for_roles(MaterialRole.GUIDANCE)):
                checks.append(PreparationCheck("annotations", ReadinessStatus.MISSING,
                                               "Supply letter-body annotations or explicit editing guidance", True))
            if annotated and cover and annotated.document_class != cover.document_class:
                checks.append(PreparationCheck("annotations", ReadinessStatus.INVALID,
                                               "Annotated letter and selected template use different classes", True))

        config = snapshot = None
        vacancy_json = vacancy_hash = matching_json = None
        matching_status = "disabled"
        if generation:
            if not isinstance(application, ApplicationRecord):
                checks.append(PreparationCheck("application", ReadinessStatus.MISSING, "Select an application", True))
            elif not finalise:
                v = application.vacancy
                try:
                    for part in (v.title, v.company, v.description):
                        validated_text(part)
                    vacancy_json = canonical_json(vacancy_context(application))
                    vacancy_hash = vacancy_snapshot_hash(v)
                    checks.append(PreparationCheck("vacancy", ReadinessStatus.READY, "Stored application vacancy snapshot used"))
                    if current_vacancy is not None and vacancy_snapshot_hash(current_vacancy) != vacancy_hash:
                        checks.append(PreparationCheck("vacancy", ReadinessStatus.WARNING,
                            "Current vacancy differs from the stored application snapshot; no replacement performed"))
                except ApplicationPreparationError:
                    checks.append(PreparationCheck("vacancy", ReadinessStatus.INVALID,
                        "Generation requires meaningful title, employer and vacancy description", True))
                if options.include_matching_advisory:
                    try:
                        matching_json, matching_status = _matching_context(application, selected_matching_attempt)
                        checks.append(PreparationCheck("matching_advisory",
                            ReadinessStatus.OPTIONAL_ABSENT if not matching_json else ReadinessStatus.UNVERIFIED,
                            "No matching assessment selected" if not matching_json else
                            "Selected matching advisory retained; applicability/freshness as recorded at selection"))
                    except ApplicationPreparationError as exc:
                        checks.append(PreparationCheck("matching_advisory", ReadinessStatus.INVALID, str(exc), True))
                else:
                    checks.append(PreparationCheck("matching_advisory", ReadinessStatus.DISABLED, "Matching advisory disabled"))
            try:
                values = self.provider.read_dotenv()
                model = options.model if options.model is not None else self.provider.setting(
                    values, "APPLICATION_MODEL", DEFAULT_APPLICATION_MODEL)
                connection = self.provider.connection(values)
                # Detect accidental assignment of a configured credential to a
                # data input or response-affecting setting; never expose its value.
                key = self.provider.setting(values, "OPENAI_API_KEY")
                def includes_key(value):
                    return bool(self.provider._usable_key(key) and isinstance(value, str)
                                and (value == key or (len(key) >= 8 and key in value)))
                if any(includes_key(value) for value in (
                    model, connection.base_url, connection.organization, connection.project,
                    vacancy_json, matching_json, *(s.text for s in report.snapshot.sources),
                    *(p.source.text for p in prompts))):
                    raise ApplicationPreparationError("Configured credential appears in application inputs or settings; review local sources")
                config = ApplicationGenerationConfigSnapshot(model, options.settings, connection, options.provider)
                checks.append(PreparationCheck("provider", ReadinessStatus.UNVERIFIED, "OpenAI settings locally validated; live compatibility unverified"))
                available = self.provider.credentials_available(values)
                checks.append(PreparationCheck("credentials", ReadinessStatus.UNVERIFIED if available else ReadinessStatus.MISSING,
                    "API credentials present; not externally verified" if available else "API credentials missing; local preparation remains available",
                    not available))
            except (AIScreeningConfigError, ApplicationPreparationError) as exc:
                checks.append(PreparationCheck("provider", ReadinessStatus.INVALID, str(exc), True))

            if config is not None and not any(c.blocking for c in checks if c.component != "credentials"):
                snapshot = ApplicationInputSnapshot(application.id, application.storage_key, op, report.snapshot,
                    prompts, cv, cover, annotated, vacancy_json, vacancy_hash, matching_json, matching_status, config)
        return ApplicationGenerationReadiness(op, tuple(checks), report.snapshot, prompts, cv, cover, annotated, snapshot)

    def prepare(self, application: ApplicationRecord, options: ApplicationGenerationOptions = ApplicationGenerationOptions(),
                **kwargs) -> ApplicationInputSnapshot:
        result = self.inspect(application, options, **kwargs)
        if result.snapshot is None:
            problem = next((c for c in result.checks if c.blocking and c.component != "credentials"), None)
            raise ApplicationPreparationError(f"{problem.component}: {problem.message}" if problem else "Select a generation operation")
        return result.snapshot
