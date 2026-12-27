# Canonical statistical metric catalogue — Phase 7A

Developer-facing definitions of the Analytics backend. Schema **5** is unchanged.
These statistics describe recorded information, not necessarily complete
real-world histories. Matching is a suitability assessment, not a probability.
Group conversion differences are associations, not proof of causation.

## API and Phase 7B integration

Import from `jobtool.services.analytics` and `jobtool.services.analytics_contracts`.
Construct `AnalyticsService(database_path)`; pass the immutable
`AnalyticsQuery(reference_date=...)`:

| Operation | Typed result |
|---|---|
| overview(query) | Statistics (Dashboard summary) |
| dashboard(query) | Dashboard: query, summary, recent usage and activity |
| operational_dashboard(query, context=..., ai_ready=..., matching_ready=...) | OperationalDashboard (Alpha round 5A; definitions below) |
| discovery(query), screening(query), matching(query) | Statistics |
| applications(query), generation(query), funnel(query) | Statistics |
| conversions(query) | tuple of Rate |
| cohorts(query), strategy(query) | tuple of OutcomeGroup |
| ai_usage(query) | tuple of UsageGroup (first is total) |
| recent_activity(query) | tuple of Activity |
| snapshot(query) | AnalyticsSnapshot, all detailed reports |

Use `operational_dashboard` for the Alpha desktop's operational overview; the
original `dashboard` and `overview` statistical reports remain unchanged. Use the individual reports for
on-demand tabs, or the complete snapshot for a consistent multi-section refresh.
Each operation opens a SQLite URI mode=ro connection, enables query_only,
starts a read transaction and closes it. No schema update, recovery, write or
storage operation. The complete snapshot reuses transaction-local projections;
multiple independent calls are not guaranteed to describe one database moment.
There is no persistent cache. Readers preserve their original WAL snapshot.

Phase 7B must use the existing global TaskCoordinator and QThread. Capture
active database path/session database-generation ID and query before worker
execution; discard stale results on replacement (even at the same path),
changed query or superseded refresh. Refresh after writes/on workspace entry.
Render labels from IDs and display unavailable and sample-size information.
Do not resolve credentials or invoke paid operations for Analytics.

### Contracts

- Statistics: immutable tuples of Metric, Rate, TimeSeries, Distribution,
  Descriptive, DescriptiveGroup and warning codes. Metric IDs are stable
  **within their section**. Counts are integers; unavailable values None.
  Report-specific companion metrics and series expose coverage.
- Rate: literal numerator/denominator, fraction 0–1 (multiply by 100 for
  display), None if denominator zero; small_sample means denominator below
  configurable threshold (default ten, including zero). No significance claim.
- Distribution: key None denotes unknown, count and common population give
  fraction; empty distribution has no fabricated categories. Descriptive:
  count, mean, median, min/max, Q1/Q3 (linear inclusive quartiles; one value
  has equal quartiles), population SD (divisor N), excluded. Empty sample
  statistics None. Days are calendar-day differences, not survival estimates.
- TimeSeries: calendar-day, Monday–Sunday week, Gregorian month/quarter/year.
  Buckets label full calendar boundaries, but count only dates inside query.
  Explicit bounded intervals include zero buckets; open-ended/all-time use
  available dated endpoints and reference date. More than 10,000 buckets
  rejected. unknown_dates is undated/invalid input count, never a zero bucket.
- OutcomeGroup: dimension/key, submitted, interviewed, offered, rejected,
  unresolved, rates/sample sizes, minimum/maximum follow-up age where known;
  cohort groups also have period boundaries. UsageGroup/Activity below.

### Common query and attribution policy

reference_date is required; ordinary live reports supply the user's current
calendar date. start/end inclusive and optional; upper bound min(end, reference).
Explicit date filters exclude undated inputs; unknown dates may contribute to
appropriate all-time recorded totals but never enter time buckets. Aware
timestamps map to UTC calendar dates, date-only historical values keep their
original dates, legacy naive ISO timestamps keep their stored wall-calendar date
(no invented offset). Native app date precision is respected; unknown is
undated, date requires date-only, timestamp requires offset. Malformed dates
become unknown/excluded. Current archive/status/score inventory is present
database state, **not an as-of reconstruction**. Known later occurrence dates
are excluded from reference-date cohort outcomes; visible corrections apply
retrospectively. Undated history cannot prove attainment as of an earlier date.

