# Round 7.1 - packaged beta.2 acceptance report

29 December 2026. **Private beta candidate with outstanding acceptance limitations; not final public release approval.** Baseline main `433c2744b7c769af9064dff9cde9f21dfc3a914a`, with local uncommitted changes. Schema remains 5. No production data, private configuration, real browser profile, real LinkedIn scrape, paid or external AI request was used.

## Build and deliverables

Windows x64 host NT 10.0.26300 (UBR 10251); Python 3.12.1, PyInstaller 6.22.3. Actual GUI and worker both show 0.1.0-beta.2 in Windows version information; embedded build identity `433c2744b7c7-dirty`. Unsigned, one-folder distribution, 152,901,013 bytes (145.8 MiB). Local archive `release/LinkedInJobTool-v0.1.0-beta.2-windows-x64.zip`, 71,142,245 bytes (67.8 MiB), SHA-256 `49e0e1b5f410568845ecc28e7f81527a77d138d3cbcb4fc21a6dec23be6bbe7e`, sidecar `.zip.sha256`. Previous beta.1 archive remains unchanged (82,677,523 bytes, independently rehashed `081b616c510627a9fae9363bac6b451d03e25091892ad5c539dd7a5fdd82dbe8`). Both archives are ignored by Git. Public resource manifest, archive bytecode/binary and credential-pattern checks, and ZIP CRC integrity passed. Actual bundled inventory and available licensing notices are included; not a guarantee of absolute secrecy or public redistribution clearance.

## Source tests

Complete suite on the final production code: **1,125 passed, 0 failed, 3 skipped** in 343.98 seconds. Skips: native LaTeX compiler failure 3221226505; native symbolic-link and junction creation denied by managed host. Added regression specifically uses the real vacancy review dialog, confirming input lifetime, application creation and no submission. Packaged resource and capability tests passed. No schema migration.

## Actual release executable and worker

`packaging/verify_release_startup.py`: **8/8 passed** on the exact beta.2 executables, copy of full distribution with Python excluded from PATH; fresh synthetic LOCALAPPDATA, temporary databases and loopback provider only.

- Source ancestor workspace accepted from the programme's own directory, including non-ASCII and spaces; last warm-to-Dashboard measured 1.59 seconds (not a clean machine or performance benchmark).
- Second packaged GUI and competing source process refused.
- Local deterministic filtering persisted canonical assessment.
- AI screening declined with zero calls, then explicitly authorised one loopback response and persisted acceptance.
- Matching authorised one loopback response and persisted success.
- Source application record visible after actual packaged restart from unrelated working directory; same database, no silent replacement.
- Surviving exact release worker prevented lock reacquisition after abrupt termination of a controlled owner fixture; malformed JSONL returned a structured failure, and subsequent lock acquisition succeeded.
- Pristine first launch Cancel produced no database; explicit new workspace initialised and was remembered on restart with no credentials.

