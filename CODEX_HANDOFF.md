# CODEX Handoff

## Current architectural policy (effective Stage 4B)

- The standalone desktop application and canonical database are the only supported path for ongoing application operations. Legacy terminal workflows and their original databases are no longer required to remain operational.
- Keep manual, non-destructive import for one-off historical migration. Preserve imported records and provenance; never write to, overwrite, or delete original legacy database files. Canonical schema migrations, backups, validation, and recovery remain required.
- Do not undertake a broad legacy-code removal exercise during a focused stage. Retire redundant code progressively after its replacement is implemented and tested. The previously proposed Stage 4F legacy compatibility stage is cancelled.
- This policy supersedes earlier roadmap language below that called for retaining terminal parity or CLI wrappers. Those descriptions remain historical implementation notes, not current requirements.

_Reviewed: 2026-12-17_

## Current state

The checkout was `main` at `151bb90` before this Step 1 change (`origin/main` at inspection); the working tree was clean at task start. Phase 1 provides a PySide6 shell, readiness summary, canonical SQLite store, basic job table, staged legacy import, backup/restore, and QThread execution for database/file operations.

Phase 2 Step 1 adds backend-only progress/cancellation contracts and a canonical SQLite job repository. No original user database was accessed. No legacy workflow, UI, prompt, schema, or personal-data changes were made.

## Backend execution map (verified source behavior)

| Workflow | Start, inputs and outputs | Data/storage | Progress, errors and integration status |
|---|---|---|---|
| Launcher/orchestration | `Find_jobs.py:main()` is an input-driven terminal menu. `run_script()` starts scripts with `subprocess.run([sys.executable, ...])`; `run_all()` runs scrape → filter → match sequentially and stops on a nonzero return. | Child scripts inherit project cwd/interpreter; no canonical DB abstraction passed in. | Historical workflow only; it is not supported for ongoing operations under the current standalone desktop policy. |
| Scraping | `scraper.py` reads `SEARCH_LIST_MODULE.search_list()`; each entry supplies search name, country, URL. It configures one `LinkedinScraper`, runs each `Query` sequentially with limit 200, and persists callback `EventData`. `custom_linkedin_scraper.py:LinkedinScraper.run()` navigates, checks login, extracts cards/details, scrolls and paginates. | `scraper.py:on_data()` writes `Output/all_jobs.db`; description changes reset screening and remove the accepted row from `Output/jobs.db`. `database.py` helpers perform the cross-file updates. | `scraper.py` uses module globals for current search/country/page/counters/tracker. **Importing `scraper.py` executes the full scrape at module scope**: it initializes DBs, constructs a scraper, registers `atexit`, runs searches and writes statistics. It is not safe to import/call from Qt. The custom scraper class itself is synchronously callable and emits callbacks, but its Chrome driver must be single-owner. Login fallback can wait up to 600 seconds; sleeps and Selenium waits are blocking; no cancellation token exists. |
| Basic/AI filtering | `Filter.py:main()` loads personal/example rules and prompts, fetches all master jobs, checks missing fields and deterministic filters, then calls AI for pending jobs. `analyse_job(job,prompt)` sends one job per sequential Responses API request and parses JSON. | Reads/writes master `jobs`; accepted jobs are copied to shortlist via `upsert_accepted_job`; rejected jobs are removed via helper. Writes summary to `LOG_FILE`. | Prints per-job state; catches screening/API exceptions per job and stores failure state. No callback/progress interface. `OpenAI()` is constructed at module import (so importing can fail before work begins if credentials are unavailable); client is module-global. The core filter functions are reusable, but `main()` couples querying, console output, API and legacy persistence. |
| AI matching | `matching.py:main()` loads candidate evidence/prompt and reads accepted jobs not marked completed. `analyse_job()` calls Responses API sequentially; `save_match()` validates/records result. | Reads/writes shortlist `jobs` matching fields, and mirrors status/error to master `jobs`. Writes log summary. | Per-job prints, catches errors, writes status. Client is module-global and constructed at import. No timeout override, progress callback, cancellation, or canonical DB adapter. Functions are directly callable only with module import side effects and old DB semantics addressed. |
| Application generation | `application_pipeline.py:main()` selects full, quick, or finalise mode. `build_application(client, quick)` reads profile files and prompt stages P01–P10, asks for job file/output directory/instructions, then calls OpenAI sequentially and writes intermediate JSON/LaTeX artifacts. Full mode preserves style/feedback analysis and critique/revision; quick mode skips those stages. `finalise_letter()` applies comments to annotated LaTeX. | No database interaction. Reads `My_Profile/` and `examples/application_pipeline/`; writes generated files under a selected folder below `Applications/`. | Prints stage start/save messages, but no structured progress or cancellation. OpenAI generation client uses a 900-second timeout in `main()`. `build_application` accepts a client but still opens Tkinter dialogs internally; `finalise_letter` does too. Extract I/O parameters and progress reporting before GUI invocation. |
| Database | `database.py:initialise_databases()` creates `all_jobs.db` and `jobs.db`, each with `jobs`; latter adds seven matching columns. Helpers copy accepted records, delete them, and refresh seen metadata. | Legacy fields are described below. Connections are fresh, but `with connect_database(...)` uses sqlite's transaction context, which commits/rolls back but does not itself close the connection; explicit close/context wrapper is needed during refactor. | `maintenance/refresh_databases.py` can back up then recreate/delete files after terminal confirmation. Do not expose this destructive workflow as routine GUI operation. |
| Configuration/setup/progress | `config.py` loads project `.env`, resolves project-relative folders, selects local settings or examples, dynamically loads search/filter Python modules, and picks model names. `setup_local.py` creates folders/copies missing profile/config examples without overwriting destinations. `progress_tracker.py` prints terminal progress and writes shared `Output/progress_history.json`. | Settings, profile, logs, databases, browser profile and generated documents currently sit in project folders (some paths can be overridden only for LinkedIn profile). | Search/filter config modules execute at load. Progress history read/modify/write is not synchronized and could race if multiple processes run. User-specific config and generated data must remain protected. |

## Database integration findings

The source schema was verified from `database.py` declarations, not from user DB files. Both old `jobs` schemas share scraped fields (`link`, `title`, company/location/country/date, LinkedIn identifiers, company link, insights, description/language, seen timestamps/hash) and screening fields (rejection data, AI analysis fields, processing status/error, prompted). `jobs.db` adds `match_score`, `match_level`, strengths/gaps/reason/status and `matched_at`.

Phase 1 canonical storage is in `src/jobtool/data.py`. It has `jobs`, `job_identifiers`, `job_versions`, `screening_runs`, `matching_runs`, `applications`, `application_documents`, `application_events`, migration/conflict ledgers, schema metadata. `jobs` currently carries only a subset of source fields and a few screening summary values. It lacks dedicated columns for `company_link`, `insights`, `LangDet`, complete filter/AI output (`ai_phd_requirement`, subject/seniority/experience/working-language/bin reason/AI reason), processing error/last processed, and some prompt/model/source metadata. Source snapshots in `job_versions.snapshot_json` preserve imported legacy rows, but they are not a substitute for indexed/current service fields.

The old scripts cannot safely point `config.ALL_JOBS_DB`/`JOBS_DB` at the canonical file: table names overlap but columns and semantics differ, old code assumes one screening row and latest matching fields in the jobs table, and it synchronizes status between two files. Introduce canonical repositories/adapters and map outputs into append-only assessment runs; do not make a path substitution. The Phase 1 schema may need a reviewed, versioned extension for missing current fields before filtering/matching integration. Application generation is independent of databases and can be adapted with explicit parameters first.

## Recommended service and task boundary

### Step 1 implementation

- `src/jobtool/services/contracts.py` exposes immutable `ProgressEvent`, `TaskContext`, and `TaskCancelled`. The context accepts an optional event callback and cancellation predicate; absent hooks are no-ops. It validates progress counts and offers `raise_if_cancelled()` for cooperative checkpoints. It contains no Qt/Tkinter or external-service dependency.
- `src/jobtool/services/jobs.py` exposes the `JobRepository` protocol, `SQLiteJobRepository`, `JobQuery`, `JobRecord`, `JobRepositoryError`, and `JobNotFoundError`. It validates the existing canonical DB at construction, retrieves by canonical `id`, lists with optional substring/status/archive/pagination filters, and creates/updates supported existing `jobs` columns. It uses `data.connect()` for per-operation connections and transactions and reads the canonical columns from SQLite metadata rather than maintaining a second schema field list.
- The repository requires an existing initialized canonical database; it will not silently create one. It deliberately does not resolve duplicate job identities, update identifier aliases, or create job-version snapshots. Callers must do those operations through a future domain service because the current canonical data layer does not define a complete write policy for them.
- `tests/test_services.py` covers contracts, create/get/update, filters, missing records, unsupported columns, rollback, and connection closure, using only temporary canonical DBs.

Suggested incremental layout (keep the existing scripts during transition):

```text
src/jobtool/
  services/
    contracts.py       # TaskContext, ProgressEvent, result/error types
    jobs.py            # canonical JobRepository adapter
    scraping.py        # orchestration/search configuration and writer
    filtering.py       # basic rules + AI service
    matching.py        # AI assessment service
    applications.py    # UI-independent pipeline inputs/output/progress
    tasks.py           # single-operation coordinator and task state
  integrations/
    linkedin.py        # owned Selenium session and callbacks
    openai_provider.py # injected client, timeouts, response validation
```

Service methods should accept explicit configuration/repository/client and `TaskContext`, return typed summaries, and raise domain-level errors. `TaskContext` should expose `report_progress(stage,current,total,message)`, `is_cancel_requested()`, and a safe cancellation check; backend code must not import PySide6/Tkinter. Use thin Qt adapters to translate progress/result/error to signals. Do not duplicate prompt contents.

## Background execution and concurrency policy

- Start with a single active long-running workflow. Disable conflicting start/import/restore actions while it owns the DB or browser; sequential scrape → filter → match is the first supported batch.
- **Scrape:** after extracting a callable child entry point, prefer `QProcess` initially to isolate Selenium/Chrome crashes and preserve UI responsiveness. Use structured JSON Lines progress/result messages on stdout and diagnostics on stderr. The child owns one Chrome driver and one search run; do not run two jobs against the same LinkedIn profile. Login fallback must be surfaced as a visible waiting state, not hidden behind a blocked console. Cancellation should request graceful driver shutdown then terminate/kill only after a bounded grace period. Test cleanup with mocked driver; no live LinkedIn tests.
- **Filter/matching:** after service extraction, use one worker thread/process at a time; requests remain serial to avoid API bursts and conflicting status writes. Set explicit request timeout/retry behavior, validate structured results, persist each result promptly, and report per-job errors without losing completed work. Do not share SQLite connections across threads; repositories create/close connections per operation.
- **Application generation:** after dialog inputs are collected in Qt, run the sequential prompt pipeline in a worker (QThread initially; QProcess if native-library crash isolation or forced cancellation is needed). Report current prompt stage; do not promise safe cancellation during an in-flight API call or file write. Preserve partial artifacts and report completion/failure stage.
- **Database/backup/restore:** keep operations serialized. Existing Phase 1 QThread pattern is appropriate for potentially long copies/imports, with close waiting for completion. Never replace/restore while another operation holds the canonical DB.
- Shared `progress_history.json`, global OpenAI clients and module-level scraper state are further reasons not to run current scripts concurrently. Add operation lock/coordinator before enabling multiple jobs.

## Phase 2 integration roadmap

1. **Service contract and canonical job repository adapter (first implementation task).** Add backend-only progress/cancellation/result types and a small repository protocol backed by Phase 1 canonical SQLite. Add tests using temporary DBs. This establishes the seam before legacy modules are changed. No UI or network integration yet.
2. **Task coordinator and worker adapter.** Add one-active-task state, structured progress/result/error, shutdown behavior, and a mock task end-to-end in PySide6. Define JSONL contract for future scrape child process. Acceptance: UI stays responsive, receives ordered messages/errors, refuses conflicting tasks, and shutdown waits safely.
3. **Scraper extraction and integration.** Move `scraper.py` top-level run into `main()`/callable orchestration with explicit search list, canonical writer, callbacks/context, and browser lifecycle. Keep `custom_linkedin_scraper.py` extraction logic initially. Run mock event fixtures and QProcess protocol tests; live scraping remains opt-in. Show results in canonical jobs table.
4. **Filtering service.** Build canonical deterministic and AI screening services using explicit configuration and repositories. Legacy CLI compatibility is not required. Add canonical screening history/current summary mapping, mock API tests, status/error tests. Acceptance: a clicked/queued screening job creates reproducible run records without old DB synchronization.
5. **Matching service.** Build a canonical matching service using injected client/profile/prompt/repository. Store every successful/failed run with input job version and available model/prompt provenance. Test invalid JSON/scores, timeout and retry behavior with fake client.
6. **Job database experience.** Replace the Phase 1 basic table with details/search/filter/sort and screening/matching history from canonical repositories; add archive/notes actions only where implemented and tested. Acceptance based on fixture DB and responsive queries.
7. **Application generation integration.** Separate `build_application` into UI-independent inputs and stage runner; replace Tkinter with PySide6 dialogs in UI, preserve quick/full/finalise. Register each document version and event only after successful file creation. Test file outputs with a fake OpenAI client; never mark generated as submitted.
8. **Application tracking and analytics.** Build on applications/events/documents schema; manual applications, lifecycle actions, and correctly denominated analytics. Test history survives job edits/archive and small denominators are shown honestly.

Stages replace legacy behavior progressively as desktop replacements become implemented and tested. No phase should execute live LinkedIn/API operations in ordinary tests. Before canonical writes, review missing-field/schema evolution against the data model and use a non-destructive, versioned schema migration only where the existing structure cannot safely support the required behavior.

## Risks/open findings

- Importing `scraper.py` is an immediate side-effect risk; it must not be used as a library until guarded/refactored.
- Selenium is synchronous, selector-sensitive, and can wait ten minutes for login. Single-profile ownership is mandatory; cancellation is only cooperative between blocking calls.
- OpenAI client construction at import makes readiness/GUI imports credential-sensitive; lazy injection is needed. Filter/matching calls do not set explicit timeouts in their current code; application generation uses 900 seconds.
- Legacy DBs are non-atomic and canonical schema is not yet a full field mapping. Two simultaneous apps/processes can contend on SQLite and progress history.
- `maintenance/refresh_databases.py` deletes/recreates DB files after backup; do not surface this as a normal task.
- These findings are source inspection only. No live browser/API runs, no original DB reads, and no Phase 2 code changes were performed.

## Verification/status

- `.venv\Scripts\python.exe -m pytest`: **26 passed**.
- `.venv\Scripts\python.exe -m compileall -q src/jobtool/services tests/test_services.py`: passed.
- Existing legacy workflows, UI, canonical schema/migration version, and prompts were not modified. No private/runtime data or original database contents were accessed.
- No live LinkedIn/OpenAI calls were made.

## Phase 2 Step 2 — task coordination (implementation)

- `src/jobtool/services/tasks.py` provides a Qt/Tkinter-independent `TaskCoordinator`. It owns one active task, task ID/state, latest `ProgressEvent`, cooperative cancellation flag, and structured `TaskResult`. A concurrent `run()` is rejected with `TaskAlreadyRunning`; task exceptions, cancellation, and success become distinct results and release the active slot.
- `src/jobtool/qt_tasks.py` is a thin `QThread` adapter. It forwards structured progress and completion through Qt signals; completion is connected to a bound `MainWindow` slot so UI updates execute on the GUI thread.
- `src/jobtool/ui.py` routes legacy DB inspection/import, activation, backup and restore through that same coordinator. These operations remain non-cancellable; close continues to ask whether to wait and retains worker references until completion. Cancellation is demonstrated only in the harmless mock task, at its explicit checkpoints. A request is not an immediate stop while work is sleeping or blocked.
- The temporary, visibly labelled developer demo provides known-total progress, unknown-total progress, controlled failure, success and cooperative cancellation. No scraper, filtering, matching, OpenAI or application-generation workflow is connected.
- `src/jobtool/services/jsonl_protocol.py` defines validation for one JSONL object per stdout line: `progress` requires `type` and non-empty `stage`, with optional integer-or-null `current`/`total` and string-or-null `message`; `succeeded` requires `type` and may include `result`; `failed` requires `type` and an `error` object containing string `type` and `message`; `cancelled` requires `type` and may include a string `message`. Extra fields, malformed JSON, non-object JSON, bad types/counts and unknown message types are rejected. Child process/QProcess transport is not implemented. Ordinary console text is rejected as invalid JSON rather than treated as protocol data; future process integration must keep diagnostics on stderr.
- Automated tests use coordinator mocks, Qt offscreen objects, and temporary local data only. No original user databases, browser, network service, candidate files or generated documents were accessed.
- Verification for this step: `.venv\\Scripts\\python.exe -m pytest` — **44 passed**; `.venv\\Scripts\\python.exe -m compileall -q src tests launch_jobtool.py` — passed; offscreen `MainWindow` smoke test with a temporary `LOCALAPPDATA` — passed. `git diff --check` is run before commit.

## Privacy

Keep candidate documents, prompts, generated applications, credentials, local settings, browser profile, databases and logs local and ignored by Git. OpenAI requests may send selected candidate/job content externally only when the user requests that AI operation. The John Smith profile is fictional example material only.

## Scraping backend Stage 1 — contracts

- `src/jobtool/services/scraping.py` defines immutable search, extracted-job, identity-decision, progress, issue, and task-summary contracts, plus small protocols for the scraper engine, browser session, and job domain service. It imports no Qt, Tkinter, Selenium, or `config.py` modules.
- `SearchDefinition.from_legacy_tuple()` converts the existing `(name, country, URL)` search rows and accepts an optional result limit. `event_data_to_extracted_job()` maps the current `EventData` shape by attributes, without importing `custom_linkedin_scraper.py` or the import-unsafe `scraper.py`.
- The current `EventData` exposes `link`, `title`, `company`, `place`, `date_text`, `company_link`, `insights`, and `description`; it has no explicit job-ID or search-provenance fields. The mapper derives a LinkedIn ID only when the link contains a numeric `/jobs/view/<id>` path or `currentJobId` query parameter. Search provenance is supplied explicitly by the caller. Missing/blank text maps to `None`; insights become a tuple.
- Existing `ProgressEvent`, `TaskContext`, and `JobRepository` are reused. No engine, Selenium integration, persistence, migration, transport, or UI behavior was implemented.
- Verification: focused tests — **5 passed**; full `.venv\Scripts\python.exe -m pytest` — **50 passed**; compileall on both changed Python files — passed; `git diff --check` — passed. Tests use synthetic data only. No browser, network service, personal data, or database was accessed.

## Scraping backend Stage 1.1 — contract validation hardening

- `_linkedin_id_from_url()` now accepts IDs only from absolute HTTP(S) URLs whose parsed hostname is `linkedin.com` or a subdomain ending in `.linkedin.com`. It safely rejects malformed URLs and unrelated/link-lookalike hosts while retaining numeric `/jobs/view/<id>` and `currentJobId` support.
- Runtime validation now rejects invalid enum values, bool-as-integer IDs/counters, non-string optional context, invalid insight members, bad progress counts/messages, and non-boolean cancellation/continuation flags. Candidate IDs remain restricted to ambiguous decisions; exact identity decisions require a positive integer job ID; summary counts and cancellation consistency are validated.
- No repository interface, schema, legacy scraper, Selenium extraction, task coordination, JSONL protocol, or UI code changed.
- Verification: focused `.venv\Scripts\python.exe -m pytest tests/test_scraping_contracts.py` — **19 passed**; full `.venv\Scripts\python.exe -m pytest` — **64 passed**; compileall on both changed Python files — passed; `git diff --check` — passed. Synthetic tests only; no personal data, databases, browser, or network services accessed.

## Scraping backend Stage 2 — canonical history and job domain

- The canonical schema is now version **4**. Its v3 migration transactionally adds `scrape_runs` and `job_observations`, their run/job/time indexes, and rebuilds `identifier_conflicts` with nullable job anchors so unresolved evidence can be retained without inventing canonical jobs. Existing conflicts are copied with their IDs and relationships; application, document, event, screening, matching, and existing version tables are not rewritten.
- `scrape_runs` stores a UUID run ID, selected-search summary, start/completion timestamps, running/terminal status, counters, cancellation state, browser cleanup result, and optional top-level error. It can be read while running and terminal runs cannot be finished twice.
- `job_observations` records each resolvable extraction, including search provenance, source URL, observed ID/hash, outcome, and company URL/insights metadata. Counts mean: `jobs_discovered` counts every extracted job handed to domain processing, including unresolved identities; `new_jobs`/`updated_jobs`/`unchanged_jobs` classify unique canonical jobs for that run; `repeated_observations` counts additional observations of a job already observed in that same run. A repeated row records material change in its metadata and does not lose a version update. An unresolved identity has no `job_observations` row because that table requires a canonical job ID; the domain result explicitly reports it as unpersisted, and the discovery counter still increments.
- `src/jobtool/services/job_domain.py` adds `SQLiteJobDomainService`, run lifecycle, identity resolution, transactional observation persistence, and job-history/observation reads. It requires an existing initialized canonical DB and uses the existing short-lived `connect()` helper with foreign keys, a 15-second busy timeout, and `BEGIN IMMEDIATE` per write. No connection is shared or held during browser/network work.
- Identity uses numeric LinkedIn IDs and canonical LinkedIn URLs; hosts must be `linkedin.com` or a subdomain. IDs embedded in URLs are checked against explicit IDs and existing owners. Conflicts are persisted in `identifier_conflicts` and not merged. Strong unmatched IDs or job URLs create distinct jobs; exact fingerprints only return review ambiguity, including a single candidate. Missing reliable identifiers return insufficient information. No fuzzy matching or title/company-only merge is performed. New LinkedIn IDs remain separate repost records.
- Initial jobs get an initial version. Existing observations compare NFKC, case-folded, whitespace-collapsed text for description, title, company, location, country, date text, and URL; company URL and insights changes also create versions. `first_seen` is retained and `last_seen` refreshes for every matched observation. Versions are append-only snapshots with company URL, insights, and search metadata; observations retain those details for each scrape. Screening/matching fields and application status/history are not reset or deleted.
- URLs stored in history are stripped of userinfo and secret-like query parameters; meaningful ordinary query parameters remain, and `currentJobId` is represented by the canonical job path. This avoids persisting credential-like URL data while retaining useful provenance.
- Tests in `tests/test_job_domain.py` cover v3 migration/rerun and backup/restore, run status/counters, ID/URL conflict and alias handling, missing/ambiguous identity, reposts, material and whitespace versioning, repeat observations, URL redaction, transaction rollback, and application-history preservation.
- Verification: focused domain/migration tests — **19 passed**; full `.venv\Scripts\python.exe -m pytest` — **83 passed**; compileall on changed Python modules/tests — passed; `git diff --check` — passed. All database tests used temporary synthetic canonical databases. No personal databases/files, browser, Selenium, LinkedIn, OpenAI, or UI were accessed. Stage 3 has not begun.

## Scraping backend Stage 3A — import safety and engine

- `scraper.py` now exposes `main()` for the legacy terminal workflow and only calls it under the `__main__` guard. Configuration, legacy DB, progress tracker, browser, and exit-hook setup happen inside that explicit CLI call; legacy callbacks and persistence behavior remain on the existing database path. The characterization harness verifies import performs no browser construction, DB access, log output, config imports, or shutdown registration, then runs the CLI against isolated fake legacy modules and temporary SQLite files.
- `SearchConfigService` reads the existing `Search_list.py` tuple format with local-over-example precedence, converts rows to `SearchDefinition`, and raises a visible `SearchConfigError` for missing, empty, unreadable, malformed, or invalid configuration. It does not import `config.py`.
- `ScrapingEngine` is GUI-independent. It takes explicit searches, run ID, `TaskContext`, domain service and injected session factory; maps `EventData` with provenance; passes each successfully mapped extraction to `record_observation` exactly once; and obtains discovered and canonical outcome counters from the domain run record. Unresolved identity, mapping, search, and cleanup issues are returned structurally. It closes the session in `finally` and distinguishes cancellation from fatal failures.
- `LinkedInBrowserSession` adapts the existing selector implementation, owns one driver/profile for a complete task, and applies explicit per-search limits. The legacy Selenium implementation gained optional cooperative cancellation checkpoints and status callbacks; default terminal behavior is unchanged. Its callback failures can be propagated for desktop persistence errors.
- Added synthetic tests for search configuration, engine mapping/provenance, unresolved identity, per-search failure, cancellation before startup, cleanup, and import-safe CLI behavior. No database schema, desktop UI, QProcess, or JSONL transport changes were made in this substage.
- Verification: focused Stage 3A/domain tests — **50 passed**; full `.venv\Scripts\python.exe -m pytest -q` — **94 passed**; `.venv\Scripts\python.exe -m compileall -q scraper.py custom_linkedin_scraper.py src/jobtool tests` — passed; `git diff --check` — passed. Database tests used temporary canonical DBs; characterization used temporary legacy DBs. No personal files, databases, browser profiles, API keys, or network services were accessed.
- Known limitation: the engine and Selenium adapter are not yet launched by a child process or surfaced in the desktop UI. Those belong to Stage 3B/3C. Selenium navigation and waits remain blocking until configured timeouts; cancellation is cooperative between checkpoints.

## Scraping backend Stage 3B — child process and JSONL transport

- `src/jobtool/scrape_child.py` is the Qt-free child entry point. The parent sends explicit database path, profile path, run ID and selected `SearchDefinition` records on stdin. The child uses the canonical domain service and the GUI-independent engine; diagnostics and extractor output are redirected to stderr, while stdout carries JSONL only.
- `src/jobtool/qt_scrape.py` supervises `QProcess`, buffers stdout until complete lines, validates each protocol message, streams stderr diagnostics, rejects malformed/multiple/missing terminal messages and nonzero exits, and distinguishes startup/child/protocol/cancel outcomes. The parent starts the run before launch and always attempts canonical finalization from persisted domain counters, including when a child exits unexpectedly. Persisted counters are read through `SQLiteJobDomainService`; the parent does not issue scraper-owned SQL.
- Cancellation uses a JSONL `cancel_request` with a request ID. The child checks the request cooperatively and acknowledges the same ID only after the engine has attempted session cleanup. The parent waits 20 seconds by default, then requests process termination and kills after a further 1.5 seconds if needed. Forced stops are recorded as cancelled with `cancellation_completed=False` and unknown browser cleanup. In-flight Selenium navigation/waits remain non-interruptible until a safe checkpoint or timeout.
- The JSONL validator now covers explicit startup, progress, status, issue, success/failure, cancellation acknowledgement, and cancel-request messages with typed summary/count validation. `TaskCoordinator` has a small external-task reservation API so QProcess scraping and existing thread-backed database tasks share the same one-task gate.
- Added synthetic child/QProcess tests for protocol-only stdout, stderr diagnostics, successful/failed/cancelled runs, malformed/invalid/missing terminal output, nonzero exit, startup failure, cancellation acknowledgement and timeout fallback. Engine tests also cover cancellation between extracted jobs and canonical `finish_scrape_run` counter agreement. No live browser or LinkedIn access was used.
- Verification in the combined Stage 3 worktree: full `.venv\\Scripts\\python.exe -m pytest -q` — **115 passed**; `.venv\\Scripts\\python.exe -m compileall -q scraper.py custom_linkedin_scraper.py src tests` — passed; `git diff --check` — passed. All database tests used temporary databases; UI tests used a synthetic search loader and temporary app data. No personal files, databases, browser profiles, API keys, or network services were accessed.
- The Find Jobs UI wiring is present in the worktree and is being committed as the next focused substage. No schema migration was added.

## Scraping backend Stage 3C — Find Jobs desktop workflow

- The desktop window now includes a Find Jobs panel with the existing search list, per-search checkboxes, select-all, start-selected and start-all actions. Configuration failures are visible and clear stale rows; an empty selection cannot start a process. The temporary developer task-demo controls were removed; the existing thread-backed task infrastructure remains.
- `ScrapeProcess` is connected to the UI through the shared `TaskCoordinator` external reservation. Database operations and the child process cannot own the application task slot simultaneously. UI work is signal-driven through `QProcess`; no scraping work runs on the GUI thread.
- The page shows current search and stage, indeterminate progress when totals are unknown, live domain counters from structured progress messages, warnings/errors/diagnostics, login-required state, cancellation requested/completed, unresolved identities and cleanup outcome. The completion dialog distinguishes extracted/discovered observations from new/updated/unchanged canonical jobs and repeated observations.
- Progress JSONL carries optional persisted outcome counts, read by the engine from `SQLiteJobDomainService` after each observation. The UI does not query SQLite during scraping progress. Search runs still persist/finalize only through the canonical domain service; legacy terminal callbacks retain the legacy database path.
- UI offscreen tests cover synthetic search selection, all-search selection, no-selection refusal, configuration error visibility, progress/login/issues, completion summary, and existing database-task shutdown. Process tests use fake Python child programs and temporary canonical databases. No browser, LinkedIn, network, or personal database was used.
- Profile selection uses `LINKEDIN_PROFILE_DIR` with environment-over-`.env` precedence, the existing project-default `linkedin_profile` path, and project-root resolution for relative paths. The UI warns that terminal and desktop scraping must not run concurrently. The UI uses a lightweight shared profile setting helper and does not import `config.py` or the legacy scraper.
- Final verification: focused scraping/UI tests — **63 passed**; full `.venv\\Scripts\\python.exe -m pytest -q` — **121 passed**; `.venv\\Scripts\\python.exe -m compileall -q scraper.py custom_linkedin_scraper.py src tests` — passed; `git diff --check` — passed. Tests use synthetic search records, fake child processes and temporary databases. No live LinkedIn or browser integration was run.
- No database schema changes, filtering, matching, application generation, analytics, or QProcess UI work outside scraping were introduced.

