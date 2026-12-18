# CODEX Handoff

_Reviewed: 2026-12-17_

## Current state

The checkout was `main` at `151bb90` before this Step 1 change (`origin/main` at inspection); the working tree was clean at task start. Phase 1 provides a PySide6 shell, readiness summary, canonical SQLite store, basic job table, staged legacy import, backup/restore, and QThread execution for database/file operations.

Phase 2 Step 1 adds backend-only progress/cancellation contracts and a canonical SQLite job repository. No original user database was accessed. No legacy workflow, UI, prompt, schema, or personal-data changes were made.

## Backend execution map (verified source behavior)

| Workflow | Start, inputs and outputs | Data/storage | Progress, errors and integration status |
|---|---|---|---|
| Launcher/orchestration | `Find_jobs.py:main()` is an input-driven terminal menu. `run_script()` starts scripts with `subprocess.run([sys.executable, ...])`; `run_all()` runs scrape → filter → match sequentially and stops on a nonzero return. | Child scripts inherit project cwd/interpreter; no canonical DB abstraction passed in. | Terminal output and child return code only. Suitable as a temporary process boundary, but child operations still target the legacy databases, so directly launching it from the Phase 1 GUI would not integrate canonical data. Preserve this workflow. |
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
4. **Filtering service.** Extract rule and AI orchestration from `Filter.py`; inject OpenAI client/config/prompts/repository; remove console-only control flow from service but retain CLI wrapper. Add canonical screening history/current summary mapping, mock API tests, status/error tests. Acceptance: a clicked/queued screening job creates reproducible run records without old DB synchronization.
5. **Matching service.** Extract `matching.py` orchestration; inject client/profile/prompt/repository and retain CLI entry point. Store every successful/failed run with input job version and available model/prompt provenance. Test invalid JSON/scores, timeout and retry behavior with fake client.
6. **Job database experience.** Replace the Phase 1 basic table with details/search/filter/sort and screening/matching history from canonical repositories; add archive/notes actions only where implemented and tested. Acceptance based on fixture DB and responsive queries.
7. **Application generation integration.** Separate `build_application` into UI-independent inputs and stage runner; replace Tkinter with PySide6 dialogs in UI, preserve quick/full/finalise. Register each document version and event only after successful file creation. Test file outputs with a fake OpenAI client; never mark generated as submitted.
8. **Application tracking and analytics.** Build on applications/events/documents schema; manual applications, lifecycle actions, and correctly denominated analytics. Test history survives job edits/archive and small denominators are shown honestly.

Each stage retains the terminal workflow until parity and acceptance. No phase should execute live LinkedIn/API operations in ordinary tests. Before stages 3–5 write canonical data, review missing-field/schema evolution against the data model and add a non-destructive schema migration rather than reusing legacy SQL.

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
