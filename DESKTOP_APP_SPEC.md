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

1. **Dashboard:** initial workspace with reporting-period discovery, usable matches and actual submissions; current active applications, independent processing queues, recruitment attention and latest recorded activity. Clickable drill-downs never initiate work. The common task controls remain available; see Alpha round 5A for metric definitions.
2. **Find jobs:** separate Scraping, Filtering and Matching secondary tabs; run selected searches, local basic filtering, AI screening or the combined filtering sequence. Display screening readiness, active-vacancy counts, execution modes, selection scope, advisory AI preflight, progress, issues, and latest run summaries. Respect rate limits and provide a stop action when the underlying operation can stop safely.
3. **Job Database:** searchable/sortable/filterable canonical vacancy table showing effective screening status, latest screening outcome, matching eligibility, matching score/level/status/freshness and archived vacancies. Filter by minimum numeric matching score and matching status. Multi-select canonical vacancy IDs for Filtering or Matching. Detail and history views distinguish effective decisions, imported and historical scores, preserved assessments, failures and superseded responses. Preserve original source URL and collected data. Notes and application history expand in their respective stages.
4. **Matching (within Find jobs):** compact overview metrics, searchable and sortable vacancy table with explicit score, level, assessment status, origin, freshness and readiness filters; default descending numeric score with missing scores distinct from zero. Review original strengths, skill gaps, rationale, date, provenance and on-demand assessment history. The resizable review pane can be hidden for table-focused review. Navigate between Matching, Job Database and Filtering while preserving the explicit vacancy selection. Evidence, preflight, confirmation, progress, issues and retained run summaries are available in the workspace.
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

### Application domain (approved Phase 6B)

Recruitment status, document readiness and generation status are independent. `Archived` is a visibility property rather than a recruitment outcome. `Ready to submit` is an optional user-selected state, not inferred from document approval. Submission is a dedicated action recording the actual date (date-only precision is valid), recorded timestamp, optional explicitly selected matching assessment and document versions. A historically confirmed submission with an unknown date is representable without fabricating a date. Subsequent recruitment actions preserve submission information; explicit corrections retain the previous values and reason. No response is user-recorded rather than automatically inferred; a later response can return the application to active recruitment. Multiple interviews and assessments, direct offers/rejections and retrospective registration are supported. A false submission can be explicitly reversed without erasing its event history.

Canonical/manual and repeated applications have independent storage identities. A linked application's snapshot preserves available company, title, source URL, location, country, description, original job identity and verified current version if available. The snapshot is independent of later vacancy updates or removal. Matching remains advisory; explicit preparation and submission snapshots retain original score/level, origin, assessment date, provenance and applicability/freshness, independently of the underlying assessment row. An older submission must not automatically inherit a newer assessment. Tracking requires neither screening acceptance nor matching, API credentials, generated documents or compilation.

Schema version 5 extends the three existing application tables and adds durable generation-run, stage-attempt and historical import-ledger tables. Legacy values and original timestamps remain intact; authoritative event and document dates are nullable, with explicit precision and separate registration timestamps. Versions and approvals refer to specific content hashes and source/parent/run/stage identities; registered successful documents are not replaced. Pending publication, successful registration, failure, historical and unverified metadata remain distinguishable; these records do not establish the presence or safety of a real file until the later document service verifies it. Generation history retains immutable plan/provenance metadata, request accounting including unknown usage, stage attempts, and artifact references (not full candidate documents or response bodies). Terminal runs and stages cannot be silently reopened; deliberate continuation uses a linked run and separately records compatible reused output.

Version 4 upgrades require a validated standalone SQLite backup, transactional schema/data checks and safe rollback. Restoring version 4 uses a staged copy that is upgraded and validated before replacement; current-version restores remain supported. Unsupported future versions are rejected. SQLite journal data is checkpointed rather than manually discarded during replacement. Database backups exclude linked document contents. Real file reconciliation and orphan recovery, material/prompt validation, request sequencing, resumability and safe compilation are later Phase 6 work. The startup upgrade runs under the global task gate in a background worker; Phase 6B introduces no Applications UI or live provider operation.

### Application materials and generation preparation (Phase 6C)

The Qt-independent preparation services use the immutable Phase 6B vacancy snapshot, including manual applications. Missing title, employer or description prevents full/quick generation preparation but not application tracking. A caller-supplied newer canonical snapshot may be compared without changing the saved context. Matching remains optional advisory analysis from the explicitly associated assessment, never candidate evidence; current, outdated, historical, imported and unknown applicability/freshness are distinguishable as recorded at selection. No score threshold or paid reassessment is required. The selected attempt may enrich the compact matching snapshot with advisory prose; it must not be silently replaced by a newer attempt.

The actual Master CV is primary factual evidence. Additional factual evidence (including the transferable-skills bank, compact Candidate Profile or explicitly vetted historical letters) is opt-in. Search Preferences, applicant guidance and feedback are separate non-factual roles. Historical references are deliberately selected for P05 style analysis and are not given to P02 unless separately vetted as factual supplementary material. No unselected files are read. The loader handles UTF-8/BOM and normalises line endings without trimming meaningful LaTeX whitespace. Each text source is bounded to 1 MiB, selected materials to 8 MiB, additional selected files to 64 and flat historical archive discovery to 256 entries. A character-count warning is not an estimated token count. Known example paths/content/fingerprints and marked example/placeholder files are excluded, duplicates are excluded within the relevant role, and arbitrary unknown fictional claims cannot be detected deterministically. Explicitly selected drafts are allowed; unselected files, auxiliaries and marked examples are not used.

P01–P10 have explicit labelled-input contracts and JSON-object or complete-LaTeX output categories. Local overrides in Git-ignored `prompts/application_pipeline/` take precedence per exact bundled filename; fallback to `examples/application_pipeline/` occurs only if that local override is absent. JSON and LaTeX braces remain literal. An optional reserved `[[input:role]]` reference may point to a separate JSON data role; unavailable required runtime artifacts are not configuration failures. Trusted instructions are distinct from untrusted vacancy, evidence and artifact data. Full/quick/finalisation stage lists remain unchanged; P05/P06 fallback artifacts and stage-skipping policy are for Phase 6D.1. No strict AI response parsing or provider execution occurs in 6C.

Template inspection supports the established article-based CV/letter, including recipient, job and body fields, and a compatible letter-class cover template. It verifies literal document boundaries, grouping/environments, package declarations, the P04 one-argument red revision macro and reports missing literal asset references. A missing macro is prepared in memory with colour support only when necessary; incompatible definitions block preparation, and original file bytes never change. Structural checks are not TeX expansion, safety evaluation or compilation verification. P10 requires a deliberately selected annotated source and apparent body comments or explicit editing guidance, with actual annotation interpretation reserved for later stages.