## Scraping backend Stage 3.1 — integration corrections

- Added `profile_config.py` as the shared lightweight resolver for `LINKEDIN_PROFILE_DIR`. Both the legacy `config.py` workflow and desktop UI now use the same environment-over-`.env` precedence, expand user directories, resolve relative paths from the project root, and preserve the `linkedin_profile` project default. The desktop path does not import the legacy scraper or `config.py` to obtain the setting.
- Extraction issue contracts and JSONL issue messages now carry optional `extraction_failed`. The parent counts only explicitly failed extraction attempts as extraction failures and takes warnings/extraction counts from the child summary when available. Canonical run persistence counters remain sourced from the domain service.
- Failed child terminal records now carry the validated `ScrapingSummary`. The parent uses it for failed runs, including login failures, and still finalizes failed status from the terminal error and validates exit status/protocol consistency. Error type and message remain preserved.
- Added synthetic tests for environment and `.env` profile resolution (including precedence/default/path expansion), child failed summaries, protocol validation, parent finalization of login failure counts, and extraction warning/failure accounting. No schema or legacy persistence changes were made.
- Verification: focused Stage 3.1 tests — **41 passed**; full `.venv\Scripts\python.exe -m pytest -q` — **131 passed**; `.venv\Scripts\python.exe -m compileall -q config.py profile_config.py src/jobtool tests` — passed; `git diff --check` — passed. Qt process tests ran offscreen with fake child programs and temporary canonical databases. No live LinkedIn scraping or Chrome session was used.
- At the time of this Stage 3 implementation, legacy terminal persistence remained routed through its legacy callbacks and databases. The current policy supersedes that operational requirement: desktop persistence is canonical, and historical databases are import-only. No personal configuration, databases, candidate documents, prompts, generated applications, browser profiles, API keys, or network services were accessed.

## Stage 4B — canonical screening persistence

- Added `src/jobtool/services/screening.py` with typed screening outcomes, attempt/history retrieval, current effective state, and matching eligibility. The service writes through canonical `screening_runs` history and the `jobs` current projection transactionally; it does not call AI providers or depend on the UI.
- Successful decisions are tied to the job version they assessed. A material new job version invalidates the effective screening projection while preserving prior attempts as history. Failed/skipped attempts remain visible without overwriting a valid decision for the same current version.
- Historical imported screening rows are exposed as typed imported results. The importer links each imported screening record to the version created for its source row. No schema migration was needed; canonical schema v4 already supports the required history and projection.
- Added synthetic temporary-database coverage for deterministic and AI outcomes, failure/skip history, repeated attempts, version changes, validation, transaction rollback, matching eligibility, and imported history.
- Current policy: desktop and canonical database are the only supported ongoing workflow. Manual non-destructive import remains for one-off historical migration; original legacy DBs remain untouched. Stage 4F legacy compatibility testing is cancelled, and broad legacy code removal remains out of scope for Stage 4B.
- Verification: focused tests (`tests/test_screening_service.py`, `tests/test_data.py`, `tests/test_job_domain.py`) — **68 passed**; full `.venv\\Scripts\\python.exe -m pytest -q` — **184 passed**; `.venv\\Scripts\\python.exe -m compileall -q src tests` — passed; `git diff --check` — passed. Tests used synthetic inputs and temporary databases. No browser, live service, personal database, candidate file, credential, or API was accessed.

## Stage 4A — deterministic filtering rules

- Added `src/jobtool/services/filter_rules.py`, a GUI-independent pure rules module. It preserves legacy NFKC/case-folding, punctuation and underscore replacement, whitespace collapsing, whole-phrase boundaries, field order (title, description, location, company), configured rule order, and first-match reason behavior. Rule lists are explicit arguments; it does not load configuration, open a database, or import the legacy filtering workflow or OpenAI.
- `Filter.py` now delegates basic-rule evaluation to that module while retaining the existing CLI responsibility and order: missing ID/data handling, deterministic rule evaluation before the status eligibility check, basic-rejection updates/shortlist removal, pending-status handling, `BASIC_FILTERED` transition, and AI call. No filters, defaults, prompt, schema, or AI behavior changed.
- Added tests for normalization (including compatibility Unicode and accents), punctuation/underscores/whitespace, whole phrase/partial-word behavior, empty rules, rule and field ordering, public example rule behavior, service import independence, direct script import resolution without package installation, and legacy workflow behavior using synthetic settings, mocked OpenAI, and temporary legacy SQLite databases. Tests verify a completed AI-screened job can still be basic-rejected, and a formerly basic-rejected job can proceed to AI after its rule stops matching.
- Verification: focused `.venv\Scripts\python.exe -m pytest tests/test_filter_rules.py -q` — **22 passed**; full `.venv\Scripts\python.exe -m pytest -q` — **153 passed**; `.venv\Scripts\python.exe -m compileall -q Filter.py src/jobtool/services/filter_rules.py tests/test_filter_rules.py` — passed; `git diff --check` — passed. No live OpenAI/API calls, scraping, browser, personal configuration, or personal databases were used.
- At the end of Stage 4A, canonical screening persistence, screening UI, and other Stage 4 work were still pending.

## Stage 4B.1 — screening version consistency

- Reviewed Stage 4B at `bd1e2ffc4ccf07a7bb431663c228bd0925fa4005`. The original writer could apply a late historical assessment to the current job projection. The original reader could also fall back to a historical failure, skipped attempt, or unversioned projection. The writer now compares the validated input version to the current version inside the `BEGIN IMMEDIATE` transaction. All historical outcomes remain in append-only history with their original version association and cannot update the projection.
- `ScreeningCurrentState` exposes `latest_attempt` and `latest_successful_attempt` across all versions, `latest_current_attempt` for the current version, and `effective_attempt` for the latest successful current-version decision. A failure or skip determines the state only when it belongs to the current version and there is no successful current-version decision. Without an applicable outcome the state is `UNPROCESSED`. Reads use a consistent SQLite snapshot.
- Unversioned attempts (including imported records and attempts on jobs without a version) remain visible in history and cannot establish current state or matching eligibility. Imported attempts with a reliable current-version association retain their typed outcomes. Matching requires explicit KEEP evidence and excludes contradictory imported rejection evidence.
- `list_matching_eligible_job_ids()` now uses one SQL statement to select the current version and latest successful native attempt per active job, plus any newer imported candidates. It decodes the relevant outcomes using the existing typed decoder and excludes historical and unversioned records, archived jobs, and superseded acceptances. The query uses the existing schema, with no index or schema migration. The mixed-history regression test compares its result with individual state inspection. A larger synthetic fixture with 121 jobs and 1,921 attempts verifies a constant statement count and only one native result decoded per job.
- Limitations: existing imported or previously inconsistent projection fields are preserved as stored; no retroactive projection repair or provenance backfill is performed. Imported decisions whose version association is absent or points to a different snapshot (including separate snapshots from master/shortlist imports) require a new current-version assessment for eligibility. The bulk query still scans/groups relevant tables under schema v4; additional indexing can be considered if measured workloads justify it. Individual state/history queries still decode their job's history.
- Verification: focused `.venv\Scripts\python.exe -m pytest tests/test_screening_service.py tests/test_data.py tests/test_job_domain.py -q` — **94 passed**; full `.venv\Scripts\python.exe -m pytest -q` — **210 passed**; `.venv\Scripts\python.exe -m compileall -q src tests` — passed; `git diff --check` — passed. New coverage includes all late historical outcome types, current-state failure/skip handling, preservation of successful outcomes, imported and missing provenance, projection consistency, rollback, and bulk matching eligibility. Synthetic inputs and temporary databases only. No personal data, browser operations, or live API calls.
- Stage 4B.1 is ready for review. Stage 4C orchestration awaits approval.

## Stage 4C — canonical deterministic filtering workflow

- `src/jobtool/services/filter_config.py` adds `FilterConfigService(project_root).load()` and immutable `FilterRuleSet`. It loads the existing trusted Python `get_filters()` format at `filters/Basic_filters.py`, falling back to `examples/filters/Basic_filters.py` only when the local path is absent. Exactly four ordered lists/tuples of non-empty phrase/reason pairs are required (title, description, location, company); empty categories are valid. Invalid, missing, or unreadable configuration raises `FilterConfigError` before job selection. Configuration errors identify the file/category/position or exception type without printing rule contents. Fresh source is loaded once per configured run, and the original files are never written.
- The rule fingerprint is SHA-256 of compact UTF-8 JSON with `ensure_ascii=False`, `evaluation_version` (currently 1), and an ordered array of category names and rule pairs. It includes the original validated phrase/reason strings and their ordering; even semantically equivalent textual edits can conservatively trigger re-evaluation. Deterministic attempts store this digest in `screening_runs.prompt_hash` via `ScreeningMetadata`; AI attempts continue to use that field for prompt provenance. Increment the evaluation version when deterministic matching semantics change.
- `src/jobtool/services/filtering.py` adds `FilteringWorkflow(repository, screening)` (both dependencies must target the same canonical DB). Call `run_configured(config, options=FilteringOptions(...), context=TaskContext(...), progress=...)` to load active rules once, or `run(rule_set, ...)` to supply a validated immutable snapshot explicitly. `FilteringMode.PENDING` is the default: reuse the latest native successful deterministic evaluation for this job version and rule fingerprint, including an evaluation that preserved an AI decision. Failed/skipped deterministic evaluations, missing provenance, new versions and changed rules are retried. `FORCE` evaluates all selected active jobs. The default selection is the active canonical ID set; explicit unique positive IDs are sorted, with missing/archived jobs reported as skipped without a screening write. An empty explicit selection is a valid zero-job run.
- `SQLiteJobRepository.get_screening_snapshot()` reads the four screening fields and latest version in one statement, verifying that the stored version snapshot agrees with those fields. Missing, mismatched or malformed version snapshots are skipped with an unversioned history record. Missing or unusable title/description and malformed field types are skipped; absent optional location/company are treated as empty by the existing evaluator. A canonical job does not need a LinkedIn ID. The existing normalized whole-phrase evaluator and first-match rule order are reused.
- `ScreeningService.record_deterministic_evaluation()` accepts deterministic result/failure/skip, explicit snapshot version (including explicit `None` for missing provenance), and metadata. Its `ScreeningWriteResult` reports the attempt, current version at write time, and whether an applicable AI decision was preserved. The version check and effective-decision check occur inside the existing `BEGIN IMMEDIATE` transaction. Late results remain associated with their original version and cannot modify the current projection. Each assessment has its own transaction.
- A successful deterministic pass with a valid effective current-version AI KEEP or BIN preserves that decision and projection. The new history row has typed state `BASIC_PASSED`, stored status `BASIC_PASSED_AI_PRESERVED`, and an explicit `preserved_ai_attempt_id` in its JSON payload. This marker distinguishes a successful evaluation from a decision-bearing success: `latest_successful_attempt` and `get_latest_deterministic_attempt()` include it, `effective_attempt` and `get_latest_successful_decision()` select decision-bearing successes, and the bulk matching query excludes the marker from native decision candidates. A new deterministic rejection supersedes AI; a subsequent pass after that rejection produces `BASIC_PASSED` without reviving historical AI. Current failures/skips preserve any effective successful decision. Existing schema v4 suffices; no migration or batch history table was added.
- `FilteringProgress` reports selected, processed, current job ID, and immutable `FilteringCounts` through an optional typed callback and existing `TaskContext` progress. Cancellation is checked before each job and after its start notification. The current assessment settles atomically; cancellation returns a partial `FilteringSummary` with `cancelled=True`, timestamps, counts, fingerprint, mode and structured issues. Completed jobs remain persisted. A caller using `TaskCoordinator` must interpret `summary.cancelled` when presenting the result (the current generic coordinator treats a normal return as success).
- Summary accounting: `processed = passed + rejected + skipped + failed + already_current + historical_only`, with `selected - processed` the unprocessed remainder. A versioned result written against a superseded version counts solely as historical-only; skipped attempts without reliable version provenance count as skipped. `evaluated` counts actual evaluator calls, including ones that fail or become historical. `ai_preserved` overlaps passes, failed and skipped attempts when an applicable effective AI decision remains in place. Already-current jobs contribute no new assessment. Recoverable evaluator `ValueError`/regex errors are recorded with sanitized diagnostics, and processing continues. SQLite/persistence, programming and callback failures propagate to the task runner, with prior committed jobs retained.
- Limitations: the Python configuration format assumes trusted local code. Unversioned or reconciled jobs whose current fields do not agree with the latest version require a reliable version before filtering can produce a current decision; no missing provenance is fabricated or historical projection repaired. Material updates must use the job domain's versioned write path. Pending checks refer to the snapshot read for the job; a later material version remains pending. Filtering reads/persists per job and retains the existing bulk matching query optimisation. No filtering UI or AI orchestration is implemented.
- Verification: focused `.venv\Scripts\python.exe -m pytest tests/test_filtering.py tests/test_filter_rules.py tests/test_screening_service.py tests/test_job_domain.py tests/test_data.py tests/test_services.py -q --tb=short` — **182 passed**; full `.venv\Scripts\python.exe -m pytest -q` — **269 passed**; `.venv\Scripts\python.exe -m compileall -q src tests` — passed; `git diff --check` — passed. Added 59 tests for configuration, fingerprints, selection, all screening transitions, current-version and imported provenance, concurrency, progress/cancellation, failure/rollback, fresh import independence and bulk eligibility. All data and configs were synthetic; no personal databases/rules/prompts, API calls or browser operation.
- Stage 4D can use the current-version snapshot and `get_latest_deterministic_attempt()` to establish current rule eligibility, the history-derived effective state to decide whether AI screening is required, and explicit input versions for AI writes. Stage 4C is ready for review; AI screening and desktop integration await their own approved stages.

## Stage 4D — canonical AI screening workflow

- The historical `Filter.py` constructed `OpenAI()` at import, loaded prompt/preferences via `config.py`, substituted preferences/title/description inline, sent `responses.create(model=FILTER_MODEL, input=...)`, and directly parsed `output_text`. It had no explicit request timeout, structured schema, retry ownership or usage accounting. The new services reuse the existing prompt, preferences, field values and model setting without importing that orchestration, opening legacy databases, or accessing candidate files.
- `ai_screening_config.py` adds `AIScreeningConfigService(project_root).load(settings=AIRequestSettings(...))`, with personal `prompts/01_Filter_prompt.txt` and `prompts/Search_Preferences.txt` preferred independently over examples only when the personal path is absent. Missing/invalid files or unknown/missing required placeholders fail validation. An intentionally blank preferences file retains the legacy “No candidate preferences supplied.” behaviour. Environment values take precedence over project `.env` for `FILTER_MODEL`, `OPENAI_BASE_URL`, `OPENAI_ORG_ID`, `OPENAI_PROJECT_ID` and lazy credential resolution. The existing default model is used only if unset; explicit model names are never redirected. Config loading parses the shared `.env` for non-secret settings; the API key is resolved only when the adapter first needs a client and is excluded from configuration representations and provenance. Optional request settings include finite timeout, bounded retry configuration, reasoning effort and maximum output tokens. Existing filtering used no temperature or other model-specific settings, so optional parameters are sent only when specified.
- The immutable instruction snapshot substitutes the existing preferences slot and marks the title/description slots as references to separate vacancy input. Each request sends the complete original title and description as a JSON object in user input, with fixed instruction text that treats the vacancy as untrusted data and clarifies KEEP/null and BIN/category consistency. The prompt template and preference texts are not rewritten on disk. Repeated authored references are respected; no extra duplicate preference content or unrelated candidate information is sent. Requests disable automatic truncation and provider response storage; context-limit errors are recorded explicitly per job.
- The prompt fingerprint is SHA-256 of compact, key-sorted UTF-8 JSON with original prompt template, effective preferences, rendered instructions including the fixed data-handling text, response-contract version and JSON schema, response parameters (including optional reasoning effort/output limit), and resolved endpoint. Vacancy content, credentials, operational timeout/backoff and retry settings are excluded. Provider and configured model are stored separately and compared when detecting outdated decisions. Unverified model support is discovered from the first requested assessment; unsupported model/schema settings fail the run without selecting a substitute.
- `ai_screening_response.py` supplies the strict JSON schema and independent local parser for all ten existing response fields. It rejects missing/extra/duplicate keys, malformed JSON, unknown enums, empty required text, nonnumeric/negative/nonfinite experience, and contradictory rejection categories. KEEP requires null `bin_reason`; BIN requires an explicit valid category. Text fields retain the established typed contract's outer-whitespace handling. New guarded writes enforce the same decision/category rule while older native and imported history remains readable. Refusal, incomplete or unexpected provider response structures and parser failures are failed attempts, never rejection decisions.
- `ai_screening_provider.py` defines an injectable `AIProvider.request(AIScreeningRequest)`, typed response/error, and `OpenAIScreeningProvider(config_service.resolve_api_key, client_factory=...)`. The adapter lazily initialises its SDK client for a config snapshot, respects the resolved connection settings, and supports `close()` or context-manager ownership by the caller. It uses the Responses API strict `text.format` JSON schema, one SDK invocation per attempt, no SDK retries (`max_retries=0`), and the configured timeout (90 seconds by default). Verified against the installed OpenAI SDK 3.49.0 signature and mock HTTP transport. Neither model support nor credentials were tested against live services.
- `ai_screening.py` adds `AIScreeningWorkflow(repository, screening, provider, sleep=...)`, `preflight(config, rules, options=...)` and `run(config, rules, options=..., context=TaskContext(...), progress=...)`. The caller loads `FilterConfigService.load()` and `AIScreeningConfigService.load()` once and supplies those immutable snapshots. A preflight makes no provider or credential calls. It reports selected, deterministically eligible, already assessed (eligible jobs with applicable AI decisions), outdated (a subset of already assessed), requiring deterministic filtering, excluded by current rules, unavailable/invalid input, planned logical assessments for the chosen mode and planned count within the limit. The eligible/needs deterministic/excluded/unavailable groups partition the selection; preflight remains advisory.
- `AIScreeningOptions` supports sorted unique positive canonical IDs (default active jobs; explicit empty selection valid), `PENDING` (default, no applicable AI decision), `OUTDATED` (applicable AI decision with different or missing prompt/model/provider provenance), and `FORCE` (all eligible selected jobs). Pending never repeats AI just because configuration changed or a re-screen failed. Outdated mode processes existing outdated decisions; pending jobs are reported as skipped in that mode. Every mode requires the latest native deterministic attempt to be a successful pass for the verified current vacancy version and active rule fingerprint; an effective basic rejection, archived/missing job, unusable title/description or missing version blocks requests. AI-only runs never perform deterministic evaluations automatically.
- `AIEligibility`/`AIScreeningGuard` in `screening.py` check reliable snapshot, version, deterministic attempt ID, active rule fingerprint, effective decision ID and archive status. The workflow rechecks immediately before each SDK invocation, including retries. `ScreeningService.record_ai_evaluation()` compares the same guard inside `BEGIN IMMEDIATE` and persists the assessed version and request usage. A changed version, new deterministic attempt/rejection, newer effective decision or archive/mismatched snapshot makes the outcome historical-only. Stored status `AI_SUPERSEDED` and JSON `inapplicable_reason` exclude these results from decision-bearing history, failure/skip fallback and bulk eligibility. The original decoded outcome remains auditable. Current failures/skips preserve applicable successful decisions, including BASIC_PASSED. Archived jobs retain their decisions but are excluded from both individual and bulk matching eligibility. No long-running transaction spans an API request and no schema migration is required.
- `AIRequestSettings` defaults to at most three request attempts per logical assessment (configurable 1–5), finite configured SDK timeout, exponential backoff from one second to a maximum of 30 seconds. Temporary connection/timeouts/rate limiting, 409 and transient server failures may retry; provider Retry-After seconds/date/milliseconds are respected, and guidance greater than the maximum or an explicit no-retry header stops retries. Waits are cooperatively cancellable in short intervals. Authentication, permissions, quota/billing, unsupported models/parameters/schema and local client/config failures stop the batch. Context overflow, refusal, incomplete/invalid output, other permanent provider errors and exhausted transient failures are recorded per job and allow continuation. Unexpected provider errors or persistence failures terminate the run with sanitized diagnostics; successful earlier transactions remain durable. A logical attempt requiring credentials but failing before the SDK invocation records failure with zero requests. Actual attempt counts are SDK invocations (known pre-invocation failures excluded); a transport failure cannot establish whether the provider billed tokens.
- `ai_usage.py` supplies `TokenUsage`, `AIRequestUsage` and `AIUsageTotals`. Each new AI assessment stores the ordered request-attempt records in `result_json.request_usage`, with available input/output/total/cached input/reasoning tokens, whether a provider response was received and sanitized failure category. Unknown is null, distinct from zero. `TokenTally.total` sums only reported values; `reported_requests` indicates partial coverage. `responses_received` counts returned provider responses including refusal/incomplete/invalid; `successful_responses` counts validated responses even when subsequently historical or unpersisted; `failed_requests` is invocations minus validated responses. Older assessments have no request usage association. No verified repository pricing mechanism was found; `estimated_cost` is unknown, with no price estimates or monetary limits.
- `max_assessments` limits logical assessments across the run (zero allowed). Retry invocations are separately counted and can consume additional tokens. Once the limit is reached, remaining eligible mode candidates are counted as `limit_unprocessed` without API calls. `AIScreeningCounts.processed = accepted + rejected + failed + skipped + already_current + historical_only`; `selected - processed - limit_unprocessed` is the remaining unvisited/unprocessed portion. `eligible` counts inspected deterministically eligible jobs, including those with existing decisions or limited by mode/limit. `logical_assessments`, `retries`, `ai_preserved` (current unsuccessful re-screenings preserving a valid AI decision), and usage overlap outcomes. In pending mode `already_current` includes applicable decisions with outdated AI provenance; preflight reports that subset separately. Each historical-only logical assessment contributes solely to historical-only outcomes. A paid response followed by persistence failure contributes a failed outcome and its available usage to the failed summary; the unsuccessful transaction creates no history row.
- `AIScreeningProgress` reports selected, eligible, processed, outcomes, requests/retries/usage and job ID through a typed callback plus existing `TaskContext`. Cancellation is checked before job processing and immediately before each request, and interrupts retry waits. An observed cancellation during blocking I/O lets the request settle under the configured SDK timeout, persists the assessment and usage and starts no more requests. SDK timeout applies to network operations, not a hard wall-clock interrupt. `AIScreeningSummary` includes mode, provider/model, fingerprints, UTC timestamps, counts, usage, issues and explicit `COMPLETED`, `LIMIT_REACHED`, `CANCELLED` or `FAILED` status. The generic task coordinator treats normal returns as success; Stage 4E must map the summary status to the actual desktop task outcome, including usage on failure.
- Limitations: no live model/credential validation, pricing service, automatic model switches, parallel/Batch requests, or actual billing confirmation. Unknown or partially reported usage stays unknown/partial. Preflight and run inspect jobs per snapshot; concurrent decisions can invalidate advisory counts. A newer deterministic pass conservatively supersedes a request guard even if the rules match. Missing/reconciled version provenance requires reliable canonical versions before requests. The provider adapter is owned/closed by its caller; Stage 4E can compose it with the existing task framework, preflight and optional limit. No UI, legacy code removal or matching calculation is part of Stage 4D.
- Verification: focused `.venv\Scripts\python.exe -m pytest tests/test_ai_screening_config.py tests/test_ai_screening_provider.py tests/test_ai_screening.py tests/test_screening_service.py tests/test_filtering.py tests/test_job_domain.py tests/test_data.py -q --tb=short` — **281 passed**; full `.venv\Scripts\python.exe -m pytest -q` — **397 passed**; `.venv\Scripts\python.exe -m compileall -q src tests` — passed; `git diff --check` — passed. Added 128 tests spanning configuration and prompt provenance, deterministic and AI eligibility, all three modes, strict response validation, the installed SDK with mock transport, version and same-version supersession, retries, cancellation, limits, usage, transaction failure and import independence. Synthetic configuration, fake credentials, mocked providers and temporary databases only; no live API requests, browser operation, personal prompt/preferences or production database access.
- Stage 4D is ready for review. Stage 4E desktop integration awaits approval.

## Stage 4E — desktop filtering and screening workflows

- `ui.py` now has Find Jobs and Job Database tabs. Find Jobs contains the existing Scraping controls and the new Filtering panel (`qt_screening.py`). The general workspace readiness readout is collapsible to leave more room for workflow controls. Filtering uses a scrollable overview/configuration/progress/results area and persistent execution buttons; a global cancellation action is visible during cancellable background work. Dark controls, alternate table rows, readable state colours and resizable layouts are shared with the existing application.
- Basic filtering supports pending/force and runs `FilteringWorkflow` locally using only the deterministic configuration. AI screening supports pending/outdated/force, with an explicit AI preflight and paid confirmation; it never invokes basic filtering automatically. Full filtering is an explicit BASIC → PREFLIGHT → CONFIRMING → AI sequence. The completed basic summary is shown and retained before AI preflight. Basic cancellation/infrastructure failure stops the sequence; completed basic results remain available if AI configuration or credentials are missing, preflight fails, no requests are planned or the user declines. Recoverable per-job local failures remain in the basic summary and are excluded by current AI eligibility checks.
- The scope selector distinguishes all active vacancies from an explicit canonical-ID selection, including an empty selection. The Job Database multi-select action transfers IDs, not table row positions. All-active mode resolves IDs once at the start of basic filtering or AI preflight; full filtering reuses the originally resolved IDs for both stages. Missing/archived jobs are screened only by the backend selection rules and reported as skipped/unavailable. Preflight freezes the database, rule and AI snapshots, IDs, scope, AI mode and logical assessment limit. Changing options/selection, reloading configuration or refreshing/activating/restoring canonical data invalidates the plan. External file edits can explicitly reuse the identified immutable preflight snapshot; reload/preflight applies new content. The combination phase and database path are checked again before the paid phase.
- `services/screening_workspace.py` provides Qt-independent worker operations and read models: `read_screening_readiness`, `read_workspace`, `run_basic`, `prepare_preflight` and `run_confirmed_ai`. Background readiness validates active personal/example rules, prompt, preferences and model/settings using existing configuration services. Local credential availability is a boolean presence check, never an authenticated test or displayed key; preflight uses a planning-only provider. Rules and prompt folder actions open local configuration locations. Basic remains enabled when AI configuration/credentials are unavailable. AI-only preflight requires validated rules/prompt/settings but can inspect eligibility without credentials; paid execution requires available credentials and explicit confirmation. No CV or application-generation input is required.
- Preflight displays selected, eligible, already assessed, outdated, needs basic, excluded, unavailable, planned and within-limit counts; assessed/outdated overlap eligible. The user can set no limit, presets 10/25/50/100 or a custom non-negative logical limit. Confirmation includes mode, scope, model, captured rule/prompt fingerprint identifiers, advisory count, configured hard logical limit, maximum attempts per assessment, limit-based and frozen-scope provider invocation ceilings, and unknown monetary cost. Outdated/force warn about repeating paid assessments. No provider is constructed until confirmation, and no run is launched when planned assessments within the limit are zero. Execution revalidates the Stage 4D guard and backend enforces the original limit.
- The existing `TaskCoordinator` and `TaskWorker` are reused. `TaskOutcome` maps normal returned values to terminal status while retaining partial summaries, and silent data inspections use `retain_result=False` to retain the latest meaningful foreground outcome/snapshot. `TaskWorker` also delivers typed progress using a queued Qt signal and handles a cancellation request arriving before the worker reserves the slot. Basic completion/cancellation/infrastructure failure maps to succeeded/cancelled/failed; AI COMPLETED/LIMIT_REACHED maps to succeeded (limit completion visibly labelled), CANCELLED to cancelled and FAILED to failed. Filtering, scrape, database import/activation/restore and inspection share the single task gate. The explicit filtering sequence keeps controls locked including between phases and during confirmation. Navigation remains available; expensive database/config/readiness/preflight work runs in workers rather than widget rendering code.
- Confirmation starts an AI worker that creates and owns `OpenAIScreeningProvider` in a context manager; provider cleanup is attempted on completion, failure, cancellation, limit completion and exceptions. If cleanup itself fails after a returned assessment summary, the failed summary retains known usage and results. The cancellation action disables repeated requests, stops between jobs/requests, and interrupts retry waits; in-flight requests settle within configured SDK operation timeouts. App close waits cooperatively for screening or non-cancellable database operations, with no QThread termination. The progress bar is based on processed/selected rather than guessed percentages; limit/cancelled partial runs retain their final counts.
- `AIScreeningWorkflow` now guards both context progress and typed progress callbacks at all emission points, including post-persistence and final events. A delivery exception produces a failed partial summary with a sanitized progress issue, preserves known usage and completed assessments, and prevents further requests. Preflight also supports cooperative checkpoints. Qt progress delivery is queued independently of widgets, and task result handling releases the worker/task gate even if presenting a result fails. The TaskCoordinator preserves returned failed/cancelled summaries instead of treating all normal returns as success.
- `qt_screening.py` presents separate preflight and latest-run tabs so a new advisory preflight does not erase the previous summary. Basic/AI summaries include modes, selected/processed/outcome and remaining counts, timestamps converted to duration, and terminal state; AI includes provider/model, logical assessments, attempts/retries, usage and limit state. Issues are listed separately with canonical-ID navigation to Job Database. Reported token totals distinguish unavailable, confirmed zero and partial coverage (reported-request denominator); cached input and reasoning are component categories. Cost remains unavailable. No persistent batch-history infrastructure or schema migration was added.
- `ScreeningService.list_job_views()` reads jobs/current version snapshots and screening histories in two ordered queries within one consistent transaction, computes the same `ScreeningCurrentState` as individual reads, and avoids a history query for each rendered cell. The overview includes active, awaiting basic/current-rule evaluation, effective basic rejection, awaiting AI, effective AI acceptance/rejection, latest current unsuccessful assessment, matching eligible and outdated AI decisions (overlapping categories). Missing/invalid rule or AI configuration yields unknown dependent metrics. Archived jobs are excluded from active counts. Unreliable version provenance remains pending for basic and prevents AI. Read-only inspection is loaded when Filtering or Job Database is viewed or explicitly refreshed; mutations invalidate stale data/preflight and visible views refresh in the background. Hidden views refresh on navigation. Silent refresh does not replace the previous filtering terminal result.
- `qt_job_database.py` uses cached canonical views for searchable/sortable multi-select rows and effective status, current-version latest attempt, and matching eligibility filters. Archived vacancies can be viewed separately or together with active ones. Imported projection values are not used to invent effective decisions; native/internal persistence statuses appear as understandable history labels. Reload preserves search, filter, sort, visible selected canonical IDs and open detail where the job still exists. Individual details/history use `ScreeningService.get_job_detail()` in a background read transaction; display typed effective and latest outcomes, available AI fields, rejection/rationale, version, provenance, provider/model, historical/superseded/preserved/unsuccessful roles and per-assessment usage. Missing imported fields remain unknown. A valid decision and subsequent failed assessment are displayed together.
- Verification: focused `.venv\Scripts\python.exe -m pytest tests/test_ui_filtering.py tests/test_screening_workspace.py tests/test_ai_screening.py tests/test_tasks.py tests/test_qt_tasks.py tests/test_ui_scraping.py tests/test_ui_shutdown.py tests/test_screening_service.py tests/test_filtering.py tests/test_data.py -q --tb=short` — **239 passed**; full `.venv\Scripts\python.exe -m pytest -q` — **438 passed**; `.venv\Scripts\python.exe -m compileall -q src tests` — passed; `git diff --check` — passed. Added 41 tests including offscreen GUI integration, readiness and missing data, confirmed/declined/no-request and full sequences, immutable options, limits, cancellation before/in request/backoff, task terminal mapping, usage and provider cleanup, display and history, batched-read equivalence/count, and progress callback failures. Existing migration/import, backup/restore, scraping, coordinator and screening tests passed in the full suite.
- Visual verification: offscreen Qt rendered the synthetic filtering, preflight and Job Database/detail views at 1040×700 and 820×600 with a standard local Segoe UI font loaded in the sandbox when the offscreen font registry was empty. Verified actual window sizes, visible fixed execution controls, readable dark table rows/status columns, scrolling and advisory preflight presentation; corrected the initial width constraint and dark alternating-row colour. Offscreen tests exercised selection, buttons, confirmation decisions, task lifecycle, cancellation and details. Native Windows display scaling, real file-opening behaviour, personal configuration and live model/authentication behaviour still require manual verification when authorised. All tests used synthetic data, fake credentials/providers and temporary databases; no production DB, personal prompt or browser operation and no live OpenAI request.
- Limitations: the table retains an in-memory view of job records/current state and renders them as Qt table items; very large databases may benefit from paging or a virtual model if measured workloads justify it. Preflight remains advisory; changing external data after the snapshot is handled by backend revalidation. Usage is unknown/partial when a provider does not report it, and monetary pricing is unavailable. Latest desktop batch summaries are in-memory; canonical assessment history remains durable. Matching can build on `ScreeningService.list_matching_eligible_job_ids()`, verified current-version histories and the shared coordinator. Stage 4E is ready for review; do not begin the matching phase before approval.

