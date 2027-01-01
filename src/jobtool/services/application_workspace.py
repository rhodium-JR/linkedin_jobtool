"""Composition and read models for the desktop Applications workspace."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json

from .applications import ApplicationService, ApplicationError
from .application_config import ApplicationConfigurationService
from .application_execution import DurableApplicationGeneration
from .application_documents import ApplicationDocuments, Integrity, document_metadata
from .application_working_copies import ApplicationWorkingCopies
from .application_external import ApplicationExternalOpening, EditorSettings
from .application_compilation import ApplicationCompilation, CompilerSettings
from .application_document_import import ApplicationDocumentImport
from .application_document_recovery import ApplicationDocumentRecovery
from .application_artifacts import _read, _child, MAX_ARTIFACT_BYTES, digest, StorageError
from .application_folders import ApplicationFolders, CreatedApplication
from .application_checkpoints import recover_accounting
from .application_generation import StageAccounting
from .ai_usage import AIUsageTotals
from .matching_workspace import display_assessment


@dataclass(frozen=True)
class VacancyReview:
    snapshot: object
    assessment: object
    existing: tuple
    provenance: object = None


@dataclass(frozen=True)
class ApplicationDetail:
    record: object
    documents: tuple
    runs: tuple
    events: tuple
    run_metrics: tuple = ()
    recruitment: object = None
    folder_status: str = "Not prepared"


@dataclass(frozen=True)
class RunMetrics:
    run_id: str
    completed: int
    invocations: int | None
    total_tokens: int | None
    uncertain: bool


@dataclass(frozen=True)
class ApplicationPublication:
    registration: object
    outputs: tuple
    issues: tuple[str, ...]

    @property
    def ready(self):
        return self.registration.complete and bool(self.outputs) and not self.issues and all(o.state=='ready' for o in self.outputs)


class ApplicationWorkspace:
    """One instance per active database, used only inside coordinated workers."""
    def __init__(self, database, root, *, output_root=None, provider_factory=None, popen=None, verification=None):
        self.apps = ApplicationService(database)
        self.root = Path(root)
        self.config = ApplicationConfigurationService(root)
        self.verification = verification if provider_factory is None else None
        self._credential_capture = []
        if self.verification is not None:
            from .ai_application_provider import OpenAIApplicationProvider
            provider_factory = lambda: OpenAIApplicationProvider(
                self.verification.capture_resolver(self.config.resolve_api_key, self._credential_capture))
        self._provider_factory, self._popen = provider_factory, popen
        self._default_root = Path(output_root).absolute() if output_root is not None else self.root.absolute() / "Applications"
        self.folders = ApplicationFolders(self.apps, self.root, self._default_root)
        self._binding = None
        self._compose_storage(None)

    def _compose_storage(self, binding):
        root = binding.root if binding else self._default_root
        self.generation = DurableApplicationGeneration(self.apps, self.config, root,
                                                        provider_factory=self._provider_factory, binding=binding)
        self.documents = ApplicationDocuments(self.generation)
        self.working = ApplicationWorkingCopies(self.documents)
        self.external = ApplicationExternalOpening(self.documents, self.working)
        self.compiler = ApplicationCompilation(self.documents, popen=self._popen)
        self.importer = ApplicationDocumentImport(self.documents)
        self.recovery = ApplicationDocumentRecovery(self.documents)
        self.repository = self.generation.repository
        self._binding = binding

    def bind_application(self, identity):
        """Select the permanent root for this operation; never relocate prior records."""
        binding = self.folders.binding(identity) if identity is not None else None
        if binding != self._binding:
            if binding and self._binding and (binding.application_id, binding.storage_key, binding.root, binding.directory, binding.logical_root_hash) == (
                    self._binding.application_id, self._binding.storage_key, self._binding.root, self._binding.directory, self._binding.logical_root_hash):
                self.generation.store.binding = binding
                self._binding = binding
            else:
                self._compose_storage(binding)

    def prepare_folder(self, identity):
        outcome = self.folders.prepare(identity)
        # Bind even after a partial failure so generation cannot use another folder.
        self.bind_application(identity)
        return outcome

    def open_description(self, identity):
        from .application_external import LaunchResult
        self.bind_application(identity)
        try:
            return self.external._default(_child(self.documents.folder(identity), "Job_Description.txt"))
        except (ApplicationError, OSError):
            return LaunchResult(False, "job_description_unavailable")


    def begin_verification(self, plan):
        self._credential_capture.clear()
        if self.verification is None:
            return None
        from ..readiness import application_catalog, application_identity
        from .application_materials import MaterialRole
        try:
            hashes, catalogue = application_catalog(self.root)
            current = self.config.inspect().materials
            # Frozen/resumed/custom inputs are not proof of current default files.
            if any(hashes.get(p.contract.stage) != p.instruction_hash for p in plan.snapshot.prompts):
                return None
            for role in (MaterialRole.MASTER_CV, MaterialRole.TEMPLATE):
                if (plan.snapshot.materials.for_roles(role)
                        and plan.snapshot.materials.dimension_hash(role) != current.dimension_hash(role)):
                    return None
            return application_identity(plan.snapshot.configuration, catalogue, current)
        except (OSError, ValueError, RuntimeError):
            # Verification must not prevent the already authorised generation.
            return None

    def finish_verification(self, config_identity, result):
        if self.verification is not None and config_identity is not None:
            self.verification.record_ai("application", config_identity, result,
                token=self._credential_capture[-1] if self._credential_capture else None, trusted=True)

    def summaries(self):
        return self.apps.list_summaries(include_archived=True, metadata_only=True, recruitment_details=True)

    def detail(self, identity):
        self.bind_application(identity)
        runs = self.repository.run_history(identity)
        grouped = {}
        for stage in self.repository.application_stage_history(identity) if runs else ():
            grouped.setdefault(stage.run_id, []).append(stage)
        metrics = []
        for run in runs:
            stages = grouped.get(run.id, ())
            latest = {stage.stage: stage for stage in stages}
            completed = sum(stage.status.value in {"succeeded", "reused"} for stage in latest.values())
            totals = AIUsageTotals()
            invocations, uncertain, missing = 0, False, False
            # Accounting is per attempt, including retries, not per latest stage.
            try:
                for stage in stages:
                    if stage.accounting_json is None and stage.status.value not in {"planned","skipped","reused"}:
                        missing = True
                    a = recover_accounting(StageAccounting.decode(stage.accounting_json))
                    invocations += a.provider_invocations
                    uncertain |= a.expenditure_uncertain
                    for request in a.request_usage:
                        totals = totals.add(request)
            except (ValueError, TypeError, KeyError, AttributeError):
                metrics.append(RunMetrics(run.id, completed, None, None, True))
                continue
            uncertain |= missing or totals.total_tokens.reported_requests < totals.request_attempts
            metrics.append(RunMetrics(run.id, completed, invocations if stages and not missing else None,
                                      totals.total_tokens.total, uncertain))
        try:
            folder = self.documents.folder(identity)
            folder_status = ("Folder ready" if folder.is_dir() else "Folder not prepared")
            if folder.is_dir() and not (folder / "Job_Description.txt").is_file():
                folder_status += "; job description not exported"
        except (ApplicationError, OSError):
            folder_status = "Associated folder unavailable; retry or recover original"
        return ApplicationDetail(self.apps.get(identity), self.documents.list_versions(identity),
                                 runs, self.apps.event_history(identity), tuple(metrics),
                                 self.apps.recruitment_progress(identity), folder_status)

    def vacancy_review(self, identity, provenance=None):
        snapshot = self.apps.review_vacancy(identity)
        state = self.apps.matching.get_current_state(identity, provenance=provenance)
        return VacancyReview(snapshot, display_assessment(state), self.apps.list_summaries(job_id=identity, include_archived=True, metadata_only=True), provenance)

    def create_vacancy(self, review, *, use_assessment=False):
        selected = review.assessment.attempt if use_assessment else None
        record = self.apps.create_from_job(review.snapshot.original_job_id, version_id=review.snapshot.version_id,
            expected_snapshot=review.snapshot, assessment_id=selected.attempt_id if selected else None,
            current_matching_provenance=review.provenance)
        return CreatedApplication(record, self.folders.prepare(record.id))

    def create_manual(self, **values):
        record=self.apps.create_manual(**values)
        return CreatedApplication(record,self.folders.prepare(record.id))

    def prepare_generation_folder(self,identity):
        """Explicit preparation, separate from the read-only AI plan."""
        outcome=self.prepare_folder(identity)
        if outcome.path is None:
            raise ApplicationError('Application output folder unavailable: '+outcome.detail)
        return outcome

    def publish_generated(self,identity,run_id):
        """Register durable outputs and expose the intended editable final files.

        Full-run P07 is retained as history but never masquerades as the final
        letter. Registration and convenience publication are independently reported.
        """
        self.bind_application(identity)
        package=self.documents.register_generated(identity,run_id)
        run=self.repository.get_run(run_id)
        target={'quick':'P07','full':'P09','finalise':'P10'}[run.mode.value]
        wanted=(target,) if target=='P10' else ('P04',target)
        outputs=[];issues=list(package.issues)
        for stage in wanted:
            registration=next((r for r in package.documents if document_metadata(r.document).get('origin_stage')==stage
                               and r.inspection.integrity is Integrity.VERIFIED),None)
            if registration is None:
                issues.append(f'{stage}: final output unavailable');continue
            try:
                output=self.working.publish_main(identity,registration.document.id)
                outputs.append(output)
                if output.state!='ready':issues.append(f'{output.filename}: existing file preserved; choose a version in Documents to replace explicitly')
            except (ApplicationError,OSError,ValueError,TypeError,KeyError):
                issues.append(f'{stage}: registered version retained; could not publish editable file')
        return ApplicationPublication(package,tuple(outputs),tuple(issues))

    def open_main_output(self,identity,kind):
        from .application_external import LaunchResult
        self.bind_application(identity)
        working=self.working.main_copy(identity,kind)
        if not working:return LaunchResult(False,'editable_output_unavailable')
        config=self.tool_settings().get('editor',{})
        settings=EditorSettings(config.get('executable'),tuple(config.get('arguments',('{file}',))))
        return self.external.edit(identity,working.working_id,settings)

    def vacancy_choices(self):
        return tuple(v.job for v in self.apps.matching.list_job_views())

    def selected_advisory(self, identity, options):
        record = self.apps.get(identity)
        attempt = None
        if options.include_matching_advisory and record.preparation_match_json and record.job_id:
            assessment_id = json.loads(record.preparation_match_json).get("assessment_id")
            attempt = next((a for a in self.apps.matching.get_history(record.job_id) if a.attempt_id == assessment_id), None)
        return attempt

    def preflight(self, identity, options):
        self.bind_application(identity)
        return self.generation.preflight(identity, options, selected_matching_attempt=self.selected_advisory(identity, options))

    def resume_preflight(self, identity, run_id, *, options=None, force=False):
        self.bind_application(identity)
        kwargs = {"selected_matching_attempt": self.selected_advisory(identity, options)} if options else {}
        return self.generation.resume_preflight(identity, run_id, current_options=options, force_fresh=force, **kwargs)

    def artifact_preview(self, application_id, run_id, stage):
        run = self.repository.get_run(run_id)
        if run.application_id != application_id:
            raise ApplicationError("Run belongs to another application")
        reference = next((a for a in self.generation.artifact_inventory(run_id) if a.stage == stage), None)
        if reference is None:
            raise ApplicationError("Verified artifact unavailable")
        raw = _read(reference.file_path, MAX_ARTIFACT_BYTES)
        if digest(raw) != reference.output_hash:
            raise StorageError("Artifact changed during inspection")
        return raw.decode("utf-8")

    def inspection_for_approval(self, application_id, document_id):
        """Show the same warning categories before invoking canonical approval."""
        return self.documents.approval_requirements(application_id, document_id)

    def tool_settings(self):
        path = self.root / "user_data" / "application_tools.json"
        if not path.exists():
            return {}
        try:
            value = json.loads(_read(path, 16384))
            if not isinstance(value, dict):
                raise ValueError
            # Only the two supported settings groups; no credentials.
            return {k: v for k, v in value.items() if k in {"editor", "compiler"} and isinstance(v, dict)}
        except (ValueError, OSError, StorageError):
            raise ApplicationError("Private application tool settings are unreadable") from None

    def save_tool(self, name, settings):
        from .application_artifacts import _path_check, _exclusive_write
        from uuid import uuid4
        import os
        if name == "editor" and isinstance(settings, EditorSettings):
            value = {"executable": str(settings.executable) if settings.executable else None, "arguments": list(settings.arguments)}
        elif name == "compiler" and isinstance(settings, CompilerSettings):
            value = {"executable": str(settings.executable) if settings.executable else None,
                     "timeout_seconds": settings.timeout_seconds, "passes": settings.passes}
        else:
            raise ApplicationError("Unsupported local tool configuration")
        previous = self.tool_settings()
        previous[name] = value
        folder = self.root / "user_data"
        _path_check(folder, directory=True, missing=True)
        folder.mkdir(exist_ok=True)
        target = folder / "application_tools.json"
        _path_check(target, missing=True)
        temporary = folder / ("application_tools-" + uuid4().hex + ".tmp")
        _exclusive_write(temporary, json.dumps(previous, ensure_ascii=False).encode("utf-8"))
        # Explicit configuration update, distinct from immutable document publication.
        try:
            os.replace(temporary, target)
        except OSError:
            raise StorageError("Local tool settings could not be saved") from None