Operation-specific local readiness distinguishes full, quick, annotated finalisation and material/template inspection from paid readiness. OpenAI configuration reuses environment-over-project-dotenv resolution, optional explicit model selection, bounded settings and lazy credentials; no model substitution, connection verification, mandatory compiler or client construction during preparation. Immutable snapshots retain exact normalised/prepared private inputs in memory. Compact provenance manifests compatible with schema 5 preserve original, normalised and prepared hashes, role-specific dimensions, prompt identities/versions, configuration hash and safe logical source identities. Stage dependency manifests include only consumed material values, prompt instructions, response-affecting configuration, contract and explicitly supplied upstream artifact identities/content hashes. Retry timing and credentials are not content dependencies. Hashes alone cannot reproduce exact inputs. The future recovery layer must retain privately stored execution inputs under an approved retention policy. Pure path planning uses the existing application storage key, a sanitised readable label and run identity, with Windows length and containment/alias checks; publication and race-safe filesystem enforcement belong to Phase 6E. No schema or lifecycle change, file creation, GUI work, API request, compilation or generation execution is introduced.

### Application generation execution (Phase 6D.1)

Generation is a sequential, Qt-independent workflow against the stored application snapshot. Full mode executes P01, P02, P05, P06, P03, P04, P07, P08, P09, with P05 paid only for deliberately selected style references and P06 paid only for meaningful feedback. Otherwise these stages produce deterministic schema-valid local profiles recording no analysis. Full mode therefore requires seven to nine logical requests; quick mode executes only P01, P02, P03, P04 and P07 as paid stages and installs local P05/P06 profiles before P03. P10 independently finalises a selected annotated letter and requires one paid request; it needs neither a Master CV, matching result nor vacancy description. P08 critiques both documents but P09 revises only the letter. The CV is not automatically revised following critique. Explicit applicant guidance remains available in both full and quick modes.

Read-only preflight inspects the Phase 6C materials, prompts, template, vacancy, selected advisory matching context, configuration and credential presence. It produces a frozen plan when ready, with stage order, origin, dependencies, response contract versions, model, request settings, exact logical request count and maximum invocations (logical requests multiplied by configured attempts). It does not resolve a credential for provider use, construct a client, create output folders, record a run, or estimate cost. The caller must display the reviewed scope and explicitly authorise that exact plan; declining is the default. Authorisation is single-use, tied to the latest reviewed plan in the engine instance. Execution never silently re-reads or expands selected materials. A missing, archived, altered-identity or materially changed stored application invalidates the plan; unrelated recruitment notes and newer canonical vacancy versions do not. P10 guards only application availability/identity because vacancy and matching are not inputs. When matching is enabled, changes to the deliberately selected assessment invalidate the plan; when disabled, they do not. Guards are checked before requests and before returning results, without holding database transactions across provider calls.

Response contracts are separately versioned (currently v1 per stage) and included in stage provenance. P01/P02/P03/P05/P06/P08 use closed nested strict JSON schemas based on the actual prompt contracts, rejecting invalid structures, duplicate keys, non-finite numbers, invalid Unicode and unrecognised factual/style source references. P04/P07/P09/P10 require complete template-compatible LaTeX, balanced literal grouping and environments, resolved known placeholders and no extraneous wrappers; CV revisions retain the one-argument red macro and colour package. Structural validation rejects detectable unexpected commands/assets but is not a TeX sandbox, factual verification, or proof of compilation. Preserve P07's 300–400-word guidance as advisory, and flag marking, annotation resolution, format and content for human review. Validated artifacts remain in memory, not published or approved.

The engine uses the shared OpenAI Responses transport, lazy credential resolution, one client per execution, no SDK retries, `store=False`, disabled truncation, explicit model and bounded timeout. Only transient failures are retried within the configured maximum and bounded provider guidance. Cancellation is cooperative: an in-flight response may settle, be accounted for and be validated, but no subsequent request starts. A changed application context makes the result no longer applicable while retaining received usage and validated content. Local failures, logical starts, provider invocations, potentially sent requests, received responses, validation and in-memory artifacts are distinct; unknown token counts remain unknown. Earlier validated artifacts survive later errors, cancellation and progress callback failure. Progress and terminal results expose sanitised typed metadata with no raw private content in routine diagnostics. Generation never modifies recruitment status, marks documents approved, or submits applications.

Phase 6D.1 does not persist generation runs or artifacts, compile, resume, create output paths, or expose a desktop generation UI. Its plan, dependency, result and accounting metadata are compatible with Phase 6B schema v5; Phase 6D.2 must add durable private input/artifact storage, recoverable publication, safe request checkpoints and compatible reuse before marking any stage as durably successful. External editing and safe compilation belong to Phase 6E and desktop integration to Phase 6F.

### Durable application generation and recovery (Phase 6D.2)

The supported future desktop generation entry point is the durable application-generation service around the existing authorised engine; in-memory execution remains for isolated tests. Preflight and resume inspection are read-only. A confirmed immutable plan binds the storage root, application identity, exact inputs, stage sequence, reused artifact identities, source run, response contracts, invocation ceiling and previous uncertain-expenditure warning. Fresh, original-frozen resume and current-input regeneration remain distinct; zero-paid plans require no provider or credential and still require explicit authorisation for new durable records. No extra paid stage may be silently substituted for a failed reuse.

Use the existing Git-ignored `Applications/` root by default (or an explicitly configured external private root). A managed directory owns the stable application storage key through an identity marker; `runs/<run-uuid>/` contains `manifest.json`, exact versioned `inputs.json`, immutable `Pxx.json` or `Pxx.tex` outputs, and per-stage publication-intent metadata/staging files. Human-readable directory labels are cosmetic; unknown folders, case collisions, aliases, traversal, reserved names, reparse points, unexpected file types and excessive path length are rejected rather than adopted. Root identity and manifest/snapshot hashes are anchored to canonical run metadata. Existing successful files are never overwritten. The Windows file account is trusted; checks are not a complete defence against a hostile process racing with the same account privileges, and ordinary local files are not encrypted by the app. Retention is indefinite by default, with no automatic deletion, backup, or upload.

Schema v5 remains authoritative. Durable run creation follows explicit confirmation and applicability/storage checks; a planned record is created before private input publication, and becomes running only after verification. Dedicated checkpoints, not optional presentation callbacks, persist stage creation, request start and response settlement before additional paid work. Append-only request events in existing stage accounting distinguish a checkpoint that may not have reached the provider, actual adapter return, potentially sent/received requests, reported token usage and final validation. Unknown expenditure stays unknown; immutable settled usage prefixes cannot be rewritten. An interrupted request does not get automatically resent. Validated artifact content is flushed to exclusive staging, verified, and its private publication intent hash recorded in the existing stage ledger; no-overwrite publication and verification precede success settlement. An interruption between filesystem and SQLite commits remains recoverable through the explicit intent rather than claiming atomic distributed publication. Context changes or cancellation stop subsequent paid work but preserve completed responses/artifacts and usage. Recruitment, user approval and submission remain independent.

Recovery inspection checks managed root/application identity, run/stage ownership, snapshot and artifact hashes, unresolved request checkpoints, staging/publication records and orphaned directories without repairing them or constructing a provider. Explicit reconciliation takes the local execution ownership lock, verifies anchored intent and content before publishing/settling recoverable outputs, and settles abandoned runs as interrupted; incompatible, missing or externally changed artifacts remain on disk and cannot be trusted for reuse. Repeat reconciliation must not duplicate usage or history. The same configured root has one OS-released local owner; future desktop integration uses the global TaskCoordinator as well. Database-only backup/restore does not include private snapshots/artifacts, and restored identities or roots must not be automatically associated with historical folders.