## Stage 5B — canonical matching persistence and historical import reconciliation

- Implemented following the approved Stage 5A investigation of `6d22f00e153bcfbff830d7e2e4b9038b307d5363`. Repository remains on the standalone desktop/canonical database architecture. Schema remains v4; `matching_runs` is the authoritative append-only assessment history, and no matching projection columns, migrations or indexes were added.
- `src/jobtool/services/matching.py` introduces the immutable `MatchLevel`, `MatchingResult`, `MatchingFailure`, `MatchingSkip`, `ImportedMatchingResult`, evidence/instruction/configuration provenance, guard, attempt, readiness, freshness, applicability and write/current-state contracts. The single `match_level_for_score` mapping requires strict integers 0–100: 90–100 Excellent, 80–89 Strong, 70–79 Good, 60–69 Moderate, 40–59 Weak, 0–39 Very weak. Native results require matching enum levels and non-empty strength/gap/rationale strings; zero is a valid result. This is structural validation, and historical scores/levels retain their original values even if inconsistent.
- Native status values are `SUCCEEDED`, `FAILED`, `SKIPPED`, `SUPERSEDED_SUCCEEDED`, `SUPERSEDED_FAILED` and `SUPERSEDED_SKIPPED`. Imported rows have a typed `IMPORTED` origin/status view with the original legacy status and source provenance. Structured native `result_json` version 1 stores the outcome, optional provenance, guard decision/version IDs, superseded reason and available `AIRequestUsage`. Provider, model, prompt hash and vacancy version also use existing table columns. A paid result always carries complete typed provenance and a validated captured guard; explicitly unversioned failure/skip records remain unsuccessful history. Historical input version ownership is checked transactionally.
- Provenance uses canonical lowercase 64-character SHA-256 fingerprints for candidate evidence, prompt/guidance and matching configuration. `EvidenceSource` contains a logical source ID, role, inclusion Boolean and per-source content fingerprint; included entries require a hash, source IDs are unique, and at least one source is included. Instruction and response-contract versions are positive integers. Configuration preserves provider/model, fingerprint, reasoning effort and maximum output tokens when supplied. No candidate text, full constructed prompts, credentials, personal file paths or raw provider objects are part of the provenance contracts. Failure diagnostics must already be sanitised when the later workflow supplies them. Fingerprints identify changes and do not reconstruct prior evidence.
- The service exposes `get_history`, `get_latest_successful`, `get_current_state`, `evaluate_readiness`, `list_states`, `list_eligible_job_ids`, `list_ready_job_ids`, `compare_provenance`, `capture_guard`, `record_success`, `record_failed_attempt`, `record_skipped_attempt` and `record_guarded_outcome`. State distinguishes latest attempt, latest successful, latest native success, current-version native success, effective assessment, latest unsuccessful attempt, imported score/assessment, historical score and three independent freshness dimensions. Selection is by recorded ID; superseded results never replace successful assessments. Outdated provenance and later failed/skipped attempts retain the effective current score. Loss of screening eligibility or archive removes applicability while retaining results. Reacceptance/restoration can reuse the verified current-version native result. Version changes make previous results historical. Imported-only assessment history is withheld from automatic pending mode and exposed for deliberate outdated/force selection; after a native assessment has been recorded, a later vacancy-version change can make the vacancy pending again. Mode execution is deferred to Stage 5D.
- General eligibility follows the authoritative screening state. Paid readiness also requires a reliable version, a genuine current-version deterministic pass for the active rule fingerprint, title/description and supplied matching provenance. Rules changing never erase matching scores. Guards capture version, effective AI decision ID, deterministic evaluation ID/rule fingerprint, prior current-version successful matching ID and frozen evidence/instruction/configuration provenance in one read transaction. Guarded writes recheck them in `BEGIN IMMEDIATE`, append one success/failure/skip or superseded row and commit atomically. Newer successful results, changed screening/deterministic decisions, material changes and archiving invalidate guards; unrelated notes and intervening unsuccessful matching attempts do not. External evidence/configuration changes are recognised through later freshness comparisons against the original frozen fingerprints, with no filesystem reads by persistence. A transient archive/restore that leaves identical final database state has no independently persisted generation token in schema v4; the check observes the current state at persistence time.
- Reproduced the historical defect before correction: importing equivalent synthetic master and shortlist rows created versions 1 and 2, the master KEEP referenced version 1, and individual screening returned UNPROCESSED/matching-ineligible. The added focused reproduction initially failed. `data.py` now reuses the material version for reliably equivalent imported observations, retaining each source/assessment ledger record and original legacy matching values. Equivalence is deliberately conservative: matching strong numeric LinkedIn identity/legitimate URL, NFKC/case-folded/whitespace-normalised title, company, location, country, date, description, company link and insights, canonical projection agreement and ledger-backed source snapshots. Unresolved identity conflicts, missing evidence and intervening material versions break equivalence. Source/assessment ledgers retain separate IDs/hashes; an equivalent new source observation does not add a redundant full vacancy snapshot.
- Existing previously imported databases are recognised read-only through `imported_version_scopes`: a contiguous newest-first equivalent version sequence with verified source hashes and canonical identity/projection. No old version rows, assessment references or ledgers are rewritten. `ScreeningCurrentState.equivalent_import_version_ids` exposes the explicit scope. Individual state, bulk eligibility and workspace reads use the same relationship; uncertain imported current snapshots are historical, later authoritative rejection controls state, and a material change/reversion cannot revive earlier acceptance. Deterministic readiness still requires a genuine pass against the actual current version. New material import versions invalidate stale screening projection fields; a reliable effective master import updates the projection, and a newly imported equivalent KEEP cannot undo a native exclusion (recorded with `native_rejection_preserved` inapplicability). Previously imported projections are not silently rewritten by a read. Both original legacy databases remain untouched.
- Changes also share the canonical material normalisation and projection invalidation with `services/job_domain.py`, use verified imported snapshot equivalence in `services/jobs.py`, and extend `services/screening.py` with transaction-aware batched views and the verified equivalent-version scope. `DESKTOP_APP_SPEC.md` records the approved matching architecture. The strict matching scorer/prompt and all UI, provider and candidate-file loading code remain unchanged.
- Matching bulk reads select relevant attempt IDs in one grouped query and decode selected matching payloads once; the existing screening histories are read in job order once in the same transaction. The synthetic performance regression verifies 1,001 vacancies, 24,001 matching assessments across multiple versions, six traced SQL statements for both small and enlarged populations, 1,001 selected matching payload decodes, and sampled individual/bulk equality. No production-scale timing or database index changes were made. Full histories remain available individually.
- Verification: focused `.venv\Scripts\python.exe -m pytest tests/test_matching_service.py tests/test_data.py tests/test_screening_service.py tests/test_screening_workspace.py -q --tb=short` — **137 passed**. Full `.venv\Scripts\python.exe -m pytest -q --tb=short` — **498 passed** (including existing offscreen Qt, import/recovery, scraping, filtering, screening and task tests). Compilation `.venv\Scripts\python.exe -m compileall -q src tests` and `git diff --check` passed. Tests used temporary canonical/legacy databases and synthetic results/provenance only. No personal configuration, databases, candidate documents, browser profiles, credentials or external API services were accessed.
- Stage 5C should load validated actual evidence and approved sources once, construct immutable matching inputs, generate the specified fingerprints/manifests, and supply `MatchingProvenance` explicitly. Stage 5D can share existing provider/request/usage patterns, capture guards at execution and submit sanitised typed outcomes. Stage 5E can consume the read models without decoding database JSON. No further stage is started before review.

## Stage 5C — candidate evidence snapshots and matching configuration

- Implemented on top of approved `8c71ea3a8735ac4af2bd1895bbd541be55fd91ac`. `services/candidate_evidence.py` provides GUI-independent `EvidenceOptions`, `CandidateEvidenceService.inspect()/load()`, source status reports, immutable `EvidenceDocument` and `CandidateEvidenceSnapshot`, and the Stage 5B evidence provenance contract. Configuration preparation does not open a database or construct an AI client.
- Default evidence is the required working `prompts/Candidate_Profile.txt`. Explicit path overrides resolve relative to the project root and expand user-directory references. The default local entry takes precedence over `examples/prompts/Candidate_Profile.txt`, with fallback only when the local entry is absent. A fallback example is identified for local readiness and always blocks paid matching. Missing explicit overrides, empty/invalid contents, decoding errors, unreadable files and unsupported formats are separately reported. Optional `My_Profile/Master_CV.tex` (LaTeX source text) and `My_Profile/Transferable_Skills_Evidence_Bank.txt` (text) require opt-in with `include_master_cv` and `include_transferable_skills`; an enabled missing or invalid source blocks preparation. Disabled sources are not read, even when configured paths point to invalid files. Prior letters, feedback, generated documents, templates and search preferences are excluded, preserving the legacy matching preference behaviour.
- Bundled example location checks include resolved paths (including links). Normalised, stripped public-example SHA-256 digests detect unmodified local copies even if the public files are absent or edited, and the project's available example source is also checked. Explicit template/demo markers are conservatively blocked. The known bundled examples include the candidate profile template, fictional Master CV and transferable-skills bank. Name-based rejection is deliberately avoided. This deterministic protection cannot verify claimed qualifications or detect every extensively edited fictional profile.
- Included files are read once as bounded regular UTF-8/UTF-8-BOM text, with CRLF and CR converted to LF, preserving the remaining formatting and whitespace. No document processors, LaTeX commands or macros are executed. The 1 MiB per local text source limit catches accidental oversized/binary selections without truncation. Source reports include character counts, presence, source origin and local path metadata hidden from representations. Large-source warnings start above 50,000 characters, and aggregate/request warnings above 100,000 characters. These are character counts, not token estimates. There is no automatic contact-detail redaction. Non-blocking warnings identify possible email addresses or labelled personal contact details for future user review. The approved local compact profile keeps default requests small.
- Evidence fingerprint version 1 uses SHA-256 of UTF-8 canonical JSON (sorted keys, compact separators, Unicode preserved) over the ordered included source records containing logical source ID, role and final text. Each included source has SHA-256 of its exact prepared text. Manifests use the existing `EvidenceSource` contract with stable unique IDs (`candidate_profile`, `master_cv`, `transferable_skills`), roles, inclusion and content hashes, with disabled entries carrying no hash. Disabled contents, filenames, local paths and modification timestamps do not affect freshness. Snapshot documents, reports and manifests are immutable; loaded text and path information are excluded from default representations and only provenance is intended for canonical assessment storage. Files edited after loading do not alter existing prepared evidence. Independent source files are captured sequentially, not as an atomic filesystem transaction.
- `services/matching_config.py` provides `MatchingOptions`, `MatchingConfigService.inspect()/prepare()`, `MatchingConfigurationReadiness`, `MatchingConfigSnapshot`, and `PreparedMatchingRequest`. The current personal `prompts/02_Matching_prompt.txt` is used when present, with example fallback explicitly identified and permitted only for instructions. Invalid local instructions do not fall back. The legacy template's required `{candidate_profile}`, `{title}`, `{description}` and optional `{comments}` placeholders are processed once into references to data in the separate JSON input. Valid literal JSON objects (including the existing five-field output example) are retained exactly in the normalised template. Double braces escape other literal braces; unsupported fields, missing required placeholders and malformed braces are rejected without reproducing the template in errors. Actual active and example prompt structures both validated with the renderer. No matching prompt content or scoring methodology was edited.
- A prepared request exposes `instructions` and deterministic `input_json`. The latter contains ordered `candidate_evidence` records, `vacancy` title/description and optional `applicant_guidance` (text or null). The explicit guidance text or selected `applicant_comments_file=Path("prompts/Applicant_comments.txt")` uses the existing optional legacy source only when selected, and guidance is distinct from factual evidence. No untrusted data is substituted into trusted instructions. Fixed framing instructs the model to treat vacancy/evidence/guidance as data, preserve the approved five-field contract, distinguish missing evidence from confirmed lack of experience and avoid unsupported claims. This mitigates instruction injection but does not prove model compliance. Literal braces, Unicode, LaTeX and JSON-like data remain intact. Vacancy data also uses LF normalisation and is never silently truncated.
- `MatchingInstructionProvenance` version 1 hashes the original normalised template and effective trusted instructions, and independently hashes actual guidance text when supplied. Evidence and vacancy contents are excluded from the instruction hash. `MatchingConfigurationProvenance` hashes provider, actual model, response-contract version 1, the five field names derived from `MatchingResult`, supported response parameters (reasoning effort, maximum output tokens, truncation disabled and store false), and endpoint identity. Timeouts/retry policies, credentials, billing organisation/project, local paths and vacancy contents are excluded. The response schema and strict parsing remain Stage 5D work. Include the final response-schema identity in response-affecting provenance and increment the contract version for meaningful schema/semantic changes. Domain score/level validation remains in Stage 5B.
- Extracted `OpenAIConfigurationSource` from the existing screening configuration service to share environment-over-`.env` resolution, the established `MATCHING_MODEL` default `gpt-6.1-terra`, explicit model overrides without redirection, endpoint/organisation/project validation, `AIRequestSettings` and lazy credential resolution. Screening behavior is preserved. Matching inspection reports independently on evidence, prompt/template, model/provider, guidance, request settings, snapshot and provenance, and local credential presence. A missing key does not prevent local configuration preparation. Key presence is unverified and connectivity is always unknown here. Provider credentials are never included in the prepared configuration/request or persisted provenance. Accidental use of the known configured key in a model, provider setting or matching input blocks preparation, without exposing the key in diagnostics. This is a narrow configured-key check, not arbitrary secret detection.
- Stage 5D should inspect and freeze one prepared configuration per matching run, prepare each vacancy through `snapshot.prepare_request(title, description)`, send precisely `request.instructions` and `request.input_json` through the future provider with `request.config.settings`, and pass only `request.provenance` into the canonical matching guard and persistence service. Resolve credentials lazily through the service. Separate freshness is provided by Stage 5B; no duplicate comparison policy, provider transport, preflight execution or desktop matching controls are implemented. Integration tests exercise individual/bulk matching state, readiness, guards, preserved native assessments and unknown imported provenance.
- Added `tests/test_candidate_evidence.py` and `tests/test_matching_config.py`, updated `DESKTOP_APP_SPEC.md` and the shared screening configuration source. Schema v4 is unchanged. Limited local structural inspection confirmed the active prompt placeholders/JSON example and profile/document formats, including a contact-pattern check without reproducing private text. Public example files and synthetic temporary candidate/configuration files were used in automated tests. All file changes were confined to the implementation, tests and documentation. No production database or actual `.env` access, credential exposure, browser activity or live API operation occurred.
- Verification: focused `.venv\Scripts\python.exe -m pytest tests/test_candidate_evidence.py tests/test_matching_config.py tests/test_ai_screening_config.py tests/test_matching_service.py tests/test_data.py tests/test_screening_workspace.py -q --tb=short` — **187 passed**. Full `.venv\Scripts\python.exe -m pytest -q --tb=short` — **549 passed** (51 new tests over Stage 5B). Compilation `.venv\Scripts\python.exe -m compileall -q src tests` and `git diff --check` passed. No live model or credential compatibility was tested. Stage 5C is ready for review, with Stage 5D awaiting approval.

## Stage 5D — canonical AI matching execution

- `ai_matching_response.py` defines contract version 2 and the complete strict Responses API JSON schema. The schema requires the five existing fields (`match_score`, `match_level`, `strengths`, `skill_gaps`, `match_reason`), integer score in 0–100, the six existing level strings and no extra properties. The local parser also checks the approved score/level mapping, meaningful nonblank qualitative strings, valid UTF-8, strict JSON, unique keys and exact field names. It preserves the model's valid qualitative text. `matching_config.py` captures the exact schema as immutable JSON, includes the entire format in the configuration fingerprint and hands a fresh copy to the provider. This supersedes Stage 5C's field-name-only response fingerprint. Instruction/evidence fingerprints and scoring methodology are unchanged.
- `ai_provider.py`, `ai_response.py` and `ai_workflow_common.py` share request transport, sanitised provider errors, strict JSON decoding, terminal status, issue types and bounded retry scheduling with AI screening. The screening provider and parser retain their existing entry points. `ai_matching_provider.py` defines `MatchingProvider.request(PreparedMatchingRequest)` and `close()`, and implements `OpenAIMatchingProvider`. The SDK client and key are resolved lazily at the first request, with one client owned by the run, explicit timeout, SDK retries disabled, strict text format, `store=False`, `truncation=disabled`, optional configured reasoning and output limits, and frozen endpoint/model/connection options. There is no model fallback. The provider submits the exact prepared instructions and JSON input, with no automatic truncation or modification. A last credential isolation check rejects a newly resolved key present in the frozen input or relevant settings before submission. Provider diagnostics use sanitised categories and messages. The installed SDK was exercised against mocked HTTP transport, including the serialised request and error responses. Actual provider/model compatibility remains unverified.
- The canonical `MatchingService` remains authoritative for eligibility, applicability, freshness, guards and persistence. General eligibility follows active/current-version AI acceptance. Paid readiness further requires verified current vacancy input, current passing deterministic rules and prepared matching provenance. `inspect_execution()` reads state, the verified vacancy snapshot and its guard in one transaction. `list_states(..., allow_missing=True)` allows explicit missing IDs to be represented in preflight. Existing normal bulk/individual read behaviour is retained.
- Stage 5D supersedes the earlier Stage 5B mode note about imported assessments. Pending selects ready vacancies without applicable native success while protecting applicable imported-only assessments. Outdated selects ready applicable native successes with known changed evidence, instructions and/or configuration. Force deliberately reassesses any scoped ready vacancy. Neither Pending nor Outdated automatically repeats an imported-only score of unknown provenance. Failed reassessment preserves it and successful native reassessment retains the imported history. `data.py` records the source observation version in future import assessment JSON while leaving the historical original input version and provenance unknown. `MatchingService` uses existing ledger/raw snapshot evidence, known source observation associations and material canonical observations to distinguish historical imports from equivalent imports. Old imports with insufficient proof of material change stay protected. No schema migration or mutation of existing imported assessment rows is required.
- `ai_matching.py` introduces immutable `MatchingExecutionOptions`, `MatchingSelection`, `MatchingPreflight`, `MatchingPlan`, `MatchingCounts`, `MatchingProgress` and `MatchingSummary`, plus `MatchingWorkflow`. Explicit IDs are positive, unique and sorted, with explicit empty scope supported. Default scope captures all currently active IDs. Preflight uses bulk matching/screening state, writes no records, resolves no credentials and creates no provider. It freezes the database, prepared configuration, rule fingerprint, scope, candidate classifications and the planned logical cap. It never expands the originally approved paid candidate population. Readiness and mode are rechecked before requests and retries. Jobs becoming unavailable before invocation consume no logical slot, so another frozen candidate may use the remaining cap. A zero limit starts no provider. One logical assessment starts at its first provider invocation; policy retries count separately, even if a provider invocation fails before an actual transport request. `invocation_ceiling = planned_assessments * max_attempts`. No monetary cost estimate is produced.
- Preflight counts selected vacancies, general eligibility, paid readiness, unmatched, applicable native/current/outdated, three individual freshness dimensions, applicable imported-only, unknown imported provenance, basic/AI prerequisites, excluded/unavailable and planned/limited assessments. General eligible partitions into unmatched, applicable native and protected imported-only. Current and outdated partition applicable native. Freshness dimensions, readiness, unknown provenance and prerequisite metrics can overlap, including historical imported provenance with unmatched. `eligible_for_mode = planned_assessments + limit_excluded`; the per-ID `MatchingSelectionKind` classifies the entire frozen scope, with a reason for each selection. State may change before execution, so all these counts are advisory except the frozen expenditure ceiling.
- Execution uses sequential calls and revalidates the captured transactional guard before invoking the provider and before retries. It does not hold a database transaction while waiting for the API. `MatchingService.record_guarded_outcome` revalidates the guard and persists the typed result and ordered request usage atomically. Changes to vacancy version, archive/screening state, deterministic decision or newer native matching success supersede the paid response, retaining it and its usage in history. Existing successful scores survive failed, skipped or superseded attempts. Temporary connection, timeout, rate limit and server failures are eligible for bounded exponential backoff; explicit provider retry guidance is respected within the configured maximum. Authentication, permission, billing/quota, configuration, client initialization and database infrastructure failures stop new requests. Refusal, incomplete or malformed responses, context limits and other individual permanent failures are recorded without retries. Recognised error codes in failed response envelopes are classified too.
- `TaskContext` cancellation is checked in preflight, before work and each request/retry, and during bounded backoff. An in-flight synchronous call settles using the configured timeout; any returned assessment and available usage are saved through the guard before stopping. Cancellation after the final completed assessment of a fully processed scope does not change the completed outcome. Context and typed progress report selected, processed, logical assessments, outcomes, invocations and cumulative usage, with the canonical job ID when relevant. Callback failure stops work with a typed partial result. Provider cleanup is always attempted, and cleanup/persistence failure retains paid usage in the summary even if a record could not be saved. `MatchingSummary.task_outcome()` maps completed/limit reached to success, cancelled to cancellation, and fatal errors to failure with the partial typed summary.
- `counts.processed = applicable_successful + superseded_successful + failed + skipped + already_current + imported_preserved`. `summary.unprocessed = selected - processed`, including `counts.limit_excluded`. Subtract that subset to identify the unvisited remainder. `superseded_failed` is a subset of `failed`. Persisted assessments, logical starts, invocations and retries overlap outcome counts. Provider invocations include lazy key/client failures. `AIUsageTotals.request_attempts` counts actual or potentially sent requests based on the provider contract. Its `responses_received` and `successful_responses` distinguish received responses and locally validated responses, including valid responses whose persistence fails. Unknown token totals remain unknown, reported zero is counted, and failed/invalid/refused/incomplete/superseded responses retain available usage. No retry is issued because persistence or a presentation callback failed. Full evidence, requests and raw responses are absent from canonical history and routine representations. Only validated qualitative matching results, compact provenance/manifests, sanitised failures and reported usage are persisted. Recognised fictional templates are also rejected by direct evidence contract construction.
- Performance verification uses a synthetic population of 1,002 vacancies with 12,002 matching history rows: bulk preflight performs the same number of traced database statements as the two-job baseline and decodes 1,002 selected matching payloads. Complete matching histories are reserved for history inspection. Ledger-backed imported candidates may require additional bulk version proof. There is no paid work or provider construction in this regression.
- Stage 5E integration: call `MatchingConfigService.inspect(options, settings)` to show evidence inclusion/readiness, source counts, size warnings and unverified credential status. `prepare()` captures the immutable snapshot even when credentials are absent. Obtain the active `FilterRuleSet` from `FilterConfigService.load()`. Use `MatchingService.list_states`/`get_current_state` and the authoritative `ScreeningService` read models to present eligibility and freshness, and `get_history(job_id)` to refresh assessment history. The desktop should not parse matching result JSON or recreate eligibility logic. Build a `MatchingWorkflow(service)` and call `preflight(config, rules, options=..., context=...)` for a read-only confirmation plan. Display its exact scope, exclusions, evidence/model/provenance, logical cap, invocation ceiling and unknown monetary expenditure. After explicit user confirmation, execute that same plan with `MatchingWorkflow(service, lambda: OpenAIMatchingProvider(config_service.resolve_api_key)).run(plan, context=..., progress=...)`. The workflow owns the provider and closes it. This is the only potentially paid operation. Adapt `MatchingProgress` and `MatchingSummary.task_outcome()` to the existing single-task gate, use `TaskContext` cancellation and navigate issue `job_id`s in the database view; render token coverage from `AIUsageTotals`. Refresh visible canonical state/history when complete. Do not start a matching run for a declined or zero-request plan. A changed scope/configuration requires a new plan or explicitly identified reuse of the confirmed snapshot.
- Known limitations: unknown historical import provenance is deliberately protected when material change cannot be proven. The existing guard identifies observed state/attempt changes; a transient archive/restore returning to exactly the same state between guard reads cannot be detected without a new generation marker. Model semantic correctness, supported models and live API compatibility are unverified. A separately authorised later verification should use one to three approved vacancies and reviewed evidence, explicitly confirmed provider/model/settings and bounded attempts. Inspect structured schema acceptance, actual usage, evidence grounding, transferable skills versus gaps and score/level consistency. Review canonical records and any sanitised failure; do not silently substitute models. No real candidate files, credentials, production databases, browser sessions or external AI calls were used in Stage 5D. Desktop matching controls and live verification remain subsequent work.
- Verification on `main` from the 549-test Stage 5C baseline `844f735`: focused `.venv\Scripts\python.exe -m pytest tests/test_ai_matching_provider.py tests/test_ai_matching.py tests/test_matching_config.py tests/test_candidate_evidence.py tests/test_matching_service.py tests/test_data.py tests/test_ai_screening_config.py tests/test_ai_screening_provider.py tests/test_ai_screening.py tests/test_screening_service.py tests/test_filter_rules.py tests/test_filtering.py tests/test_tasks.py tests/test_qt_tasks.py tests/test_screening_workspace.py tests/test_ui_filtering.py -q --tb=short` — **587 passed in 68.98s**. Full `.venv\Scripts\python.exe -m pytest -q --tb=short` — **694 passed in 77.39s** (145 additional tests over the baseline). `.venv\Scripts\python.exe -m compileall -q src tests` and `git diff --check` passed. Stage 5D is complete for review. Stage 5E requires separate approval.

## Stage 5E — desktop Matching and canonical assessment views