| Query option | Applies to | Non-applicable / limitations |
|---|---|---|
| period (monthly default), start/end/reference | Activity/series, execution and submission cohorts, duration follow-up | Not historical inventory. |
| include_archived_jobs, include_archived_applications (both default true) | Independent current parent sets and descendants | Excluding archived jobs does not exclude historical linked applications. Backlog counts active only. Local archive is not rejection or online closure. |
| scope combined/default, native, imported | Jobs by existence of migration ledger; apps by legacy_unknown vs native snapshot origin; historical attempts additionally by origin | Native attempt on an imported vacancy belongs to combined parent-population view, not imported paid execution. Imported documents do not make manual applications legacy. |
| company, country, location | Case-insensitive exact current vacancy field; captured application field independently | Explicit attribute filter excludes unknown but not manual simply for missing link. |
| category, seniority | Current structured applicable AI classification of vacancies/descendants | **Not applicable** to application history (no retained reliable classification association); strategy Unknown. Employment type is not available. |
| score_min/max, matching_level | Current native effective vacancy score, exact retained submission score for apps | Missing score not zero. Never substitute preparation/current score. |
| application_status, manual | Application records and descendant history | Not discovery/screening/matching/scrape records. Unverified association is not a manual/linked assertion. |
| score_population | Matching distribution: current native default, latest imported, latest historical successful native, all successful native attempts within execution window | Never pool native and imported by default. |
| score_bands, score_threshold | Submission strategy; default canonical bands; threshold 70 | Integer edges from 0 to 101, threshold 0–100; separate missing/provenance groups. |
| minimum_follow_up_days (default 0) | Submission cohorts, conversion rates, strategy | Positive filter needs known submission date and sufficient calendar-day follow-up. |
| small_sample_threshold, activity_limit (default 50, max 500) | Rate and bounded feed | No workflow changes. |
| rule_fingerprint, ai_identity (provider/model/prompt fingerprint), matching_provenance | Configuration-dependent readiness and freshness | Unavailable if not supplied and nonempty population, not inferred from old settings. Empty population gives zero. Caller supplies reviewed fingerprints/provenance; Analytics does not read candidate evidence. |

Scrape-run metrics ignore record filters. Generation/usage scope uses owning
records, not submission date. Histories use current archive and vacancy
attributes unless explicit historical application snapshots are available.
For all count metrics the numerator is the stated record count; denominator
is not applicable. Distributions divide category count by selected population.

## Discovery

Unit unique canonical vacancy unless specified; repeat observations and versions
never create new vacancy IDs. Common archive/import policies above.

| Metric / series ID | Definition/source/attribution |
|---|---|
| total_vacancies, active_vacancies, archived_vacancies | Current jobs, archived_at null/not null. Local active does not establish online availability. |
| imported_vacancies | Jobs associated with migration_ledger, not entire imported history. |
| discovered | Unique jobs with reliable stored jobs.first_seen in window. Import preserves source first_seen, not import date. |
| unknown_discovery_dates | Jobs without parseable first_seen. |
| observations | job_observations rows by observed_at (unit observation). |
| reobserved_unique | Unique job IDs with non-new observation in window, including newly discovered in period. |
| previously_known_observed_again | Non-new observed unique jobs with known first_seen strictly before explicit start; no pre-window count without lower bound. |
| multiple_recorded_versions | Current jobs with multiple job_versions rows; old equivalent snapshots may exist. |
| proven_material_version_changes | Unique jobs with changed observation or non-new observation explicitly marked material_changed; lower bound. |
| scrape_runs, scrape_succeeded, scrape_partial, scrape_failed, scrape_cancelled, scrape_running | Run count by started_at, independent of record filters. Stored succeeded with failed/incomplete selected searches is descriptive partial; other states preserved. Categories reconcile. |
| new_jobs_per_scrape_run; scrape_run_points | Descriptive statistics and ordered typed per-run points (run ID, starting calendar date, stored status, new_vacancies) of persisted new_jobs over selected non-running runs. No sum of result counters as unique vacancies. |
| company, country, location, job_type, seniority, working_language | Current unique-vacancy distribution; company/location/country from jobs; classification from effective typed AI result only; unknown otherwise. |

Series discovered, observations, scrape_runs use the corresponding dates.
Original posting date is relative/free text and not reliable absolute date.
Country is stored source/search country, not verified legal work location.

## Screening

