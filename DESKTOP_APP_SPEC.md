# Windows Desktop Application Specification

## 1. Purpose and principles

Build a polished, dark-by-default Windows desktop application for personal LinkedIn vacancy discovery, screening, matching, application preparation/tracking, and job-search analysis. The application is local-first: candidate files, prompts, databases, logs, generated documents, and browser profiles remain on this computer except for data explicitly sent to LinkedIn through browser activity or to OpenAI during a requested AI operation. Keep the system understandable and maintainable for one user. Reuse proven business logic and prompt content where it is reliable; replace architectural constraints where they impede the finished product.

**Current support policy:** the desktop application is the standalone supported application. The canonical database is the sole supported database for ongoing operations. Original terminal scripts and their legacy databases are historical sources only; legacy CLI behavior and backward compatibility are not required. Retain the manual, non-destructive import workflow for one-off historical migration. Never write to, overwrite, or delete original legacy database files. Preserve canonical migrations, backups, validation, and recovery safeguards. Retire redundant legacy code progressively as replacement functionality is implemented and tested; do not make broad removals part of an unrelated stage.

The UI must not own business logic. It must remain responsive during scraping, API requests, file generation, and database work. Readiness is per-workflow: an unavailable API key or CV must not prevent use of configured scraping/database features. No first-launch wizard is required; optional guided setup and readiness checks are available from Settings.

## 2. Recommended stack and architecture

- **Python 3.10+ and PySide6 (Qt Widgets):** native Windows desktop controls, mature table/model support, accessibility, and worker/process integration. Widgets are a good fit for a data-heavy personal tool; Qt Quick would add QML complexity without a demonstrated need. Use a consistent dark palette and restrained styling.
- **SQLite:** appropriate for a single-user local application, simple backup, and transactional records. Use one canonical database instead of synchronised master/shortlist databases. Keep database access behind a small repository/service boundary; use short-lived connections and explicit transactions. Enable WAL where appropriate, foreign keys, busy timeout, and versioned migrations.
- **Existing Selenium and OpenAI client:** retain behind adapters initially. Selenium's page selectors and LinkedIn behavior remain a reliability risk; isolate selectors/browser lifecycle so it can be replaced if needed. OpenAI is the sole initial provider, behind a small provider-independent AI interface; do not build multi-provider selection or abstractions beyond the seam needed to isolate prompts, request/response validation, and errors.
- **Background work:** use `QProcess` for the first integration of existing script workflows where process isolation is valuable; capture stdout/stderr and exit status. For extracted in-process work, use QObject workers moved to QThread with signals for progress, result, error, and completion. Never share SQLite connections across threads. Cancellation is cooperative and only offered where safe.
- **Charts:** start with Qt Charts if its availability in the chosen PySide6 distribution is confirmed; otherwise use simple Qt-painted charts or Matplotlib only where charts justify the dependency. Avoid adding PyQtGraph without a demonstrated high-volume/interactive plotting need.
- **Packaging:** begin with PyInstaller one-folder Windows builds for easier diagnosis and browser/runtime support, then evaluate one-file only if startup and antivirus behavior are acceptable. Pin and test dependencies; document Chrome requirements and keep user data outside the install directory.

Suggested structure (adapt during implementation, avoid needless layers): `src/jobtool/` with `ui/`, `services/` (scrape, screen, match, applications, analytics), `data/` (repositories, migrations), `integrations/` (LinkedIn/Selenium, OpenAI, secret store), `config/`, and `main.py`; `tests/`, `resources/`, and packaging metadata at root. Backend modules must not import PySide6.

## 3. Main user areas

1. **Dashboard:** counts and recent activity for collected, screened, matched, and applied jobs; active task progress; configuration warnings; items needing attention. Every metric states its time window and denominator.
2. **Find Jobs:** create/edit/enable search configurations; run one or a workflow; show progress, counts, errors, and task history. Respect rate limits and provide a stop action when the underlying operation can stop safely.
3. **Job Database:** searchable/sortable/filterable table with configurable visible columns; detail view for description, source link, screening/matching results, notes, and application history. Preserve original source URL and collected data.
4. **Matching:** review score, strengths, gaps, rationale, assessment time/model; select and rerun assessments.
5. **Applications:** generate quick or full documents, review output paths, open LaTeX externally, finalise annotated letters, and manage application status, dates, notes, and history. Generating documents never implies submission.
6. **Analytics:** collection and screening counts over time, application activity/status, and interview/offer conversion. Define cohort/window and denominator; suppress or qualify percentages for small samples and distinguish unknown/no response.
7. **Settings/readiness:** profile/document paths, output location, browser/profile, searches, filters, models, and API configuration. Show workflow-specific Green (verified), Red (missing/failed), Amber (present, untested), Grey (optional/not applicable). A file's existence alone is not a successful verification.
8. **Prompt Manager:** browse the actual prompt files by workflow/category; view/edit/save, display modification time, open externally, back up before overwrite, restore available example defaults. Do not duplicate prompt bodies in source code.

