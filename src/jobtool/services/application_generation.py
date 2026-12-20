"""Durable generation and document metadata only; no AI or filesystem execution."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from enum import Enum
import hashlib
import json
from pathlib import Path
import re
import uuid
import ntpath

from ..data import connect, validate_application_database
from .ai_usage import AIRequestUsage, TokenUsage
from .applications import (ApplicationError, ApplicationNotFound, EventType, append_event,
                           fingerprint, json_text, now, occurrence, optional_text, positive_id,
                           require_application, require_owned, required_text)


class GenerationMode(str, Enum):
    FULL = "full"
    QUICK = "quick"
    FINALISE = "finalise"
    OTHER = "other"


class RunStatus(str, Enum):
    PLANNED = "planned"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class StageStatus(str, Enum):
    PLANNED = "planned"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    REUSED = "reused"
    SKIPPED = "skipped"


class DocumentOrigin(str, Enum):
    AI = "ai"
    USER = "user"
    IMPORTED = "imported"
    COMPILED = "compiled"


class DocumentRole(str, Enum):
    DRAFT = "draft"
    EDITED = "edited"
    ANNOTATED = "annotated"
    REVISED = "revised"
    FINALISED = "finalised"
    IMPORTED = "imported"
    COMPILED = "compiled"


class PublicationStatus(str, Enum):
    PENDING = "pending"
    PUBLISHED = "published"
    FAILED = "failed"
    HISTORICAL = "historical"
    UNVERIFIED = "unverified"


def identifier(value, label="identifier"):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise ApplicationError(f"Invalid {label}")
    return value


def _enum(value, expected):
    if not isinstance(value, expected):
        raise ApplicationError(f"Expected {expected.__name__}")
    return value.value


def _metadata(value=None):
    """Versioned, bounded compact metadata; not a store for raw text or prompts.

    Stage-specific contracts will further restrict these manifests in 6C/6D.
    This validates shape, identifiers, lengths and declared hash fields only.
    """
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ApplicationError("Metadata must be an object")

    def visit(item, depth=0, key=""):
        if depth > 8:
            raise ApplicationError("Metadata nesting is too deep")
        if key.endswith(("_hash", "_fingerprint")) or key in ("hash", "fingerprint"):
            fingerprint(item)
            return
        if key in {"raw_prompt", "raw_response", "candidate_text", "document_text", "api_key", "password", "secret"}:
            raise ApplicationError("Private content is not permitted in generation metadata")
        if isinstance(item, dict):
            for name, child in item.items():
                identifier(name, "metadata key")
                visit(child, depth + 1, name.lower())
        elif isinstance(item, (list, tuple)):
            for child in item:
                visit(child, depth + 1)
        elif isinstance(item, str):
            required_text(item, "metadata value", 512)
        elif item is not None and type(item) not in (int, float, bool):
            raise ApplicationError("Invalid metadata value")
    visit(value)
    try:
        encoded = json_text({"schema_version": 1, "data": value})
    except (TypeError, ValueError) as exc:
        raise ApplicationError("Metadata must be finite JSON data") from exc
    if len(encoded.encode("utf-8")) > 65536:
        raise ApplicationError("Metadata is too large")
    return encoded


@dataclass(frozen=True)
class RequestCheckpoint:
    """Append-only request-start/return events within the schema-v5 stage ledger."""
    attempt: int
    request_hash: str
    recorded_at: str
    phase: str
    request_sent: bool | None = None
    response_received: bool | None = None
    tokens: TokenUsage = TokenUsage()
    error_code: str | None = None

    def __post_init__(self):
        positive_id(self.attempt, 'provider attempt')
        fingerprint(self.request_hash, optional=False)
        required_text(self.recorded_at, 'request timestamp', 64)
        if self.phase not in {'start', 'return'} or not isinstance(self.tokens, TokenUsage):
            raise ApplicationError('Invalid request checkpoint')
        if self.error_code is not None:
            identifier(self.error_code, 'sanitised error code')
        if self.phase == 'start':
            if self.request_sent is not None or self.response_received is not None or self.tokens != TokenUsage() or self.error_code:
                raise ApplicationError('Request start cannot claim a provider result')
        elif (type(self.request_sent) is not bool or type(self.response_received) is not bool or
              (self.response_received and not self.request_sent)):
            raise ApplicationError('Invalid provider settlement status')


@dataclass(frozen=True)
class StageAccounting:
    """Individual invocations/requests are separate from logical stage execution."""
    local_failures: int = 0
    logical_starts: int = 0
    provider_invocations: int = 0
    potentially_sent_requests: int = 0
    validated_outputs: int = 0
    persisted_artifacts: int = 0
    retries: int = 0
    request_usage: tuple[AIRequestUsage, ...] = ()
    expenditure_uncertain: bool = False
    request_checkpoints: tuple[RequestCheckpoint, ...] = ()
    publication_hash: str | None = None

    def __post_init__(self):
        for name in ("local_failures", "logical_starts", "provider_invocations", "potentially_sent_requests",
                     "validated_outputs", "persisted_artifacts", "retries"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ApplicationError("Accounting counters must be non-negative integers")
        if type(self.expenditure_uncertain) is not bool or not isinstance(self.request_usage, tuple) or not all(isinstance(item, AIRequestUsage) for item in self.request_usage):
            raise ApplicationError("Invalid stage usage")
        received = sum(item.response_received for item in self.request_usage)
        if not (len(self.request_usage) <= self.potentially_sent_requests <= self.provider_invocations
                and self.persisted_artifacts <= self.validated_outputs <= received
                and self.retries <= self.provider_invocations and self.logical_starts <= 1):
            raise ApplicationError("Inconsistent stage accounting")
        if not isinstance(self.request_checkpoints, tuple):
            raise ApplicationError('Invalid request checkpoint history')
        fingerprint(self.publication_hash)
        for i, event in enumerate(self.request_checkpoints):
            if (not isinstance(event, RequestCheckpoint) or event.attempt != i // 2 + 1 or
                    event.phase != ('start' if i % 2 == 0 else 'return') or
                    (i % 2 and event.request_hash != self.request_checkpoints[i-1].request_hash)):
                raise ApplicationError('Invalid request checkpoint sequence')
        if self.request_checkpoints:
            returned = tuple(e for e in self.request_checkpoints if e.phase == 'return')
            sent = tuple(e for e in returned if e.request_sent)
            invocations = sum(e.error_code != 'stopped_before_invocation' for e in returned)
            if self.provider_invocations != invocations or self.potentially_sent_requests != len(sent):
                raise ApplicationError('Request counters disagree with durable checkpoints')
            if any(usage.response_received != event.response_received or usage.tokens != event.tokens or
                   (event.error_code is not None and usage.error_code != event.error_code)
                   for usage, event in zip(self.request_usage, sent)):
                raise ApplicationError('Usage disagrees with durable request settlement')

    def encode(self):
        return _metadata(asdict(self))

    @classmethod
    def decode(cls, encoded):
        if encoded is None:
            return cls()
        envelope = json.loads(encoded)
        if envelope.get("schema_version") != 1 or not isinstance(envelope.get("data"), dict):
            raise ApplicationError("Unsupported stage accounting metadata")
        data = envelope["data"]
        data["request_usage"] = tuple(AIRequestUsage(row["response_received"], TokenUsage(**row["tokens"]), row["error_code"])
                                      for row in data["request_usage"])
        data['request_checkpoints'] = tuple(RequestCheckpoint(**{**row, 'tokens': TokenUsage(**row['tokens'])})
                                            for row in data.get('request_checkpoints', ()))
        return cls(**data)

    def extends(self, previous):
        # Already recorded counts and per-request records cannot disappear.
        fields = ("local_failures", "logical_starts", "provider_invocations", "potentially_sent_requests",
                  "validated_outputs", "persisted_artifacts", "retries")
        return (all(getattr(self, name) >= getattr(previous, name) for name in fields)
                and self.request_usage[:len(previous.request_usage)] == previous.request_usage
                and self.request_checkpoints[:len(previous.request_checkpoints)] == previous.request_checkpoints
                and (previous.publication_hash is None or self.publication_hash == previous.publication_hash)
                and (not previous.expenditure_uncertain or self.expenditure_uncertain))


@dataclass(frozen=True)
class GenerationRun:
    id: str
    application_id: int
    parent_run_id: str | None
    mode: GenerationMode
    status: RunStatus
    created_at: str
    started_at: str | None
    completed_at: str | None
    plan_json: str = field(repr=False)
    context_json: str = field(repr=False)
    summary_json: str | None = field(repr=False)
    error_code: str | None


@dataclass(frozen=True)
class StageAttempt:
    id: int
    run_id: str
    stage: str
    attempt: int
    status: StageStatus
    created_at: str
    started_at: str | None
    completed_at: str | None
    dependencies_json: str = field(repr=False)
    input_hash: str | None
    contract_version: int | None
    artifact_ref: str | None = field(repr=False)
    output_hash: str | None
    reused_attempt_id: int | None
    accounting_json: str | None = field(repr=False)
    error_code: str | None


@dataclass(frozen=True)
class DocumentVersion:
    id: int
    application_id: int
    document_type: str
    file_path: str = field(repr=False)
    version: int
    origin: str
    role: str | None
    file_format: str | None
    content_hash: str | None
    parent_id: int | None
    source_document_id: int | None
    generation_run_id: str | None
    stage_attempt_id: int | None
    publication_status: PublicationStatus
    actual_created_at: str | None
    date_precision: str
    registered_at: str | None
    legacy_generated_at: str
    approved: bool
    metadata_json: str | None = field(repr=False)


def _run(row):
    return GenerationRun(row["id"], row["application_id"], row["parent_run_id"], GenerationMode(row["mode"]),
                         RunStatus(row["status"]), row["created_at"], row["started_at"], row["completed_at"],
                         row["plan_json"], row["context_json"], row["summary_json"], row["error_code"])


def _stage(row):
    return StageAttempt(row["id"], row["run_id"], row["stage"], row["attempt"], StageStatus(row["status"]),
                        row["created_at"], row["started_at"], row["completed_at"], row["dependencies_json"],
                        row["input_hash"], row["contract_version"], row["artifact_ref"], row["output_hash"],
                        row["reused_attempt_id"], row["accounting_json"], row["error_code"])


def _document(row):
    return DocumentVersion(row["id"], row["application_id"], row["document_type"], row["file_path"], row["version"],
                           row["origin"], row["role"], row["file_format"], row["content_hash"], row["parent_id"],
                           row["source_document_id"], row["generation_run_id"], row["stage_attempt_id"],
                           PublicationStatus(row["publication_status"]), row["actual_created_at"], row["date_precision"],
                           row["registered_at"], row["generated_at"], bool(row["approved"]), row["metadata_json"])


DOCUMENT_QUERY = """SELECT d.*,EXISTS(SELECT 1 FROM application_events e WHERE e.document_id=d.id
    AND e.application_id=d.application_id AND e.event_type='document_approved') AS approved FROM application_documents d"""


def _get_run(db, run_id):
    row = db.execute("SELECT * FROM application_generation_runs WHERE id=?", (identifier(run_id, "run ID"),)).fetchone()
    if row is None:
        raise ApplicationNotFound("Generation run not found")
    return row


def _get_stage(db, stage_id):
    row = db.execute("SELECT * FROM application_generation_stages WHERE id=?", (positive_id(stage_id),)).fetchone()
    if row is None:
        raise ApplicationNotFound("Generation stage attempt not found")
    return row


RUN_TERMINAL = set(RunStatus) - {RunStatus.PLANNED, RunStatus.RUNNING}
STAGE_TERMINAL = set(StageStatus) - {StageStatus.PLANNED, StageStatus.RUNNING}


class ApplicationGenerationService:
    """Persistence seam for later orchestrators, with no external side effects."""
    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        validate_application_database(self.database_path)

    def create_run(self, application_id, mode: GenerationMode, *, plan, parent_run_id=None):
        frozen = _metadata(plan)
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            application = require_application(db, application_id)
            if parent_run_id is not None:
                parent = require_owned(db, "application_generation_runs", identifier(parent_run_id), application_id)
                if RunStatus(parent["status"]) not in RUN_TERMINAL:
                    raise ApplicationError("A resumed run requires a terminal parent")
            run_id, stamp = str(uuid.uuid4()), now()
            # Keep compact vacancy and matching references; no candidate text.
            vacancy_hash = hashlib.sha256(json_text({name: application[name] for name in (
                "company_snapshot", "title_snapshot", "source_url_snapshot", "location_snapshot", "country_snapshot",
                "description_snapshot", "snapshot_job_id", "snapshot_version_id", "snapshot_origin")}).encode("utf-8")).hexdigest()
            context = json_text({"schema_version": 1, "application_storage_key": application["storage_key"],
                                 "job_id": application["snapshot_job_id"], "version_id": application["snapshot_version_id"],
                                 "vacancy_hash": vacancy_hash,
                                 "matching": json.loads(application["preparation_match_json"]) if application["preparation_match_json"] else None})
            db.execute("""INSERT INTO application_generation_runs
                (id,application_id,parent_run_id,mode,status,created_at,plan_json,context_json) VALUES(?,?,?,?,?,?,?,?)""",
                (run_id, application_id, parent_run_id, _enum(mode, GenerationMode), RunStatus.PLANNED.value, stamp, frozen, context))
            append_event(db, application_id, EventType.GENERATION_CREATED, occurred_at=stamp, run_id=run_id)
            return _run(_get_run(db, run_id))

    def get_run(self, run_id):
        with connect(self.database_path, require_existing=True) as db:
            return _run(_get_run(db, run_id))

    def run_history(self, application_id):
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN")
            require_application(db, application_id)
            return tuple(_run(r) for r in db.execute("SELECT * FROM application_generation_runs WHERE application_id=? ORDER BY created_at,id", (application_id,)))

    def application_stage_history(self, application_id):
        """One metadata-only read, scoped to the selected application's runs."""
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN")
            require_application(db, application_id)
            return tuple(_stage(row) for row in db.execute(
                """SELECT s.* FROM application_generation_stages s
                   JOIN application_generation_runs r ON r.id=s.run_id
                   WHERE r.application_id=? ORDER BY s.id""", (application_id,)))

    def transition_run(self, run_id, status: RunStatus, *, summary=None, error_code=None):
        _enum(status, RunStatus)
        if error_code is not None:
            identifier(error_code, "sanitised error code")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = _get_run(db, run_id)
            prior = RunStatus(row["status"])
            allowed = (prior is RunStatus.PLANNED and status in {RunStatus.RUNNING, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.INTERRUPTED}
                       or prior is RunStatus.RUNNING and status in RUN_TERMINAL)
            if not allowed:
                raise ApplicationError("Invalid generation run transition")
            stamp = now()
            if status in RUN_TERMINAL:
                if db.execute("SELECT 1 FROM application_generation_stages WHERE run_id=? AND status IN ('planned','running') LIMIT 1", (run_id,)).fetchone():
                    raise ApplicationError("Settle outstanding stage attempts first")
                if status in {RunStatus.SUCCEEDED, RunStatus.PARTIAL}:
                    if not db.execute("SELECT 1 FROM application_generation_stages WHERE run_id=? AND status IN ('succeeded','reused') LIMIT 1", (run_id,)).fetchone():
                        raise ApplicationError("Completed or partial run requires successful or reused output")
                if status is RunStatus.SUCCEEDED:
                    if db.execute("""SELECT 1 FROM application_generation_stages s WHERE run_id=? AND status NOT IN ('succeeded','reused','skipped')
                        AND attempt=(SELECT MAX(attempt) FROM application_generation_stages WHERE run_id=s.run_id AND stage=s.stage)""", (run_id,)).fetchone():
                        raise ApplicationError("Successful run has unsuccessful latest stages")
                append_event(db, row["application_id"], EventType.GENERATION_FINISHED, occurred_at=stamp,
                             run_id=run_id, metadata={"status": status.value})
            db.execute("UPDATE application_generation_runs SET status=?,started_at=?,completed_at=?,summary_json=?,error_code=? WHERE id=?",
                       (status.value, stamp if status is RunStatus.RUNNING else row["started_at"], stamp if status in RUN_TERMINAL else None,
                        _metadata(summary) if summary is not None else None, error_code, run_id))
            return _run(_get_run(db, run_id))

    def create_stage(self, run_id, stage, *, dependencies=None, input_hash=None, contract_version=None):
        identifier(stage, "stage")
        fingerprint(input_hash)
        if contract_version is not None:
            positive_id(contract_version, "contract version")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            run = _get_run(db, run_id)
            if RunStatus(run["status"]) in RUN_TERMINAL:
                raise ApplicationError("Cannot append to a terminal run")
            prior = db.execute("SELECT status,attempt FROM application_generation_stages WHERE run_id=? AND stage=? ORDER BY attempt DESC LIMIT 1", (run_id, stage)).fetchone()
            if prior and StageStatus(prior["status"]) not in {StageStatus.FAILED, StageStatus.INTERRUPTED, StageStatus.CANCELLED}:
                raise ApplicationError("Previous stage attempt is not retryable")
            cursor = db.execute("""INSERT INTO application_generation_stages
                (run_id,stage,attempt,status,created_at,dependencies_json,input_hash,contract_version) VALUES(?,?,?,?,?,?,?,?)""",
                (run_id, stage, prior["attempt"] + 1 if prior else 1, StageStatus.PLANNED.value, now(), _metadata(dependencies), input_hash, contract_version))
            return _stage(_get_stage(db, cursor.lastrowid))

    def stage_history(self, run_id):
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN")
            _get_run(db, run_id)
            return tuple(_stage(row) for row in db.execute("SELECT * FROM application_generation_stages WHERE run_id=? ORDER BY id", (run_id,)))

    def get_stage(self, stage_id):
        with connect(self.database_path, require_existing=True) as db:
            return _stage(_get_stage(db, stage_id))

    def record_stage_accounting(self, stage_id, accounting: StageAccounting):
        """Record cumulative accounting at safe checkpoints of a running attempt."""
        if not isinstance(accounting, StageAccounting):
            raise ApplicationError("Expected stage accounting")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = _get_stage(db, stage_id)
            if row["status"] != StageStatus.RUNNING.value or _get_run(db, row["run_id"])["status"] != RunStatus.RUNNING.value:
                raise ApplicationError("Only running attempts accept accounting checkpoints")
            if not accounting.extends(StageAccounting.decode(row["accounting_json"])):
                raise ApplicationError("Accounting must preserve recorded usage")
            if any(event.request_hash != row['input_hash'] for event in accounting.request_checkpoints):
                raise ApplicationError('Request checkpoint fingerprint disagrees with stage')
            db.execute("UPDATE application_generation_stages SET accounting_json=? WHERE id=?", (accounting.encode(), stage_id))
            return _stage(_get_stage(db, stage_id))

    def transition_stage(self, stage_id, status: StageStatus, *, artifact_ref=None, output_hash=None,
                         reused_attempt_id=None, accounting: StageAccounting | None = None, error_code=None):
        _enum(status, StageStatus)
        fingerprint(output_hash)
        if accounting is not None and not isinstance(accounting, StageAccounting):
            raise ApplicationError("Expected stage accounting")
        if error_code is not None:
            identifier(error_code, "sanitised error code")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = _get_stage(db, stage_id)
            run = _get_run(db, row["run_id"])
            prior = StageStatus(row["status"])
            allowed = (prior is StageStatus.PLANNED and status in {StageStatus.RUNNING, StageStatus.REUSED, StageStatus.SKIPPED, StageStatus.CANCELLED, StageStatus.FAILED, StageStatus.INTERRUPTED}
                       or prior is StageStatus.RUNNING and status in STAGE_TERMINAL - {StageStatus.REUSED, StageStatus.SKIPPED})
            if not allowed or RunStatus(run["status"]) in RUN_TERMINAL:
                raise ApplicationError("Invalid stage transition")
            if status in {StageStatus.RUNNING, StageStatus.SUCCEEDED, StageStatus.REUSED} and run["status"] != RunStatus.RUNNING.value:
                raise ApplicationError("Run must be running")
            if status is StageStatus.REUSED:
                source = _get_stage(db, reused_attempt_id)
                source_run = _get_run(db, source["run_id"])
                if (source_run["application_id"] != run["application_id"] or source["stage"] != row["stage"]
                        or source["status"] not in (StageStatus.SUCCEEDED.value, StageStatus.REUSED.value)
                        or not row["input_hash"] or source["input_hash"] != row["input_hash"]
                        or row["contract_version"] is None or source["contract_version"] != row["contract_version"] or not source["output_hash"]):
                    raise ApplicationError("Incompatible reused stage")
                if accounting is not None and accounting != StageAccounting():
                    raise ApplicationError("A reused stage cannot record new requests")
                if (artifact_ref is not None and artifact_ref != source["artifact_ref"] or
                        output_hash is not None and output_hash != source["output_hash"]):
                    raise ApplicationError("Reused artifact does not match the source")
                artifact_ref, output_hash = source["artifact_ref"], source["output_hash"]
            elif reused_attempt_id is not None:
                raise ApplicationError("Reuse reference requires reused status")
            if status in {StageStatus.SUCCEEDED, StageStatus.REUSED}:
                required_text(artifact_ref, "artifact reference", 1024)
                fingerprint(output_hash, optional=False)
            if prior is StageStatus.PLANNED and status is not StageStatus.RUNNING and accounting is not None and accounting.provider_invocations:
                raise ApplicationError("An unstarted stage cannot record an invocation")
            if status is StageStatus.RUNNING and (artifact_ref is not None or output_hash is not None):
                raise ApplicationError("A running stage has no completed output")
            previous_accounting = StageAccounting.decode(row["accounting_json"])
            if accounting is not None and not accounting.extends(previous_accounting):
                raise ApplicationError("Accounting must preserve recorded usage")
            if accounting is not None and any(event.request_hash != row['input_hash'] for event in accounting.request_checkpoints):
                raise ApplicationError('Request checkpoint fingerprint disagrees with stage')
            if status is StageStatus.INTERRUPTED and prior is StageStatus.RUNNING:
                accounting = accounting or previous_accounting
                # Legacy records lack authoritative request-start/return checkpoints.
                # Managed v5 runs can distinguish a local interruption from an ambiguous request.
                managed = bool(json.loads(run['plan_json'])['data'].get('snapshot_hash'))
                pending = bool(accounting.request_checkpoints and accounting.request_checkpoints[-1].phase == 'start')
                if not managed or pending:
                    accounting = replace(accounting, expenditure_uncertain=True)
            stamp = now()
            db.execute("""UPDATE application_generation_stages SET status=?,started_at=?,completed_at=?,artifact_ref=?,output_hash=?,
                reused_attempt_id=?,accounting_json=?,error_code=? WHERE id=?""",
                (status.value, stamp if status is StageStatus.RUNNING else row["started_at"], stamp if status in STAGE_TERMINAL else None,
                 optional_text(artifact_ref, "artifact reference", 1024), output_hash, reused_attempt_id,
                 accounting.encode() if accounting is not None else row["accounting_json"], error_code, stage_id))
            return _stage(_get_stage(db, stage_id))

    def register_document(self, application_id, *, document_type, file_path, origin: DocumentOrigin,
                          role: DocumentRole, file_format, content_hash=None, parent_id=None, source_document_id=None,
                          run_id=None, stage_id=None, actual_created_at=None, publication=PublicationStatus.PENDING, metadata=None,
                          historical_identity=None):
        identifier(document_type, "document type")
        identifier(file_format, "file format")
        path = required_text(file_path, "document path", 4096)
        fingerprint(content_hash)
        _enum(origin, DocumentOrigin); _enum(role, DocumentRole); _enum(publication, PublicationStatus)
        if publication is PublicationStatus.PUBLISHED:
            fingerprint(content_hash, optional=False)
        if publication is PublicationStatus.FAILED:
            raise ApplicationError("Reserve publication before recording failure")
        actual, precision = occurrence(actual_created_at)
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            require_application(db, application_id)
            if historical_identity is not None:
                if origin is not DocumentOrigin.IMPORTED or publication is not PublicationStatus.PENDING:
                    raise ApplicationError("Historical association requires an import reservation")
                source_identity, item_identity = historical_identity
                fingerprint(source_identity, optional=False); fingerprint(item_identity, optional=False)
                fingerprint(content_hash, optional=False)
                prior = db.execute("SELECT * FROM application_import_ledger WHERE source_identity=? AND item_identity=?",
                                   historical_identity).fetchone()
                if prior:
                    if (prior["application_id"], prior["source_hash"], prior["association_certainty"]) != (application_id, content_hash, "confirmed"):
                        raise ApplicationError("Historical source conflicts with prior association")
                    existing = require_owned(db, "application_documents", prior["document_id"], application_id)
                    if existing["document_type"] != document_type or existing["file_format"] != file_format:
                        raise ApplicationError("Historical source has a different document type")
                    return _document(db.execute(DOCUMENT_QUERY + " WHERE d.id=?", (existing["id"],)).fetchone())
            if parent_id is not None:
                parent = require_owned(db, "application_documents", positive_id(parent_id), application_id)
                if parent["document_type"].casefold() != document_type.casefold() or parent["publication_status"] in ("pending", "failed"):
                    raise ApplicationError("Invalid parent document version")
            if source_document_id is not None:
                source = require_owned(db, "application_documents", positive_id(source_document_id), application_id)
                if source["publication_status"] in ("pending", "failed"):
                    raise ApplicationError("Source document is not registered")
            if origin is DocumentOrigin.COMPILED or role is DocumentRole.COMPILED:
                if (origin is not DocumentOrigin.COMPILED or role is not DocumentRole.COMPILED or file_format.lower() != "pdf"
                        or source_document_id is None or source["file_format"] != "tex" or not source["content_hash"]
                        or source["document_type"].casefold() != document_type.casefold()):
                    raise ApplicationError("Compiled PDF requires its exact registered LaTeX source")
            run_mode = None
            if run_id is not None:
                run_mode = require_owned(db, "application_generation_runs", identifier(run_id), application_id)["mode"]
            if stage_id is not None:
                stage = _get_stage(db, stage_id)
                if run_id != stage["run_id"]:
                    raise ApplicationError("Stage does not belong to selected run")
                if publication is PublicationStatus.PUBLISHED and stage["status"] not in ("running", "succeeded", "reused"):
                    raise ApplicationError("Stage has no publishable output")
            if origin is DocumentOrigin.AI and (run_id is None or stage_id is None):
                raise ApplicationError("AI document requires run and stage provenance")
            # Do not let a new version point at a previously registered filename.
            # Case-fold and normalise separators for Windows; no actual file access.
            normal = ntpath.normcase(ntpath.normpath(path))
            if any(ntpath.normcase(ntpath.normpath(r[0])) == normal for r in db.execute(
                    "SELECT file_path FROM application_documents WHERE application_id=? OR ?!='imported'", (application_id, origin.value))):
                raise ApplicationError("Document path is already registered")
            version = db.execute("SELECT COALESCE(MAX(version),0)+1 FROM application_documents WHERE application_id=? AND lower(document_type)=lower(?)", (application_id, document_type)).fetchone()[0]
            stamp = now()
            cursor = db.execute("""INSERT INTO application_documents (application_id,document_type,file_path,version,generated_at,
                generation_mode,metadata_json,origin,role,file_format,content_hash,parent_id,source_document_id,generation_run_id,
                stage_attempt_id,actual_created_at,date_precision,registered_at,publication_status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (application_id, document_type, path, version, actual or stamp, run_mode, _metadata(metadata), origin.value, role.value,
                 file_format, content_hash, parent_id, source_document_id, run_id, stage_id, actual, precision, stamp, publication.value))
            append_event(db, application_id, EventType.DOCUMENT_RESERVED if publication is PublicationStatus.PENDING else EventType.DOCUMENT_REGISTERED,
                         occurred_at=stamp, document_id=cursor.lastrowid, run_id=run_id)
            if historical_identity is not None:
                db.execute("""INSERT INTO application_import_ledger (source_identity,item_identity,source_hash,application_id,
                    document_id,registered_at,association_certainty,metadata_json) VALUES(?,?,?,?,?,?,?,?)""",
                    (*historical_identity, content_hash, application_id, cursor.lastrowid, stamp, "confirmed", _metadata()))
            return _document(db.execute(DOCUMENT_QUERY + " WHERE d.id=?", (cursor.lastrowid,)).fetchone())

    def complete_publication(self, application_id, document_id, *, content_hash=None, actual_created_at=None, failed=False):
        if type(failed) is not bool:
            raise ApplicationError("Failure must be Boolean")
        fingerprint(content_hash, optional=failed)
        actual, precision = occurrence(actual_created_at)
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = require_owned(db, "application_documents", positive_id(document_id), positive_id(application_id))
            if row["publication_status"] != PublicationStatus.PENDING.value:
                raise ApplicationError("Only pending publication can be completed")
            if row["content_hash"] is not None and content_hash is not None and row["content_hash"] != content_hash:
                raise ApplicationError("Published content does not match the reservation")
            if actual is not None and row["actual_created_at"] is not None and actual != row["actual_created_at"]:
                raise ApplicationError("Publication date does not match the reservation")
            if not failed and row["stage_attempt_id"] is not None:
                stage = _get_stage(db, row["stage_attempt_id"])
                if stage["status"] not in ("running", "succeeded", "reused"):
                    raise ApplicationError("Stage has no publishable output")
            stamp = now()
            db.execute("UPDATE application_documents SET publication_status=?,content_hash=?,registered_at=?,actual_created_at=?,date_precision=? WHERE id=?",
                       (PublicationStatus.FAILED.value if failed else PublicationStatus.PUBLISHED.value,
                        content_hash or row["content_hash"], stamp, actual or row["actual_created_at"],
                        precision if actual is not None else row["date_precision"], document_id))
            append_event(db, application_id, EventType.DOCUMENT_FAILED if failed else EventType.DOCUMENT_REGISTERED,
                         occurred_at=stamp, document_id=document_id, run_id=row["generation_run_id"])
            return _document(db.execute(DOCUMENT_QUERY + " WHERE d.id=?", (document_id,)).fetchone())

    def approve_document(self, application_id, document_id, *, review_warnings=()):
        if not isinstance(review_warnings, tuple):
            raise ApplicationError("Review warnings must be immutable")
        for warning in review_warnings:
            identifier(warning, "review warning")
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = require_owned(db, "application_documents", positive_id(document_id), positive_id(application_id))
            if row["publication_status"] not in ("published", "historical") or not row["content_hash"]:
                raise ApplicationError("Approval requires registered, fingerprinted content")
            if not db.execute("SELECT 1 FROM application_events WHERE application_id=? AND document_id=? AND event_type=?", (application_id, document_id, EventType.DOCUMENT_APPROVED.value)).fetchone():
                append_event(db, application_id, EventType.DOCUMENT_APPROVED, occurred_at=now(), document_id=document_id,
                             metadata={"content_hash": row["content_hash"], **({"acknowledged_warnings": review_warnings} if review_warnings else {})})
            return _document(db.execute(DOCUMENT_QUERY + " WHERE d.id=?", (document_id,)).fetchone())

    def document_history(self, application_id):
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN")
            require_application(db, application_id)
            return tuple(_document(row) for row in db.execute(DOCUMENT_QUERY + " WHERE d.application_id=? ORDER BY d.document_type,d.version", (application_id,)))

    def get_document(self, application_id, document_id):
        with connect(self.database_path, require_existing=True) as db:
            row = db.execute(DOCUMENT_QUERY + " WHERE d.application_id=? AND d.id=?", (positive_id(application_id), positive_id(document_id))).fetchone()
            if row is None:
                raise ApplicationNotFound("Document version not found")
            return _document(row)

    def register_import(self, application_id, *, source_identity, item_identity, source_hash=None,
                        document_id=None, confirmed=False, metadata=None):
        required_text(source_identity, "source identity", 4096)
        required_text(item_identity, "item identity", 4096)
        fingerprint(source_hash)
        if type(confirmed) is not bool:
            raise ApplicationError("Association confirmation must be Boolean")
        encoded = _metadata(metadata)
        certainty = "confirmed" if confirmed else "uncertain"
        with connect(self.database_path, require_existing=True) as db:
            db.execute("BEGIN IMMEDIATE")
            require_application(db, application_id)
            if document_id is not None:
                require_owned(db, "application_documents", positive_id(document_id), application_id)
            row = db.execute("SELECT * FROM application_import_ledger WHERE source_identity=? AND item_identity=?", (source_identity, item_identity)).fetchone()
            if row:
                if (row["application_id"], row["document_id"], row["source_hash"], row["association_certainty"], row["metadata_json"]) != (application_id, document_id, source_hash, certainty, encoded):
                    raise ApplicationError("Historical source registration conflicts with prior association")
                return row["id"]
            return db.execute("""INSERT INTO application_import_ledger (source_identity,item_identity,source_hash,application_id,
                document_id,registered_at,association_certainty,metadata_json) VALUES(?,?,?,?,?,?,?,?)""",
                (source_identity, item_identity, source_hash, application_id, document_id, now(), certainty, encoded)).lastrowid