Shared ScreeningService effective decision/version/guard semantics. Preserved
deterministic pass counts as successful evaluation but does not replace effective
AI decision. Failure/skip not rejection. Imported decisions can be effective
only under canonical verified version rules. Invalid persisted records excluded
and affected states unavailable.

| IDs | Population/definition |
|---|---|
| deterministic_version_pass, deterministic_version_reject | Latest deterministic evaluation for current version, regardless of current rules fingerprint. |
| awaiting_deterministic, deterministic_current_pass, deterministic_current_reject, deterministic_reassessment | Active jobs, supplied rules fingerprint and version validity; missing/failed/mismatched latest evaluation needs screening. Reassessment subset has current-version deterministic history. |
| ai_eligible, awaiting_ai | Active, shared guarded eligibility, supplied rules, usable title/description. Awaiting additionally has no effective AI decision. |
| ai_accepted, ai_rejected | Effective current state, one per selected vacancy, verified imports included. |
| ai_configuration_outdated | Effective AI decision with supplied provider/model/prompt identity mismatch. |
| historical_ai_only | Native AI decision in history without effective current AI decision. |
| imported_effective, imported_history | Current effective imported decision; any imported history per job. |
| unsuccessful_without_decision, screening_state_unavailable, invalid_screening_records | No effective decision with current failure/skip; job states unavailable after invalid history; invalid attempt count. |
| imported_attempts, imported_attempt_dates_unverified | Imported screening records, regardless of date filter; run_at can be last_seen or import fallback, not reliable execution date. |

For both native stages deterministic and ai, suffixes form stable metric IDs:
_attempts all persisted records, _successful non-superseded pass/reject or
accept/reject, _pass and _reject partition successes, _failed, _skipped,
_superseded recorded outcomes/guards (superseded failures may overlap),
_unique_evaluated unique successful vacancies, _recorded_requests and
_recorded_retries lower bounds from request usage, _unknown_accounting AI
records missing accounting. Unit attempt except unique_evaluated, temporal
attribution screening_runs.run_at. Both attempts series use execution date.
deterministic_recorded_rejection_reason groups recorded reasons; rule field
and phrase identity not persisted, cannot reconstruct from current rules.
Native successful AI decisions expose ai_job_type, ai_seniority, ai_subject_area,
ai_working_language, ai_phd_requirement and ai_bin_reason (rejects only last).
No speculative free-text classification.

| Rate ID | Numerator / denominator |
|---|---|
| deterministic_attempt_rejection | Successful native rejection decisions / native successful pass-or-reject attempts in window. |
| ai_attempt_acceptance | Successful native acceptances / native successful accept-or-reject attempts in window; superseded excluded. |
| deterministic_current_rejection | Current active rule-applicable rejects / active rule-applicable pass-or-reject jobs. Omitted if rules unavailable; don't label 0%. |
| ai_current_acceptance | Effective AI accepted jobs / effective AI accepted and rejected jobs, verified imports included. |

## Matching

Shared MatchingService state, readiness, protected imported assessment and
applicability. Current inventory is unique jobs, not attempts or date-filtered
history. Malformed native history excludes affected state, exposes counts.

| IDs | Definition |
|---|---|
| matching_eligible, matching_ready, awaiting_matching | Canonical general eligibility, full supplied current rule/evidence/instruction/config readiness, and canonical pending flag; imported-only protected excluded from pending. |
| applicable_native, imported_assessment, imported_protected | Effective native; latest retained imported assessment; imported-only protected state. Not mutually exclusive. |
| outdated, historical_only | Canonical outdated flag given current configuration; historical assessment without effective native one. |
| strong_or_excellent | Effective native score at least 80; unique job. |
| matching_state_unavailable, invalid_matching_records | Excluded state and invalid attempt counts. |
| native_attempts, successful_attempts, validated_success_attempts | Native execution records in window, non-superseded successes, validation successes including superseded successful outputs. |
| failed_attempts, skipped_attempts, superseded_attempts | Native statuses; superseded may overlap failures/skips. |
| imported_attempts, unknown_assessment_dates | All-time imported provenance count; imported or undated native attempts. Imported run_at may be fallback; no invented execution series. |
| scores, missing_scores | Valid integer 0–100 scores in selected score population; selected assessment without valid score. Missing assessment separate in inventory. |
| selected_scores | Descriptive score stats. |
| score_level; score_histogram | Existing canonical levels 90–100 Excellent, 80–89 Strong, 70–79 Good, 60–69 Moderate, 40–59 Weak, 0–39 Very weak; histogram 0–9 through 80–89 and 90–100. |
| score_population_country, score_population_job_type | Counts from selected score population by current vacancy attributes. |
| descriptive_groups | country/job_type: group stats; assessment_period: stats of native non-superseded successes by execution date; discovery_period: separate current-native score population by first_seen. |
| native_assessments, successful_native_assessments | Native run_at count series all attempts and successful attempts. |