- Implemented directly on clean `main` from approved Stage 5D `ffe228952969294f357bd07642ee36553e909cfc`. `qt_matching.py` implements the Matching tab with a compact active-vacancy overview, explicit execution scope/mode/limit, numeric score sorting, search and status/score filters, expandable level/origin/freshness/readiness/company/location filters, multi-selection and navigation. The resizable review pane contains Assessment, Provenance, History, Evidence, Preflight, Run details and Issues. Hide it for table-focused review. High scores are shown first by default, with deterministic canonical-ID ties and distinct missing and zero scores. All vacancies, including historical or ineligible jobs, can be reviewed. Labels and tooltips distinguish overlapping metrics and AI suitability from interview/offer probability.
- `services/matching_workspace.py` provides Qt-independent `MatchingRow`, `MatchingDisplay`, combined workspace read data, readiness/overview, `DesktopMatchingPlan`, preflight and confirmed execution adapters. `MatchingService.list_job_views()` shares its existing bulk candidate/state logic with `list_states()` and supplies screening and matching views from one consistent transaction. `screening_workspace.build_workspace()` reuses those screening views without reading the database again. A filtering-only refresh retains the existing screening-only read path; Matching and Job Database use the combined read path. Local configuration is inspected in worker threads. Complete matching history is fetched only through the individual `MatchingService.get_job_detail()` transaction, which also evaluates historical imported applicability for the requested history. No schema changes were needed; canonical schema version remains 4.
- Both desktop tables consume the same `display_assessment()` selection. Effective native success has priority, followed by current-version native assessment (explicitly marked ineligible where appropriate), then historical/imported fallback and finally an available latest attempt. Imported scores and levels are presented verbatim, including inconsistent combinations, with unknown provenance clearly identified. Prior-vacancy and superseded results are identified, and the latest unsuccessful attempt is shown separately where a score is retained. Valid integer scores sort numerically; out-of-range/unusable legacy values can be inspected as original text but do not participate as validated numeric scores. `qt_matching_views.py` shares score cells, status styling, safe literal display and assessment/provenance formatters. Paragraphs in strengths, gaps and rationale are preserved in plain text. History shows original outcome, applicability, provider/model, relevant version/screening references, fingerprints, sanitised issues and reported usage. Tooltips escape stored strings.
- `qt_job_database.py` adds matching score, level, status, freshness, minimum score and matching status filters, matching details and multi-ID transfer to Matching. Matching opens the selected canonical record in Job Database, and selected vacancies can be transferred to Filtering for prerequisites. Sorting, filters, selection and scroll position are preserved where possible across ordinary reads. Job Database retains its existing archive, screening detail/history and filtering features.
- Evidence controls default to the compact candidate profile, with unchecked Master CV and transferable-skills evidence. Guidance may be omitted, read from the established applicant-comments file or entered explicitly (one guidance source). The Evidence tab shows source inclusion, origin, validation, character counts, warnings, prompt fallback and credential presence. Invalid evidence, missing credentials or unknown freshness leave historical and native review available; missing credentials block paid execution. Local readiness is labelled separately and unavailable configuration-dependent counts use an em dash. Reload configuration or change evidence controls to refresh readiness and expire a previous plan.
- `MainWindow` integrates the matching preflight/confirmation/execution phases with the existing task coordinator, worker, cancellation, progress and safe shutdown gate. A read-only preflight captures the active database, rules, evidence and model settings, exact selected/all-active IDs, candidate scope, limit and invocation ceiling via `MatchingWorkflow.preflight`. No provider is constructed. The scrollable confirmation shows all counts, evidence sources and warnings, provenance, credential state, IDs and unknown expenditure; Decline is the actual default on Qt offscreen and Windows. Force is prominently identified as a deliberate repeat of existing assessments. Declined, cancelled, failed, empty, zero-limit, expired and missing-credential plans cannot initiate requests. An explicitly confirmed immutable snapshot is reused even if its source files subsequently change. Desktop option changes, refresh or database changes invalidate the old plan. The workflow retains sole provider ownership; it receives the exact approved plan and performs revalidation/persistence itself. No visible-filter execution scope, implicit screening or automatic background paid matching was introduced.
- Accounting clarification in `services/ai_matching.py`: `MatchingCounts.local_pre_request_failures` is a subset of skipped/failed vacancy processing outcomes, including request preparation, provider factory and pre-invocation infrastructure failure. The request-preparation issue has its own category. Existing `processed` and logical assessment invariants are unchanged. Factory failure can produce one failed vacancy with zero logical starts, invocations and potentially sent requests. Lazy client/key failure can produce one invocation with zero sent requests. The run-details formatter explicitly separates those counts, `AIUsageTotals.request_attempts`, responses received, validated replies, persisted assessment attempts and applicable/superseded successes. It reports known zero, unknown and partial token coverage, including cache/reasoning components, without estimating monetary cost. Limit-excluded vacancies are distinguished from the remaining unprocessed scope. The previous terminal summary is retained on ordinary refresh; a presentation failure cannot discard the typed summary or paid usage and a later successful refresh can render it. Issues link by canonical vacancy ID.
- Synthetic performance regression uses 1,002 vacancies with 12,002 matching history rows including native and imported records. The combined read matches the two-vacancy baseline trace count (seven traced statements) and decodes 1,002 selected matching payloads. Complete matching history is excluded from that bulk read. The final focused run measured 0.190 s for the combined read and 0.142 s to populate both Qt tables. These are local synthetic timings. Screening histories retain the existing bulk streaming semantics. Larger tables still allocate Qt items on the GUI thread; consider a model/view adapter only if real data measurements justify a change.
- Visual verification rendered synthetic data via Qt offscreen at 1040×700, 820×600 and 1440×900, plus native Windows Qt at 1040×700, 820×600 and 1248×704 logical pixels (the available display limits the larger native size). Inspected title, dark theme and selected-row contrast, matching columns and score statuses, review pane, assessment details, scrolling and confirmation. Geometry tests cover visible execution controls, review pane collapse, advanced filters and default Decline. The cancellation test exercises an active mocked request at 820×600. Corrected initial minimum-height and native selection colour, and verified that all controls fit at the supported minimum size. At narrow sizes the horizontally scrollable table and adjustable/collapsible review pane expose the remaining columns and details. Synthetic screenshots are kept outside the repository. No production vacancy or personal candidate data was used for the visuals.
- Verification: focused `.venv\Scripts\python.exe -m pytest tests/test_ui_matching.py tests/test_ui_filtering.py tests/test_ui_scraping.py tests/test_ui_shutdown.py tests/test_matching_service.py tests/test_ai_matching.py tests/test_ai_matching_provider.py tests/test_matching_config.py tests/test_candidate_evidence.py tests/test_screening_workspace.py tests/test_data.py tests/test_qt_tasks.py tests/test_tasks.py -q --tb=short -s` — **336 passed in 61.68s**. Full `.venv\Scripts\python.exe -m pytest -q --tb=short` — **714 passed in 101.43s** (20 additional tests over the 694-test baseline). `.venv\Scripts\python.exe -m compileall -q src tests` and `git diff --check` passed. With `QT_QPA_PLATFORM=windows`, `.venv\Scripts\python.exe -m pytest tests/test_ui_matching.py::test_visual_layout_and_confirmation_synthetic -q --tb=short -s` — **1 passed in 4.30s**; `.venv\Scripts\python.exe -m pytest tests/test_ui_matching.py::test_cancellation_and_global_gate_during_inflight_request -q --tb=short` — **1 passed in 1.90s**. The first native attempt established the display's larger-window constraint; the final visual test uses the available native geometry and all three supported logical sizes passed.
- Known limitations and next work: imported provenance without material-change proof remains unknown/protected under Stage 5D. Existing transient archive/restore guard limitation remains. Run summaries are local to the session. Model support, evidence-grounded scoring quality and actual usage remain unverified against the live API. Phase 5 is ready for review. Separately authorised bounded live verification as described in Stage 5D remains; application generation should begin only after review and approval. No schema, scoring, prompt methodology, browser/legacy workflow or candidate document changes were needed. No real API key, personal database, candidate file, browser profile or external AI service was accessed during implementation and tests.

## Stage 6B — canonical application domain and persistence

- Implemented from approved baseline `277543ffd53e74c05d058a6d84d8a33833692e60` on `main`. The v4 DDL is retained as `V4_SCHEMA` in `data.py` for fresh construction and genuine older-schema fixtures; fresh databases create their externally visible version 5 schema inside one transaction. `application_schema.py` defines the additive v5 extension. No existing application, event, document, vacancy, version, scrape, screening, matching or import-ledger row is removed or renumbered.
- `applications` adds `storage_key`, `location_snapshot`, `country_snapshot`, `description_snapshot`, `snapshot_job_id`, `snapshot_version_id`, `snapshot_at`, `snapshot_origin`, `preparation_match_json`, `submission_match_json`, `submission_documents_json`, `submission_recorded_at`, `submission_date_precision`. Storage keys are unique and immutable; migrated records receive UUIDs, and an insert trigger supplies a random hex identity for existing direct SQL inserts. The snapshot IDs intentionally retain historical numeric identifiers rather than cascading live references; creation validates the verified current version through the established job snapshot logic. Missing historic provenance remains `legacy_unknown`. No application folder is created or renamed.
- `application_documents` adds `origin`, `role`, `file_format`, `content_hash`, `parent_id`, `source_document_id`, `generation_run_id`, `stage_attempt_id`, `actual_created_at`, `date_precision`, `registered_at`, `publication_status`. `application_events` adds `actual_occurred_at`, `recorded_at`, `date_precision`, `previous_status`, `new_status`, `generation_run_id`, `metadata_json`. Existing raw non-null `generated_at` and `occurred_at` are preserved as legacy compatibility columns; new unknown occurrences have null authoritative dates and explicit `unknown` precision, with the old mandatory timestamp column falling back to registration time. Do not interpret that compatibility timestamp as historical evidence. Existing documents remain `unverified` and `legacy_unknown` until deliberate later review. Date-only ISO values retain their original precision; timezone-aware timestamps are required for full times.
- New `application_generation_runs` stores `id`, `application_id`, `parent_run_id`, `mode`, `status`, `created_at`, `started_at`, `completed_at`, `plan_json`, `context_json`, `summary_json`, `error_code`. New `application_generation_stages` stores `id`, `run_id`, `stage`, `attempt`, `status`, `created_at`, `started_at`, `completed_at`, `dependencies_json`, `input_hash`, `contract_version`, `artifact_ref`, `output_hash`, `reused_attempt_id`, `accounting_json`, `error_code`; uniqueness is `(run_id,stage,attempt)`. New `application_import_ledger` stores `id`, `source_identity`, `item_identity`, `source_hash`, `application_id`, `document_id`, `registered_at`, `association_certainty`, `metadata_json`, unique `(source_identity,item_identity)`. Same recorded source, association and metadata are idempotent; changed associations/hashes conflict rather than silently updating. File discovery, identity normalisation and uncertain-association review remain Stage 6E. Added indexes for storage identity, application-by-job, event history and application generation runs.
- `data.initialize` uses a version/identity read-only probe, validates v4, reserves a write transaction before backup, makes a standalone SQLite backup with a timestamped unique bounded filename, validates it and applies the additive changes before checking schema, record counts, integrity and FKs and finally setting the version marker. Failures roll back the original transaction and retain backup/staging artifacts. Valid older v1–v3 initialisation paths are preserved for recognised canonical databases; older-than-v4 restore inputs remain unsupported. Current v5 is validated rather than silently repaired. `restore_database` explicitly validates v4 or v5 using version-specific rules, copies via SQLite backup rather than raw file copy, upgrades the staging copy if v4, validates it, preserves the active DB and only then activates it. `activate_staging` uses the same safe SQLite copy/replacement seam. Backup source connections are read-only and backup destinations use DELETE journal mode for portability. Replacement checkpoints active and staged WAL, requires a quiescent database and refuses persistent locks/sidecars; bounded retry of a known failed Windows rename handles transient access/sharing errors without deleting the active file. All database replacement still assumes the established single-task gate and no separately running writer process. Selected source backups remain unchanged; backup contents do not include external documents.
- `services/applications.py`: `ApplicationService` uses short-lived `connect` transactions, typed immutable vacancy/application/event/summary records, validated canonical/manual creation, independent multiple applications, optional matching association and advisory reassociation, explicit submission and submission correction/reversal, recruitment-event and flexible status transitions, notes, archive/restore, event/history and bulk list/read operations. Creation begins at Preparing. Ready is optional; Applied requires a dedicated submission action (including explicitly unknown historical date), and subsequent assessment/interview/outcome events never change the submission date. No response is explicitly recorded and a later response returns it to Applied. Corrections require a reason and preserve raw history; a false submission is explicitly reversed, not erased. Legacy status values remain visible as raw values even if unknown. Legacy submission dates/statuses remain unverified until explicitly registered/corrected. Normal post-submission transitions require confirmed submission. Archive is independent of outcome. Manual applications require title and employer; description is optional. No score, screening, provider, generated-document or compiler prerequisite exists.
- Matching snapshots reuse the established matching decoder and transaction-aware matching state/legacy-import applicability logic; no alterations to scoring or matching semantics. Preparation and submission snapshots retain original score/level, status/origin, recorded date, version and observation identity, provider/model, compact provenance and applicability/freshness when known. They are independent JSON snapshots, not cascading FKs to matching history; they survive vacancy removal and later matching. Caller explicitly selects the assessment; known post-submission assessments/documents are rejected, and unknown dates are not treated as proof. Submission supplies optional document identities, versions and hashes. The submission event preserves submitted matching and document snapshots and later corrections retain original values. Matching result prose is not candidate evidence.
- `services/application_generation.py`: `ApplicationGenerationService` implements typed generation modes/run states/stage states, metadata-only run/stage/document/import operations and event boundaries. Runs have UUIDs and immutable bounded versioned plan data plus independently captured application/vacancy hash and matching context. Terminal runs/stages cannot reopen; a resumed plan creates a distinct linked run with a terminal parent. Stage retry allocates a new attempt after a failed/interrupted/cancelled attempt; successful or reused attempts are preserved. Reused output must reference a successful/reused same-application stage with matching input hash and contract version; no new requests are attributed. Stage-specific dependency validation, actual response validation and execution ordering belong to 6C/6D. Stage accounting stores independent logical starts, provider invocations, potentially sent requests, local failures, retries, validated/persisted counts, ordered `AIRequestUsage` and uncertainty; checkpoints cannot erase previous counts/usage, and an interrupted running attempt preserves available accounting while flagging uncertainty. Unknown usage stays null. No pricing, network or filesystem execution is present.
- Document registration validates application ownership, parent type, run/stage and exact LaTeX source relationships, with `BEGIN IMMEDIATE` allocation of increasing per-type versions (case-insensitive grouping preserves legacy version numbers). Pending publication can settle to published or failed only once. Successful metadata cannot be overwritten; a new version cannot inherit approval. File reference collisions use Windows lexical path normalisation and prevent newly created output from reusing registered paths. No files are read, written or hashed; the future document publisher must verify actual hashes, paths, alias/junction safety and no-overwrite publication. Approval is an event for a particular registered, fingerprinted version; this stage relies on its caller's asserted publication status/hash, not actual file presence. PDF metadata requires a registered LaTeX source and hash. Database and filesystem publication are not claimed to be atomic. Historical source records with unknown hashes/dates remain representable. `list_summaries` uses one aggregate SQL statement for application/document/approval/latest-run/activity projections; complete histories are separately retrieved and no filesystem work occurs in the summary query.
- The existing desktop starts a background task for an existing database (v5 validation or supported older upgrade) and holds the global gate until completion; fresh empty database initialisation remains a small synchronous setup. Failed validation or upgrade leaves database workflow actions unavailable, but recovery controls are available once the task settles. No Applications workspace, prompts, AI generation, finalisation, real file migration, editing, compilation or analytics changes. `README.md` now identifies the desktop as sole supported workflow; legacy generation instructions remain clearly labelled historical. `DESKTOP_APP_SPEC.md` records application policies and v5 safeguards.
- Implementation details decided within the approved design: use explicit authoritative nullable date columns rather than rebuilding the three legacy tables; persist compact independent JSON snapshots; use typed string enums for new records while raw historical values remain readable; UUID storage/run identities; versioned bounded JSON envelopes (not the future stage-specific schema); resume using a linked run; per-document event approval and publication states instead of a separate duplicate approval document. Version 4 backups restored after v5 work have no previously assigned v5 storage key; restored v4 records receive new keys and any existing local folders require deliberate later reconciliation. Database backup does not claim to include files, and hashes alone do not provide full reproducibility. Lexical paths and compact manifests are not filesystem or full privacy validation; Phase 6C/6D/6E must validate source selection, safe paths, evidence/prompt contracts, publication and run recovery. Uncertain historical dates and imported scores remain distinguishable; no production database, real candidate documents, prompts, credentials, application files, browser or live AI requests were used in implementation/tests.
- Verification on the final implementation: `.venv\Scripts\python.exe -m pytest -q --tb=short` — **732 passed in 114.04s**, 18 additional tests over the 714-test baseline. Focused `.venv\Scripts\python.exe -m pytest tests/test_applications.py tests/test_ui_application_migration.py tests/test_data.py tests/test_job_domain.py -q --tb=short -s` — **68 passed in 15.86s**. With `QT_QPA_PLATFORM=windows`, `.venv\Scripts\python.exe -m pytest tests/test_ui_application_migration.py -q --tb=short` — **1 passed in 0.73s** (native Qt migration/task gate, not visual Applications workspace verification). `.venv\Scripts\python.exe -m compileall -q src tests` and `git diff --check` passed. Synthetic bulk summary: 300 applications, 3,000 documents, 3,000 events and 3,000 generation runs, one traced SQL statement, 0.016 s in the final focused run; no real-data timing or filesystem checks. Initial focused runs exposed WAL-mode backup sidecars, excessive nested staging filenames and a transient Windows replacement access-denied error; standalone backup journal handling, bounded filenames and safe bounded rename retry corrected them, with explicit regression coverage and final green runs. All tests are synthetic/temporary; no live provider or browser verification occurred.
- Deployment status: Phase 6B implementation and verification are complete **locally**, pending review and commit/push. The current workspace grants read-only access to `.git`, so committing and pushing cannot be performed from it; GitHub `main` and the local HEAD remain the approved Stage 5E baseline. The working tree deliberately contains the Phase 6B implementation, tests and documentation, not private files. Review these changes, commit directly on `main` in a Git-writable environment, push to `origin/main`, and verify synchronisation before approving Phase 6B. Stop here; Phase 6C is not implemented.

## Stage 6C - application material snapshots, prompts, templates and configuration

Baseline: work started on the clean approved Phase 6B commit 25edcb92a041df45502ec545af209e23f89d0512 on main; local HEAD, origin/main and the live GitHub main reference resolved to that SHA. This supersedes the older Phase 6B deployment-status note above. Schema stays at 5; no change to matching response contract 2, application lifecycle, existing pipeline, earlier task coordination or desktop views.

### Implemented local services