`packaging/frozen_acceptance.py` (developer-only separate PyInstaller harness in `build/acceptance-dist`, not shipped; same native Qt and frozen production modules, real dialog buttons, exact release worker): **7 PASS, 2 NOT VERIFIED**. Actual release worker refused unauthorised/fabricated token; authorised malformed JSONL failure returned. Selenium's lazy Chrome driver/service imports now resolve and the actual worker reaches ChromeDriver. Browser session creation failed with `session not created: Chrome failed to start: crashed` / `DevToolsActivePort file doesn't exist`. Chrome 159.0.8154.113 and cached ChromeDriver 159.0.8154.112, local fixture only. Browser success, extraction, duplicate handling and cancellation after persistence could not be verified in the final frozen executable; the precise cause of Chrome's crash is not established. No unsafe browser flags were added.

Remaining native frozen harness checks passed: create from a historical matched vacancy (advisory and stable identity, job description export); Quick plan declined without requests, then five loopback requests and 75 tokens, CV/letter registered; working copies, immutable versions, controlled editor dispatch, P10; Full with omitted optional inputs, P08 refusal, linked two-stage resume, all nine stages with optional evidence; actual submission confirmation and retained match, interviews 1-4/rescheduling/correction, rejection, inactivity/reopen; Dashboard/QPainter and all five Analytics tabs rendered; three verified backup kinds including complete multi-root archive with exclusions, verified restored and relocated copies, immutable document and generation snapshot/working-copy retention, journalled interruption blocks startup and recovers. Total application-generation loopback invocations 23. Restore/relocation/recruitment service calls in this harness are direct native service calls where specifically noted, not all clicked through the release GUI.

## Outstanding and recommendation

Private evaluation may proceed cautiously using BETA_TESTING.md and retaining the original source launcher and backups; successful browser scraping/cancellation on an ordinary Windows desktop is outstanding before declaring complete acceptance. Existing native compiler failure remains; real installed external LaTeX editor invocation, a genuinely clean Windows machine without the development environment, actual provider/LinkedIn compatibility, full settings edits, exhaustive native UI interaction/analytics export and new multi-size screenshots of the final release were not independently completed here. Actual UIA screenshots at three supported logical sizes were obtained in the previous beta.1 round, not repeated on beta.2. Complete licence/source/redistribution review remains open (DEPENDENCY_LICENSING.md). No licence change, packages uploaded, release published or issues closed. No unrelated development phase started.

The functional defects fixed were source ancestor workspace rejection, direct worker authorisation gap, Selenium lazy import missing from the frozen build, and the real form's Qt widget lifetime after accepting. Unused native Qt binary groups removed. Changed code: runtime_paths.py, workspace_lock.py, scrape_child.py, qt_scrape.py, qt_application_views.py; packaging jobtool.spec/release_tools.py/verify_portable.py, acceptance.spec/frozen_acceptance.py/verify_release_startup.py, upstream licences; tests test_packaging.py and test_ui_applications.py. Documentation README, DESKTOP_APP_SPEC, CODEX_HANDOFF, PORTABLE_WINDOWS, BACKUP_AND_RECOVERY, BETA_TESTING, DEPENDENCY_LICENSING, RELEASE_NOTES_beta.2, this report.

Git: local HEAD and origin/main tracking ref remain `433c2744b7c769af9064dff9cde9f21dfc3a914a`. Managed read-only `.git` prohibits commit/push; changes and ignored release artefacts preserved. Issue #10 stays open pending review. Do not tag or publish before the local work is committed, reviewed, and the exact clean commit rebuilt and verified.

## Private beta.3 — final native verification, 31 December 2026

Baseline: `8f35dc6fbae90a29483eb9a5a91bb84987f6df2e`; build `8f35dc6fbae9-dirty`.
Source regression **1,141 passed, 3 skipped, 0 failed** in 366.84 s. Skips are
existing native MiKTeX compiler failure 3221226505 and sandbox-denied symlink and
junction creation. Focused source Qt/worker tests verify slow generation with
maximum heartbeat gap ~31 ms, safe independent notes and queue review, cooperative
cancellation, Full and Quick registration, no-AI recovery, edit preservation and
complete backup/restore. URL preview decline, deduplication and unsafe input tests
use mocks only.

The actual unsigned release executable was driven independently through Windows
UI Automation with a temporary configuration/database and a local-only mock HTTP
provider. Final `packaging/verify_beta3.py` run: all six checks passed:

| Check | Result |
| --- | --- |
| Existing synthetic workspace startup | Pass |
| Native Applications 820x600, 1040x700, 1248x704 | Pass, 300% scaling |
| Basic filtering and delayed mocked AI screening | Pass; decline no request; one accepted mock response; navigated during delay in 0.88 s |
| Create from canonical vacancy, decline and authorise Full generation | Pass; eight mock responses, navigation during delay, succeeded canonical run, three published versions, named CV/letter in `(Fixture Lab) Synthetic Research Engineer`, direct open buttons enabled; no recorded submission |
| Settings output folder controls | Pass; Change folder available |
| Clean shutdown | Pass |

Early UI Automation attempts had selection/confirmation/folder-lookup problems in
the verifier itself. The final script uses actual menu creation, Decline and the
canonical folder association; the final run passed. GUI screenshots (synthetic only)
are in `build/beta3-screenshots`, with JSON results; `build/beta3-native-verified.log`
contains the final check output. `build/beta3-regression.log` and
`build/beta3-release-audit.log` retain independent regression and release results.

Actual release Quick, detailed queue interaction, simultaneous notes/recruitment
updates, manual editor dispatch, status double-click, direct cancellation and recovery
were not all clicked through in this verifier; relevant source tests passed. It is
not a claim that every reported freeze is solved or every real-world browser/provider
path is verified. Broader task queue lifecycle, individual historical UUID folder
rename/relocation, wider wording audit, Excel export and other-site import remain
open. At minimum logical size some legacy application table headers still clip; no
major layout redesign. Existing live LinkedIn, external editor/MiKTeX on the real
installation, clean-machine acceptance and licensing/public distribution gates remain.

Artifact (private only): `release/LinkedInJobTool-v0.1.0-beta.3-windows-x64.zip`;
71,181,934 bytes (distribution 152,942,674 bytes), SHA-256
`6d70c01261041627677aefad90666fdf59f5ee0fee759ad798f1b173b589100f`.
Release tools verified reviewed public resources, embedded modules and distribution
privacy, ZIP integrity and checksum. Previous beta.2 ZIP independently rehashed:
`49e0e1b5f410568845ecc28e7f81527a77d138d3cbcb4fc21a6dec23be6bbe7e` unchanged.
No production databases or private prompts/evidence modified; no live LinkedIn,
paid AI or public release. Schema 5 unchanged. Git is managed read-only, so source
changes and local artefacts retained, no commit/push/tag; HEAD and origin/main
tracking ref remain baseline. Issues remain open for review.

Completion comments were posted to GitHub #13–#22; all remain open for review.

## Private beta.4 - application usability and safe task queue, 1 January 2027

Baseline: `50a38464a0b675d8e783c735fcde4d0f8668194a`; build
`50a38464a0b6-dirty`, schema 5 unchanged. Synthetic, temporary workspaces and
loopback provider only. No live LinkedIn, paid AI, or production data access.

Final full source regression: **1,156 passed, 3 skipped, 0 failed** in 384.93 s.
The three skips were existing MiKTeX native compiler failure 3221226505 and
Windows sandbox-denied symlink and junction creation.

The actual unsigned Windows distribution built successfully. Native UI Automation
verified startup, Applications at 820x600, 1040x700 and 1248x704 logical pixels
(300% scaling), and Excel export: actual recorded submission date, literal
formula-like text, frozen header, summary sheet and excluded private notes.
The screenshots are readable; some existing application table headings truncate.
Two independent native queue scenarios verified navigation and approval while
AI screening was blocked on a local mock response. An unchanged approved Full
plan ran automatically after screening: one screening plus eight generation
invocations, a durable successful generation and three registered document
versions. A separate native run waited for publication and the actual Ready /
Application documents ready status before closing; shutdown passed. Archiving
the queued target after approval blocked all generation calls and left no
generation run; that scenario also shut down cleanly.

The focused source tests also verify queue order/cancellation/history, changed
inputs, frozen screening/matching scope, safe retry, discarded approvals on
shutdown, and individual historical-folder conversion including generated and
edited documents, conflict, interrupted activation/recovery, complete backup and
restore. Actual executable conversion and complete backup have not yet been fully
verified: the earlier native UIA sequences timed out or required termination
when attempting subsequent operations. Startup and independent restart were
observed; a complete native backup was not verified. These are not claims of
a demonstrated application defect or of full native acceptance. The original source tests cover the storage-maintenance transaction.

Native reports: `build/beta4-native-queue-settled.log`, `build/beta4-native-changed.log`,
`build/beta4-native-backup-diagnostic.log`, `build/beta4-native-conversion-final.log`; screenshots and actual exported example workbook
are under `build/beta4-screenshots`. Regression output and release audit are under
`build/beta4-regression-final.log` and `build/beta4-release-audit.log`.
The first regression run detected a calendar-year-dependent analytics fixture
and two tests requiring adaptation to the isolated preflight contract; all four
passed after the test-only corrections. No production code change was made to
resolve those test failures.

Private candidate: `release/LinkedInJobTool-v0.1.0-beta.4-windows-x64.zip`,
71,810,085 bytes (distribution 153,666,240 bytes), SHA-256
`323cea3a6957e98d79ae56993d6d09e3c969683d114575b2b888ad952bdaa9fa`.
The built-in release audit and ZIP integrity check passed. The separate beta.3
archive remains unchanged. This is not a public release or a clean-commit build.
The managed read-only Git directory prevents committing and pushing; local work
is preserved. Issue #10 stays open, as do #17, #18, #20 and #22 pending review.
Do not publish the archive; retain beta.3 and confirm outstanding native
acceptance before approving Beta.4 for broader use.