Resume creates a new linked durable run. Select reusable artifacts deterministically from the specified source and its linked ancestors, requiring original same-application run/stage lineage, valid immutable output, current validation/response and fallback contracts, and exact stage-specific direct material, prompt, provider configuration and upstream artifact fingerprints. Keep source identities and historical usage; the new run records explicit `reused` attempts with zero new usage. Changed inputs invalidate affected consuming stages and their dependants, not independent ones; retry-only settings do not affect response compatibility. Regeneration creates new artifact IDs even for identical content, conservatively invalidating affected downstream dependencies. Revalidate exact selected reuse and retained inputs before execution and at reuse; any discrepancy blocks without increasing the confirmed paid ceiling. Stage outputs and their verified references are exposed for Phase 6E registration, not automatically registered as user-facing document versions, compiled, approved or submitted.

### Application document management and compilation (Phase 6E)

Generation artifacts are immutable execution outputs; user-facing application documents are separate canonical version records, registered explicitly from verified P04/P07/P09/P10 artifacts, with original run/stage provenance and hash. Quick P07 doubles as the review-ready letter without duplicate document records. Independently verified terminal partial outputs can be registered, but never represent a completed package. JSON analyses and P08 critique remain generation artifacts. Reused artifact registration is idempotent and does not recount AI usage. Registration, manual editing, compilation and approval never submit or alter recruitment status.

Schema v5 remains authoritative. Managed relative document references are bound to the application storage identity and configured root, with canonical content hashes and compact provenance; document contents stay private under the same ignored application root. Document reservations, exclusive staging, verified no-replace publication and settlement are separated by short transactions. Recoverable staged/published bytes can be explicitly reconciled against reservations; conflicts or ambiguous orphan directories are preserved for review. A historical import deliberately selects a source and application/type, copies exact bounded bytes, and atomically records its association in the import ledger; unknown dates and origin remain unknown. No inference of submission from documents or timestamps.

Independent managed working copies preserve identity, source document/hash, creation time and exact changed bytes across restarts. Opening for editing targets the working copy only. Register edited or annotated LaTeX explicitly as a new immutable version; unchanged content does not create duplicates. Preserve comments and revision markup, distinguish macro definitions from actual visible uses, and report likely editorial annotations rather than deleting them. P10 preparation selects an owned registered annotated cover-letter version; exact source identity/hash is included in the frozen generation plan. If the file changes before execution, require a new review or explicit confirmation to use the already frozen content. The new finalised version links to its annotated source; older direct-file P10 executions may lack that canonical source association and must be identified, never fabricated.

Optional local compilation uses a selected verified registered TeX version, a separate private working directory, a directly configured trusted MiKTeX pdfLaTeX executable, bounded passes/time/output, shell escape and automatic package installation disabled, and a credential-free controlled environment. No arbitrary commands, external assets or automatic package/network fetches; conservative self-contained source allowlist, explicit safety acknowledgement and bounded subprocess termination. Best-effort native Windows job containment covers owned descendants where permitted. These restrictions are not a complete filesystem sandbox; unsupported source/compiler requirements are reported, not silently rewritten. PDF structural verification is bounded and conservative, not full rendering or malware detection. Successful PDF versions link the exact TeX source/hash, compiler executable fingerprint and settings; no previous PDF or approval is overwritten. Retained raw compiler outputs are private. Newer TeX versions do not inherit an older source's PDF.

Document listing is metadata-only; explicit integrity inspection distinguishes verified, missing, modified, pending, failed, unverified historical or unsafe/unsupported records. Approval requires explicit confirmation, verified bytes and acknowledgement of relevant review warnings; approval is version-specific, not proof of factual accuracy or submission. Historical submission references are retained exactly. The Phase 6F workspace must invoke these Qt-independent services in the established task coordinator/background workers; it must not reproduce business logic or block the GUI. A complete coordinated private-storage backup/restore and automatic root relocation are deferred.

### AI screening and expenditure

Only active vacancies with a successful deterministic pass for their current reliable version and active rule fingerprint are eligible for AI screening. The default pending mode processes vacancies awaiting an AI decision; an applicable existing acceptance or rejection is preserved even if the AI configuration has changed. Explicit outdated-assessment mode re-screens effective AI decisions with different or missing prompt/model/provider provenance. Explicit force mode re-screens all selected deterministically eligible vacancies. All modes respect current deterministic exclusions. Provide an advisory no-request preflight, an optional maximum number of logical assessments, separate request/retry counts, and reported token usage (including partial or unavailable usage). Monetary estimates remain unknown unless supported by reliable pricing. Use sequential requests, bounded retries, finite configured SDK timeouts and cooperative cancellation. If a vacancy version or eligibility changes while a request is in flight, store its assessment and usage in history without superseding the newer decision. Failed re-screening preserves an applicable successful decision. The desktop must distinguish completed, cancelled, request-limited and failed runs, including available usage if persistence fails.

Desktop AI and full filtering require explicit confirmation of the planned assessments and expenditure controls before constructing the authenticated provider. Full filtering first runs local deterministic evaluation, presents its results, then performs advisory AI preflight and requests confirmation. Cancellation, configuration failure, no planned assessments or declining confirmation retain completed local results. The preflight freezes selected canonical IDs, the active database, rule and AI configuration snapshots, execution mode and logical limit. AI rechecks eligibility at execution; configuration changes require a new preflight or explicitly identified reuse of the stored immutable snapshot. The single task gate covers the sequence and confirmation, with no conflicting import, restore, activation or scraping. Refresh data asynchronously and retain useful summaries and history; the user can navigate safely during background work.

### Matching assessments and expenditure

General matching eligibility follows authoritative current-version AI acceptance for an active vacancy. Paid matching additionally requires verified vacancy-version provenance, a current successful deterministic pass against the active rules, required vacancy content and validated matching evidence/configuration provenance. Changing rules blocks paid matching until evaluated and retains existing applicable scores. Successful native matching results are append-only and use the existing five-field matching response with integer scores 0–100 and the six approved levels. The service derives effective state from matching history. Failed, skipped and superseded attempts preserve prior applicable success. Evidence, instruction and configuration freshness are separate from applicability. Archived or rejected vacancies retain inspectable history, and a restored or reaccepted vacancy may reuse an applicable native assessment for its verified current version.

Historical imported matching scores and explanations remain inspectable with their original values and unverified provenance. Pending matching excludes vacancies with an applicable imported-only assessment and preserves applicable native assessments even when their provenance is outdated. An imported assessment proven to belong to materially different historical vacancy content does not block Pending. Outdated mode selects only applicable native assessments with known outdated evidence, instructions or configuration. Force deliberately reassesses any scoped ready vacancy, including imported-only assessments. All modes respect paid readiness and the established preflight, confirmation, assessment limits and request accounting controls. Matching preflight freezes selected IDs, the eligible candidate population, the prepared configuration and rule fingerprint, and the maximum logical assessments and provider invocations. Execution rechecks authoritative state before each request and persists late responses and available usage in history with their original fingerprints. Candidate evidence remains in local source files; assessments store compact manifests and fingerprints, with no persistent full evidence snapshots. Application history is independent of matching eligibility.