Alternative populations label different units. Imported scores may have
inconsistent historical level labels; bins use canonical numerical bands.
Zero valid. Latest historical successful native excludes effective current;
all successful attempts view counts repeated rematching. Superseded validated
outputs accounted for, not added to successful score population.

## Funnel

inventory_{discovered,screened,passed,ai_screened,ai_accepted,matched,submitted,
interviewed,offered} are independent unique vacancy counts. Discovered here
means selected current job inventory. Screened/passed latest current-version
successful deterministic evaluation, AI screened effective decision, accepted
KEEP, matched effective native assessment. Submission/interview/offer use
explicit linked applications and effective recorded milestones through
reference date, distinct job IDs. Later steps may exceed earlier steps.
Manual applications do not become vacancies.

cohort_{same step names}: start with selected vacancies with known discovery
date in query window; progressively intersect same sets, outcomes through
reference date. This is a current-condition cohort, **not** historical sequence
proof. Applications after discovery interval may count. submitted_without_current_pass,
submitted_without_current_ai_acceptance, submitted_without_current_match
are current-condition set differences, not proof of bypass at submission.
manual_submitted is application count. A fully historical progression funnel
needs decision chronology/configuration not reliably retained in schema 5.

## Applications and recruitment

Unit canonical application ID; repeated applications and manual applications
are distinct. Current records/status counts are not creation/submission-date
populations. Explicit submission_recorded_at establishes submission (the
ApplicationRecord contract); generation, registration or approval never does.
Legacy applied_at/status alone is not verified submission. Actual applied_at
with precision establishes submission date. Snapshot fields survive job changes.

| IDs | Definition |
|---|---|
| total_applications, active_applications, archived_applications | Current records/archive state. |
| preparing, ready | Exact current Preparing or Ready to submit status. |
| submitted, unsubmitted | Explicit current submission exists or does not, independent of files. |
| submitted_in_cohort | Explicit submission in selected submission-date window and follow-up filter. Unknown date only all-time/no minimum follow-up. |
| known_submission_dates, unknown_submission_dates | Submitted records with known/unknown actual date. |
| manual, vacancy_linked | Explicit manual origin without link vs current or retained original vacancy identity; unverified legacy association need not fit either. |
| legacy_unverified_submission | Legacy applied_at without explicit recorded submission. |
| awaiting_response | Active unresolved submissions without recorded response, assessment, interview, offer or rejection evidence; not necessarily employer silence. |
| progressing | Active current Assessment or Interview state. |
| terminal_current | Current Offer, Rejected, Withdrawn. Offer means recorded positive outcome, not acceptance/hire; No response unresolved. |
| corrected_events_excluded, ambiguous_corrections | Prior-epoch or affected events excluded; status corrections with affected history lacking event identity. |
| inconsistent_event_dates, unknown_event_dates | Event precedes known submission (exact aware timestamps where possible; otherwise calendar days); effective event with unknown occurrence date. |
| missing_submission_match, invalid_submission_snapshot | Cohort members without valid retained assessment score; malformed submission-match JSON among selected applications. |
| interview_offer_order_unknown | Reached both milestones but subsequent event order cannot be proved from known dates/precision. |
| current_status | Mutually exclusive current recruitment status distribution; unrecognised status Unknown. |

Recruitment milestones require effective recorded events, not current status
inference. Assessment/interview scheduled or completed counts as **reaching**
milestone, not proof of attendance. Explicit recorded status changes to
corresponding status count as recorded milestones. For assessment, interview,
offer, rejection, withdrawal, response, no_response:
{milestone}_events counts effective in-date-window events (undated only in
all-time totals); {milestone}_event_applications counts unique affected
applications; reached_{milestone} counts submission-cohort members reaching
the milestone through reference date. Historical milestones may overlap.
Rejection following interview retains interview evidence. Offer does not imply
interview. Withdrawal is not employer response. Only explicit response_received
establishes recorded-response metric; no claim about employer origin of other
events. recruitment_events and milestone series use actual_occurred_at and
precision, not recording time. created uses application created_at; submitted
uses actual corrected date, never registration.