## 4. Data model and application lifecycle

Replace the two current `jobs` databases with one canonical SQLite database, introduced through a tested, non-destructive import migration that first backs up both files and retains originals until validation. Proposed entities:

- `jobs`: stable internal ID; nullable LinkedIn job ID and URL; collected vacancy fields; first/last seen; description and hash; archive timestamp/reason. Description changes update the same job when identity is sufficiently strong and create a new observed version; they do not erase history.
- `job_identifiers`: job ID, identifier type/value, normalized value, source, first/last seen; unique constraints prevent assigning the same strong identifier to different active jobs. Preserve former URLs/IDs as aliases when LinkedIn changes them. LinkedIn numeric ID is the strongest key; canonical LinkedIn URL is next. If neither exists, compute a conservative fingerprint from normalized company, title, location, and description text, with description similarity used only to propose matches. A fingerprint is evidence, not proof: ambiguous matches are reported for user review, never auto-merged. Reposts with a new LinkedIn ID remain distinct vacancy episodes linked by an optional `repost_of_job_id`/related-job relation; do not collapse them solely because text resembles an earlier posting. Repeated observations of the same stable ID update `last_seen` and create a job version when meaningful fields change.
- `job_versions`: append-only snapshots or changed-field records, with observation time and description hash, so description changes can be audited and application snapshots remain understandable.
- `screening_runs` and `matching_runs`: append-only timestamped assessments, prompt content hash/version, model/provider, input job-version reference, structured result, and error state. Re-running after prompt/model/job changes creates a new run; prior assessments remain unchanged. The effective screening decision belongs to the current job version; failed and skipped attempts remain visible in history. A deterministic pass preserves an applicable effective AI acceptance or rejection while recording the evaluation and rule-set fingerprint. A new deterministic rejection supersedes an AI decision; removing that exclusion returns the job to basic passed, pending AI screening. Historical AI decisions are retained as history without automatically restoring them as effective decisions. Matching eligibility requires an effective AI KEEP for the current version.
- `applications`: independent record with nullable job reference (manual applications allowed), employer/title/source details snapshot, current status, key dates, notes, and created/updated timestamps. Multiple applications may reference the same vacancy (for example separate roles/recruitment cycles); the UI may warn about likely duplicates but must not enforce one application per job. Archive/soft-delete jobs; preserve application rows and snapshots if a job is archived or explicitly removed from active views.
- `application_events`: append-only status changes and user-recorded events, with timestamp and optional note. Document-generation events refer to document records; generated documents do not imply submission.
- `application_documents`: ID, application ID, document type (CV, cover letter, other), file path, version, generation timestamp, mode (quick/full/finalisation/manual/other as applicable), and structured non-secret metadata (for example prompt/model identifiers, source job-version ID, output format). Files stay on disk; rows track history and location. Versions are per application and document type, monotonically increasing, with original paths retained when a new version is produced. “Open previous version” resolves its stored path and reports missing files without deleting history. Backup of the database does not automatically include external documents; GUI backup must offer an explicit option to include linked document files and report excluded/missing paths. `application_events` may reference a document ID to record generation/finalisation, while status events remain separate.
- `search_configs`, `task_runs`, and `schema_version` as needed for persistent configuration, operation history, and migrations.

Statuses should distinguish vacancy processing from application progress. Suggested application statuses: `Not applied`, `Preparing`, `Ready to submit`, `Applied`, `Interview`, `Assessment`, `Offer`, `Rejected`, `Withdrawn`, `No response`, `Archived`. “Not applied” is a derived/default state for jobs without an application; an explicit application record begins at `Preparing`. Record submission only via an explicit user action. Manual applications may have no linked job. Keep snapshots so later vacancy edits do not rewrite application history.

### AI screening and expenditure