Matching requires a structurally valid actual candidate profile at `prompts/Candidate_Profile.txt` or an explicitly configured path. The default request uses this compact profile. Recognised fictional examples, unmodified example copies and explicitly marked templates block matching. Supplementary `My_Profile/Master_CV.tex` and `My_Profile/Transferable_Skills_Evidence_Bank.txt` are optional and included only by explicit selection. An enabled source must be readable and valid. Disabled sources and unrelated application documents do not affect matching readiness or freshness. Personal matching instructions at `prompts/02_Matching_prompt.txt` take precedence, with a clearly identified bundled prompt fallback when the personal prompt is absent. Applicant guidance can be explicitly supplied as text or through the existing optional `prompts/Applicant_comments.txt` path. Search preferences remain separate from matching.

Freeze evidence and configuration once per matching run. Prepare trusted instructions using the existing matching template and provide candidate evidence, vacancy fields and optional guidance as separate structured JSON data. Store independent evidence, instruction and response-affecting configuration fingerprints with compact source manifests. Credential presence is an unverified local readiness indication. Configuration inspection and request preparation work without contacting the provider. Show included source counts, character counts and relevant privacy/size warnings during preflight. Evidence is never silently truncated, and suitability claims require supplied factual evidence.

Desktop matching presents general AI-screening eligibility and local paid readiness separately from credential presence. Missing or invalid configuration leaves existing scores and history available. Native effective results take precedence, with explicitly labelled imported and historical fallback assessments and a separate latest-attempt status. Display original imported scores and levels, including inconsistent historical combinations. Use plain-text assessment and provenance rendering, and load complete history only for an explicitly requested vacancy. Job Database and Matching share the same assessment-selection read model.

Execution requires a background read-only preflight for all active vacancies or explicit selected canonical IDs, with a validated logical assessment limit or an explicit unlimited choice. Visible filtered rows do not implicitly define paid scope. Confirm the frozen scope, mode, evidence, configuration, exclusion counts, planned logical assessments and maximum provider invocations in a scrollable dialog defaulting to Decline. The confirmed snapshot may be reused after external file changes as explicitly disclosed by the confirmation. Changes to desktop options or database invalidate a stored plan. Require credentials before paid execution and reuse the global task gate through confirmation and execution. Report processed vacancy outcomes, local pre-request failures, logical starts, provider invocations, actual or potentially sent requests, responses received, validated responses and persisted attempts separately. Report partial and unknown token coverage and distinguish limit-excluded from other unprocessed vacancies. Cancellation is cooperative and preserves returned assessments and usage. Monetary expenditure remains unknown.

Equivalent, ledger-backed import observations may share one material vacancy version. Previously imported versions may be recognised as a contiguous equivalent sequence using verified source identity, material content and source provenance; retain original versions and assessment associations. Material changes, uncertain provenance and intervening rejection prevent historical acceptance from being resurrected. Imported acceptance still requires an actual current deterministic evaluation before paid matching.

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


## Phase 6F implementation notes — Applications workspace

The Applications tab is the desktop presentation of the Phase 6B–6E canonical application services. It uses a metadata-only filtered/sortable application table, collapsible resizable review area, and Overview, Preparation, Documents, Tracking and Run history tabs. Creation from a vacancy reviews the exact snapshot and can deliberately reuse/open an existing record or create a separate application. Manual applications remain independent of vacancies, matching and AI readiness.

All durable generation, filesystem operations, selected-record detail and metadata read models are routed through the existing global QThread task gate. Confirmation defaults to decline, uses a frozen plan, and distinguishes provider work from local-only linked reuse. Selecting a different record or changing preparation inputs invalidates the prior review. Changing a selected annotation or resume source also invalidates its review. Modal follow-up decisions retain the global task gate, and same-path database replacement invalidates the prior database generation, pending selections, review state, service instances and application-specific drafts after an explicit unsaved-notes decision. Selected-application run counts derive from canonical stage-attempt metadata, not assumed fields in a run summary; missing or uncertain usage is not reported as zero. Approval warnings are rechecked against the explicitly reviewed warning set before version-specific approval. Generation, registration, approval, compilation and recruitment status are independent. Registered documents and historical references are not overwritten.

The workspace does not implement full Dashboard/Analytics, Settings, Prompt Manager, automated submission, or coordinated database-plus-storage backup. The consolidated application status counts use canonical metadata; unsettled latest runs are not inferred to be interrupted without recovery inspection. Editor and compiler choices can be saved only in ignored local configuration. Recovery and historical import are explicit. Schema remains v5. Native TeX availability and live AI compatibility require separate authorised verification.

## Phase 7A implementation notes — canonical Analytics backend

The read-only Qt-independent Analytics service derives statistics from schema 5
within a consistent short-lived read transaction. See [ANALYTICS_METRICS.md](ANALYTICS_METRICS.md)
for authoritative metric IDs, population definitions, date attribution, scope,
sample-size/unknown-data rules, conversion denominators, effective correction
policy and Phase 7B API. Current inventories, historical execution/activity,
and dated submission cohorts are distinct. Matching at submission uses the
exact retained assessment, not the current vacancy match; generation, document
approval and recruitment remain separate. Daily/weekly/monthly/quarterly/yearly
time series use real dates, and provider usage retains missing/partial coverage.
No schema migration, new index, provider invocation, private file access or GUI
changes. Phase 7B will add the desktop Analytics and Dashboard surfaces using
background execution and database-generation invalidation. It must not imply
predictive significance, perfectly reconstructible historical state or complete
old/imported AI accounting.

## Phase 7A.1 - practical first-use release

Prioritise the existing Windows desktop workflow with the local virtual
environment and private configuration. The Job Database adds local-calendar
first-discovery presets, sortable discovery dates, matched-only review and
explicit-submission exclusion. Existing import, confirmation, immutable
document and external-editor workflows remain authoritative. No new schema
migration or coordinated backup mechanism is introduced.

Phase 7B Analytics/Dashboard, Settings/Prompt Manager redesign, packaging and
extended onboarding remain deferred. Also defer job-description export into
application folders and any accompanying folder redesign; neither is necessary
for first use.

## Alpha development round 1 - navigation and vacancy review

The three implemented main workspaces are Find jobs (Scraping, Filtering,
Matching), Job Database and Applications. The existing Matching instance is
reparented, with selected canonical IDs carried across navigation and refresh;
the existing task gate, replacement generation and paid confirmations remain.
The Database menu opens the active database's parent directory using the local
desktop association, as well as retaining its existing four operations.

Job Database defaults to Title, Company, Scraped date (first discovery in local
calendar days), Stage, Match score and Location. Optional columns remain
available; drag headers to reorder, resize, or use Columns > Reset columns.
The versioned UI-only preferences are stored alongside the active database
as an ignored .columns.ini file. Invalid settings revert to defaults.
Reset filters restores the default active-vacancy scope, empty search, Any
score, All dates, any matching status, any stage and unchecked Hide submitted,
in one local render. Opening selected links accepts absolute HTTP(S) URLs with
a host and no embedded credentials, deduplicates and reports skipped/failed
links, and asks before opening more than five unique links. No application
state is changed.