Reversal invalidates previous submission-epoch events. The canonical
status_corrected has no target event ID. A correction from one milestone status
to another invalidates earlier events asserting the corrected-away milestone
in that submission epoch; unrelated distinct milestones remain. This
conservative policy can undercount older genuine repeated events if only one
was erroneous. Ambiguous corrections counted and flagged. Correction date not
historical milestone date; don't fabricate attainment from target status.
Terminal resolution for cohorts requires current terminal outcome plus retained
effective terminal milestone evidence through reference date; current status
distribution independent. Before-submission dates inconsistent and excluded
with count; unknown dates undated. Fully historical as-of state reconstruction
is not possible in general.

### Conversion rates

| ID | Numerator / denominator |
|---|---|
| preparation_to_submission | Application records in selected creation cohort with explicit submission by reference date / all records in same creation cohort. Not unrelated period submissions divided by period creations. |
| interview | Submitted in selected cohort with effective recorded interview milestone / submitted cohort. |
| offer | Submitted cohort with recorded offer / submitted cohort. |
| interview_to_offer | Interviewed cohort with proven subsequent dated offer (same-day exact timestamps must be ordered) / interviewed cohort. Unknown order surfaced separately. |
| rejection | Submitted cohort with effective rejection milestone / submitted cohort. |
| withdrawal | Submitted cohort with effective withdrawal milestone / submitted cohort. |
| recorded_response | Submitted cohort with explicit response_received / submitted cohort. Lower-bound recorded response, not true response probability. |
| resolved | Submitted cohort with effective Offer, Rejected or Withdrawn evidence and current terminal status / submitted cohort. No response not resolved. |

Cohorts grouped by actual submission date; later events may occur outside this
window but up to reference date. January submission with February interview
belongs to January conversion and February event activity. Unknown submission
dates contribute to all-time outcomes but not a dated cohort. Groups and three
rates use same submitted denominator. Age/follow-up exposed explicitly; no
silent exclusion of immature cohorts. Historical as-of limits apply as above.

### Timing and strategy

creation_to_submission: calendar-day difference between recorded creation and
actual submission (retrospective registration may produce negative durations:
excluded). submission_to_{response,interview,assessment,offer,rejection}:
earliest known qualifying recorded event minus submission, conditional on
attainment; missing/inconsistent dates excluded. interview_to_offer: dated
interview to qualifying subsequent offer. Unresolved applications with known
dates have separately described unresolved_wait_days through reference date.
No elapsed time zero assigned to unresolved/no response; equal valid calendar
dates may yield 0-day duration. Not survival analysis.

Strategy OutcomeGroup dimensions:
- submission_score_band, submission_matching_level, submission_score_threshold,
  submission_assessment_origin: exact stored submission_match_json score and
  origin; valid integer 0–100 with retained assessment ID. Provenance-prefixed
  bands/levels/threshold groups separate native, legacy_import, unverified;
  missing score/assessment Unknown. No lookup of current/preparation match.
- company, country, location: application snapshot, not latest vacancy.
- association: vacancy_linked, manual or unverified.
- job_category, seniority, employment_type: unknown only; no reliably retained
  historical classification association.

Every group returns its submitted denominator and count reaching interview,
offer, rejection, unresolved and corresponding rates/sample-size cautions.
Group totals within a dimension reconcile to the selected submission
population. No arbitrary benchmark or statistical significance.

## Generation and documents

Unit run, stage attempt or document version as indicated. Run date started_at
or created_at if not started; stage statistics use owning selected run date.
Current durable status only; no inferred interruption from unsettled status,
no reconciliation. No file reads. Application archive/record scope applies.

| IDs | Definition |
|---|---|
| generation_runs, full_runs, quick_runs, finalisation_runs, linked_resume_runs | Unique generation run rows by stored mode and parent_run_id; linked resume overlaps mode. |
| run_status | Distribution by persisted planned/running/succeeded/partial/failed/cancelled/interrupted. |
| stage_attempts, stage_status, retried_stages | Stage rows, persisted status distribution, attempts numbered >1 (distinct from provider request retries). Successful, failed, cancelled, reused, interrupted, skipped and unsettled remain separate. |
| local_fallback_stages | Successful stages with local_fallback action in frozen plan metadata; not inferred from success or zero tokens. |
| registered_cv, registered_cover_letter, registered_pdf | Version metadata with published, historical or unverified legacy registration, by type/format; overlaps (CV PDF can count in both). |
| approved_documents, imported_documents | Registered versions with document_approved event or stored imported origin. |
| applications_with_documents, applications_with_approved_documents | Unique owning application IDs, not versions. |
| unknown_registration_dates, document_publication | Missing registration timestamp and recorded publication-state distribution. |
| generation_runs, document_registration series | Run start or creation and actual registered_at respectively, never actual submission/creation date. |