Only active vacancies with a successful deterministic pass for their current reliable version and active rule fingerprint are eligible for AI screening. The default pending mode processes vacancies awaiting an AI decision; an applicable existing acceptance or rejection is preserved even if the AI configuration has changed. Explicit outdated-assessment mode re-screens effective AI decisions with different or missing prompt/model/provider provenance. Explicit force mode re-screens all selected deterministically eligible vacancies. All modes respect current deterministic exclusions. Provide an advisory no-request preflight, an optional maximum number of logical assessments, separate request/retry counts, and reported token usage (including partial or unavailable usage). Monetary estimates remain unknown unless supported by reliable pricing. Use sequential requests, bounded retries, finite configured SDK timeouts and cooperative cancellation. If a vacancy version or eligibility changes while a request is in flight, store its assessment and usage in history without superseding the newer decision. Failed re-screening preserves an applicable successful decision. The desktop must distinguish completed, cancelled, request-limited and failed runs, including available usage if persistence fails.

### Identity and two-database reconciliation

During import, match records first by LinkedIn numeric ID, then normalized canonical LinkedIn job URL and extracted ID, then exact normalized strong fingerprint. Detect one-to-many and many-to-one identifier collisions, conflicting non-empty fields, and materially different descriptions as conflicts. Never use title alone or fuzzy similarity alone to merge automatically. Fuzzy candidate matches are included in the dry-run report for review. Preserve all source rows and provenance in an import ledger; where records are merged, retain alternate URLs/IDs and the union of observations/versions.

When `all_jobs.db` and `jobs.db` contain the same vacancy, the master row supplies scraped fields and screening state; shortlist-only matching fields/runs are retained as matching history. For conflicting values, prefer non-empty values with latest trustworthy `last_seen` for mutable scraped fields, earliest `first_seen` for first-seen date, and retain every conflicting value/provenance in the report/ledger rather than silently discarding it. Screening decisions are not overwritten by an older shortlist copy. Conflicts that cannot be resolved by these rules require explicit user choice before commit.

### Migration safety contract

Migration is an explicit GUI workflow with: (1) read-only source inspection; (2) dry-run report containing counts, invalid records/fields, duplicate groups, identifier collisions, conflicts, proposed resolutions, and warnings; (3) user review/choice for unresolved conflicts; (4) timestamped backup of both originals; (5) import into a new canonical database or staging copy; (6) record/field validation and referential-integrity checks; and (7) post-import comparison report. It is idempotent using source database identity, source row IDs, and a migration ledger so rerunning does not duplicate imported records. Validate required fields, types, enum values, timestamps, unique identities, and relationships; quarantine/report invalid rows rather than silently coercing or dropping them.

Rollback means discard the staged/new canonical DB and restore the application pointer to the untouched originals; it never edits source DBs. Originals remain untouched and available until migration validation succeeds and the user explicitly accepts the result. Test repeated dry runs/imports, rollback, and recovery against copies of representative real databases before use on originals. Do not recreate databases as a migration strategy.

## 5. Existing project assessment

**Verified in checkout:** historical scripts remain in the repository: `Find_jobs.py` launches scripts in subprocesses; `scraper.py` coordinates legacy callbacks and master DB writes; `Filter.py` screens and synchronizes accepted jobs; `matching.py` assesses legacy accepted jobs; and `application_pipeline.py` runs staged prompt generation. The desktop application uses the canonical database and service boundaries. The legacy scripts/databases are not supported for ongoing operations; only manual historical database import remains supported. `setup_local.py` copies missing example/profile files without overwriting existing destinations. Tkinter imports occur in `application_pipeline.py`. Declared requirements are OpenAI, Selenium, langdetect, python-dotenv; README specifies Python 3.10+ and Chrome.

- **Retain initially behind interfaces:** language detection, useful filter/matching logic, prompt stages, LaTeX outputs/templates, Selenium extraction pending live reliability assessment, and OpenAI integration pending error/response review.
- **Refactor:** remove terminal interaction and module-global state from workflow services; replace Tkinter with UI-provided inputs; make progress/errors structured; centralize DB transactions and configuration; make prompt paths consistently discoverable/editable.
- **Replace:** terminal menu as primary UI; dual-database synchronization; destructive refresh as routine data management. Replace with PySide6, canonical database, migrations, backup/restore.
- **Remove only after dependency/use verification:** obsolete paths, helpers, and duplicated legacy workflows. Do not infer obsolescence from names alone.