Stage is a bulk-derived presentation, not a stored status. An explicit linked
submission (including an archived application attempt) takes precedence,
followed by current basic/AI rejection. A current, eligible native match with
current screening and no known unsuccessful latest attempt is Matched;
unverified imports, historical scores and review-required scores are labelled
separately. Known outdated/unsuccessful screening or unavailable current
assessments are review states rather than successful advancement. The normal
Scraped, Filtered and AI screened labels reflect effective decisions. Details
retain screening and matching provenance, description and application history.

No change to canonical schema, paid scopes or other deferred alpha issues,
Analytics, Settings or packaging.


## Alpha development round 2 - processing scopes and simpler execution

This section supersedes the earlier desktop Pending/changed-job workflow and
manual preflight interaction. Filtering and Matching share four independent
population scopes: All unprocessed jobs (default), Last scraping run, Scraped
since a date, and Selected jobs only. Their processing modes remain separate.
The latest persisted scraping run is selected by recorded start time, with
distinct active canonical IDs from its observations; its date, status
(including incomplete searches) and candidate count are displayed. An
empty or absent run, including failure or cancellation, never falls back
to all vacancies. Date scopes include the selected local calendar day of
first discovery, exclude unknown dates, and use the same date interpretation
as Job Database. Empty explicit selection stays empty, including navigation
from Matching to Filtering.

Ordinary basic filtering skips previous successful basic evaluations;
ordinary AI screening and matching additionally preserve previous successful
assessments across vacancy versions, including imported historical decisions
and scores. An unsuccessful attempt without a prior successful assessment
can still be retried. Current applicability, deterministic rule fingerprints,
native matching provenance and the existing canonical eligibility/guard
contracts remain authoritative. Previously assessed vacancies with stale
or historical results are available for deliberate review. The existing
outdated and force modes are accessible only via collapsed Advanced options;
changing back to the routine view resets the mode. No reassessment choice or
authorisation is persisted across launches.

Basic filtering is local. Run AI screening and Run matching automatically
prepare a read-only background plan, with an optional manual preview in
Advanced options. The view and paid confirmation report the scoped population,
eligible/planned counts, provider/model, warnings, limits and maximum attempts.
Empty, invalid, cancelled or declined plans make no paid requests. Advanced
re-evaluation additionally requires a separate default-No confirmation
identifying the assessment type, scope, potential extra requests and retained
history; basic force has a separate zero-AI-request warning. Authorisation is
one-use, bound to the reviewed plan; scope, selection, configuration and
database-generation changes invalidate it. Configuration fingerprints are
rechecked in the worker before execution, so changes on disk after review
require a new plan rather than using stale inputs. Once started, the approved
snapshot remains frozen. Canonical eligibility and version guards are rechecked
before provider invocations, and the AI screening plan now also freezes the
eligible request population and caps logical assessments to its planned count.

Run both resolves the vacancy population before basic filtering and reuses
those exact IDs for automatic AI preflight. Declining the paid stage retains
completed local work and explicitly reports that AI screening was not run.
No schema migration, prompt changes, provider changes or production-data
changes. All other alpha issues and Phase 7B remain deferred.

## Alpha development round 3 - readiness and configuration organisation

The main heading has a compact, keyboard-accessible readiness button with a
coloured dot and text: **Setup incomplete** (red), **Files ready** (amber),
or **Ready** (green). Its details pop-up separates the local database, local
filter rules, LinkedIn scraping, AI screening, matching and application
generation; disabled/optional evidence and external LaTeX tools do not block
the overall status. Local checks are read-only, use the existing configuration
services and run through the global background task coordinator at startup,
after relevant operations/configuration refreshes and on explicit refresh.
They do not scrape, submit, invoke providers or issue paid test requests.

Only a protocol-validated real scraping run with completed searches, or a
validated new response from a production provider, is evidence of successful
external compatibility. Successful portions of incomplete runs can verify a
workflow; unsuccessful attempts, invalid responses, reused results and
injected test providers cannot. Authentication, billing and configuration
failures are distinguished from transient failures/cancellation. Each workflow
is independent. Readiness is informational and does not grant execution
authorisation or change eligibility, paid confirmation or task safety.

Private, versioned workspace-readiness.json beside the active database stores
only a workflow's latest sanitised outcome, UTC timestamp and configuration
identity. Relevant provider/model/connection, instructions/evidence or browser/
search configuration changes invalidate the corresponding verification.
Application compatibility covers the active prompt catalogue and default
Master CV/cover template; individual optional materials and generated content
remain subject to each application's normal preparation checks. No credential,
raw response, personal evidence or reusable credential hash is stored. A
process-local credential continuity token is discarded on exit. As of alpha
round 4, unchanged, locally ready configuration retains its last-known green
verification across restart, labelled with its verification date and previous-
session provenance; it is not a new external test. Missing/corrupt metadata
is treated as unverified.
A deleted browser profile requires a fresh sign-in; creation is normally
handled by the existing scraping workflow. Known configuration failures are
shown as red until the configuration changes or real success replaces them.

Filtering provides direct Filter terms (opens the active rules directory,
never executes it), Filter prompt, and Search preferences shortcuts. Matching
provides a compact Open files menu for its prompt, profile and supported
optional CV, skills and applicant-comments sources. The active local/example
resolver is used, example fallback is labelled, and missing/unopenable files
are reported. Optional evidence remains opt-in. No physical files have been
relocated or replaced; application-generation prompts remain separate.

Native Windows investigation reproduced the 20 ms precise-timer warning
during the existing Applications combo-box size-adjustment setters. A
standalone Qt-only test reproduced the fallback starting at combo box 17
when rapidly creating 100 controls and setting the two sizing properties.
The warning did not occur with a small standalone window; observed native
layout, cancellation and task coordination remained functional. This
identifies the internal Qt widget timing path, not an application 20 ms
scraping/task timer. No timer intervals, styling, warning handlers or global
timer policy were changed in production. The underlying Windows timer
allocation failure is environment-dependent and has not been repaired.

No schema migration, private configuration changes, live service calls or
other alpha issues are included.


## Alpha round 4: application folders and recruitment tracking (#8, #9)

Creating a new application from a canonical vacancy in Job Database, Matching
or Applications immediately prepares its private folder and exports the stored
original vacancy snapshot, without generating documents or recording submission.
The folder has a readable `(Company) Job Title` label, Windows-safe Unicode
naming, bounded path lengths and collision suffixes. Its identity marker and
permanent audited SQLite storage association, not the human-readable name,
identify the application. Existing managed folders are retained in place.
The association is reserved before filesystem publication; partial failure
leaves the application record intact and permits explicit retry for that
record. A missing managed folder with existing run/document history requires
recovery, not silent reassignment. Unrelated directories are not adopted.