Registration/approval metadata do not prove external file bytes still exist
or match a fingerprint. Actual historical creation/registration dates may
differ. Private paths, contents, notes and frozen generation snapshots not
accessed by reporting.

## AI usage

Unit durable logical assessment or stage and individual provider/request
receipt. Group dimensions total, workflow (ai_screening, matching,
application_generation excluding P10, p10_finalisation), model (recorded only,
Unknown if absent), period, generation_mode, stage. Period attributes native
assessment records to run_at and generation to stage started_at (or
created_at); no per-request timestamp for older screening/matching. Grouping by
period is execution activity, not application submission date. No pricing.

| UsageGroup field | Definition |
|---|---|
| logical_operations | Durable logical AI assessments with accounting, or generation logical_starts; unknown accounting count separate. |
| provider_invocations_recorded, potentially_sent_requests, retries_recorded | Screening/matching durable potentially-sent receipts are lower bounds for invocations/retries (non-sent invocations not durably retained). Generation canonical counters and unmatched start increase potential sent, not proven invocation. |
| responses_received, validated_responses | Receipt received and locally validated success; generation uses validated_outputs; receipt not necessarily validated. |
| persisted_successful_outputs | Persisted non-superseded assessment/decision or generation artifact counts; not provider response count. |
| local_preparation_failures | Recorded local stage failure accounting; older assessment histories do not expose this exact counter. |
| uncertain_requests | Recorded uncertain expenditure/potential request or unsettled request without receipt; generation uses copy-only recover_accounting. Not money. |
| accounting_unavailable_operations, invocation_coverage_incomplete | Missing/malformed accounting, lower-bound invocation counters, unmatched starts. Imports cannot establish paid historical usage; excluded from usage rather than assumed zero. Unpersisted operations cannot be resurrected. |
| unknown_dates | Operations with unavailable date (total coverage); unknown date never allocated to time buckets. |
| any_usage_reported_requests, requests_without_any_reported_usage | Potentially sent receipts with at least one reported token field; remainder without any reported field. |
| tokens | TokenCoverage per input_tokens, output_tokens, total_tokens, cached_input_tokens, reasoning_tokens: sum only exact reported values, None when no report; reported_requests and potentially_sent_requests; missing_requests difference. Reported 0 known zero; partial sums labelled partial. |

Cached input and reasoning are subsets, not additions. Unsettled durable return
receipt merged once through existing read-only recovery accounting in memory.
Reused stages contribute no paid work; linked resumes count their own stage
records, not parent usage again. Local fallback not assumed paid. A zero-paid
resume doesn't change totals. Unknown model not substituted from configured
model. No raw response, prompt, private path, credentials or estimated costs.

## Dashboard and activity

Dashboard uses current backlog states above and selected date range for recent
metrics (all-time query defaults to month-to-date in reporting reference
calendar). discovered_recent unique discoveries; awaiting_deterministic,
awaiting_ai, awaiting_matching, strong_or_excellent as above; preparing,
ready, awaiting_recorded_response, progressing active applications;
submitted_this_month actual dated submissions in reference month independently
of recent window; interviewed_recent, offers_recent unique applications with
effective dated interview/offer events in recent window. Usage is recent
execution-window total. Display unknown configuration-dependent backlog as
unavailable; never infer readiness from old settings. No detailed statistical
distributions required.

Recent activity derives from native screening/matching execution records,
completed scrape runs and durable application event recording timestamps.
Identity stable type + record ID; timestamp order UTC where present,
deterministic identity tie-break. Separate actual occurrence (nullable)
prevents late retrospective recording from appearing as recent occurrence.
Unknown imported execution dates not used; historical documents may have a
registration event but not actual submission. Only bounded identity, kind,
timestamps, associated job/application ID and canonical status are returned.
No new activity table, note body, private path, document/candidate text,
credentials, AI response body. Phase 7B maps kind/status to display-safe
labels and navigation.