Key migration risk: current accepted-job removal on changed descriptions and separate DB transactions can break history or leave records inconsistent. Import must reconcile IDs, duplicates, screening/matching status, timestamps, and application history (which does not yet exist) without modifying originals. Personal files and the fictional John Smith example must remain distinct.

## 6. Privacy, setup, and reliability

Separate storage by purpose: **application data** (canonical DB, settings, logs, task history, backups) under a per-user Windows application-data directory; **personal candidate documents/prompts** and **generated applications** in user-selected folders, preserving current files in place unless the user chooses import/copy; **browser profile** in a dedicated local user-data folder with restricted access; **credentials** in Windows Credential Manager or DPAPI-backed secure storage, never in ordinary settings/logs. Provide GUI backup/restore for the DB/settings and optional linked document files. Backup is timestamped, integrity-checked, and restorable through a staged validation step; restore never overwrites the active database until validation and explicit confirmation. State clearly which externally selected files are included. Never log API keys or full candidate content. An environment-variable fallback may be used for development. Validate a key only through an explicit test action and never display its value. OpenAI requests must make clear that selected job/profile content leaves the device.

Use structured rotating logs with redaction, visible task errors and retry guidance, graceful shutdown, and automatic/explicit timestamped SQLite backups before migrations. Test restore, not just backup creation. Avoid silently retrying non-idempotent operations. Selenium cancellation may require quitting the browser; describe task state accurately if an operation cannot be interrupted immediately.

## 7. Development roadmap and milestones

### Phase 0 — discovery and decisions (current)
Document actual modules, schemas, data locations, workflows, and open decisions. **Complete when** migration inputs and key user decisions are recorded; no code/data changes.

### Phase 1 — working foundation, readiness, and data safety
Create the minimal project skeleton, pinned environment, automated test harness, logging, config/readiness model, versioned canonical DB, basic job-list query/view, GUI backup/restore, and safe import wizard with dry-run report using copies. Keep infrastructure limited to what these working features require. Test migrations, idempotency, conflicts, rollback, restore, and preservation from Phase 1. **Milestone:** a working desktop shell shows workflow readiness and a basic job list, imports copied legacy databases with a reviewed report, and backs up/restores through the GUI without changing originals.

### Phase 2 — shell and task framework
Build dark navigation, dashboard shell, task list, QProcess integration and structured task protocol. **Milestone:** run a harmless/mock task, observe progress/result/error, and close gracefully without UI freezes.

### Phase 3 — jobs and search configuration
Implement job table/detail and search configuration; adapt scraper behind service/process boundary; persist results to canonical DB; show failures and cancellation state. **Milestone:** mocked scrape works end-to-end; live LinkedIn validation is opt-in and separately documented.

### Phase 4 — filtering and matching
Port/refactor rules and AI assessments to services with structured validated outputs and histories. **Milestone:** fixtures and mocked API cover accepted/rejected/invalid/timeout paths; UI can review and rerun assessments.

### Phase 5 — applications and prompt manager
Extract generation from Tkinter; preserve full/quick distinctions and finalisation; add prompt manager, output review/opening, and explicit application lifecycle/events. **Milestone:** mocked generation writes reviewable outputs; generated documents do not mark as submitted; app records survive job edits/archive.

### Phase 6 — analytics and dashboard completion
Implement metrics with documented time windows/denominators and low-sample handling. **Milestone:** analytics match fixture-derived expected counts and clearly distinguish missing outcomes.

### Phase 7 — Windows release hardening
Add UI/service/database tests, error-path tests, packaging, upgrades, log/data locations, backup recovery instructions, and user documentation. **Milestone:** clean Windows install/upgrade works with existing data preserved; no secrets or personal files enter the build/repository.

Each phase depends on the earlier data contracts and remains independently usable. Automated tests should use temporary databases, fixture HTML, and mocked API/browser boundaries; do not make live LinkedIn or paid API calls in routine CI.

## 8. Decisions to confirm before irreversible implementation

No blocking architectural decision remains from the refinements above. Before implementation, the user will still need to choose source folders during setup/import and decide case-by-case whether to permanently delete archived records. Default behavior is to archive and preserve; permanent deletion is explicit, warned, and does not cascade into application/event/document history. OpenAI is the initial provider; the interface seam does not imply a commitment to add others.