`Folder parent` selects an existing private parent for future folders, stored
locally in `user_data/application_storage.json`; the established private
`Applications/` root remains the default. Parents inside the repository are
restricted to the ignored `Applications/` tree. Changing the preference does
not move existing applications. Overview offers a prominent Open application
folder button and actions to prepare/export missing files, open the original
job description and open its stored vacancy URL. Historical/manual records
can be prepared deliberately; unassociated legacy generation retains the
original default storage behaviour (prepare explicitly first to choose the
new readable location). The export is UTF-8 `Job_Description.txt` containing
available snapshot metadata and the literal stored description; first discovery
is captured when a new vacancy application is created, not looked up later.
Unknown metadata is omitted, and a missing description is explicitly reported.
Existing exports, including user edits, are never overwritten. Generation,
registration, recovery, external editing and optional compilation continue to
use the same associated private store and existing ownership/integrity checks.
New independent working copies use `CV.tex` or `Cover_Letter.tex` within their
unique working-copy directories; older names and immutable versions remain valid.
Database-only backup/restore excludes private folders; back up every used parent.
An older restored database may lack the association and must not automatically
adopt a readable orphan by its name.

The Applications table foregrounds title, company, actual application date,
recruitment stage, interview round, outcome and matching score. Existing filters
remain, with additional unresolved/presumed-unsuccessful and round filters.
Interview scheduled/completed events accept an explicit round (1 through 999,
so 4+ is supported); the same round is used for rescheduling or completion.
Historical unknown rounds are not inferred from event counts. Corrections
require an explicit original event and reason, preserving the original audit
record. Recruiting activity and submission remain independent of document and
generation readiness.

Review inactive applications is shown when eligible records exist. Eligibility
requires a known actual submission date and unresolved recruitment; two calendar
months are counted from the later of submission and reliable recruitment activity,
with month-end clamping. Unknown activity dates, archived or terminal cases,
explicitly ongoing activity and unsuperseded future appointments are excluded.
Notes, generation, document changes and administrative updates do not restart the
clock. The review lists candidates and activity dates with explicit selectable
confirmation; a transactional recheck protects against changes after review.
Accepted candidates receive an audited No response — presumed unsuccessful
outcome with inference date, policy and last activity, not a fabricated employer
rejection date. No automatic changes occur on launch or refresh. A later actual
response or interview can reopen the case; previous events remain preserved.

Workspace readiness retains last-known green where local prerequisites and saved
configuration identity still agree. The previous successful verification date
and session provenance are explicit. Changed configuration, missing credentials
and known failures still affect readiness. Credential changes detected in the
current process invalidate continuity; replacement of one present credential
by another across a restart cannot be detected without storing a credential
fingerprint, which is deliberately not done. No live compatibility is implied.
The Qt timer policy is unchanged. Schema stays v5; no new migration, analytics,
packaging or unrelated alpha features are included.

## Alpha round 5A - operational Dashboard (#10, part A)

Dashboard is the first and initially selected main workspace. Find jobs (and
its three tabs), Job Database, Applications, Database menu and global task
controls remain unchanged. The reporting period defaults to Last 7 days;
Last 30 days, This month, This year, All time and an inclusive custom calendar
range are available. The period is not stored across launches.

- New vacancies are distinct first discoveries, including archived records
  in the historical period; unknown discovery dates are excluded. Good matches
  are active vacancies discovered within the period with usable scores >=70,
  including separately labelled, protected imported scores and current eligible
  native matches. Outdated, rejected and superseded assessments are excluded.
- Applications submitted counts actual recorded submissions, not preparation,
  including historical/archived attempts. Active applications is a current,
  unarchived unresolved submission inventory. Unknown actual submission dates
  are included in the all-time total only, not plotted or used in dated totals.
  The native submission chart uses actual dates and zero-filled daily, weekly
  or monthly buckets; hovering displays each bucket's count.
- Independent current processing counts follow normal unassessed Round 2
  eligibility, not a historical funnel; review-only assessments and protected
  imports are distinct. Unavailable counts are labelled rather than guessed.
- Current recruitment attention shows actual upcoming unsuperseded interview
  appointments, unsubmitted preparing/ready records, and eligible inactivity
  review cases using Round 4's existing audited progression. No automatic
  recruitment status changes. Recent activity shows the latest eight recorded
  events, distinguishes occurrence from recording date and links to relevant
  entities when available.
- Card and queue drill-downs capture exact canonical IDs; Job Database and
  Applications display an explicit clearable Dashboard population, and queue
  navigation selects those jobs in the normal unassessed scope. Inactivity
  review rechecks the selected cases and retains explicit confirmation.
- Read-only SQLite snapshot and local configuration inspection run as a single
  cancellable background task. Refresh on entry/dirty state, period change or
  explicit Refresh; coalesce changes and defer while other work is active.
  Database-generation and revision guards prevent stale results on replacement
  or period/configuration change. No polling, provider request, schema change
  or new dependency. Detailed Analytics, Settings and packaging remain deferred.

See ANALYTICS_METRICS.md for precise operational dates, conditions and coverage.

## Alpha round 5B - detailed Analytics workspace (#10, part B)

Analytics is the last primary workspace; Dashboard remains the initial view.
Five lazy tabs separate Application activity, Recruitment outcomes, Matching
effectiveness, Scraping and screening, and AI usage. Reports use the existing
Phase 7A read-only canonical statistical projections (UTC calendar attribution)
with additional documented aggregations, without a schema migration.

- Shared reporting periods: Last 7/30/90 days, This month, This year, All time
  (default), and inclusive custom dates; Automatic, Daily, Weekly and Monthly
  aggregation. Current inventory is explicitly independent of period. Filters
  apply only to relevant tabs: exact recorded company/location, current
  recruitment outcome, minimum 30/60-day submission cohort age, score origin
  and range at submission, and the discovery funnel threshold. AI usage uses
  only dates/aggregation. Reset clears filters; preferences are session-only.
- Application activity uses actual submitted attempts, dated weekly/monthly
  averages, cumulative counts, previous comparable period and employer/location
  distributions. Recruitment shows recorded milestones and current outcomes
  separately, corrected explicit interview rounds and observed elapsed times.
  Unknown dates, small samples, no response and unresolved outcomes are labelled.
- Matching compares current usable native and protected imported vacancy
  scores with retained scores at submission, separately. Score-band outcome
  counts/rates use actual scored submissions only. No inferred score, predictive
  probability or automatic threshold recommendation.
- Scraping and screening distinguish unique first discoveries, repeat observations,
  run/attempt counts, native screening decisions and rejection categories, and a
  single discovery cohort funnel through current effective matching and actual
  submissions. Current usable score threshold counts are separate.
- AI usage reports durable logical operations, provider invocations, response
  validation, retries, known tokens and reporting coverage by workflow, model,
  stage and date. Reused stages do not double-count tokens. Missing usage is
  unavailable, not zero. No monetary cost estimation.
- Compact native Qt dark charts have hover counts, expandable definitions and
  supporting read-only tables. Exact population cards and eligible table rows
  can open the existing Job Database or Applications with a clearable Analytics
  snapshot. Aggregate CSV exports require an explicit destination and include
  filter/period/definition metadata. There is no individual-record bulk export.
- One selected-tab report runs in a cancellable background read-only SQLite
  snapshot. Changes coalesce, busy tasks defer refresh, stale/replaced results
  cannot drill down or export; no background polling or paid requests. Settings,
  Prompt Manager, packaging and coordinated backup remain deferred.

See ANALYTICS_METRICS.md for exact populations, coverage and denominator rules.

## Alpha round 6A - Settings and Prompt Manager (#10, part C)