## Audit limitations and deferred decisions

No schema change or new index. Reliable absolute posting date, externally open
vacancy state, structured employment type, exact deterministic rule field/phrase,
historical classification at submission, targeted event-correction identity,
complete as-of state, complete old provider invocation counters and imported
actual execution dates not reliably available. Missing/partial data explicit.
Native readiness verification temporarily reads each job's text and version
snapshot in the shared helper; analytics retains only readiness flags and
exposes no vacancy body. No application file or frozen generation input opened.
No new dependencies, predictive modelling, graphical/plotting UI, threshold
changes, monetary cost estimates, new workflow features or packaging.

## Alpha round 5A operational Dashboard (separate from Phase 7A reports)

The `OperationalDashboard` is an immutable current read projection with named
populations of canonical job or application IDs, counts/coverage notes, a
submission TimeSeries and a small activity feed. It is constructed within the
same read-only Analytics transaction. The older `dashboard`, `overview`,
matching-at-submission, conversion and other Phase 7A reports retain their
existing definitions and UTC attribution. Dashboard uses local calendar days,
consistent with the Job Database Scraped date and Round 4 Tracking semantics.
Dates are inclusive; Last 7/30 include today; month/year are month/year to date.
Custom ranges cannot end in the future or have inverted endpoints.

| Population | Definition |
|---|---|
| `new` | Unique canonical first discoveries during the period, including historical archived vacancies; unknown dates excluded even in all-time. |
| `good` | Active vacancy, first-discovery date in scope (unknown allowed only in all-time), usable score >=70; native effective successful assessment, canonical matching readiness and all three current evidence/instructions/configuration fingerprints, or still-protected successful import without supersession, material job change or effective screening rejection. Imported count separately labelled as unverified provenance. This is not the older >=80 native strong-match statistic. If native scores cannot be verified due to unavailable configuration/state, show unavailable, not zero. |
| `submitted` | Actual recorded submission per application attempt (including archived); occurrence date, not record/creation date. Unknown dates excluded from restricted periods, included in all-time total only. |
| `active` | Current unarchived actually submitted applications with unresolved Applied/Assessment/Interview status; No response, rejection, withdrawal and terminal outcomes excluded. Independent of reporting period. |
| `basic` | Current active vacancy requiring basic filtering under current rules, with no prior basic assessment history; previous assessments requiring review shown separately. |
| `ai` | Current deterministic screening eligibility, AI data available, no successful AI decision or prior successful AI history; superseded/history/configuration changes requiring review are separate. Failed attempts without successful assessments remain retryable. |
| `matching` | Canonical pending matching eligibility, no successful native/imported assessment. Previously assessed review cases and protected imported-only assessments separately labelled; no reassessment authorised by Dashboard. |
| `interviews` | Actual unsuperseded dated scheduled appointments today or later in current unresolved submitted applications; use explicit interview rounds and existing corrections, reschedules and completions. Count appointments; linked application IDs are distinct. |
| `preparing`, `ready` | Current unarchived, unsubmitted attempts of the corresponding recruitment status. |
| `inactivity` | Current Round 4 audited inactivity eligibility; the existing explicit review rechecks the selected cases. |

Independent queues and recruitment attention are period-independent. Missing
rules, provenance or invalid persisted assessment states may make a total or
review count unavailable; local AI setup unavailability is labelled separately
from the known eligible population. Unknown is never an inferred zero.

Submissions chart uses zero-filled inclusive daily buckets for <=31 days,
weekly for <=180 days, monthly for longer ranges (yearly safety guard for ranges
exceeding 80 years). All-time derives its dated range from earliest actual
known submission to today. An unknown date is never assigned to the recording
day; chart notes disclose unplotted submissions. Bucket endpoints may extend to
calendar week/month boundaries; counts remain restricted to the selected range.
No probabilistic inference is made.

Latest eight activity events are ordered by recording time independently of the
period. Occurrence is displayed separately when it differs or is unknown.
Relevant scraping, screening, matching, creation, submission, generation and
recruitment events are included, not fictional reconstructed imported activity
or private response bodies. Some run events have no single target to open.

## Alpha round 5B detailed workspace