- services/application_materials.py: typed source options, per-source statuses and immutable snapshots. Master CV (CV_001) is primary factual evidence. Optional explicitly enabled transferable-skills bank (SKILLS_001), compact Candidate Profile (PROFILE_001), additional factual materials and deliberately vetted historical factual letters are distinct sources. Search Preferences, optional Feedback Notes and optional Applicant Comments or explicitly selected/entered applicant guidance are independent non-factual roles. Only one guidance source may be selected. The default CV and cover template use the existing private files; no fictional fallback is used. Supplementary factual files, compact Candidate Profile, Search Preferences, Applicant Comments and historical letters default to unselected; full mode inspects the optional feedback file, quick mode does not read it, and P10 requires only its own inputs. Historical letters selected for style alone are never supplied to P02. Matching is optional and advisory. The actual CV, template and full text are not copied into ordinary database metadata.
- Selected files have regular-file/extension checks, bounded UTF-8/BOM decoding, LF normalisation preserving whitespace, distinct raw-byte and normalised-content SHA-256 hashes, role/status and path retained only in local reports/objects. Text limits are 1 MiB per source, 8 MiB aggregate selected material, 64 additional selections and 256 flat archive entries; stage input JSON has an independent 8 MiB cap. Warnings above 100,000 characters are character counts, not token estimates. Unselected materials are not read; style archive discovery lists only filenames/metadata, not unselected contents. Explicitly selected drafts are allowed; unselected drafts, auxiliaries, examples and duplicates are excluded. Content-based IDs/order for selected supplementary/style collections avoid host-specific paths. Duplicate factual content is excluded across factual roles; a deliberately dual-role letter can be used once in each separate role. Known bundled paths, normalised bundled hashes (including the public historical-letter collection and its protected default copy), explicit example/placeholder names and content markers block fictional material. Arbitrary modified/unknown fiction cannot be identified with certainty. The user must deliberately vet sources; contradictory evidence must be surfaced, not silently intensified. Git ignore now protects additional private profile files while retaining explicit public example exceptions.
- services/application_prompts.py: immutable contract inventory for the ten established prompt files. An existing valid prompts/application_pipeline/<exact filename> overrides its corresponding examples/application_pipeline/ default; absent local file falls back, invalid/present local file blocks. The actual prompts are labelled-input instructions rather than format strings. Literal JSON examples, LaTeX braces and escaped text are retained. The new optional reserved [[input:role]] or [[input:Pxx]] reference expands only to a trusted reference to separate JSON data; a preceding backslash escapes the token. Unsupported/malformed reserved tokens and missing contract-required ones are errors. No bundled prompt requires a substitution token. Stage instructions map JSON keys to original labelled input names. Trusted generic factual/style/format safeguards supplement both bundled and local instructions, and P02 explicitly distinguishes vetted factual letters from ordinary style references. No personal prompt bodies or personal scientific details were copied into the tracked repository; no private prompts rewritten.
- services/application_templates.py: structural inspection of article CVs, article cover templates with recipient/job/body slots and compatible letter-class templates, literal document boundaries, braces/environments, package/custom command declarations, missing literal asset warnings. P04 specifically expects a single-argument red revision macro \AI, defined as \newcommand{\AI}[1]{\textcolor{red}{#1}}. The actual Master CV uses article, has neither the macro nor an explicitly loaded colour package, and passed structural checks with the derived addition of xcolor and that exact definition. A compatible pre-existing definition with explicit color/xcolor is preserved, missing definition inserted in-memory and incompatible/duplicate definitions block preparation. Transformations are idempotent and recorded with original/normalised/prepared hashes and version. The actual cover template uses article and its actual three slots were recognised, with no missing literal asset warnings. Neither real file was changed or compiled. This is intentionally limited literal structural validation, not full TeX expansion, dependency verification, security analysis or proof of compilation. P10 requires an explicitly chosen complete annotated letter, its matching template class, and apparent body comments or explicit editing guidance; comment presence is not proof of editorial meaning. Actual annotation processing is later work.
- services/application_config.py: ApplicationConfigurationService.inspect/prepare uses a provided immutable Phase 6B ApplicationRecord, no database connection or write. Full/quick require stored title, company and description; manual tracking remains independent. A supplied current vacancy can trigger a difference warning without replacing historical context. Finalisation does not need the CV or a vacancy description. Material-only/template-only inspection does not read provider configuration. Selected matching snapshot remains advisory (default included if explicitly associated, optional disable); matching details may be enriched by the *same* selected typed MatchingAttempt. Status distinguishes current-at-selection, outdated, historical, imported-unverified, uncertain freshness and missing; no selection of newer results, reassessment or minimum score. Current matching applicability beyond the stored snapshot is not asserted. Credentials missing blocks eventual paid readiness, not local preparation. No compiler requirement for source preparation. Invalid configuration reports local blockers; provider presence is unverified.
- Legacy application uses one APPLICATION_MODEL and a 900-second client timeout, not per-stage settings. New config reuses OpenAIConfigurationSource and AIRequestSettings: explicit model > environment > project .env > gpt-6.1-terra; no old gpt-5-mini auto-substitution in the new service. OpenAI only, validated endpoint, lazy credential resolution, 900-second default and upper timeout, default three attempts / maximum five, bounded backoff (maximum 300 s), optional reasoning effort/output-token settings. Shared response parameters disable provider-side truncation and storage. No provider construction or network check. Configured credentials are checked for accidental occurrence in inputs/settings without exposing their value; no key is included in provenance. No real credential values were inspected in development/tests.
- ApplicationInputSnapshot retains immutable normalised and prepared material, prompt instructions, vacancy and optional selected matching JSON, and configuration. It exposes fresh serialisable compact provenance dictionaries: independent role dimensions, original/content/prepared hashes, vacancy hash byte-compatible with Phase 6B, prompt and instruction hashes/contract versions, provider/configuration hash, mode and storage identity. Raw candidate documents, prompts, vacancy prose, matching prose, paths and secrets are excluded from ordinary metadata. Response-affecting provider configuration (model, endpoint, organisation/project, response parameters) is fingerprinted; credentials, retry timing and filesystem timestamps are excluded. Source data can change on disk after snapshot creation without changing it. No durable raw-input storage, cache reuse, stage execution or resume logic is implemented. Phase 6D.2 should privately persist exact approved inputs/run artifacts with content hashes, limited access and deliberate retention; a hash alone is not reproducibility.
- prepare_stage prepares only declared material roles and caller-attested validated upstream artifact identities/content/hash/contract versions. Missing/extra/duplicate upstream dependencies raise local runtime dependency errors, separate from configuration readiness. JSON and LaTeX outputs remain distinct categories; the actual legacy parser and prompts agree on JSON-object vs complete-LaTeX categories, but their weak output validation is not carried forward. The stage input hash includes stage/contract, exact instruction and request config hashes, output category, per-consumed-role hashes, and upstream identities/hashes. Thus changing P09 cannot invalidate P01 directly, template changes affect only consuming stages, and unchanged prompts alone never prove reuse. ValidatedStageArtifact verifies the captured content hash and contract; validation and trusted same-application/run lineage must be enforced by 6D.1/6D.2 before use. Local fallback artifacts for P05/P06 are not manufactured by 6C. Before paid execution a future workflow must confirm the immutable plan, verify the live canonical application/storage identity and selected snapshot against the frozen plan before persistence, and revalidate dependencies.
- services/application_paths.py: read-only private-root path planning with stable canonical v5 storage key, readable sanitised Unicode label from the historical employer/title, canonical run ID and safe relative artifact filename. It rejects traversal, absolute-path injection, Windows reserved device names, invalid characters, trailing periods/spaces and root escapes/aliases, and bounds the planned path to 240 UTF-16 code units. Cosmetic label shortens if required while preserving the storage key and room for a UUID run. The same application directory is planned for differing short/canonical run IDs. No folders/files are created. Race-safe no-overwrite publication, junction checks at write time and historical folder reconciliation (including different storage keys assigned on restoring v4) remain Phase 6E. Very long output roots may need to be shortened.
- Private information minimisation: P01 gets only vacancy context; P02 gets factual sources, P05 only style references and P06 only explicit feedback; templates and original CV enter only stages consuming them, matching prose only P03 advisory context. P10 receives annotated letter, formatting template and guidance only. The original full CV/template and deliberately selected letters can still contain contact/formatting information; stripping them safely without altering their historical source/formatting contract requires additional user decisions. Structured separation does not eliminate AI prompt injection.

### Existing stage dependency inventory

| Stage | Required direct material | Optional direct material | Runtime upstream outputs | Output |
|---|---|---|---|---|
| P01 | Vacancy | None | None | JSON job analysis |
| P02 | Original Master CV | Selected supplementary factual evidence, vetted factual letters | None | JSON candidate knowledge base |
| P05 | Selected historical style references | None | None | JSON writing-style profile |
| P06 | None (preserve legacy empty-feedback possibility) | Feedback | None | JSON feedback profile |
| P03 | None | Guidance, selected search preferences, selected matching advisory | P01, P02, P05, P06 | JSON strategy |
| P04 | Prepared original CV | Guidance | P01, P02, P03 | Complete LaTeX CV |
| P07 | Vacancy, letter template | Guidance | P01, P02, P03, P05, P06, P04 | Complete LaTeX initial letter |
| P08 | Vacancy, original CV, letter template | None | P01, P02, P03, P05, P06, P04, P07 | JSON critique of both |
| P09 | Letter template | Guidance | P07, P08, P02, P03, P05, P06 | Complete LaTeX revised letter |
| P10 | Annotated letter, letter template | Guidance | None | Complete LaTeX final letter |

Full sequence P01,P02,optional P05,P06,P03,P04,P07,P08,P09 (eight/nine logical requests in the legacy pipeline); quick P01,P02,P03,P04,P07 (five); independent P10 (one). Full configuration inventory retains P05 and P06; missing optional references/feedback do not block preparation. The legacy pipeline already uses local P05 fallback when letters absent and local P05/P06 profiles in quick mode. The future engine must deliberately supply explicit fallback artifact identities/hashes for downstream contracts; no paid skipping or sequencing is implemented here. P08 critiques CV and letter, P09 only revises the letter.

### Older private writing-prompt reconciliation (no private excerpts)

Performed limited read-only inspection of the three older private prompts for their writing directives and the actual Master CV/letter template for their structural contract. The following classification reconciles their generic requirements with the active pipeline; the private text and examples were not copied or concatenated.

| Older prompt | Already preserved / incorporated generic safeguard | Not automatically adopted / recommendation |
|---|---|---|
| 03 Master CV | Accuracy, supported quantified claims, accessible professional British English, preservation of technical detail and LaTeX structure, explicit marked changes | Master-CV creation/completeness and page-length requirements are a separate task, not vacancy tailoring. No replacement Master CV or expansion of P04. Keep personal preferences in private guidance. |
| 04 Tailor CV | Source-grounded, conservative changes, original formatting, revision marking, direct vs transferable experience, avoidance of generic positioning and invented achievements | Preserve P04's existing change-comment/red marking policy. Personal phrasing constraints belong in private feedback/guidance; do not broaden personal statement rewriting or reintroduce rejected wording. |
| 05 Cover Letter | Natural professional British English, factual evidence, tailored employer motivation, accessible technical detail, avoid clichés, excessive institutional names and generic openings, maintain formatting and consistency with CV | Older word-length preference (300–450) differs from P07's 300–400; retain existing P07 range until user approves change. One-page aspiration is valuable but cannot be verified without compilation. Past example letters remain style references only; personal contact/header conventions stay in the actual private template, and personal likes/dislikes stay in private guidance. |

The generic instruction supplement preserves objective safeguards, including avoiding invented facts, not treating matching/style as experience, limiting unsupported aggregate numerical claims, and respecting explicit exclusions. Personal disliked sentences were not inserted into tracked code or examples. To carry the specific private exclusions into actual full/quick generation, they must be available in private guidance/feedback selected for the operation; this is a readiness/preference decision before live execution, not a reason to rewrite private files without permission.

### Decisions before Phase 6D.1

1. Recommend skip P06 when no meaningful feedback exists: preserve an explicit local empty profile and downstream artifact identity/hash rather than pay for empty analysis. Full then costs seven to nine logical requests (depending on meaningful style and feedback), vs eight/nine historically. Approve only as part of sequencing design.
2. Recommend P05 only with deliberately selected meaningful style references, retaining existing local fallback semantics and recording whether the resulting artifact is local or paid. Preserve quick's five and P10's one logical request.
3. Recommend keep current P07 word range, conservative CV philosophy and explicit candidate feedback/guidance. Seek user approval for a different range, any stronger personal statement/length policy or older subjective writing requirements. Establish the private disliked-phrasing guidance before live testing, including how to apply recurring instructions in quick mode without an extra paid analysis.
4. Supplementary evidence stays unchecked by default; no automatic expansion of factual history. Current saved matching association is advisory and optional. Explicit vetting is necessary for historical letters used factually.
5. Do not invent independent CV-only or letter-only paid modes yet; decide only after the actual run/execution requirements and usefulness are reviewed. P08 CV critique remains advisory; adding a CV-revision stage would alter the workflow and expense.
6. Retain the derived red macro solution and user review of marked output. Do not modify the source CV, automatically accept changes or promise successful LaTeX compilation. Actual template structure has now been checked, not compilation or generated-document quality.
7. Recommend an explicit private retained-input policy for 6D.2: store exact frozen run inputs and validated intermediates locally with stable artifacts/hashes, clear retention options and no raw content in ordinary database metadata. Discuss contact minimisation and deletion/retention trade-offs before paid execution/recovery.
8. Phase 6E must reconcile existing folders and v4-restored identities, and enforce safe publication at time of write. No automatic application submission.

### Verification and deployment

- Final focused Windows Python run: .venv\Scripts\python.exe -m pytest tests/test_application_preparation.py tests/test_applications.py tests/test_candidate_evidence.py tests/test_matching_config.py -q --tb=short -s — **120 passed in 10.35s**. Full .venv\Scripts\python.exe -m pytest -q --tb=short — **783 passed in 85.31s**, 51 additional tests over the approved 732-test baseline. .venv\Scripts\python.exe -m compileall -q src tests passed. Windows-native path-planning tests include Unicode, invalid names, absolute/traversal inputs, duplicate labels, stable short/UUID path planning and long-root refusal without creating files; separate native Qt verification is not required because no GUI changed. Early focused attempts encountered the sandbox's unusually long temporary paths, then a short-run versus UUID path budget issue; the fixture now plans against an intentionally nonexistent short root while preserving long-root rejection, and the final runs passed.
- Representative synthetic preparation: 14 selected sources, 302,848 normalised characters, 0.223 s (including prompt resolution and local snapshot/provenance construction; no API or generation). Bounded source/aggregate limits cap material size; no exact memory profiling or token estimation. Schema-v5 synthetic application run creation accepts the compact snapshot manifest, stage dependency metadata passes the existing metadata validator and the vacancy hash agrees with the independently captured 6B context. Full regression includes the previous scraping/filtering/matching and canonical migration tests.
- Private inspection was limited to the three old private prompt files (generic directive/requirement assessment only), Master CV and cover-letter template structural markers, packages, revision macro and asset checks; no full private content or fingerprints were printed or committed. Older subjective writing instructions remain for the user to reconcile rather than silently adopting them. No production database, real API credentials, historical private letters, generated applications or browser sessions were accessed. Actual private materials were not modified; no LaTeX compilation, live AI requests or live generated-document quality/compatibility verification occurred.
- Deployment status: Phase 6C is implemented and tested locally, ready for manual review and commit. The provided workspace grants read-only access to .git, so no commit/push is possible from this environment; local HEAD and origin/main remain 25edcb92a041df45502ec545af209e23f89d0512. The GitHub connector independently verified that main was at that baseline. The working tree deliberately contains the Phase 6C source, tests, privacy-ignore and documentation changes only. Review, commit directly on main in a Git-writable environment, push to origin/main and verify synchronisation. Suggested message: Add application material snapshots and generation configuration. Stop after Phase 6C; do not begin 6D.1 until reviewed and approved.

## Phase 6D.1 — Qt-independent application-generation engine (2026-12-20)

### Implementation and public contracts

The approved starting point was `main` at `6236f74a6eafdb56a7fbcb56313429c930011da6`, synchronised with origin/main and independently inspected on GitHub. Phase 6D.1 introduces `services/ai_application.py` (preflight, authorisation, sequential execution, typed stages/artifacts/progress/results), `ai_application_response.py` (versioned strict validation and local profiles), `ai_application_schemas.py` (static public prompt-derived schema shapes) and `ai_application_provider.py` (injectable provider). The only existing Python module changed is `ai_provider.py`: a backwards-compatible optional instruction argument permits different stage instructions with the same frozen application configuration and shared client. No schema, UI, legacy pipeline, private guidance or template changes.

`ApplicationGenerationEngine.preflight(application_id, options, ...)` reuses ApplicationService and ApplicationConfigurationService. `GenerationPreflight` carries readiness checks, application/title/company, frozen stage information and logical/maximum invocation counts when inputs are available. The plan includes immutable Phase 6C input snapshot and provenance, ordered paid/local classification, response-contract fingerprints, settings, matching guard, unique plan identity and fingerprint. The caller must display its precise scope (including data leaving the device), then call `authorise(plan, confirmed=True)` after deliberate user approval. Decline is the default; `execute(plan, authorisation, context=..., progress_callback=...)` requires the exact issued plan and exact single-use authorisation from the same engine, not merely a boolean or matching string hash. Another review invalidates the previous pending approval. This is an in-process caller contract, not a cryptographic security boundary. The future Qt adapter will use the global TaskCoordinator and QThread. No provider, output folder, durable run or status update is created by preflight. Credential presence is inspected without passing a key into the plan.

### Sequence and dependency graph

| Stage | Output / version | Direct dependencies | Execution |
|---|---|---|---|
| P01 | Vacancy analysis JSON v1 | none | Full, quick paid |
| P02 | Candidate knowledge base JSON v1 | none | Full, quick paid |
| P05 | Style profile JSON v1 | none | Full paid only with selected meaningful style; otherwise local v1; quick local v1 |
| P06 | Feedback profile JSON v1 | none | Full paid only with meaningful feedback; otherwise local v1; quick local v1 |
| P03 | Strategy JSON v1 | P01, P02, P05, P06 | Full, quick paid |
| P04 | Marked tailored CV LaTeX v1 | P01, P02, P03 | Full, quick paid |
| P07 | Initial letter LaTeX v1 | P01, P02, P03, P05, P06, P04 | Full, quick paid |
| P08 | Independent critique JSON v1 | P01, P02, P03, P05, P06, P04, P07 | Full paid |
| P09 | Revised letter LaTeX v1 | P07, P08, P02, P03, P05, P06 | Full paid; never revises CV |
| P10 | Finalised annotated letter LaTeX v1 | none | Independent paid finalisation |

Full follows the table order excluding P10, with seven, eight or nine logical paid stages (default ceilings 21, 24, 27). Quick follows the first seven rows with P05/P06 local (five paid; default ceiling 15). Finalisation only executes P10 (one paid; default ceiling 3). Ceilings use the actual settings, not hardcoded costs. Fallbacks have the complete stage schemas: P05 zero analysed letters, empty analysis lists, nullable unanalysed characteristics and explicit limitations; P06 source-material-available false, previous-profile-update false, empty preference/rule arrays and explicit no-analysis note. Both are deterministic validated JSON with stable content/fallback version fingerprints, distinct local provenance and zero provider accounting. Quick still passes explicit applicant guidance to P03/P04/P07 through the existing contracts. P10 requires an annotated letter and compatible template but not CV or vacancy text. Phase 6C keeps selected supplementary evidence explicitly opt-in and matching optional advisory only.

### Response contract and security decisions

- The six JSON shapes are deliberately independent closed objects: exact nested field inventory, required keys throughout, strict arrays/booleans/non-negative integer count and enum constraints, with null only for nullable text. Each schema is supplied using native strict OpenAI JSON schema format. The original prompt JSON examples specify empty arrays without item examples (e.g. ambiguous issues, feedback and critique lists); conservatively those arrays contain non-empty strings rather than inventing additional object schemas. Metadata version identifiers must equal the existing `1.0`. P01 employer-identified/research-completed flags are booleans; research status uses the existing research status enumeration. P05 letter IDs/count must agree with the effective style inventory, P02 source IDs/types exactly with selected factual inventory, P02/P03 citations must refer to factual source IDs, P05 citations to style IDs, and P06 availability/profile-update flags reflect this execution. Outputs are parsed with duplicate-key/non-finite-number rejection, checked recursively for types, unexpected/missing fields, meaningful text and Unicode, and canonically serialised. No malformed-output AI repair call. Schema-valid evidence or employer claims still require review; no live browsing is performed by this workflow.
- P04/P07/P09/P10 require complete article or compatible letter-class documents with the source-compatible class and active preamble, literal brace/environment balance, same body environment skeleton, resolved known slots, no Markdown fences or arbitrary prose outside the document, no unexpected file/asset references or obvious dangerous/new commands. The CV retains the configured red macro and colour package, checks obvious malformed markers, changed source must contain new revision marking, and major structural command removals are rejected. The checks are deliberately conservative; an otherwise valid TeX variation may require human review or contract refinement. Exact semantic revision marking/original text correspondence, factual accuracy, annotation resolution, template fidelity and one-page fit cannot be proven. P07 retains 300–400-word guidance; approximate identifiable letter body length is advisory only. P10 compares to the selected annotated source to preserve layout, not to the unrelated fictional example. No LaTeX is executed or compiled; generated TeX remains untrusted and a separate safe compilation boundary is mandatory in 6E. Structured inputs separate instructions from data but do not eliminate prompt injection.
- Validated ApplicationStageArtifact extends the Phase 6C contract with application/execution/plan identity, AI versus fallback action, response contract version/hash, input hash, dependency JSON and advisory findings. Only engine-validated artifacts populate the dependency registry, and each required upstream artifact is checked for current execution/application/plan, stage, response contract, content and dependency fingerprints and canonical revalidation. No caller-supplied historical artifact is accepted for reuse. `prepare_stage` is reused for every paid stage, augmented with response-contract provenance. Raw inputs and outputs are excluded from routine repr and ordinary metadata. Explicit private personal writing exclusions remain in selected guidance rather than public hardcoded biographical wording.

### Execution, guards, cancellation and accounting

The engine verifies the authoritative application record before stages, provider construction/each request/retry and after responses/before returning. Identity, storage key, archival availability, stored vacancy snapshot and enabled preparation-match selection matter, not new canonical vacancy versions or notes. P10 ignores unrelated vacancy/matching changes; disabled matching is ignored. Context lost while a response is in flight retains usage and any validated artifact but returns `not_applicable`, with no downstream request. No SQLite transaction spans provider calls. The transport lazily resolves and checks the actual key against frozen input/instructions/settings; one SDK client per execution with explicit model, max_retries=0, bounded timeout, store=False and disabled truncation. No automatic model substitution. Shared retry delay handles transient errors and bounded guidance only; invalid responses, refusal, incomplete, authentication/quota/configuration/context-limit and local errors do not trigger repair or retries. Cooperative cancellation checks before construction and requests, during waiting and after settling. A completed late response is validated/accounted even after cancellation. No assertion of remote cancellation.

`ApplicationGenerationProgress` includes execution identity, stage and purpose, lifecycle/action, completed/planned counts, current attempt, usage and sanitised issue; TaskContext receives compatible generic progress. A failing callback disables subsequent progress reporting and records a warning, without repeating a request. Each immutable StageOutcome includes StageAccounting, input/dependency manifest, optional validated artifact and sanitised issue. StageAccounting separates local failures, logical starts, provider invocations, potentially sent requests, received usage, validation, retries and persisted artifacts (always zero in this stage). Unknown token counts remain None, known zero stays zero, cached and reasoning usage are separate tallies. A received invalid output is still a received/charged attempt where usage is available. Unexpected adapter failures are conservatively potentially sent with unknown usage, never blindly retried. Client cleanup runs on all constructed-provider paths and cleanup failures are reported without discarding results.

`ApplicationGenerationResult` carries operation, identity, exact plan metadata, timestamps, terminal state (succeeded/partial/failed/cancelled/not_applicable), all stage outcomes and artifacts, fallback/document output views, usage, invocation count and unprocessed stages. A later fault never removes a previously validated response; the complete-success label is reserved for all planned stages. These are in-memory documents only, never persisted, approved, submitted or ready on the basis of AI generation alone.

### Phase 6B compatibility and Phase 6D.2 recommendation

Synthetic schema-v5 tests demonstrate `plan.manifest()` accepted by `create_run`, `StageOutcome.dependency_manifest` and `ApplicationStageArtifact.input_hash` by `create_stage`, `StageAccounting.encode`/`record_stage_accounting` by the stage ledger and `result.summary_manifest()` by run completion (test uses interrupted status to avoid claiming durable artifact success). Manifests include compact hashes/version IDs and request usage but no candidate/vacancy text or document bytes. The engine does not mutate DB state, create actual output directories or publish files. No schema migration was needed.

For 6D.2, review and approve retention/privacy first. The exact current boundaries are engine `execute` after authorisation, `_execute` stage preparation (dependency manifest and input fingerprint), immediately before `provider.request` (invocation), response settlement/validation (usage and validated artifact), `artifact_from`, and final result. Introduce a dedicated durable execution adapter/checkpoint interface at those boundaries, separate from optional presentation progress; never rely on a swallowable progress callback for persistence. Create the durable run only once confirmation and applicability are verified; securely, privately store exact frozen inputs under stable application/run identity with bounded files and a manifest, not in ordinary SQLite metadata. Store stage attempt and pre-request accounting before invocation (potentially sent/unknown expenditure on interruption), then settle known request status and usage once without double-counting. The engine's intermediate validation-pending usage is provisional in memory; durable adapter should persist settled accounting with final validation state or use explicit attempt events so immutable accounting prefixes are not rewritten. Stage success requires validated artifacts durably recoverable.

Use staged local writes to a controlled private run directory, checksums and atomic non-overwriting publication, recording pending/successful states transactionally through existing 6B contracts. Reconcile interrupted states against file existence and verified hashes; do not mark a missing/changed artifact successful. Preserve earlier documents, do not overwrite user edits, and allow explicit recovery/resume with linked parent runs. Verify stage, original ownership, content and input/dependency fingerprints, contract versions and required provenance against the new plan. The current engine deliberately binds artifacts to a single execution. Full artifact manifests retain original plan/execution identities; stage dependency references omit those transient ownership IDs while retaining application ID, stable artifact IDs, content/input hashes and response/fallback contracts. Later compatible reuse must explicitly verify original lineage and independently compare applicable role, prompt, configuration, contract and upstream content/identity fingerprints, rather than treating an old plan ID as a new run's authority. Reuse only compatible completed required stages; changed inputs or incompatible dependencies invalidate their dependants and require newly confirmed paid scope. Retain partial artifacts (including valid responses after context changes), preserve previous successes, display interrupted/in-flight expenditure as unknown where appropriate. Ask the user about retention/deletion duration, private snapshot storage location/backup inclusion and whether to retain superseded/interrupted private artifacts before implementation. Stop before any of these durable actions, UI, compilation, editing or live API testing.

### Final verification and deployment

- Final focused Windows Python run: `.venv\Scripts\python.exe -m pytest tests/test_ai_application.py -q --tb=short` — **118 passed in 21.28 s**. Final full suite: `.venv\Scripts\python.exe -m pytest -q --tb=short` — **901 passed in 106.01 s**, 118 additional tests over the approved 783-test baseline. `.venv\Scripts\python.exe -m compileall -q src tests` passed. Tracked and new-file Git whitespace checks passed (only normal LF/CRLF conversion notices). No separate native desktop visual test was necessary because no UI or platform-specific functionality changed. Regression suite includes the existing canonical, scraping, filtering, matching and application preparation/persistence tests.
- Representative synthetic run, using 15 selected sources totalling 302,928 normalised characters: 0.234 s local preflight and 0.134 s sequential mocked orchestration (nine provider invocations, nine validated artifacts). This is local overhead, not provider latency, token estimation, or a claim about real writing quality. Actual OpenAI compatibility and LaTeX compilation remain unverified and separately authorised. No production database, real API credentials, actual Master CV, private guidance, private previous letters, generated applications or browser sessions were accessed or modified. No live AI requests, compilation or application publication occurred.
- Git: `HEAD`, local `origin/main`, and GitHub `main` independently verified at `6236f74a6eafdb56a7fbcb56313429c930011da6` (Phase 6c), branch `main`. Managed workspace permission profile supplies read-only access to `.git` despite allowing source edits; Git write access is unavailable and supported sandbox elevation was explicitly rejected because `sandbox_approval` is disabled. Do not circumvent the restriction or change repository ACLs. No new commit or push occurred. Working tree contains only the three intended modified tracked files (`CODEX_HANDOFF.md`, `DESKTOP_APP_SPEC.md`, `src/jobtool/services/ai_provider.py`) and five new source/test files (`src/jobtool/services/ai_application.py`, `ai_application_provider.py`, `ai_application_response.py`, `ai_application_schemas.py`, `tests/test_ai_application.py`). Review and commit these exact paths on main in an authorised Git-writable session, suggested message `Implement application generation engine and stage response contracts`; push origin/main and verify local/GitHub synchronisation. Phase 6D.2 remains unstarted pending review and approval.

## Phase 6D.2 — durable application generation and dependency-aware recovery (2026-12-20)

### Baseline and integration boundary

Approved clean starting checkout `main` / `origin/main` / GitHub `main` at `7abbcb07776a2e18207ad403185549734815889d` (Phase 6D.1). This supersedes the older handover paragraph stating Phase 6D.1 was uncommitted. Schema v5 and application response contracts v1 remain unchanged. No production DB, actual profile, private prompts/letters, actual API credentials or generated user documents were used during this work; all tests use synthetic sources, temporary canonical DBs and mock providers.

New modules: `services/application_artifacts.py` (versioned private snapshot/manifest, path safety, exclusive staging/publication and local ownership); `application_checkpoints.py` (mandatory authoritative durable checkpoints and source-artifact verification); `application_execution.py` (`DurableApplicationGeneration`, immutable resume preparation, usage and typed verified artifact inventory); `application_recovery.py` (read-only inspection and explicit reconciliation). Existing `ai_application.py` retains its in-memory testable engine and exact single-use authorisation, now with separate optional mandatory checkpoints, explicit reused-action plans and common stage fingerprint preparation. `application_generation.py` extends the existing schema-v5 StageAccounting JSON format with append-only request checkpoints and an immutable publication-intent hash; older metadata without these keys decodes with empty/default values. No additional DB tables, schema version or migration. The existing run/stage/document/event services remain authoritative. New focused tests are in `tests/test_application_execution.py`. No UI/application-document registration, real provider, external editor, compilation, backup or historical-folder migration implementation.

### Storage, snapshot, manifest and ownership

The durable entry point uses the ignored project `Applications/` root unless an explicit external private root is supplied; another directory inside the project is rejected. Physical layout uses the existing 6C path planner and reserves no competing user-facing document layout:

```
Applications/
  .execution.lock
  <canonical-storage-key>_<cosmetic-company-role>/
    identity.json
    runs/<canonical-run-uuid>/
      inputs.json
      manifest.json
      P01.json                  # or P04.tex, etc., exact validated content
      P01.intent.json           # private original artifact metadata, dependency proof, size, hash
      P01.stage                 # exclusive staging while publication is incomplete
      *.tmp                     # exclusive metadata staging when interrupted; retained
```

Application marker contains application ID/storage key and format version; unknown folders, ambiguous/case aliases and identity conflicts refuse adoption. Existing verified identity directories are stable regardless of cosmetic label changes. The plan binds a normalised root-path fingerprint (no raw root path in ordinary DB metadata); a wrong root or restored incompatible storage identity is reported, not reconciled automatically. The configured root is checked for reparse points, traversal, reserved names/ADS, trailing dots/spaces, case collisions, regular file type and UTF-16 Windows path limits at operation time. Bounded reads, exclusive creates with local account permissions where practical, no-overwrite publication (Windows rename, POSIX hard link), flush/fsync and final hash verification; bounded short retries only for Windows sharing/locking errors at publication. No claim of security against a hostile same-account replacement race or power-loss durability across both SQLite and filesystem. The root lock uses OS file locking released at process exit; it is exclusive for generation/reconciliation using the same configured root, not distributed ownership. The future Qt integration must retain the global TaskCoordinator, particularly when changing root configuration. Reparse-point attribute rejection is implemented; actual native junction creation in this managed sandbox was denied, so junction fixture verification is limited (see final test report).

Snapshot format v1 stores only selected normalised/prepared material text and source identities/roles/hashes, exact effective prompt content/instructions, prepared CV and letter/annotated templates, frozen vacancy/matching JSON, configuration response-affecting settings and retry policy, and provenance. Source paths and API credentials are excluded. Explicit bounded canonical UTF-8 JSON, no executable serialisation. The original source-byte hash is retained for provenance, without duplicating raw source bytes. Snapshot bytes SHA-256 is anchored in canonical run plan metadata; manifest v1 binds root, application/storage identity, run and parent, plan ID/hash, snapshot identity/hash/byte size, exact stage inventory/response contracts and creation time. Restore validates canonical plan hash, manifest ownership/version and exact file inventory, snapshot hash, current contract support and reconstructed immutable snapshot provenance; it never substitutes mutable current source files. Prompts/evidence/outputs stay private; ordinary DB plan/stage/accounting records contain only bounded metadata, IDs, compact hashes and usage. Default retention is indefinite, including superseded and partial artifacts, no deletion or automatic backup/upload. SQLite backups include only canonical records, not private run directories. Database restore can leave missing/orphaned artifacts or incompatible v4-to-v5 storage IDs; inspect and preserve, never infer association from title or folder dates. Root relocation is not automatic and requires deliberate later reconciliation.

### Confirmed durable execution and accounting

`DurableApplicationGeneration.preflight` is read-only and binds root identity to the exact plan; `authorise(plan, confirmed=True)` and `execute(plan, token)` retain the Phase 6D.1 single-use exact-plan token. After checking applicability, cancellation, storage/selected-reuse readiness and acquiring root ownership, snapshot serialisation precedes canonical planned-run creation. The engine execution ID becomes the durable run ID. Private inputs/manifest are published and restored/verified before run transitions to running. Stage preparation uses the one common `prepare_stage_input` implementation, then creates the canonical stage attempt with input hash, dependency manifest and contract version before any provider invocation. In-memory execution remains isolated for existing tests, not the future desktop workflow.

Stage action is read from the immutable run plan: paid, deterministic local fallback or reused. A stage attempt contains zero or multiple provider attempts. Append-only RequestCheckpoint start/return pairs contain attempt sequence, frozen request fingerprint, timestamp, sent/received flags, reported TokenUsage and sanitised provider error. A durable start is recorded immediately before the possible provider call; a second cancellation/guard check can settle an explicit not-invoked checkpoint. A start without a return after real interruption represents **possible**, not confirmed, invocation/expenditure. The existing confirmed-invocation counter is not fabricated; uncertain expenditure is separately visible. A return event persists received usage before structural validation, without rewriting the existing immutable `request_usage` prefix. Final validation adds the settled usage entry once; reconciliation can derive a known-but-not-validated receipt from the retained event. Stages with no paid requests (local or reuse) have zero paid counts/usage; `persisted_artifacts` in StageAccounting counts paid validated artifacts only (existing invariant), while canonical successful stage status and verified inventory represent local fallback publication. Retry policy/counts remain bounded by the approved plan. A durable write error stops further requests. If an ordinary local exception occurs around receipt persistence, the available known receipt can be settled locally without resending; a genuine terminated process cannot claim that memory. No exact-once remote request guarantee, no monetary estimates.

Successful validation is accounted first. Write staged exact UTF-8 output exclusively, flush, verify; write immutable private publication intent containing original ApplicationStageArtifact manifest, validation findings, input/dependency proof and file hash/bytes; anchor its SHA-256 in stage accounting; publish without replacing any destination; verify content and lineage against the canonical stage/plan/intent; then transition successful stage with immutable relative artifact ref and output hash. A crash before intent anchoring leaves preserved but untrusted staging; after anchoring, recovery can verify and publish staged output or settle verified final output. No automatic regeneration or adoption of conflict. Cancellation/context change after a response retains valid output and usage with original context and prevents further calls. Final durable run status maps completed/partial/failed/cancelled/interrupted; no-longer-applicable remains explicit in terminal summary. In-memory validation without publication is not a successful canonical stage. Progress events remain non-authoritative; callback failure does not repeat a request. The checkpoints cover snapshot persistence, pre-request, receipt, validation, publication and run settlement independently of presentation.

### Recovery and resume contracts

`ApplicationRecoveryService.inspect_run` / `inspect_application` return typed findings, snapshot availability, active ownership, recoverable artifact counts/sizes, usage and uncertainty without sending requests, creating run records, deleting or repairing content. Report abandoned nonterminal runs, incomplete stages/snapshots, unreturned checkpoints, verified pending staging/final output, missing/corrupt/unsupported artifacts, publication conflicts, orphaned staging/run directories, conflicting roots/identities and invalid accounting. `reconcile(run_id, confirmed=True)` acquires the same exclusive local owner; active runs and incompatible storage roots/IDs are not altered. With a supported verified frozen snapshot and canonical publication-intent anchor, settle successful recoverable artifacts after complete validation and hash verification. Otherwise preserve files and explicitly interrupt incomplete stage/run; unresolved conflicts require manual review. A terminal record is not rewritten; repeated inspection/reconciliation does not duplicate usage or history. Complete interrupted runs may then be resumed with zero new requests rather than silently promoted as a current package. Missing/orphaned content after database-only restore is not silently acquired or deleted.

`resume_preflight(application_id, source_run_id, current_options=None, force_fresh=False)` uses exact original retained inputs by default, or explicitly selected current Phase 6C inputs when requested. An incomplete nonterminal run first requires reconciliation. It compares exact stage-specific direct role hashes, effective prompt/response/provider configuration, local fallback contract/version and ordered upstream artifact identities/content using the same fingerprint builder as execution. Deterministic candidate selection: explicitly selected source's latest successful/reused stage, then nearest linked parent(s), never unrelated history/cross-application. A reused stage anchors original attempt linkage, artifact ID, origin run/plan, hashes and contract; an explicit trusted verification path validates original ownership rather than weakening original same-execution checks. Unknown or invalid artifacts never become a paid stage after confirmation; preflight may propose newly paid work with reasons, exact ceiling and uncertain past expenditure, but execution must stop if confirmed reuse or retained snapshot changes. Revalidate before new run creation and again at actual reuse. New execution has linked parent; original history/content never rewritten. `force_fresh=True` deliberately disables historical reuse. Zero-paid linked runs need explicit confirmation but no provider construction, credential presence, or fabricated usage. Linked/application summaries aggregate each canonical original attempt once, not the historical usage of a reused artifact. The original/current input distinction and review warnings are explicit in ResumePreflight; current usage is independent of historical usage.

### Dependency invalidation rules

All rows use actual `PROMPT_CONTRACTS`, not a duplicate dependency graph. A change to a direct material, prompt or response contract invalidates its consuming stage; any regenerated upstream receives a new artifact identity even if same output bytes, conservatively invalidating descendants. Independent stages remain eligible. The principal expected matrix (other consuming stages additionally checked through their actual direct-role hashes):

| Change | Direct or first affected stages | Propagation |
|---|---|---|
| Vacancy | P01; P07/P08 direct | P03, P04, P07–P09 |
| Master CV/factual supplements | P02 (CV also P04/P08) | P03, P04, P07–P09 |
| Selected style references | P05 | P03, P04, P07–P09 |
| Feedback | P06 | P03, P04, P07–P09 |
| Guidance or enabled matching advisory | Relevant consuming stages, first generally P03 | Their downstream stages |
| Cover-letter template | P07, P08, P09 (P10 in finalisation) | Dependant letters/critique |
| One stage prompt/response contract | That stage | Exact graph descendants; P09 alone has no descendants |
| Fallback contract | Applicable local P05/P06 | P03, P04, P07–P09 |
| Response-affecting provider configuration | Paid stages | Their downstream stages |
| Retry-only settings, unrelated recruitment note, new run identity | None by itself | None |

P05/P06 local artifacts remain zero-paid and their exact local reason/version participates in the input hash. In full mode with no optional analyses, a failure at P09 leaves a one-logical-request resume (max 3 default), P08 failure leaves P08/P09 (max 6), a fully reusable run needs zero, and an explicitly fresh full plan with both optional paid analyses has 9 logical requests (max 27). Original input resume cannot silently reinterpret an unsupported frozen response contract; use newly prepared current inputs if necessary.

### Phase 6E handover

`DurableApplicationGeneration.artifact_inventory(run_id)` returns verified immutable file references (current stage attempt, original run, artifact and content/input identity, output category, size, private path excluded from repr). Use P04 to register tailored CV, P07 initial letter, P09 revised letter, P10 finalised annotated source as exact `application_documents` versions with matching run/stage/content lineage; keep P08 critique as a related JSON execution artifact, not a document to compile. Defer registering user-facing versions until 6E, avoiding redundant independent copies. An external edit must be a deliberate separate version/copy with its own hash/provenance, never edit an immutable run artifact in place; annotation selection must identify exact source/version and P10 lineage. Approvals attach only to exact version hashes. Compilation needs a separate strict sandbox and safe LaTeX policy, optional user-initiated external process and output validation; no shell escape or arbitrary AI-derived paths. Existing unmanaged historical folders must be inventoried and explicitly associated, never adopted automatically after v4 restore. Backup UI should clearly distinguish canonical DB-only backup from coordinated private snapshot/artifact backup, with explicit destination and privacy implications. No automatic submission or document approval.

### Phase 6D.2 verification and deployment status (20 December 2026)

- Final Windows repository-venv regression: **951 passed, 1 skipped** (192.58 s). Focused `tests/test_application_execution.py`: **50 passed, 1 skipped** (86.55 s). Both commands exited 0. Existing baseline was 901 tests. The one skip is the actual Windows junction test: the managed sandbox denied `mklink /J`; mocked reparse-attribute rejection and other native local filesystem tests passed. Native junction creation/rejection therefore remains to be verified in an appropriately authorised environment.
- Tested pre-request and receipt checkpoints, local failures, cancellation/context changes, exact input restoration, non-overwriting publication, missing/corrupt content and conflicts, read-only inspection, idempotent reconciliation, stage-specific resume/reuse and lineage, unknown versus known-zero usage, and old database view/orphan preservation. Thirteen injected abrupt-failure checkpoint boundaries were exercised; three tests also terminated a real child process via `os._exit(73)` at the request checkpoint, inside the mocked provider and after artifact publication. These are local synthetic tests, not live API or power-loss guarantees.
- Representative synthetic timing on this Windows workspace (15 selected sources, 302,933 characters): preflight 0.227 s; snapshot publication 0.042 s; restore 0.054 s; nine artifact publications including settlement 0.713 s total; mocked durable execution 2.041 s; recovery inspection 0.195 s; three linked resume preflights 0.332/0.828/0.866 s; verified reconciliation 0.290 s; history lookup 0.015 s (5 runs, 37 stage attempts, 12 observed SELECT statements, no file reads). Ten mocked provider calls across this history. These measurements are illustrative, not performance guarantees or model latency.
- No live OpenAI/LinkedIn calls, production databases, actual candidate material, document compilation, document registration, or application submission were used. Schema remains v5; optional accounting JSON fields do not require a migration. Coordinated private artifact backup and native junction verification remain outstanding, as do the Phase 6E and 6F implementations.
- Implemented locally from `7abbcb07776a2e18207ad403185549734815889d` on main. The managed permission profile explicitly makes the repository's .git directory read-only and disallows sandbox elevation. A non-mutating write-handle probe of the index was denied. No commit/push, permission change, security bypass, or branch creation was attempted. Local HEAD and origin/main tracking ref remain at the baseline; the implementation is an uncommitted working-tree change awaiting an authorised Git workflow. The phase is pending review/approval.

## 20 December 2026 — Phase 6E: application documents, external editing, P10 and compilation

Implemented on the approved `d5e5e5d405ddd23d970d756442828ea9c8f54b7b` (phase 6d) baseline. The canonical database remains schema version 5; no DDL, migrations, legacy writes, UI or provider methodology changes. `ApplicationGenerationService` adds an optional historical association to the existing document reservation transaction, and warning identifiers to explicit approval events. The optional annotated-document ID/hash are anchored in the existing plan manifest (omitted for older plans, preserving their hashes), and original-input resumes propagate those fields. No live OpenAI/LinkedIn operation, personal profile reads, real application documents or production database operations.

### Document interfaces and identity

Create `ApplicationDocuments(durable_generation)` using the same `DurableApplicationGeneration` instance and its repository, application service and managed storage. Its `register_generated(application_id, run_id, stages=None, restore_as_new=False)` accepts owned terminal runs, uses the Phase 6D.2 verified original artifact chain and validates actual bytes and response contracts. P04 -> CV draft; P07 -> initial cover letter (also quick review target); P09 -> revised full review letter; P10 -> finalised cover letter. P08 and other JSON remain execution artifacts. PackageRegistration returns each DocumentRegistration (identity, created flag, integrity), run status, issues, review letter identity and completeness. Partial/abandoned runs can register independently verified outputs but are never complete packages. Repeated original artifact registration and linked reuse return the same document ID; explicit restoration as a new version from a verified original requires a non-verified earlier version (never replaces its bytes). P09 links to the registered P07 parent when available; P10 anchors the annotated source. Older directly selected P10 file runs may lack a registered source association and generate a review warning instead of invented lineage.

The same ApplicationArtifactStore owns the default ignored Applications root, application directory identity marker and OS-released single storage lock. New private directories are `documents/` (readable type + random 32-character file identity, e.g. `cv-<uuid>.tex`), `working/<uuid>/` (edit.tex + identity.json), and `compilation/<uuid>/` (exact source.tex, output.pdf, auxiliary and private diagnostic files). Canonical numeric versions are allocated transactionally per application/type including PDF versions; filename identity is independent of the allocated number so collisions cannot overwrite. Relative root references are anchored by storage key, root hash, storage format version and filename in compact metadata; no source paths, raw text or credentials in SQLite. Generation files remain untouched. Reparse points, case collisions, unsafe names, overlong paths (240 UTF-16 units) and managed hard-linked document aliases are rejected; same-account concurrent hostile mutation and power-loss guarantees are explicitly out of scope. Storage owners do not span editor sessions and transactions do not span filesystem or subprocess activity.

Publication reserves the canonical row with captured exact SHA-256, writes an exclusive .stage sibling, verifies bytes, publishes with shared no-replace logic, re-verifies, then completes the existing reservation/event. A crash before any staged bytes remains pending; exact re-selection of a historical source or a generated artifact can continue that same reservation. A confirmed mark-failed action on an empty reservation is terminal. Conflicting staging/final bytes are not adopted or overwritten. A failed historical association remains in its import ledger, so an identical item cannot silently create an additional replacement row. Relative references with different root/application identity are not automatically relocated or adopted.

`inspect(application_id, document_id)` returns DocumentInspection (verified/missing/modified/pending/failed/unverified historical/unsafe/unsupported, findings, private path excluded from repr). `capture(..., fmt=...)` rechecks exact bytes before returning. `list_versions(application_id)` joins canonical metadata in two service queries, without file reads, and exposes exact submission flags, latest TeX identity and whether a PDF belongs to that latest source. Do not equate metadata-only approval with current integrity. `approve(..., confirmed=True, acknowledge_warnings=True)` rechecks managed bytes, requires explicit acknowledgement when review markers, likely editorial comments, annotated source or compiled-source integrity warnings apply, and records warning codes in the existing approval event. Approval does not transfer or change recruitment status. Use existing Phase 6B record_submission for actual explicit submission and exact document references.

### Working copies and P10

`ApplicationWorkingCopies(documents).create(application_id, document_id)` produces independent persistent copies linked to the exact registered TeX hash with separate working IDs. `inspect`, `list` and `register(application_id, working_id, annotated=False)` capture bytes, compare original fingerprint and distinguish no change from registered immutable user version; repeated identical registration from the same copy/role is idempotent. Exact captured bytes, not a later editor save, become the new fingerprint. Registered history is never modified. Preserve functional LaTeX comments, escaped percent signs, commented original CV wording and review macros; the definition itself is not a visible marker. Likely editorial comment detection is advisory, not a semantic interpretation. No automatic CV finalisation or annotation removal.

`finalisation_preflight(application_id, document_id, options)` requires a verified registered annotated cover-letter version. The Phase 6C/D preparation and stage-specific evidence boundaries remain authoritative; frozen annotated original byte hash and canonical source identity enter the exact confirmed plan. `authorise_finalisation(review, confirmed=False)` defaults to decline; `execute_finalisation(review, authorisation, use_confirmed_frozen=False, context=...)` requires a fresh review if the registered source file changed unless the user explicitly chooses the already confirmed frozen source. Generation and cancellation are delegated to the durable engine. Register successful P10 output through register_generated, retaining source ID/hash, original artifact and stage provenance. No additional review request.

`ApplicationExternalOpening(documents, working_copies)` returns LaunchResult from `edit`, `open_pdf`, `open_application_folder` and `open_document_folder`. Windows default associations via os.startfile; explicit EditorSettings accepts a validated absolute .exe and immutable structured arguments with a single standalone {file} token. No shell, no synchronous wait, no editing of registered versions, no editor termination. Presence or argument construction does not prove a real editor was opened.

### Compilation

`ApplicationCompilation(documents).discover()`, `readiness(CompilerSettings, source=...)`, `compile(application_id, document_id, settings, acknowledged=True, context=TaskContext(...))` are Qt-independent. Initially supports direct trusted MiKTeX pdflatex only; detected executable is not verified until an actual successful operation within that service instance. Configured path is private; binary fingerprint plus settings fingerprint retained for exact provenance. One or two bounded passes, 1–120 second total timeout. Input is exact captured registered TeX bytes in a fresh owned isolated directory. Conservative command/package/environment/custom-macro allowlist for self-contained article/letter documents; reject dynamic names, arbitrary external assets, file access, TeX scripting, unsafe hyperlinks and unsupported constructs. No source rewriting. This can reject legitimate custom templates; extend the policy only with deliberate review. Explicit safety acknowledgement required because shell escape disabled is not a full OS sandbox. Trust installed local compiler/packages; MiKTeX installer disabled, no extra packages installed, controlled environment omits AI credentials and inherited TeX overrides. Windows native job object attempts descendant containment, falling back to stopping only owned direct process if denied; bounded termination, no unrelated process termination. No successful native compiler verification in this restricted session.

Compiler stdout/stderr are discarded (no unbounded pipe capture); private bounded logs and auxiliary/output inventory retained under compilation directory; only sanitised diagnostic codes, warning codes, source/compiled hashes and settings identity recorded canonically. Compilation checks captured output is a bounded regular PDF with header, EOF, xref and catalog/root/size structure. This is conservative structural validation, not full PDF rendering, semantic page validation or malware scanning. Unsupported PDF variants may be rejected; no new PDF library dependency. Exact source document/hash, compiler identity/settings and compilation time link PDF versions via existing source relationship. Failed or cancelled operations retain earlier successful PDFs and never imply approval. No cleanup/deletion of private documents or historical logs. XeLaTeX, LuaLaTeX, latexmk, external assets and stronger compiler filesystem isolation are deferred.

### Historical import, reconciliation and backup

`ApplicationDocumentImport(documents).inspect_folder(directory, application_id=None)` performs bounded flat read-only recognition, duplicate hash/possible registration detection, and reports unsupported/unsafe candidates. No recursive user directory scan or automatic association. `import_file(application_id, source, document_type, confirmed=True, actual_created_at=None)` captures bounded exact TeX, PDF or UTF-8 historical cover-letter text, requires explicit association, preserves the external original and unknown historical dates. Ledger keys hash the selected canonical location and exact item bytes, so repeat exact imports are idempotent and conflicting same-item application/type associations rejected. Different external locations are deliberately distinct provenance even if content matches; inspection can suggest duplicates. No fabricated generation or submission.

`ApplicationDocumentRecovery(documents).inspect(application_id)` reports pending reservation without bytes, verified staging, published awaiting settlement, fingerprint/destination conflict, missing/modified/failed/unsupported records, unsafe or unassociated private files and active ownership. `reconcile(application_id, document_id, confirmed=True, mark_failed=False)` settles verified bytes only under shared lock, idempotently; empty reservations may be explicitly marked failed, conflicts remain untouched. `storage_inventory()` shallowly identifies directories with exact canonical identity, conflicting/unknown/orphaned directories and inventory limits. Restored v4 storage keys or old DB-only restore records cannot safely establish an ambiguous directory association: preserve and review, not rename or auto-adopt. Existing verified identity and pending canonical reservation suffice for controlled recovery. Back up both canonical DB and entire managed root including runs, documents, working and compilation; root hash prevents silent relocation. Coordinated backup, root relocation and ambiguous historical folder association UI are deferred.

### Phase 6F interface handoff

Construct the durable generation and document services for the active database/root, and the lightweight working-copy, import, recovery, external-opening and compilation adapters. Route mutation, explicit inspection, preflight, hashing, import, compilation and generation through the existing single TaskCoordinator/QThread workers; no Qt dependencies in these services. Load list_versions for metadata-only browsing (exact version, role, origin, parent/source/run/stage, approval and submission choices), then inspect selected documents explicitly. Show package completeness separately from generation run state, PDF/source lineage, annotated/finalised status and recruitment submission. Use structured result states rather than inferring success from file presence or exit status. Paid P10 confirmation must default to decline with exact frozen source and request ceiling. Compilation is separately optional, local, requires safety acknowledgement, and uses TaskContext progress/cancellation. Provide explicit buttons for register selected verified artifacts, create/open working copy, register edits/annotations, verify, compile, approve with warnings, historical inspection/import and recovery; never automatically submit, approve, register arbitrary files or re-run requests. A missing compiler, missing asset, integrity warning or historical unverified record must not block tracking. Keep 820 × 600 logical minimum and dark theme when implementing UI in 6F. Do not commence 6F until review/approval.

### Phase 6E verification and deployment status (20 December 2026)

- Final full Windows repository-venv pytest run: **990 passed, 3 skipped** (232.31 s, exit 0), up from the approved 951 passed and 1 skipped baseline. Final application-specific suite (application domain, preparation, AI, durable execution, documents and application UI migration): **276 passed, 3 skipped** (158.29 s, exit 0). Focused document suite: **39 passed, 2 skipped** (28.17 s, exit 0); the final compiler containment/executable-identity refinements were also covered in both subsequent successful final suites. Python compilation and tracked/untracked whitespace checks passed.
- Native Windows synthetic tests passed for direct child-process cancellation, actual abrupt child exit at document publication followed by verified idempotent recovery, exclusive locked-file rejection, case-insensitive alias rejection, bounded paths, no-overwrite publication, UUID/version identity, managed Unicode/space argument construction. Editor launch was mocked; no actual user's editor was opened. Simulated reparse-point rejection remains covered. Native directory junction and symbolic link creation were denied by the managed environment, hence the two link tests remain skipped, not equivalent to real native rejection tests.
- Native MiKTeX pdfLaTeX detected and a synthetic smoke invocation attempted; exited 3221226505. Even the separate version probe reported denied registry access and denied creation of the user MiKTeX configuration directory. No successful real PDF compilation or deliberately invalid native compilation could be verified here. Mocked success/warning/failure/timeout/cancellation, missing/invalid output, PDF provenance and preservation of earlier PDFs passed; actual owned direct child cancellation passed separately. Native descendant job assignment itself was not independently verified. No software/packages installed and no sandbox bypass.
- Synthetic workload of 20 historical TeX documents in one application: full-suite observed 2.235 s for sequential publications, 0.005 s for metadata-only list, 0.855 s for complete explicit integrity inspection (application-specific repeat: 2.270/0.005/0.786 s). These timings include local filesystem/SQLite work, not AI or compiler latency. The metadata test also explicitly rejects document-body reads during ordinary listing.
- No production database, real candidate documents, actual application submission or live AI requests. Existing `.gitignore` protects all document subdirectories under Applications; settings models are in memory and do not write personal config. Schema remains v5 exactly; no database DDL changed. No Phase 6F UI implementation.
- Local branch main, HEAD and origin/main tracking ref remain `d5e5e5d405ddd23d970d756442828ea9c8f54b7b`, independently confirmed as actual remote main via GitHub connector. A non-mutating write-handle probe of the index was denied (MethodInvocationException); the managed environment explicitly marks .git read-only and disallows sandbox elevation. No repository permissions changed, no commit/push, no branch, no security bypass. The implementation and documentation are preserved in the working tree for an authorised commit/review. Phase 6E is implemented locally but pending review and approval; native compiler and link acceptance items are unresolved.


## Phase 6F — Desktop Applications workspace (20 December 2026; local review candidate)

- Baseline: main `6ba1a4addefbfdcacca3a6ec1dd70b43128bd530`. The existing canonical schema and Phase 6B–6E domain/persistence architecture remain authoritative. New Qt modules: `qt_applications.py` (workspace and task gate), `qt_application_views.py` (plain text/typed tables/dialogues), `qt_application_preparation.py`, `qt_application_runs.py`, `qt_application_documents.py`, and `qt_application_tracking.py`. `services/application_workspace.py` composes the existing Qt-independent services for the active database/private output root. No schema migration or new AI provider.
- Application list uses a bulk metadata projection excluding vacancy description and notes. The currently selected record loads detailed context, document metadata, run metadata and event history separately. Search, filters and typed sorting retain identity; the vertical splitter and collapsible review pane support the minimum layout. Existing vacancy attempts can be deliberately opened or a separate one created using a verified reviewed snapshot; manual records do not require a match or vacancy. Job Database shows application counts/statuses and both Job Database and Matching offer navigation to the vacancy review. The previous shell has no separate operational Dashboard, so the Applications header uses canonical counts, including latest unsettled runs; full Dashboard/Analytics and publication-wide attention aggregation remain later work.
- Preparation uses explicit selected material roles (including separately vetted factual letters and style-only references), selected model/settings and optional guidance, full/quick operations, and registered annotated sources for P10. All preflights are read-only; confirmed plans are frozen, single-use, invalidated on selection/config changes, and default to decline. User may choose registration after generation; no automatic approval or submission. Durable history, linked frozen/current/fresh resume review, stage accounting, verified artifact preview, explicit checkpoint reconciliation and independent document registration use the existing backend. Unknown usage stays unknown.
- Document tabs display immutable versions, actual/registered dates, roles, publication/approval/lineage and submission references. Integrity/preview, working copies, annotation/P10, optional restricted MiKTeX compilation, explicit historical import, approval and publication recovery are worker-backed. Local editor/compiler choices may be remembered in ignored `user_data/application_tools.json` only if explicitly selected. Compiled warning acknowledgement is now also retained in canonical approval metadata. No file overwrite of registered material.
- Tracking separates recruitment status and actual submission from document and run status. Explicit submission includes date or a genuinely unknown historical date, optional exact document and advisory references, and a review of selected integrity findings; notes, events, status corrections, archive/restore and submission corrections/reversal remain deliberate. Submission correction can explicitly change document references; date-only backend callers retain stored historical references. Unsaved notes are session drafts; close or active database replacement requires an explicit discard decision. Back up the entire private Applications directory separately from canonical SQLite.
- MainWindow retains one TaskCoordinator, QThread for application operations, queued progress, cooperative cancellation and cross-workspace gates. Application identity and database are captured before worker execution, with stale presentation rejection. Restore/activation discards cached workspace instances only after success. No external API or LinkedIn calls were made; all new tests use temporary fixtures and mock providers/compilers.
- Verification: full repository-venv pytest run against the implementation at collection time **996 passed, 3 skipped** (307.43 s, exit 0; six new Applications test cases). Subsequent additions/refinements verified separately by the nine-case Applications suite on the Windows Qt platform (9 passed in 20.37 s after final functional changes), plus the additional integrated matched-vacancy workflow (1 passed in 7.04 s on native Windows Qt), including full/quick preparation/decline/execute, imported matched-vacancy review, duplicate attempts, notes/submission/archive, annotated working copy and P10, mock compilation and approval, cooperative cancellation/global gate, metadata listing, and native visual/keyboard checks. A 151-row synthetic workload measured metadata read 0.010 s and UI refresh 0.045 s (not an AI latency benchmark). Native screenshots captured with synthetic data at 820×600 and 1248×704 logical pixels (screen-limited); some wide metadata tables require horizontal scrolling. Native MiKTeX synthetic smoke again failed with exit 3221226505; actual native symlink and junction creation remain denied; these explain the three full-suite skips.
- Privacy: `git check-ignore` confirms `Applications/`, `user_data/` and personal Master CV are ignored. No production applications/database, candidate files, credentials, live provider, or actual employer submission used. Compilation with fake process is not native compiler acceptance. An integrated native Qt synthetic workflow successfully used an imported matched vacancy, full preflight and decline, confirmed generation, registered CV and letter, CV working-copy edit and registration, annotated-letter working copy and registration, P10, mocked PDF compilation, approval and explicit submission of selected exact versions and matching reference. Additional separate UI integration coverage for recovery conflicts, direct external editor launching, historical folder imports, exact selection corrections and main-window close/restore edge cases is recommended before full phase acceptance. Advanced guidance file selection and full Dashboard remain limitations of the current desktop implementation.
- Git: `HEAD` and `origin/main` tracking ref both equal `6ba1a4addefbfdcacca3a6ec1dd70b43128bd530`, independently confirmed actual remote main via GitHub connector. Session permission profile marks `.git` read-only. Non-mutating read/write index-handle probe denied; supported elevation request rejected by policy (`sandbox_approval=false`, `request_permissions=false`). No ACL changes, bypass, branch, commit or push attempted. Changes remain local and uncommitted pending authorised commit/review. Recommended next step: review Phase 6F against the remaining acceptance checklist, resolve outstanding verification items, then commit/push from an approved Git-write-enabled session. Do not start Analytics, Settings, Prompt Manager, packaging or coordinated backups until Phase 6F is reviewed and approved.

## Phase 6F.1 - Applications corrective acceptance (20 December 2026)

- Starting state: clean main at `1ae2c568501f646eeed48fc105e1d923b81e39d1` (Phase 6F), local tracking ref and independently fetched GitHub main both matched. Before any code changes, the full repository-venv pytest baseline completed with **1,000 passed, 3 skipped** (295.17 s, exit 0).
- Confirmed integration defects and corrections:
  - Database restoration previously compared paths and left application-specific display/pending state and other workspace records cached across a same-path replacement. MainWindow now increments a session database generation after successful restore/activation, clears stale selected IDs, drafts, guidance, pending document/run selection, summaries, detail and service instances, and reloads the visible workspace through the established gate. Failed or declined restore preserves existing drafts. Generation authorisation additionally checks the exact application storage key. Queued result/progress callbacks carry the database generation and operation identity.
  - Nested follow-up confirmation/file-picker dialogues could release the effective global task gate. Applications now holds its existing confirming phase for the whole modal interaction and rejects displaced/closing contexts. A close requested during confirmation is completed safely without starting paid work. Programmatic application filter changes while busy are deferred; result and pending resource selection retain the captured application identity. Failed summary loads clear stale presentation and allow explicit retry.
  - Saving notes could erase a newer session draft. Successful persistence clears only the exact saved value; unsaved drafts and temporary guidance remain per application, including ordinary refresh/navigation. Database replacement or exit explicitly warns about unsaved notes. Temporary guidance is not transferred across databases.
  - Cancelling a multi-file evidence chooser previously replaced the selected files with an empty list. Cancellation now leaves the previous selection and review intact; separate Clear buttons intentionally reset each optional material role. Source selection changes expire an annotated-letter or linked-resume review.
  - Editor arguments formerly accepted any JSON iterable, including object keys. The UI now accepts only an array and delegates the existing standalone file-placeholder validation to EditorSettings. Remembered editor settings are saved only after a successful launch request. No shell is introduced.
  - Document approval previously duplicated warning derivation in the workspace adapter and could acknowledge a changed warning set. The shared Qt-independent approval_requirements method returns exactly the warnings shown; approval rechecks them under existing ownership and rejects a changed set until another explicit review. Existing confirmed backend callers can still use their original contract; the UI always supplies the reviewed warnings. Compilation, approval, registration and actual submission remain independent.
  - Recovery confirmation previously reported unconditional successful settlement. UI now reports the actual reconciled run status and finding count; inspection remains read-only. Document/run display is cleared when selection changes. The run-history table had incorrectly expected detailed stage/usage fields in compact run summaries, displaying Unknown for successful known accounting. Selected application detail now loads stage metadata with one application-scoped query and derives completed/latest stage counts, per-attempt invocations and recovered token totals; partial or missing usage remains labelled. No artifact-body reads or per-application queries on ordinary listing.
  - Long form dialogues now wrap rows in a scrollable body with fixed confirmation/cancellation buttons; compact application table rows and headers improve minimum-window usability. No visual redesign.
- Architecture: narrowly extended the existing presentation and selected-record read model; no schema migration, no new coordinator/repository, no generation methodology or AI model change. Canonical schema version remains **5**. Existing artifact and document storage policies remain unchanged.
- Coverage: expanded existing synthetic application UI tests to 22 cases, including same-path restore with overlapping application/document IDs and distinct storage keys, modal re-entrancy, drafts and guidance, stale P10/resume inputs, blocked credentials/invalid material/archived records, read-only and explicitly confirmed run/document recovery, historical import cancellation/idempotence, mocked structured Unicode/space editor launch, changed approval warnings, hidden-workspace completion, worker failures, cancellable/non-cancellable safe close, submission corrections/reversal/repeated events, archive/restore and run accounting. The automated close tests use a synthetic settlement surrogate. Supplemental native checks closed during an actual mock-provider generation request and an actual synthetic document publication (paused at published bytes): the run cancelled after the in-flight response, publication settled with unchanged source and exact managed bytes, and neither submitted the application. Native abrupt publication-process exit and conflict protections are separately exercised by existing service tests. The UI does not repeat every service-level storage fault permutation. A supplemental synthetic same-path restoration with a reused vacancy ID but changed vacancy title independently verified empty selection and newly loaded rows across Matching, Job Database and Applications.
- Native Windows focused Applications suite on final implementation: **22 passed** (71.42 s, exit 0). Native available logical screen was 1280 x 752 at DPR 3 (300% scaling). Captured at 820 x 600 and 1248 x 704; 1280 x 800 and 1920 x 1080 logical were screen-limited rather than separately verified on native Windows. Representative synthetic screenshots are outside the repository in `%LOCALAPPDATA%/Temp/jobtool-6f1-visuals`; manual inspection showed usable dark-theme controls, scrollable content, compact rows, readable run counts and visible decline/cancel actions. Actual native recovery confirmation/inspection dialogues were separately exercised with a synthetic unsettled checkpoint and staged publication, declining both and asserting unchanged canonical records and no provider calls. No production candidate data or actual employer record was used. Wide tables still use horizontal scroll, with resize/collapse available.
- Larger synthetic benchmark (final Windows focused suite): **1,000 applications** (900 manual, 100 linked attempts to one synthetic vacancy, 50 with historical matching advisory, 143 archived, 857 active, 333 historical submissions, 167 interview events; 20 registered historical letters including ten approved, five additional versions and two generated documents; 17 failed/interrupted metadata runs plus one successful and one partial mock-backed run). Metadata-only summaries 0.020 s with one SELECT; workspace refresh 0.072 s; filter/search 0.074 s; sort 0.003 s; selected-record detail 0.020 s; document listing 0.005 s; run history 0.003 s; recruitment history 0.002 s. A separate cold window construction, database startup and initial population of the same-size mixed synthetic workload completed in 0.192 s (offscreen Qt; metadata 0.022 s, refresh 0.103 s). These are local synthetic timings, not AI latency or a production database benchmark. Normal listing excludes description/notes and uses the existing bulk projection; no schema/index optimisation introduced.
- Final full repository regression, against the final implementation: **1,012 passed, 3 skipped** (310.74 s, exit 0); final complete Applications-specific regression: **298 passed, 3 skipped** (231.72 s, exit 0); focused native Windows Applications suite: **22 passed** (71.42 s, exit 0, as above). The suites overlap and their counts must not be added. Python compileall over src/tests and Git whitespace checks passed. All three full-suite skips are documented below. No failures remained.
- Native acceptance blockers, reproduced in both final regression suites: MiKTeX synthetic compiler smoke exited 3221226505 (test_application_documents.py:352); native symbolic-link creation denied (test_application_documents.py:408); native junction creation denied (test_application_execution.py:289). Mocked compilation and simulated path protections are exercised by the regression suite. No software or security settings changed. Live OpenAI/LinkedIn and real candidate end-to-end testing remain separately authorised.
- Git: branch main; index read/write handle denied (Access to the path .git/index is denied), explicit managed profile grants only read access to .git. Supported escalation request rejected automatically by granular policy (sandbox_approval=false, request_permissions=false). No permission changes, security bypass, branch, commit or push. Independently fetched remote main still `1ae2c568501f646eeed48fc105e1d923b81e39d1`. Intended commit message: Complete Phase 6F acceptance testing and integration corrections. Phase 6F.1 corrective implementation and synthetic regression acceptance are complete locally, with no known failing automated tests. Formal closure requires an authorised commit/push and review; native compiler and reparse-point acceptance remain separately outstanding. Preserve all local changes for an authorised main commit; do not begin Phase 7 until review and explicit approval.

## Phase 7A — canonical Analytics backend

- Baseline verified clean main at `db4e2e0ace9f8c1bd979943962197e6a51d1f2ad`
  (phase 6f.1); local tracking ref and independently fetched GitHub main
  matched. This supersedes Phase 6F.1's old pending deployment note.
- New Qt-independent modules under services: analytics.py (public
  AnalyticsService and report orchestration), analytics_contracts.py
  (immutable AnalyticsQuery, metric/rate/distribution/time series/description
  and group/usage/activity/snapshot result contracts), analytics_queries.py
  (read-only connection, transaction-local bulk projections and date/statistics
  helpers), analytics_recruitment.py (effective events, cohorts, conversions,
  timing and strategy) and analytics_usage.py (durable coverage and in-memory
  checkpoint settlement). No GUI, charting library, provider invocation,
  new dependency, schema/index migration or task coordinator. Schema remains 5.
- Public methods: discovery, screening, matching, applications, conversions,
  cohorts, strategy, generation, ai_usage, recent_activity, funnel, dashboard,
  overview and complete snapshot. All accept AnalyticsQuery; current
  inventory and date-filtered execution/occurrence history are distinguished.
  Inclusive/open date ranges, UTC aware timestamp day and unshifted date-only
  historical dates, daily/weekly/monthly/quarterly/yearly buckets, explicit
  archive and origin scopes, category/score/status/association filters where
  applicable, minimum follow-up and small-sample counts. Undefined rates None;
  unknown dates/scores/tokens not replaced with zero. No predictive claims.
- Authoritative metric catalogue and Phase 7B interface guide:
  ANALYTICS_METRICS.md. Discovery uses unique IDs, observations and recorded
  new-job counts separately. Imported screening/match run_at may be fallback
  rather than exact execution date, and those historical attempts are not
  fabricated into time series. Actual posting date, structured employment type,
  exact deterministic rule field/phrase and historical application classification
  are not reliably persisted. Use recorded reason/categories or Unknown;
  no re-running rules. Native current matching score population one effective
  assessment per vacancy; imported, historical and all native successful
  attempts separate. Score 0 valid. Funnel independent inventory versus
  progressive set-intersection discovery cohort, current conditions not proof
  of historical progression; no invented manual LinkedIn vacancies.
- Application conversion uses explicit submission and actual corrected dates,
  recorded events and current terminal state where appropriate. Separate
  creation cohort and submission cohort; later interview/activity belongs to
  actual event period while eventual outcome belongs to original submitted
  cohort; reference date clips known later events. Unknown historical dates
  remain unbucketed. No response not rejection, withdrawal not employer
  response, offer does not prove interview. Only explicit response_received
  establishes recorded-response rate. Interview reached means recorded
  scheduled/completed or explicit corresponding status transition, not proven
  attendance. Reversal clears prior epoch. Status corrections lack target event
  identity; conservatively invalidate corrected-away category in epoch and
  expose ambiguity. Correction date not assumed milestone date. No fully
  reliable historical as-of state reconstruction. Use captured submission
  matching score/origin and vacancy company/location/country snapshots, never
  current/preparation match, for strategy. Sample sizes, unknown scores and
  provenance visible; no automatic matching/filtering changes.
- Usage: screening/matching request receipts expose lower bounds for invocations
  and retries (unsent requests not durably recorded). Generation uses
  StageAccounting/recover_accounting in memory, pending start potential
  request not proven invocation, known returns merged once, reused stages
  excluded, resume counts own work only. Per-field token coverage, actual
  known zero, unknown and partial sums, separate cached/reasoning subsets.
  P10 distinct workflow subset. No cost estimation. Metadata-only documents,
  approvals and activity; no file integrity assertion or recovery.
- Minimal shared read improvements: screening caller-owned bulk reader may
  accept decoded history and return verified snapshot readiness flags without
  retaining full vacancy text. Shared AI guard conditions reused by analytics;
  matching uses same required-data predicate. Exact version verification still
  transiently reads individual job text/version snapshots. SQL profile
  established imported_version_scopes repeating an unindexed scan for each
  imported job; changed to set membership/one version scan with same predicates,
  no index or schema change. Activity queries metadata status instead of
  decoding assessment bodies. Short-lived mode=ro + query_only transaction;
  no persistent cache. Phase 7B must use existing QThread/task gate and discard
  stale results after database generation changes, even same-path replacement.
- Synthetic example (focused tests): seven app records, five explicit
  submissions after reversal, four January dated and one unknown date, no
  February submission. One January cohort interview (two February interview
  events), one offer and one rejection: 1/4 = 25% each for January cohort,
  1/5 = 20% each in all-time submitted population. Offer without interview,
  corrected erroneous interview, reversed submission and explicit no-response
  do not inflate counts. Separate retained native score 0 submission remains
  in Very weak band after vacancy rematched to 95. Accounting example: three
  potentially sent requests, two responses, one unmatched start; two total
  token receipts (15 and 0) sum 15, with 2/3 report coverage; input 10, output 5,
  cached 3 and reasoning 2 are subsets. No duplicate usage on linked reuse.
- Final representative synthetic performance run (21 focused tests including
  benchmark, 11.89 s): 10,000 vacancies, 30,000 observations, 20,000 screening
  attempts, 10,000 matches (9,500 native / 500 imported), 1,000 applications,
  5,000 recruitment events, 2,000 runs and 6,000 stage rows (3,000 reused),
  with archived, unknown/missing, partial-token and corrected cases. Timings
  in seconds and traced statements after read transaction setup:
  Dashboard 1.664 / 14; discovery 0.908 / 8; screening 0.857 / 5;
  matching 1.437 / 7; applications 0.043 / 2; cohorts 0.027 / 2;
  strategy 0.032 / 2; generation 0.055 / 6; AI usage 1.118 / 6;
  recent activity 0.265 / 6; complete snapshot 2.405 / 18.
  Fixture construction 0.930 s. Before the measured scan/metadata
  optimisation Dashboard 4.333 s, discovery 3.428 s, recent activity 0.986 s,
  complete snapshot 5.073 s. Timing is local Windows synthetic, not a
  production dataset latency claim. Snapshot within indicative few seconds;
  Dashboard still exceeds few-hundred-ms target and belongs in background,
  with explicit loading feedback. Do not promise immediate synchronous refresh.
- Focused supplementary final-domain runs (before final isolated Analytics
  edge-case fixes, no domain changes thereafter): screening/filtering/AI
  screening/provider **222 passed (31.12 s)**; matching/config/AI matching/
  provider **224 passed (26.09 s)**; Applications domain + mocked AI application
  and execution **185 passed, 1 skipped (127.29 s)** (native junction denied).
  Focused Analytics + synthetic benchmark on final code **21 passed (11.89 s)**.
  Tests include zero/missing scores and tokens, retries/no sent invocations,
  interrupted/settled checkpoints, linked reuse, correction/reversal,
  duplicate/manual/archived records, explicit submission vs documents,
  leap/date/DST/time-order edge cases, no provider/storage invocation,
  consistent read while concurrent writer commits, and empty database.
- No production database, actual private evidence/document, credentials, live
  OpenAI or LinkedIn accessed or modified. Git ignore protection rechecked.
  No native GUI changes; existing MiKTeX/reparse-point acceptance and real-world
  integration remain separately authorised. No Phase 7B UI yet.
- Final complete repository regression against the final code:
  **1,033 passed, 3 skipped** (335.98 s, exit 0; repository .venv interpreter,
  QT_QPA_PLATFORM=offscreen). Previous first complete run had 1,031 passed,
  3 skipped before two isolated chronological edge-case regressions and typed
  per-run points; final suite re-run rather than claiming the earlier result.
  Skips: native MiKTeX synthetic compiler exited 3221226505
  (test_application_documents.py:352), native symbolic link creation denied
  (test_application_documents.py:408), native junction denied
  (test_application_execution.py:289). Same previously documented environment
  limitations; no assertions weakened. Python compileall over src/tests,
  tracked Git diff whitespace and direct trailing-whitespace checks of all
  untracked new code/documents passed. No failing tests.
- Final Git: main; local HEAD and origin/main both remain
  `db4e2e0ace9f8c1bd979943962197e6a51d1f2ad`; independently fetched GitHub main
  before and after verification matches. Explicit managed profile marks .git
  read-only. Non-mutating read/write index handle denied (Access to the path
  .git/index is denied). Supported elevation request automatically rejected
  (sandbox_approval=false, request_permissions=false). No ACL modifications,
  security bypass, development branch, staging, commit or push attempted.
  Intended commit: Implement canonical analytics backend and statistical reporting.
  Exactly 15 intended changed files (7 tracked modifications, 8 new);
  no private files staged, no unrelated working changes. Implementation and
  synthetic acceptance complete locally, ready for architecture/metric review,
  pending authorised commit/push and synchronisation verification. Dashboard
  performance and historical-data limits above remain explicit; Phase 7B
  desktop Analytics/Dashboard is not implemented. Stop here until formal review.

## Phase 7A.1 - practical first-use release

- Phase 7A was subsequently committed to `main` at
  `ace24d3b2664fc3c465258d1828f7af3b6c68b18` (local HEAD, origin/main
  and GitHub main verified before starting this stage). The Analytics backend
  is untouched. No schema migration, new paid workflow or Phase 7B UI.
- Everyday Windows launch: double-click `launch_jobtool.bat` or run
  `.venv\Scripts\python.exe launch_jobtool.py` from the repository root.
  The batch launcher resolves its own directory, uses the existing interpreter,
  and reports a missing interpreter or unsuccessful process exit.
- Job Database: read the existing canonical first_seen field as part of the
  bulk screening read model; display/sort first-discovery calendar dates and
  filter today / last 3, 7 or 30 inclusive local calendar days / all time.
  Preserve date-only and legacy naive dates; convert aware timestamps to local
  dates; unknown dates only appear in All time. Add matched-only (valid numeric
  score, including zero and imported/historical scores) and Hide submitted
  (explicit submission on a linked application, including archived attempts).
  Matching also offers matched-only and labels its assessment date explicitly.
  Existing review, sorting, search, rationale and prepare-application actions
  remain in place. These are review controls, not changes to paid scope.
  Filter choices are session-local; no new settings subsystem.
- Read-only local configuration checks passed for personal search/rule/filter
  and matching configuration, candidate profile, Master CV, transferable
  skills, cover-letter template, Quick and Full preparation against a
  synthetic application; credentials present but live compatibility unverified.
  The dedicated Chrome profile exists; browser login is unverified. TeXstudio
  and a user .tex association are installed; existing external working-copy
  editor workflow is sufficient. The default historical-letter archive has
  two example/template-marked entries which are correctly excluded. Select
  genuine style references explicitly if using Full generation; Quick does
  not need them. No personal files were replaced or disclosed.
- Read-only source inspection: 2,350 master rows and 333 accepted-list rows,
  333 shared IDs with identical ISO-compatible first_seen values, 333
  valid integer matching scores (0-100). Existing comparison reported zero invalid rows,
  zero conflicts, 333 duplicate groups and 3,462 possible-duplicate warnings.
  No canonical database found at inspected default Windows locations.
  Production import/upgrade has NOT been performed or authorised. On first
  launch create the empty canonical database, choose Import legacy databases
  (all_jobs.db then jobs.db), review dry-run warnings, approve source backups
  and separately accept integrity-validated staging/activation. Both original
  sources and prior canonical backup remain preserved. Verify imported scores
  before using Pending/Outdated; avoid Force unless intentionally reassessing.
- Minimal live acceptance (separate user authorisation): one configured search,
  one newly discovered vacancy, deterministic screening, selected AI screening
  (one logical request, default maximum three invocations), selected Pending
  matching if accepted (one logical request, default maximum three), then
  Quick generation (five logical requests, default maximum 15 invocations).
  For an existing protected imported match skip unnecessary paid reassessment.
  Review each frozen plan; never treat these ceilings as actual sent requests.
  Register available documents, create/open working copies, edit/compile
  externally, register edits and explicitly record actual submission only after
  applying. No live LinkedIn or OpenAI invocation during this stage.
- Deferred: Phase 7B, Dashboard widgets, settings and prompt management,
  packaging/onboarding, coordinated backups, optional job-description export
  into application folders and folder redesign. No integrated MiKTeX investigation.
- Verification against final production changes: focused offscreen suite
  4 passed; focused native Windows suite 4 passed (including the existing
  representative-size rendering/confirmation tests). Complete regression
  via the repository interpreter with QT_QPA_PLATFORM=offscreen:
  **1,034 passed, 3 skipped** (374.14 seconds, exit 0). The same previously
  documented MiKTeX compiler, symbolic link and junction environment skips
  remain; no new failures. The new synthetic test covers calendar boundaries,
  unknown dates, imported scores, numeric threshold, archived submitted
  applications, drafts, sorting, navigation and matching review. The batch
  file was inspected; no production launch, live scrape, paid request or
  database import was performed.
- Git: local main and origin/main remain at the above approved Phase 7A
  commit. Phase 7A.1 changes are local and uncommitted because the established
  managed read-only .git restriction still applies. No repeated permission
  probes, ACL changes, workarounds, staging or push attempts.

## Alpha release - bug fix 001

- Phase 7A.1 is now committed at `1188512` on main. Fix the real
  scrape child to pass its existing domain service to ScrapingEngine.run;
  no other production call sites found. A new synthetic test retaining the
  real child, engine and SQLite domain reproduced the exact missing-domain
  TypeError before the fix and afterwards verified a persisted observation,
  successful terminal summary and browser cleanup.
- Consolidate the four database commands into a compact Database menu;
  existing handlers and safety dialogues are unchanged. Both the button
  and its actions are disabled whenever the global task gate is occupied
  or closure is pending. The menu dispatch and gate are tested.
- Focused regression: 31 passed (offscreen), 2 passed (native Windows);
  no live scraping or paid requests, no production data changes. The
  harmless Qt timer warning was left unchanged. No full-suite rerun or
  subsequent development phase was requested.
- Local changes remain uncommitted under the established managed read-only
  Git restriction; no permission workarounds attempted.

## Alpha development round 1 - navigation and Job Database usability

- Started with clean main at `ca6fe59f0089041b468701f80f80656a81f9501d`
  (Alpha bug fix 001, local and GitHub main verified). Issues #2, #4 and #5
  inspected through the GitHub connector; all open and left unchanged.
- Three main workspaces: Find jobs (Scraping, Filtering and Matching),
  Job Database, Applications. The existing Matching instance is moved into
  Find jobs; secondary selection occurs before main-tab refresh to retain
  requested IDs and avoid accidental screening-only fetches. Task coordination,
  confirmation, cancellation and database replacement remain unchanged.
  Database menu now sits in the heading row; compact secondary tabs recover
  table space in the 820 x 600 layout.
- Database > Open database location opens the actual db_path parent with
  QDesktopServices; missing/inaccessible locations or failed desktop dispatch
  report a concise warning. Existing safety dialogues and handlers retained.
- Job Database default visual order: Title, Company, Scraped date (existing
  first_seen local calendar date), Stage, Match score, Location. All existing
  columns remain available; optional visibility, header order and widths are
  versioned UI preferences beside the active DB (`<database>.columns.ini`,
  Git-ignored). Required columns stay visible. Invalid/old preferences use
  defaults. Reset columns restores the default layout.
- Reset filters uses blocked control signals and exactly one local render;
  restores the default All active scope, empty search, Any stage, Any score,
  All dates, Any matching status and unchecked Hide submitted. No cross-session
  filter persistence added. Open links uses selected canonical URLs, strict
  HTTP(S) validation (host required; embedded credentials rejected), deduplicates,
  reports skips/failed desktop requests, and defaults confirmation to No above
  five distinct links. No browser or application mutation in tests.
- Stage is derived in the Qt-independent job_database_workspace read model
  from bulk screening/matching/application records. Explicit linked submissions
  (including archived attempts) take precedence even after later assessment
  changes; draft/legacy status alone is not submission. Current basic/AI
  rejections take precedence over scores. Matched requires effective current
  native match and current screening; imported, historical and review-needed
  scores have separate labels. Current screening review flags and historical
  or unsuccessful attempts are distinguished. Stage filter and detail view
  retain the existing provenance and application information. No per-row query
  or stored stage field. Canonical schema remains 5.
- Focused offscreen checks passed. Final native Windows suite: 11 passed,
  including 820 x 600, 1040 x 700 and 1248 x 704 logical sizes, and confirmation
  default decline. The initial nested-layout regression was corrected by
  consolidating the database menu into the heading row. Visually inspected
  synthetic 820 x 600 Job Database and Matching captures. Bulk-data benchmark:
  1,002 synthetic vacancies / 12,002 matching rows, seven traced read
  statements, 1,002 decoded matching payloads; read 0.188 s, both tables
  0.173 s, stage filter plus reset 0.094 s (native Windows run). No additional
  queries during render/filter/reset.
- No live scraping, paid AI, browser openings, production database writes,
  personal file changes or schema migrations. Existing permission restriction
  means the round remains local until authorised commit/push. No subsequent
  alpha issues or Phase 7B started; #3, #6-#12 remain deferred.
- Final complete regression on the final production code and tests:
  **1,041 passed, 3 skipped, 0 failed** (278.67 seconds, exit 0,
  QT_QPA_PLATFORM=offscreen, repository venv). The skips are the same
  documented MiKTeX synthetic compiler exit 3221226505, denied native
  symbolic link and denied junction creation. No new failures or weakened
  assertions. Git diff whitespace and ignored UI-preference/private-file
  checks passed. Local HEAD and tracking origin/main remain at ca6fe59;
  the managed .git read-only restriction prevented commit/push without
  re-probing or bypassing it. Issues #2, #4 and #5 remain open for review.


## Alpha development round 2 - filtering and matching scopes

- Started on clean main at cb781dfaf4366dba842137a050796f0aaf0cae4e.
  GitHub main and open issue #3 verified through the connector. Round 1 is
  approved; issues #2, #4 and #5 are closed. Issue #3 left open for review.
- Shared Qt-independent processing_scope.py resolves active canonical IDs
  in bulk: all, latest persisted scrape run and its distinct observations,
  local first-discovery date boundary, or explicit selection. Both panels
  show the latest run's date, recorded status/partial status and active
  candidate count; no fallback for missing or empty runs. The shared
  discovery_date helper retains the Job Database's semantics. Scope controls
  have a native calendar picker and short tooltips.
- Default desktop execution preserves previously successful assessments across
  versions and imported history; basic, AI and matching expose unfiltered,
  awaiting screening, unmatched and separate review counts. Canonical
  pending/outdated/force contracts are retained; the stricter routine
  desktop policy is carried into the workflow options and checked again
  during execution, not implemented as Qt eligibility logic. Force and
  outdated controls and the optional advisory preflight button are in
  collapsed Advanced options. Collapsing resets modes; no persistent
  authorisation. Advanced execution needs an additional default-No warning
  before paid confirmation (or before local forced basic filtering).
- Normal screening/matching run buttons automatically prepare read-only
  background plans. Screening freezes both scope and preflight-eligible
  request IDs and caps paid starts at the reviewed logical count. Matching
  retains its existing immutable plan and guard. Both invalidate reviewed
  plans on database generation, selection, scope or local configuration
  changes; revalidate rule and AI fingerprints before provider construction.
  This deliberately supersedes the earlier pre-execution file-change reuse
  behaviour; during execution the authorised configuration remains fixed.
  Task coordination, cancellation, retry accounting and history preserved.
- Run both freezes the ID population before the basic phase and passes it to
  the AI service even if new observations/jobs appear meanwhile. Declining
  AI retains local decisions and reports no AI execution. Empty Matching
  selection carried into Filtering remains an explicit empty scope.
- No schema migration (v5), private files or production data modified, no
  live LinkedIn/OpenAI calls. Prompt restructuring, Qt timer, document export,
  interviews, readiness redesign, Analytics/Settings and packaging remain
  deferred. Managed .git remains read-only; no workarounds, commit or push.
- Verification: complete offscreen regression via repository venv:
  **1,060 passed, 3 skipped, 0 failed** (287.50 s, exit 0). The same
  established environmental skips remain: synthetic MiKTeX compiler exit
  3221226505, denied native symbolic-link creation, denied native junction
  creation. During the complete run a final narrow configuration guard
  refinement was made (compare model/settings/connection as well as
  assessment provenance) and two model-change test cases were added.
  Final affected-code regression on screening, matching, their Qt workspaces,
  workspace read models and processing scopes: **213 passed, 0 failed,
  0 skipped** (59.83 s); final native Windows Qt checks **5 passed** (5.81 s),
  including minimum 820 x 600 logical geometry, native date-picker/Advanced
  layout, default-decline paid confirmation and re-evaluation, and frozen
  combined scope with declined AI. No repeated complete suite run. Compilation
  and Git whitespace checks passed. No live validation performed.

## Alpha development round 3 - readiness and configuration organisation

- Started from clean main at 0941b3a9d7fbe791973f53211710553c65354603;
  verified GitHub main and open issues #6, #7, #11 and #12 using the
  connector. All four are left open pending review.
- Replaced the broad file-presence readiness display with a compact
  colour-and-text main-heading indicator and non-modal details pop-up.
  Independent checks reuse the existing search, deterministic-filter,
  AI-screening, matching and application preparation services. Local
  inspection runs on the shared coordinator; a pending forced workspace
  refresh is preserved across that inspection. No live readiness test.
- Added minimal, versioned, atomic, private workspace-readiness.json records
  beside the active database, with one sanitised outcome, timestamp and
  configuration identity per workflow. Genuine validated new results from
  production adapters (or validated real scraping-child completed searches)
  provide evidence; injected provider factories, malformed responses,
  local reuse and mere attempts do not. Partial genuine success can verify.
  Authentication, billing and configuration failures are distinguished
  from transient outcomes; prior evidence survives transient failure.
  Provider credential continuity stays in process memory only; no secret or
  reusable key hash persisted. Prior verification on restart is amber until
  a genuine new result; known same-configuration setup failures remain
  visible. Individual application options/materials still require existing
  preflight; global application identity includes the default core materials
  and prompt catalogue. Metadata failure does not undo a completed operation.
- Filtering shortcuts resolve the active rules directory and prompt/preferences
  files; Matching's compact Evidence menu resolves the matching prompt,
  candidate profile, optional CV, skills and applicant-comments file.
  Examples and missing files are identified; native opening is guarded.
  No moves, copies or edits of personal/default prompt and evidence files.
- Native Windows timer investigation: observed 14 exact warning instances
  on the synthetic startup, and traced them to QComboBox size-adjustment
  setters at qt_application_views.py:45-46 during Applications construction.
  A separate Qt-only diagnostic reproduced the warning at the 17th of 100
  rapidly created combo boxes (168 fallback warnings in that diagnostic);
  small standalone windows did not reproduce it. The application has no
  explicit 20 ms timer. Existing matching debounce is 350 ms; scraping
  cancellation timers are 20,000/1,500 ms. The observed 20 ms native fallback
  is Qt's internal widget sizing timing under Windows timer allocation
  pressure, not task sequencing. No proven functional problem; no
  production warning suppression or speculative timing/style change.
- Schema remains v5. No production database, configuration, prompts, evidence
  or documents modified. No live LinkedIn/OpenAI calls. Managed .git is
  read-only; preserve the local changes for the user's normal commit/push
  workflow. All other alpha issues and Phase 7B remain deferred.
- Final verification after the last production-code change: repository venv
  complete offscreen regression **1,067 passed, 3 skipped, 0 failed**
  (387.84 s, exit 0). The three existing skips were the unavailable native
  compiler (3221226505), denied Windows symbolic-link creation and denied
  junction creation. Native Windows Qt checks **6 passed, 0 failed**
  (13.41 s), covering synthetic readiness, shortcut resolution, minimum
  logical window size and visual layout, payment confirmation/cancellation
  and global task coordination. The exact timer warning was captured during
  the native diagnostic; normal interaction remained functional. The
  managed Git restriction prevented commit/push; local HEAD remains
  0941b3a9d7fbe791973f53211710553c65354603. No live service validation.


### Alpha development round 4: application folders and recruitment tracking (#8, #9)

- Starting approved main: `49e134759c9d05b679cb024944958e78cab46ae8`.
  Additive behaviour only, canonical schema stays v5. The new Qt-independent
  `ApplicationFolders` service reserves a Windows-safe readable directory in an
  audited storage-assignment event tied to the stable storage key before
  publishing its identity and immutable initial snapshot. New vacancy creation
  from existing selectors does this automatically. UTF-8 Job_Description.txt
  reproduces the saved description; the discovery date is captured at creation,
  unavailable fields omitted. Existing or edited exports are not replaced.
  Partial failure preserves the record and retries the same binding; lost managed
  files require recovery rather than silent reassignment. Collision/length,
  identity, alias/reparse, no-overwrite and private-path protections remain.
- New parent selection is a private versioned user_data/application_storage.json
  preference; existing parent choices outside the project or in its ignored
  Applications tree. Existing identities and legacy directories stay in place.
  The workspace binds generation, document management, external opening,
  working copies and recovery to the selected canonical folder association.
  Explicit folder preparation enables readable paths for older/manual records
  without managed history; unassociated legacy generation still uses its default
  storage behaviour. A backup predating the association cannot safely adopt a
  readable orphan by name. Database-only backups exclude all private roots;
  back up all parents used over time. No private files have been changed by
  development. New working-copy names are CV.tex and Cover_Letter.tex inside
  independent copy IDs; older names and immutable versions remain valid.
- Applications UI has a prominent Open application folder control, original
  description/URL actions, retry/export existing record, private folder parent
  chooser and refined recruitment table/filter choices. The existing global
  task gate and modal guards apply. Creation, generation and folder opening
  never set submission. The bulk review control shares the existing summary
  row to preserve the native minimum 820 x 600 logical layout.
- Recruitment round metadata and correction events are additive and audited.
  Scheduled/completed/rescheduled interviews accept the same explicit number;
  old unknowns stay unknown. Inactivity candidates require actual known
  submission, two calendar months from reliable activity (month-end clamp),
  unresolved status and no archived, unknown-date, ongoing or future scheduled
  exclusion. Review checkboxes precede the explicit inferred-outcome transaction;
  the service rechecks each frozen candidate and ignores stale/ineligible ones.
  Inference retains its policy, date and last activity; employer rejection date
  remains unknown. Later response/interview reopens the case without discarding
  history. Summary query batches relevant events, with no per-row SQL.
- Readiness previous-session valid evidence remains green for unchanged local
  setup with the genuine prior verification date. Changed configuration, missing
  credentials and known failures retain their existing safeguards. In-process
  credential change invalidates continuity; changed present credential across
  restart cannot be identified without storing a fingerprint, deliberately
  avoided. No unsolicited live test. No modifications to timer policy.
- New synthetic regression suite tests snapshot fidelity, Windows-safe names,
  collisions, preference/restart/legacy compatibility, retry and ownership,
  generation and immutable working/registration paths, vanished managed folder
  guard, calendar boundaries, round corrections, rescheduling, unknown/future/
  ongoing exclusions, stale bulk candidate/reopening and Qt review/layout.
  Existing test contracts and readiness regressions retained. No production
  databases, candidate data, prompts, documents or live services touched.
- Managed .git remains read-only; do not investigate or circumvent it. Preserve
  local implementation and leave issues #8 and #9 open pending review.
- Final verification after the last production-code change: complete repository
  venv offscreen suite **1,080 passed, 3 skipped, 0 failed** (295.50 s, exit 0).
  Existing skips: native compiler failure 3221226505, Windows symbolic-link
  creation denied, and Windows junction creation denied. A targeted native
  Windows Qt run **23 passed, 0 failed** (18.12 s); additional targeted run
  **2 passed, 0 failed** (3.73 s), one repeated after strengthening the synthetic
  folder/description opener assertion and one historical recruitment test.
  Native window remains 820 x 600 with filters expanded and inactivity review
  available. External opener target was checked with a mocked native launch,
  not by opening actual personal files. The first focused runs exposed an
  unnecessary summary transaction, a test assertion and an extra minimum
  height; corrected before the successful full regression. No live scraping,
  paid requests or actual production-data verification. No commit/push because
  of the established managed Git permission restriction; local HEAD remains
  the starting approved commit. Round 5 not started.

### Alpha development round 5A: operational Dashboard (#10, part A)

- Started from clean main `f4ab0953cb2a38d0c619f3ec1d41872459ac6eaa`;
  GitHub connector confirmed the same latest remote commit. Issue #10 remains
  open, as required. Existing managed `.git` restriction remains in force.
- Dashboard is now the initial primary workspace alongside Find jobs, Job
  Database and Applications. A compact reporting-period selector (default
  last seven local calendar days), four metric cards, native submission chart,
  independent processing queues, recruitment attention and latest recorded
  activity use the existing dark Qt layout. Lower content scrolls vertically at
  the logical minimum. Period preference is session-only; no new settings or
  preferences mechanism.
- `services/analytics_dashboard.py` and `AnalyticsService.operational_dashboard`
  reuse the Phase 7A read model and read-only transaction. The original
  statistical APIs/definitions remain unchanged. Operational definitions in
  ANALYTICS_METRICS.md deliberately use the local-calendar first discovery and
  submission semantics of Rounds 1-4, with explicit archived/unknown coverage.
  Good >=70 includes eligible fresh native and separately labelled protected
  imported scores, not stale/rejected scores. Actual submissions count attempts,
  not preparations; active inventory excludes archived and resolved outcomes.
  Current queues follow normal unassessed eligibility; review and protected
  imports are separate. Existing Round 4 audited progression and scheduled
  event supersession are reused for upcoming interviews and inactivity.
- `qt_dashboard.py` owns refresh revision, database-generation validation,
  pending/dirty state and one cancellable global-coordinator worker. The
  dashboard only queries when visible and needed, defers while another task
  owns the gate, coalesces repeated requests, and uses no polling. The lightweight
  `qt_dashboard_components.py` implements reusable metric cards and a custom
  Qt-painted zero-filled integer submission chart with native hover tooltips.
  The recent activity list shows latest recording order but labels occurrence
  separately. No new dependency. Readiness checks are local only.
- `ui.py`, `qt_job_database.py` and `qt_applications.py` route drill-downs to
  exact frozen canonical IDs, with labelled, clearable Dashboard snapshot filters.
  Queue drill-downs select explicit IDs in the unassessed mode; they never
  initiate processing or preflight. Inactivity review rechecks eligibility and
  still requires explicit user confirmation. Application or job detail activity
  navigation uses existing routes. Database replacement clears the snapshot
  selections. No production database, private files, prompts or application
  records changed. Schema remains v5; no live provider or scraping requests.
- Added `tests/test_dashboard.py` synthetic domain, native layout/navigation,
  refresh safety, shutdown and realistic-size performance tests. The existing
  navigation expectation in `tests/test_ui_matching.py` is updated for Dashboard.
- Full Analytics workspace, settings/prompt management, coordinated backups,
  storage relocation and packaging remain deferred. Do not start Round 5B
  without review and explicit instruction.
- Final production-code native Windows run (Windows Qt platform, 300% scaling):
  **6 passed, 0 failed** in 14.66 s, concurrent with complete suite. Verified
  820 x 600, 1040 x 700 and 1248 x 704 logical sizes, custom range controls at
  minimum, drill-downs, cancellation, replacement and shutdown. Screenshots
  captured from synthetic records at all three sizes (2460 x 1800, 3120 x 2100,
  3744 x 2112 physical pixels). No horizontal Dashboard scroll; vertical scroll
  is intentional. Small fixture initial display 0.304 s, ready 0.444 s, chart
  rendering 0.0023-0.0165 s. Large fixture (5,001 vacancies, 5,002 screening
  attempts, 3,751 matching attempts, 120 applications): initial display 0.291 s,
  data ready 1.413 s, worker retrieval 1.038 s; period refresh 0.996 s (worker
  0.964 s); chart render 0.0104 s. 21 GUI timer heartbeats during retrieval,
  largest observed interval 0.097 s. This is one synthetic benchmark, not a
  production-data SLA. Earlier native run without concurrent regression load
  observed 0.873 s initial worker and 0.896 s period worker. No new warning or
  environmental investigation was needed.
- Complete regression after the final production-code change: **1,086 passed,
  3 skipped, 0 failed** (416.20 s). Skips are the pre-existing native compiler
  failure 3221226505, symbolic-link creation denied and junction creation denied
  by the Windows sandbox. No new skips or failures. Earlier focused existing
  Analytics, recruitment and Qt regression run: 35 passed. Final native Dashboard
  run: six passed, as above. Local worktree retains all changes for user review;
  no commit or push attempted under the established managed Git restriction.

## Alpha round 5B - detailed Analytics workspace (#10, part B)

Implemented on approved Round 5A main baseline 65a51b501d132efa573b29decedfc3fffde0c898.
Dashboard remains the initial workspace; Analytics is the last top-level tab.
The five report tabs use one lazy, cancellable, globally coordinated background
load with immutable query/revision and database-generation checks; dirty views
refresh on demand, stale snapshots cannot drill down/export, and no polling is
introduced. No change to schema v5, canonical evidence, historical records,
existing workflow eligibility or paid authorisation.

- `services/analytics_workspace.py` adds Qt-independent aggregate projections,
  and `services/analytics.py` provides the read-only consistent single-tab
  snapshot with SQLite cancellation progress handling. The existing Phase 7A
  reports remain; the discovery funnel has additive threshold metrics.
  `analytics_queries.py` and `analytics_recruitment.py` expose effective event
  identifiers/round correction metadata without private note bodies;
  `analytics_dashboard.py` shares the operational usable-score predicate.
- Application activity uses actual submissions and elapsed calendar-day rates;
  recruitment uses explicit effective milestones, corrected interview rounds and
  valid observed response times. Matching separates current usable native and
  protected imported scores from retained submission scores and cohorts.
  Scraping separates first discoveries, runs, observations, native execution
  counts and a single effective-state funnel. AI usage preserves durable
  accounting/coverage and stage reuse without double-counting; no cost guesses.
  Precise definitions and denominator/unknown rules: ANALYTICS_METRICS.md.
- `qt_analytics.py` owns scoped controls, revision/epoch guards, lazy refresh,
  report rendering, exact-ID drill-downs and background aggregate CSV export
  (UTF-8 BOM, spreadsheet formula protection, period/filter/definition metadata).
  `qt_analytics_charts.py` provides native painted grouped charts with tooltips;
  `qt_dashboard_components.py` adds reusable card values/chart options. The
  period default is All time; filter preferences are session-only. Charts use
  hover, not click-to-drill; exact populations are exposed via cards/tables.
  `ui.py`, `qt_job_database.py` and `qt_applications.py` integrate the workspace
  and explicit clearable Analytics populations, retaining global gating.
- `tests/test_analytics_workspace.py` covers cohort definitions, provenance,
  date and round corrections, usage coverage, navigation, filtering, refresh,
  cancellation, replacement and layout. `tests/test_analytics_performance.py`
  extends the representative synthetic benchmark to the new tabs;
  `tests/test_ui_matching.py` updates the primary navigation assertion.
- Focused regression: 33 passed in 33.34 s. Final-code native Windows Qt at
  300% scaling: 6 passed in 8.02 s; checked 820 x 600, 1040 x 700 and 1248 x 704
  logical sizes, including visible tabs and controls, with screenshots of each
  tab at the minimum and largest sizes. Vertical report scrolling is intentional.
- Representative synthetic database: 10,000 vacancies, 30,000 observations,
  20,000 screening records, 10,000 matching records, 1,000 applications,
  5,000 events and 6,000 generation stages. Per-tab worker retrieval / ready /
  chart grab / filter ready (seconds): Application activity .031 / .053 / .007 /
  .056; Recruitment outcomes .044 / .075 / .002 / .092; Matching effectiveness
  1.577 / 1.602 / .002 / 1.576; Scraping and screening 1.987 / 2.015 / .003 /
  1.856; AI usage 1.279 / 1.310 / .002 / 1.074. Maximum GUI heartbeat gap for
  the three longer worker loads was .097 s. Synthetic benchmark, not a
  production performance guarantee. No new dependencies, private data changes,
  production database access, live LinkedIn or paid provider requests. Settings,
  Prompt Manager, coordinated backup, storage relocation and packaging remain
  deferred. Issue #10 remains open pending review; stop after Round 5B.
- Complete regression after the final production-code change: **1,092 passed,
  3 skipped, 0 failed** in 315.74 s (5:15). Existing skips only: native compiler
  failure 3221226505, Windows symbolic-link creation denied, and Windows
  junction creation denied. Git diff --check clean (line-ending warnings only).
- Local main and origin/main tracking ref remain at the approved baseline;
  GitHub connector independently confirmed the latest remote commit and open
  issue #10. The managed read-only .git restriction remains; no commit or push
  attempted, and all changes are retained in the working tree for review.

## Alpha round 6A - Settings and Prompt Manager (#10, part C)

Implemented from main baseline 06f071f65909e4f479fb2fd420b46373301d29db.
No schema migration or unrelated product development. The heading cog opens
an idle-only, modal Settings window; primary navigation remains Dashboard,
Find jobs, Job Database, Applications, Analytics. It shares the global worker,
blocks configuration edits during tasks/confirmation, suspends automatic
workspace refresh while the dialog is open, and refreshes local readiness after
closing. No paid request, live scraping or automatic processing.

- New `services/settings_config.py` is the Qt-independent configuration inventory,
  bounded private file snapshot/safe-save service, literal AST editors for
  supported search triples and all four phrase/reason rule lists, and validation
  adapters to the existing AI, material and prompt contracts. Existing runtime
  custom Python compatibility is retained; the integrated editors never execute
  custom code. Unchanged source/comments retained; edited list comments may move.
  Explicit example override confirmation, external-edit byte comparison, backup
  before atomic replace, UTF-8 and newline/BOM preservation, alias refusal.
  `user_data/cfg_backups/` is ignored; dotenv backups are private and can contain
  existing credentials. No key is rendered or edited in the interface. Text and
  literal backup versions can load into a draft. File-save errors retain drafts.
- `qt_settings.py` and `qt_settings_editors.py` provide eight categories, native
  dark compact file/table editors, category/file switching warnings, search,
  restore/revert/backup history, independent model/request controls with source
  labels, path selectors, external openings and existing future-folder-parent
  and tool configuration. Read-only matching CV preview; session-only explicit
  matching evidence opt-in. Application defaults are configurable while actual
  per-run optional evidence and historical-letter selections remain explicit.
- `services/ai_screening_config.py`, `matching_config.py`, `application_config.py`,
  `qt_application_preparation.py` resolve optional request/material defaults using
  the existing environment-over-dotenv architecture, preserve direct per-run
  overrides and validators. `search_config.py` compiles fresh trusted source so
  a same-size search edit cannot be masked by timestamp-cached bytecode.
  `readiness.py` uses resolved application defaults; identity comparisons retain
  unrelated previous verification records. Existing workflow shortcuts route to
  relevant Settings editors (`qt_screening.py`, `qt_matching.py`, `ui.py`).
- `qt_preferences.py` implements opt-in private versioned filter persistence on
  accepted close, safe recovery of corrupt/older values, no stored record IDs,
  plans, paid authorisations or re-evaluation modes; existing column preferences
  remain independent. Reset includes columns. Detailed inventory and precedence
  in DESKTOP_APP_SPEC.md; user workflow in README.md.
- `tests/test_settings.py` adds synthetic regressions for literal search/rule
  editing and normalisation/order, unsupported Python, example overrides, prompt
  marker checks and Unicode/LaTeX, backups/conflict/failed writes, independent AI
  settings and environment precedence, credential exclusion, native navigation,
  preferences, affected preflight expiry, unrelated readiness and no paid calls.
  Existing focused configuration/Qt tests: 230 passed. Final new focused set:
  nine passed. Final complete regression and native verification below.
- Final comprehensive regression: 1,101 passed, 3 skipped, zero failed in
  317.67 seconds. Skips: native MiKTeX compiler unavailable (exit 3221226505),
  Windows symbolic-link creation denied, and Windows junction creation denied.
- Native Windows Qt Settings suite: nine passed (5.97 seconds) at 820 × 600,
  1040 × 700 and 1248 × 704 logical pixels, effective Windows scaling 300%.
  Settings, Filter terms and Prompt Manager screenshots captured for all three
  sizes. Additional minimum-size test at effective 375% scale: one passed,
  eight deselected (4.35 seconds). Separate synthetic native smoke verified
  material path selection, default resolution, optional evidence opt-in,
  external tool settings and category/footer accessibility.
- Git diff whitespace check clean (line-ending notices only). Local HEAD and
  origin/main remain 06f071f65909e4f479fb2fd420b46373301d29db; GitHub remote
  verified at that baseline. The managed read-only .git restriction remains;
  changes are preserved locally without attempting a workaround. Issue #10
  remains open for review. No live calls, production/private data edits or
  new schema migrations. Round 6B has not started.

## Alpha round 6B - Coordinated backups and storage management (#10)

Implemented against main baseline 3a7d309424b74fdbc4702408691574034ef6b196.
Canonical schema remains version 5. The original raw SQLite backup and restore
workflow remains available; no production/private data or live AI/scraping calls
were used in verification.

- New `services/workspace_backup.py`: versioned standard ZIP archives, online
  SQLite snapshot, selectable database/configuration/complete coverage, explicit
  private-file inventory, optional previous letters, managed application trees,
  portable logical root mapping, file checksums, bounded safe verification and
  cooperative cancellation/progress. Incomplete archives are clearly identified;
  corrupt, unsupported and unsafe archives cannot be activated. Known credentials
  are excluded, but the archives are not encrypted or authenticated.
- `services/workspace_maintenance.py`: stage verified restoration to unused
  paths before default-Cancel explicit activation; preserve original database and
  application directories. Map managed roots to new unique subdirectories without
  rewriting immutable document/generation snapshots. Selective configuration
  restore uses current installation locations; non-secret dotenv settings merge,
  process environment wins, external executable paths require deliberate review.
  Durable activation journal and active DB pointer protect against partial
  activation; unresolved recovery blocks normal tasks, permits explicit checked
  roll-forward; no automatic deletion or destructive rollback. Database and
  managed application folder relocation preserve source copies and require
  protective backup and source rechecks before activation.
- `services/backup_schedule.py`: opt-in in-app idle scheduling, complete-success
  timestamps, retry throttle, bounded history/verification, auto-only verified
  retention. No OS scheduler or backup when the application is closed. Automatic
  archives omit historical letters; unsupported arbitrary Python and unmanaged
  external assets are reported rather than recursively swept into archives.
- `qt_backup.py`, `qt_settings.py`, `ui.py`: Backup & storage Settings category and
  Database menu shortcut; worker-backed create, inspect, verify, stage, recovery,
  relocation, and scheduling with global task gates and database generation
  guards. Existing Settings dotenv backups now contain allowlisted non-secret
  settings only; existing older private backups are not modified.
- `.gitignore` protects archive/partial and readiness paths. See the new
  BACKUP_AND_RECOVERY.md for inventory, restore/relocation and recovery procedures
  and limitations. README.md and DESKTOP_APP_SPEC.md updated.
- `tests/test_workspace_backup.py` covers portable round trips, corrupt/unsafe
  archives, cancellation, configuration-only and legacy restoration, schedule
  retention, durable journal recovery, original-copy preservation, native UI
  and representative workload. Updated existing Settings and UI tests.
- Native Windows Qt verification: two tests passed at effective 300% scale;
  screenshots at 820 x 600, 1040 x 700 and 1248 x 704 logical pixels, including
  scheduling and default-Cancel activation dialogue. Additional min-size test
  at 375% scale: one passed, 17 deselected. Representative synthetic workload:
  10,000 vacancies and versions, eight managed applications and 2 MiB editable
  document, archive 2,013,853 bytes; create 3.333 s, verify 0.655 s, restore staging
  4.868 s, activation 0.785 s; maximum GUI heartbeat gap 0.075 s. Timings are
  illustrative, not guarantees for production storage.
- Final complete regression: 1,119 passed, 3 skipped, zero failures in
  457.66 seconds. Skips are unchanged: native MiKTeX unavailable (exit
  3221226505), Windows symbolic-link creation denied, Windows junction creation
  denied. Final offscreen benchmark: create 2.350 s, verify 0.416 s, restore
  stage 4.047 s, activate 0.660 s, maximum GUI heartbeat gap 0.065 s.
- Git diff whitespace check clean (line-ending notices only). HEAD and
  origin/main remain at 3a7d309424b74fdbc4702408691574034ef6b196, independently
  verified against GitHub main. Managed read-only `.git` prevents commit/push;
  implemented changes remain in the working tree. Issue #10 stays open for
  review. Round 7 has not started.

## Alpha round 7 — Windows packaging and final acceptance (#10)

Implemented against main baseline 5f4afe3304c1aca681a925cc4fb957bb5604e6b9.
Application version 0.1.0-beta.1 is defined in `runtime_paths.py`; canonical
schema 5 and backup format 1 retained. The source launcher now uses the same
startup entry as the frozen GUI. No production DB, personal material, real
browser session or paid service used in tests.

- `runtime_paths.py`, `startup.py`, `workspace_lock.py` distinguish bundled
  read-only programme resources from selected writable workspace. Packaged
  first launch explicitly chooses an existing source workspace or new per-user
  private directory. Selection persists under LOCALAPPDATA; `--workspace`
  selects an existing root for the current launch. Original `.env`, relative
  paths, browser profiles, materials, preferences, database pointer, maintenance
  journal and application storage remain in place. No copying or replacement.
  The default DB remains unchanged; missing relocated DB remains blocked.
  Bounded private startup logs contain exception types only. About and icon,
  Windows version metadata and Settings logs shortcut added.
- Both supported source and packaged GUI launches hold a conservative global
  Windows mutex across all configured workspaces; child holds a separate mutex
  plus a reference to the parent GUI mutex where present, and observes pipe EOF
  for cooperative cleanup. A surviving worker blocks restart; kernel handle
  cleanup removes stale locks. No cross-machine/external-editor guarantee.
- `packaging/jobtool.spec` builds a windowed one-folder GUI and a separate
  console-subsystem JSONL worker, sharing private-free bundled runtime. Qt
  QProcess uses the sibling executable when frozen, source Python module mode
  otherwise. Installed Chrome/compatible driver still required; Selenium Manager
  bundled, may download a driver. No browser credentials or accounts included.
- `requirements-build.txt`, tested constraints, `build_windows.ps1`,
  `packaging/release_tools.py`, original icon and `PORTABLE_WINDOWS.md` provide
  a repeatable Windows x64 build and local ZIP/checksum procedure. Actual build
  resources and embedded archives audited against explicit inventory; no tests,
  personal configuration or production data. Optional UI acceptance harness
  (`requirements-acceptance.txt`, `packaging/verify_portable.py`) stays outside
  distribution. Qt Charts is GPLv3 or commercial; the original MIT project
  licence is unchanged, and public redistribution must await licence/source
  obligation review. Unsigned local beta only; no installer/public release.
- Existing Dashboard fixed-date activity test now freezes recorded timestamps
  to its historical report reference date; no production analytics change.
  Five new runtime-path/configuration/pointer/lock/version tests passed.
- Final full regression: 1,124 passed, 3 skipped, zero failures in 337.59 s.
  Skips: native MiKTeX exit 3221226505, Windows symbolic-link creation denied,
  Windows junction creation denied. Offscreen workload: 10,000 vacancies,
  eight managed applications and 2 MiB editable sources; backup 1.540 s,
  verify 0.286 s, restore stage 2.363 s, activation 0.351 s, maximum GUI
  heartbeat gap 0.056 s. No production data was used.
- Built on native Windows 11 x64 using Python 3.12.1, PyInstaller 6.22.3
  and Qt 6.12.1. Final build metadata: 5f4afe3304c1-dirty. Release output:
  `dist/LinkedInJobTool/LinkedInJobTool.exe`, sibling worker and `_internal`,
  182,498,600 bytes; `release/LinkedInJobTool-v0.1.0-beta.1-windows-x64.zip`,
  82,677,523 bytes, plus `.zip.sha256` sidecar. Actual ZIP CRC, inventory and
  embedded Python archive checked; SHA-256:
  `081b616c510627a9fae9363bac6b451d03e25091892ad5c539dd7a5fdd82dbe8`.
  No installer, signing, public redistribution or GitHub Release. Build,
  distribution and release outputs are ignored by Git.
- Actual frozen executable acceptance was partial: fresh isolated workspace
  creation, existing synthetic workspace with relocated DB, restart, duplicate
  GUI refusal, idle graceful exit on isolated startup/restart, database reset,
  Dashboard and navigation to five Analytics tabs, General Settings display,
  and worker JSONL dispatch/error handling were verified. On a synthetic recorded
  vacancy, basic filtering, AI screening and matching completed: persisted
  BASIC_PASSED, AI_ACCEPTED and SUCCEEDED, matching score 82. Two loopback
  mock requests in total; declining screening confirmation sent none.
  No real API key, external provider request or LinkedIn session used.
- Native Dashboard screenshots at 820 x 600, 1040 x 700 and 1248 x 704 logical
  pixels at 300% scale, plus Job Database, General Settings and Analytics,
  saved to the project Library. Cold initial launch approximately 2.59 s;
  seeded 1,001-vacancy launch approximately 1.12–1.28 s and Windows working
  set approximately 161 MiB. Running outside the repository with PATH limited
  to System32 demonstrated bundled runtime use, not a clean-machine test.
- The native UI automation environment denied cursor positioning and did not
  reliably activate Qt list/combobox or nested application/backup dialogues.
  Full Settings editing, native successful/cancelled scraping worker operation,
  application creation/generation/working-copy/submission, cancellation during
  a task, complete backup/restore/relocation/recovery, Analytics values/exports
  and the full frozen end-to-end sequence remain unverified in the actual bundle.
  Existing source regression coverage passed; do not treat it as frozen
  acceptance. The optional native harness records NOT VERIFIED as a nonzero
  result; the last harness adjustments were syntax-checked only.
- HEAD and origin/main remain at 5f4afe3304c1aca681a925cc4fb957bb5604e6b9,
  independently verified against GitHub main. Managed read-only `.git` blocks
  commit and push. The local changes and ignored release artefacts are preserved;
  issue #10 remains open. This is a local beta candidate, not final release
  approval. No further development phase begun.

## Round 7.1 - final private beta acceptance and corrections

- Baseline 433c2744b7c769af9064dff9cde9f21dfc3a914a; local build 0.1.0-beta.2 / 433c2744b7c7-dirty, schema 5 unchanged. Fixed real application form input lifetime, frozen Selenium lazy Chrome imports, source-workspace ancestor validation and ephemeral GUI-to-worker authorisation. No production/private files modified; no external service traffic or paid AI.
- Full final source suite 1,125 passed, 3 native host skips (compiler, symbolic link, junction). Actual release startup smoke 8/8; real GUI/source interoperability, first-use cancel/create/restart, deterministic/AI filtering and matching with two loopback calls, cross-process exclusion and stale-worker lock recovery verified. Separate native frozen developer harness 7 PASS, 2 NOT VERIFIED: application creation, Quick/Full/P10 generation and linked resume, immutable documents, submission/interviews, native dashboard rendering, backups and restoration/relocation/recovery passed; browser session creation crashed (DevToolsActivePort missing), so successful local-page extraction, duplicate scraping and cancellation after persistence unverified. No browser safety bypass. 23 loopback application requests, no real requests.
- Local beta.2 ZIP, 71,142,245 bytes, SHA-256 49e0e1b5f410568845ecc28e7f81527a77d138d3cbcb4fc21a6dec23be6bbe7e; beta.1 preserved independently. Release audit/CRC passed; unused Qt Charts/Virtual Keyboard/QML/Quick/PDF/WebEngine removed, actual bundle inventory and Qt licence texts supplied. MIT retained; public distribution clearance remains outstanding. No public release creation.
- See PACKAGED_ACCEPTANCE_REPORT.md for exact evidence and boundaries, BETA_TESTING.md for practical first use and DEPENDENCY_LICENSING.md for open licensing gate. The managed Git restriction persists; local changes preserved, issue #10 open. Private evaluation candidate only, not complete frozen acceptance or clean-machine verification. No subsequent phase begun.

## Private beta.3 — development handover (31 December 2026)

Baseline main `8f35dc6fbae90a29483eb9a5a91bb84987f6df2e`. This round prioritises
#13/#18 and #19/#21/#22; the managed Git restriction still applies. Source changes
are local, no database migrations and no production or paid-provider operations.

- A: the previous global gate explained the reproduced disabled-click behaviour
  during slow generation; the Qt heartbeat and primary provider were running in
  the focused mock reproduction. Explicitly safe short workers now allow browsing,
  notes and unrelated recruitment actions during primary processing. One primary
  task retains cancellation and progress. Deferred completion protects active
  short operations and modal confirmations. The in-memory Tasks queue is limited
  to deduplicated Quick/Full application review requests, with no automatic paid
  execution; broader task lifecycle/history, generic queuing and exhaustive native
  concurrent-edit/queue/cancellation acceptance remain review items. Not proof against every freeze.
- B: generation binds a readable folder before execution, and automatic validated
  registration publishes identity-linked root editable files. No overwrite of
  previous edits; explicit publication archives previous working bytes. Run-history
  recovery needs no provider and is idempotent. Named working copies are included
  in complete backup/restore. Historical UUID associations are not blindly relocated;
  safe explicit coherent set relocation remains in Settings, and a per-folder
  historical rename/relocation assistant is deferred. General Settings uses the
  preferred application output folder with adjacent Open/Change controls.
- C: Add new dropdown and recruitment table double-click use existing canonical
  transitions and explicit dated submission. Cancel is non-mutating.
- D: individual LinkedIn URL preview via bounded public HTTPS, no redirect/auth
  bypass. Structured JobPosting metadata or manual fallback. Reviewed confirmation,
  canonical deduplication and a labelled persisted observation run. Other sites are
  unsupported by the current strong vacancy identity contract. No live retrieval
  performed. A single-job import counts as the latest recorded run.
- E: prominent imported-score labels clarified; canonical matching protection,
  applicability and numeric values unchanged. Broader interface wording audit and
  before/after review (#17) deferred.
- F: Excel export (#20) deferred: neither openpyxl nor XlsxWriter was installed in
  the project environment. Do not generate a CSV pretending to be XLSX; choose
  a maintained workbook writer and verify safe text/date output in its own round.

Run `packaging/verify_beta3.py` against the actual distribution for native smoke,
loopback processing and screenshots. See PACKAGED_ACCEPTANCE_REPORT.md for results
and remaining acceptance; beta.3 is an unsigned private candidate, not a public
release. Retain the previous verified beta.2 archive independently. Git issues
remain open pending review; do not claim clean main or approved release.

### Beta.3 verification results

Full source regression: 1,141 passed, 3 skipped, 0 failed (366.84 s). Skips:
MiKTeX native synthetic compiler exit 3221226505; Windows sandbox disallows native
symlink and junction creation. Slow-generation source test measured a maximum Qt
heartbeat gap of about 31 ms, with independent application notes and queued review
behaviour verified. Full/Quick and recovery/edit protection/backup are covered by
source Qt and service tests.

Actual PyInstaller release GUI: 6/6 final native smoke checks succeeded, including
startup, 3 logical sizes at 300% display scaling, delayed AI screening navigation
(0.88 s to switch workspaces), actual created/selected canonical application,
declined preflight (no request), delayed Full generation (8 loopback responses),
3 published document versions and named editable documents in the readable folder,
enabled Open CV/cover letter buttons, Settings Change folder and clean shutdown.
Native Quick generation, every independent edit/queue/cancellation path, and external
editor dispatch still require further release-GUI acceptance; the source tests do
not prove all those native interactions. See PACKAGED_ACCEPTANCE_REPORT.md.

Candidate local ZIP: `release/LinkedInJobTool-v0.1.0-beta.3-windows-x64.zip`,
71,181,934 bytes; distribution 152,942,674 bytes; SHA-256
`6d70c01261041627677aefad90666fdf59f5ee0fee759ad798f1b173b589100f`.
Privacy audit and ZIP integrity succeeded. Previous beta.2 checksum verified unchanged.
Build ID `8f35dc6fbae9-dirty`; HEAD and origin/main tracking ref unchanged, .git
read-only. No commit, push, tag or public publication attempted. Screenshots and
logs under ignored `build/beta3-*`; no production files included.

GitHub completion comments were posted successfully on issues #13–#22; no issue
states were changed. For the private candidate, close older programme instances,
open a PowerShell at the repository root and run:

```powershell
# Start using the existing private workspace.
& .\dist\LinkedInJobTool\LinkedInJobTool.exe --workspace "$PWD"
```

Keep the original workspace, canonical database and beta.2 archive intact;
verify the existing backups before using real records. No setup wizard is needed
when the same valid workspace is selected.

## Private Beta.4 — development handover (1 January 2027)

Baseline: clean main / origin/main tracking ref
`50a38464a0b675d8e783c735fcde4d0f8668194a` (Beta.3).
Schema 5 unchanged; no production database, personal configuration, prompt,
evidence or real application files modified. No live LinkedIn or paid requests.

- A (#20): worker-backed genuine .xlsx export via openpyxl 3.1.5 +
  et-xmlfile 2.0.0, canonical application/recruitment projection and recorded
  dates, German/English, optional summary, file replacement confirmation
  and atomic publication. Formula-like text forced to literal cells; excluded
  private fields. Selected table population is frozen on dialogue entry.
- B (#18): extended the existing ReviewQueue with session-only QueuedExecution
  records, ordering, cancellation, terminal history and review actions. The
  primary coordinator stays serial; the independent lane is limited to safe
  short operations. Generation preflight retains an isolated issuing service,
  reserves the identity while storage is locked and compares a newly inspected
  fingerprint (same original plan identity) before using the exact authorised
  plan. Screening/matching use bulk current-state fingerprints and frozen
  eligibility/configuration; queue-scope changes or blocked eligibility do
  not silently expand the original plan. Scraping validates the selected
  search configuration/profile before starting QProcess. Dependent AI after
  queued basic filtering is explicitly reviewed later. A running screening/
  matching panel itself cannot start another same-panel preflight; cross-
  workspace preparation and independent application work remain available.
  Existing Beta.2 perceived freeze was consistent with then-global gating;
  no independent proof of a separate freeze root cause exists.
- C (#17): focused wording pass and contextual, keyboard-accessible help
  buttons across the workspaces and Settings/Prompt Manager; no redesign.
- D (#22): individual UUID-folder preview and copy/verify activation with
  the existing maintenance journal, new private database copy and original
  storage retained. The immutable document-reservation directory alias is
  validated and preserved in complete backup/restoration. No schema change
  or automatic merge/import; recovery of saved outputs needs no new AI.
- E: new private Beta.4 build and release metadata. See
  PACKAGED_ACCEPTANCE_REPORT.md for actual native release checks and limits,
  and RELEASE_NOTES_beta.4.md for practical changes.

Final Beta.4 regression: 1,156 passed, 3 skipped (existing native compiler,
symlink and junction restrictions), zero failed. Native actual executable
Excel and both queue scenarios, document publication and clean queue-case
shutdown passed at 300% scaling. Native full conversion/complete-backup
interaction remains unverified; source conversion/recovery/backup/restore
regressions passed. The private release archive and SHA-256 are in the
acceptance report; the managed Git restriction keeps changes local.