A compact Settings cog in the heading opens a modal, native dark Settings
window while the application is idle. The five existing primary workspaces
remain unchanged. Category sidebar: General, Scraping, Filtering, Matching,
Applications, AI configuration, Prompt Manager and Appearance/preferences.
Readiness details and workflow configuration shortcuts link to the relevant
editors. A modal editor suppresses automatic workspace refresh until closed;
reads and substantive validation/saves use the existing global task gate.
Configuration cannot be saved during a workflow or paid confirmation.

### Configuration inventory and precedence

| Configuration | Active/private path and fallback | Validation and editing |
|---|---|---|
| Search list (required for scraping) | `searches/Search_list.py`, else `examples/searches/Search_list.py` | Existing `(name, country, full HTTP(S) URL)` triples, at least one. Add, edit, duplicate, delete and reorder; full LinkedIn URL retains its supported parameters. No invented enabled field. |
| LinkedIn browser profile | `LINKEDIN_PROFILE_DIR` environment, then project `.env`, then `linkedin_profile/` | Existing resolver, relative to root. Select/open directory; no cookie access or browser launch. |
| Basic filter terms | `filters/Basic_filters.py`, else `examples/filters/Basic_filters.py` | Four ordered phrase/reason lists: title, description, location, company. Safe AST literal parsing in editor; reuse FilterRuleSet and normalisation. Paste multiple terms with optional tab-separated reasons; identify duplicate normalised terms and empty rows. Existing trusted runtime compatibility retained for custom files, which the editor refuses to rewrite. |
| Screening prompt/search preferences | `prompts/01_Filter_prompt.txt`, `prompts/Search_Preferences.txt`; respective `examples/prompts/` fallback | Active source shown; required screening placeholders validated, preference text can be empty. |
| Matching prompt/profile | `prompts/02_Matching_prompt.txt`, `prompts/Candidate_Profile.txt`; respective `examples/prompts/` fallback | Matching placeholder validator, bounded meaningful UTF-8 evidence. Existing evidence validator still excludes fictional profiles, including copied examples. |
| Optional matching evidence/guidance | `My_Profile/Master_CV.tex`, `My_Profile/Transferable_Skills_Evidence_Bank.txt` with matching's existing `defaults/example_profile/` fallback, and `prompts/Applicant_comments.txt` | CV read-only preview/external editing, skills and comments text editor. Explicit session-only CV/skills/guidance selection remains required; file edits never opt in. |
| Application materials | Existing `My_Profile/` Master CV, letter template, skills, feedback, Previous_Cover_Letters paths by default. Optional environment then `.env` path keys `APPLICATION_MASTER_CV`, `APPLICATION_COVER_TEMPLATE`, `APPLICATION_TRANSFERABLE_SKILLS`, `APPLICATION_HISTORICAL_DIRECTORY`, `APPLICATION_FEEDBACK` (blank feedback disables it). | Browse/open actual default material paths; validate newly selected documents/templates and reject known fictional material. LaTeX editing external. Separate default feedback text editor and externally selected path access. Preparation's existing explicit selections take precedence; historical references are not auto-included. |
| P01–P10 | `prompts/application_pipeline/<contract filename>` with per-file `examples/application_pipeline/` fallback | Discover via actual contracts; validate reserved role markers and required roles, preserve ordinary braces/Unicode/LaTeX. Legacy inactive prompts are not listed as active. |
| AI model and request settings | Existing project `.env`, environment overrides, existing defaults; `FILTER_MODEL`, `MATCHING_MODEL`, `APPLICATION_MODEL`. Optional corresponding `*_TIMEOUT_SECONDS`, `*_MAX_ATTEMPTS`, `*_REASONING_EFFORT`, `*_MAX_OUTPUT_TOKENS`, `*_INITIAL_BACKOFF_SECONDS`, `*_MAX_BACKOFF_SECONDS`. | Shared AIRequestSettings validator, application-specific bounds. Current explicit per-run application controls remain supported. Environment-controlled default values shown read-only. Credential presence only; credentials remain externally managed. |
| Applications parent and tools | Existing `user_data/application_storage.json` and `user_data/application_tools.json` | Existing Round 4 parent service (only future folders); existing EditorSettings and CompilerSettings structured arguments and bounds. No compile or launch on save. |
| Interface preferences | Ignored `user_data/interface_preferences.json` (version 1) and existing per-database `.columns.ini` | Opt in to remembering Job Database filters, Dashboard reporting period and Analytics period/filters; restore valid values only, capture on accepted close. No record selections, task authorisations or reassessment modes persisted. Reset includes columns. |

The integrated editors accept supported literal configuration only; no arbitrary
Python is executed by the editor. Preserve untouched source and comments where
practical (comments inside a rewritten list are retained, but can move within
that list). Custom code remains externally editable, not silently replaced.
Prompt Manager has multiline editing, search, counts, source/path, revert draft,
restore shipped default, external open, and selectable private backup history.
Save validates structure, not writing quality or live model compatibility.
Example overrides are created only after explicit confirmation; shipped examples
are never written. No global migration or copy-on-startup.

Safe saves use bounded UTF-8 reads, byte snapshots, newline/BOM preservation,
linked-path refusal, private `user_data/cfg_backups/` timestamped previous-version
copies and same-directory atomic replacement. Detect external changes and offer
reload, cancel or explicitly confirmed overwrite with backup. A failed write
retains the draft. Dotenv edits merge only supported non-secret keys; the private
previous `.env` backup can contain existing credentials and must remain private.
No credential content is displayed or exported by Settings. Settings changes
invalidate the relevant prepared plans and trigger existing local readiness
identity rechecks; unrelated recorded verification is preserved. No automatic
scraping, screening, matching, generation, compilation or submission.
Database schema remains v5. Database relocation, coordinated backup/storage
management, packaging and other deferred work are outside Round 6A.

## Alpha round 6B — coordinated backup, recovery and storage (#10)

Settings adds **Backup & storage**, also reachable from the Database menu. The
existing SQLite-only backup/restore and legacy import remain supported. A distinct
standard unencrypted `.jobtool.zip` v1 archive supports database, configuration,
and complete workspace coverage. See [BACKUP_AND_RECOVERY.md](BACKUP_AND_RECOVERY.md)
for the exact format, privacy, bounds and practical recovery instructions.
Canonical schema stays v5. Backups are made through the global task gate and
SQLite backup API, not copying a live WAL database. Managed roots come from
canonical application associations and validated legacy identity folders, not
the current preferred parent alone. File inventories, hashes, second reads,
database data-version checks, and canonical document/run verification detect
missing or changed data. Incomplete coverage is distinct from corrupt or
unsupported archives; incomplete complete-workspace archives cannot be activated
as complete restores. Optional previous letters require explicit inclusion.
Only supported private configuration and allowlisted non-secret settings are
included. Raw dotenv, credentials, browser authentication, old backups and
readiness metadata are excluded; new Settings dotenv backups retain only
supported non-secret values.