`AnalyticsService.workspace_report(query, view, context=..., assessment_origin=...,
submission_score_range=...)` returns immutable aggregate cards, charts and tables
for one tab in a read-only, cancellable transaction. All original Phase 7A report
APIs and Round 5A operational Dashboard definitions remain available. Unlike the
Dashboard's local calendar, the Analytics reports retain Phase 7A's UTC calendar
attribution for stored timestamps. Calendar ranges are inclusive; all-time
includes undated submissions in totals, never assigns a date or plots them.
First-discovery counts require known first_seen. Unknown historical execution
and usage dates are not reconstructed. Automatic bucket sizing uses the existing
calendar-period policy; explicit Daily, Weekly and Monthly aggregation is available.
Current inventories are not historical as-of estimates.

| View | Population and metric definitions |
|---|---|
| Application activity | Actual submitted application attempts, including archived. Distinct known employer names (trimmed, case-insensitive); active inventory is current unarchived submitted Applied/Assessment/Interview, independent of period. Weekly/monthly rates are dated submissions divided by elapsed inclusive days, multiplied by 7 or 30.44. All-time starts at earliest dated submission. Previous-period comparison uses the immediately preceding equal number of days; zero baseline has no percentage. Cumulative count uses selected period only. |
| Recruitment outcomes | Denominator is actual submissions in the selected cohort (after relevant filters). Response means an explicit effective response_received event, a recorded lower bound. Interview, offer, rejection and no-response use existing effective historical milestones, which can overlap. Current outcome distribution is mutually exclusive and reflects present status, not historical as-of status. Confirmed rejection, no response, withdrawal and unresolved are distinct. Current unresolved inventory excludes archived, No response and terminal outcomes. Future appointments do not constitute historical attainment until their date. Corrected explicit interview rounds are counted once per application, fourth+ grouped; completion is separate, and conversion uses the intersection with the previous explicit round. Unknown rounds do not imply earlier rounds. Elapsed days use only valid actual submission and first qualifying event dates; median/mean are conditional on observed dated events. |
| Matching effectiveness | Active current usable native matches require effective successful assessment and current readiness/provenance; protected imported scores are separate. Inability to verify native readiness makes native inventory unavailable. Submission scores are the exact retained valid assessment (including zero, separate Native/Imported/Unverified provenance), never the latest vacancy score. Score bands 0-39, 40-59, 60-69, 70-79, 80-89 and 90-100; unknown counts remain visible but do not receive score-dependent rates. Within each band response/interview/offer numerators use effective recorded milestones and denominators are submitted applications in that band. Associations do not imply causation or statistical probabilities. |
| Scraping and screening | Unique first discoveries separate from scraping runs and repeated observation rows. Successful non-superseded native filtering/screening attempts are pass/reject denominators, with unique evaluated, failure, skip and superseded counts separate. Recorded rejection reasons only. Imported records are not dated native executions. Discovery funnel uses nested Phase 7A effective-state intersections, not independently windowed attempts nor a reconstructed historical sequence. Additional cohort_matched_above_threshold and cohort_submitted_above_threshold metrics retain the same effective-native matched population and actual submission requirement; manual submissions are separate. Current usable score inventory (native/protected imported, thresholds 60/70/80/90) is stricter and period-independent. |
| AI usage | Existing durable usage accounting, grouped by workflow, model, generation stage and period; P10 remains its existing finalisation workflow dimension. Logical operations, recorded invocations, received/validated responses, retries, uncertain requests and missing accounting are distinct. Token subtotals are known reported input/output/cached input/reasoning, with reported/potentially-sent coverage for each field. Cached/reasoning subsets are not added to total. Zero recorded activity in an empty chart bucket is not zero for requests with missing usage reports. Reused stages and failed/interrupted/cancelled stage outcomes are counted separately; reused artefacts never add parent tokens again. No inferred old usage or monetary costs. |

Company/location filters use case-insensitive exact stored labels (application
snapshots for application cohorts); no geographic inference. Employer/location
charts present top ten plus Other. Current outcome filters apply to applications;
30/60-day maturity requires actual submission dates and is not the inactivity
rule. Score range/origin are submission-only filters in Matching effectiveness;
current vacancy inventory ignores them, maturity, outcome and period. Scraping
run counts are independent of vacancy filters. AI usage only has period and
aggregation filters. Small sample means denominator below ten and rates with
zero denominator are unavailable. Current inventories and historical cohorts may
legitimately differ. The GUI exposes definitions, coverage and a supporting table
selector; chart hover is informational. Drill-downs use exact immutable IDs only
where available, and CSV exports contain aggregate rows, not individual records.