Restoration prepares validated copies into new unused paths and stages supported
configuration replacement with conflict hashes and protective versions. The
existing database remains intact. Stable application keys, folder labels and
original logical root fingerprints are retained in staged canonical associations
(`logical_root_hash` optional metadata, no schema change), keeping immutable
document and generation provenance valid after a physical move. No in-place
rewriting of artefacts or old DB, no merging, no silent folder adoption. Selective
configuration groups are supported; interdependent managed document/database
contents are restored together. External tool executable paths require reselection;
environment-controlled settings and credentials remain local. A private
`user_data/active_database.json` routes the new database after validation; every
workspace uses the same replacement-generation guard and invalidates stale plans.
Existing folders may be relocated as a verified coherent set; changing the
preferred parent for future applications remains independent.

Activation is an individually atomic, journalled roll-forward sequence, not a
multi-file transaction. The private pending record blocks normal workflows on
startup or after failure; explicitly recover a previously authorised plan only
when the staged files and current targets match their expected hashes. External
conflicts require review rather than arbitrary overwrite or deletion. Cancellation
is cooperative during copy/verification, unavailable during activation; workers
report files/bytes and completion. Originals and unadopted staging copies remain
for inspection. Backups/relocations assume one application instance and closed
external writers; cryptographic authenticity/encryption and arbitrary external
folders are not supported. Automatic backup defaults disabled, optionally daily,
weekly or monthly in idle intervals, with a separate conservative auto-only
retention group and failed-attempt throttling. No continuous scheduler, cloud
sync, live provider requests, schema migration or packaging in this round.

## Alpha round 7 — Windows portable beta

The application version is independent of schema 5 and defined once in `jobtool.runtime_paths`. Programme resources resolve from the frozen bundle (source tree in development), private configuration from the selected existing or new private workspace, and the canonical default remains `%LOCALAPPDATA%/LinkedInJobTool/jobtool.sqlite3`. Active database and pending maintenance preferences stay with the original workspace, and application-folder associations are not automatically relocated. First launch selection is explicit; a missing saved workspace or relocated database must not create a replacement. Packaged examples remain read-only defaults; factual example protections still apply.

Windows one-folder distribution has a windowed GUI executable and a separate console-subsystem worker invoked through QProcess redirected JSONL pipes; source mode still uses `-m jobtool.scrape_child`. One machine-wide GUI lock conservatively serialises workspace writers, including different configured databases and shared application roots; a surviving worker blocks restart. Kernel handle cleanup releases stale locks. Original external-process/single-writer maintenance limitations still apply. Startup logging is bounded and content-free. See PORTABLE_WINDOWS.md for build, upgrade, private data and licensing policies.

## Round 7.1 - private beta acceptance corrections

An existing source workspace may contain its built portable programme, but the programme directory and descendants cannot be selected as the private workspace. A GUI-issued transient capability authenticates the scraping worker; standalone or stale worker launches are refused, including with another GUI present. This is cooperative same-machine writer exclusion, not a security boundary against arbitrary same-user code. Accepted application form inputs remain alive long enough to read them after dialog closure. No schema or generation contract changes. The beta.2 distribution excludes unused Qt modules, documents exact binary inventory and retains the private-only redistribution gate.

## Private beta.3 — everyday responsiveness and application output

A primary scraping, filtering, matching or generation task retains its global
progress, cancellation and ownership. Explicitly safe short reads and independent
recruitment/notes writes use a separate short-lived worker while it runs; settings,
backup/restore, configuration and conflicting mutations remain gated. Application
generation is bound to the authorised application ID, not the current selection.
Changing selection does not redirect outputs or completion data. Scraping completion
is shown in the status and scraping details rather than a blocking modal. The Tasks
menu can queue deduplicated Quick/Full generation **reviews** for other applications
in memory; this is not an automatically executing paid queue. Review the next item,
preflight current inputs and confirm payment anew. Closing the programme discards
pending review requests. No concurrent paid operations or automatic authorisation.

New manual and vacancy-linked applications use stable readable `(Company) Job Title`
folders with collision-safe suffixes. Before generation the associated folder is
prepared, rather than relying on an unbound artefact fallback. Verified Quick and
Full outputs are automatically registered; Full uses P04/P09, Quick uses P04/P07.
Incomplete Full runs do not silently substitute P07 for the final cover letter.
Immutable document versions remain canonical. Root `CV.tex` and `Cover_Letter.tex`
are editable identity-linked working copies; they are not silently replaced by later
generation. Explicit publication of a different version preserves the previous
working bytes, and never overwrites an unassociated pre-existing file. Recovery from
Run history reuses validated outputs without paid requests. Existing historical
UUID folders/associations remain where they are; do not rename them externally.
Preferred output directory changes apply to new folders only. Complete backups
include the two specifically allowed named editable root files and their metadata.

Applications has an Add new menu and double-click recruitment editor; submission
is still explicit with a recorded date and interview events retain their history.
Individual public LinkedIn URLs can be previewed, corrected or completed manually
and explicitly imported as a canonical single-vacancy observation/run. Unavailable
public pages require manual details; no authenticated retrieval, arbitrary hosts
or external-site identity invention. Imported matching scores display as Matched
(imported) when numeric, with provenance and protection unchanged. Schema 5 remains.

## Private Beta.4 — practical workflow completion

- **Applications → Export to Excel** writes a genuine XLSX from the canonical
  recruitment projection. All actual submissions (including archived records)
  is the default; an inclusive submission-date range excludes unknown dates,
  and the currently filtered population preserves distinct application IDs
  and clearly marks unsubmitted records. English/German, optional summary,
  real Excel dates, literal untrusted strings, readable widths, frozen header
  and table filters are supported. No private notes, match scores, internal IDs,
  AI assessments, evidence or prompts are exported. Saving is on a worker and
  requires explicit confirmation before replacing an existing file.
- The **Tasks** menu retains one primary processing slot. The safe short-task
  lane can prepare exact screening, matching and Quick/Full/P10 work for a
  different application or workflow during processing. Approved unchanged
  plans execute in order; canonical population/version/assessment and
  configuration/evidence/annotation guards are compared before any queued
  provider invocation. Changed inputs require fresh approval; no requests are
  added automatically. Queued work can be reordered/cancelled, with session-only
  terminal summaries. Pending approvals are discarded on exit. A currently
  active screening/matching workspace retains its own controls until completion;
  use another workspace to prepare the next task. Run both queued behind other
  work executes basic filtering and makes the dependent AI review explicit.
  Storage preparation waits for the primary owner's lock. Maintenance and
  database replacement remain unavailable with pending work.
- The Overview action **Convert historical folder name** previews a managed
  UUID-prefixed folder and its proposed readable sibling. Conflicts require an
  explicitly approved unused alternative; no merge or adoption of unrelated
  folders occurs. Copy and validation stage a new coherent database and folder
  before separate activation via the existing durable maintenance journal.
  Original folder/database remain available, the default parent is unchanged,
  and the canonical binding retains the verified old directory alias for
  immutable document reservations. Document and run provenance/hashes remain
  authoritative; the alias is carried through complete backup and restoration.
  New file additions or changed bytes invalidate activation. Registered
  versions and working copies are preserved without AI regeneration.
- Contextual keyboard-accessible information buttons supplement tooltips in
  Dashboard, Scraping, Filtering, Matching, Job Database, Applications,
  Analytics, Settings and Prompt Manager. Important cost, destructive-action
  and integrity warnings remain visible. No schema migration (schema 5).
