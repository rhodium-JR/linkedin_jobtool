# LinkedIn Job Tool

A local Windows desktop application for collecting job listings, filtering them, assessing suitability and preparing application documents.

**Packaged beta (end users):** extract the complete portable Windows x64 release and launch `LinkedInJobTool.exe`. No Python installation is required. See [PORTABLE_WINDOWS.md](PORTABLE_WINDOWS.md) for private workspace selection, existing installation compatibility, prerequisites, build and safe upgrade instructions.

## Development from source � first-time setup

1. Install Python 3.10+ and Chrome. Create the project-only virtual environment from an installed Python launcher/runtime: `py -3.12 -m venv .venv` (or replace `3.12` with an installed compatible version). This is the only setup command that uses the system Python; all subsequent Python and pip commands must use `.venv\Scripts\python.exe`.
2. Install project dependencies with `.venv\Scripts\python.exe -m pip install -r requirements.txt`.
3. Run `.venv\Scripts\python.exe setup_local.py`.
4. Add your OpenAI API key to the root `.env` file.
5. Replace the working files created in `My_Profile/` with your own information. The public `.example` files are starter copies; your working files are Git-ignored.
6. Run `.venv\Scripts\python.exe launch_jobtool.py` to start the supported desktop job-search workflow.

### Everyday Windows use

If the virtual environment and private files are already configured, double-click
`launch_jobtool.bat` in the repository (or run `.venv\Scripts\python.exe launch_jobtool.py`
from its root). No installer or additional setup is required.

On first use, the default canonical database is created at
`%LOCALAPPDATA%\LinkedInJobTool\jobtool.sqlite3`. To bring across existing
vacancies, screening decisions and matching scores, choose **Database → Import legacy databases**
and select `Output/all_jobs.db` first and `Output/jobs.db` second. Review the
read-only comparison, resolve any conflicts and explicitly accept the validated
staging database. The originals are preserved; activation backs up the previous
canonical database. Check imported scores and decisions before running any paid
work. Matching Pending/Outdated preserve protected imported-only assessments;
Force deliberately permits reassessment.

The app opens on **Dashboard**. Select a reporting period to review new
vacancies, usable matches scoring 70 or above, actual submissions and the
submission chart. Active applications, processing queues, recruitment attention
and recent activity always describe current or latest recorded information, not
the selected reporting period. Click a count to inspect its population; this
never starts processing or paid work. Reset filters in Job Database or clear the
Dashboard selection in Applications to return to the normal view.

Use **Find jobs** for Scraping, Filtering and Matching. **Database > Open
database location** opens the directory of the currently active database.
Use **Job Database** to search title, company or location, restrict the
first-discovery date (today, last 3/7/30 calendar days including today, or all dates),
set a minimum score (for example 70), choose **Matched (any score)**, and
**Hide submitted**. The Scraped date column uses local calendar dates, not
posting, last-seen or assessment dates; unknown dates are included only in All
dates. Click column headers to sort by first discovery or score. The matched
filter includes valid imported and historical scores with their provenance labels.
Hide submitted uses explicitly recorded submissions, including archived attempts,
not inferred recruitment statuses. These filters are for review, not for changing
paid execution scope. Double-click a vacancy for its description and matching
rationale or select it and choose **Prepare application**.

The Stage column distinguishes effective screening, current and historical
matches, rejections, review-required assessments and actual submissions.
Choose **Reset filters** to restore the default active-vacancy view. Use
**Open links** for selected stored vacancy URLs (with confirmation for more
than five distinct URLs). Use **Columns** to show or hide optional columns,
drag headers to rearrange them, and **Reset columns** to restore the default.
Column preferences are saved locally beside the active database.

For a first paid application test, select **Quick generation**, review the
evidence, run Preflight and check the confirmed maximum invocation ceiling:
five logical stages, up to 15 invocations at the default three attempts each.
To edit, register the resulting documents, create working copies, and use
**Working copies → Open in editor** (system association or a chosen executable).
Compile externally if preferred; only record a submission after actually applying.

### Project Python environment

The repository uses only `.venv/`; it is excluded from Git. In PowerShell, activate it with `\.venv\Scripts\Activate.ps1` if desired, but commands and scripts should still use the explicit interpreter path so they do not depend on shell activation or PATH. Install packages only with `.venv\Scripts\python.exe -m pip`. Run tests with `.venv\Scripts\python.exe -m pytest` (after installing the test dependencies). If `.venv` is missing, create it using an installed compatible Python 3.10+ runtime, then install requirements. Do not silently fall back to a global interpreter.

Codex and other coding agents should follow the same rule from `AGENTS.md`. Codex desktop does not expose a documented project setting that forces every terminal command to a particular Python interpreter; project instructions are the reliable repository-level control. IDEs may additionally be pointed at `.venv\Scripts\python.exe` in their interpreter settings.

For desktop development and tests, install `.venv\Scripts\python.exe -m pip install -r requirements-dev.txt`. Start the desktop application with `.venv\Scripts\python.exe launch_jobtool.py`; run its tests with `.venv\Scripts\python.exe -m pytest`.

## Canonical database upgrade and recovery

The desktop application uses schema version 5. On opening a supported older canonical database it reserves the application task gate, creates a timestamped integrity-checked backup beside the database, and upgrades in a background worker. Existing data and historical source databases are preserved. Keep the backup until you have verified the upgrade. If the upgrade fails, the original transaction rolls back; the application reports the failure and does not substitute an empty database. Close other processes using the database before upgrading, activating or restoring it.

The existing Restore control accepts valid version 4 or 5 canonical backups. Version 4 is upgraded in a separate staging copy; the selected backup is not modified and the active database is only replaced after validation and preservation of the prior active database. Database backups do not include external application documents. Version 5 application storage identities survive backup/restore; a restored pre-v5 record has no original v5 storage identity and is assigned one during its migration. Historical folder reconciliation remains a later, deliberate workflow.

Phases 6B–6E implement local application tracking, material preparation, durable generation, document registration, working copies, historical imports and optional restricted PDF compilation as backend services. Phase 6F exposes them in the desktop Applications workspace through the existing task coordinator. No document generation, editing, compilation or approval records a recruitment submission.

## Using the Applications workspace

- Select one vacancy in Job Database or Matching and choose **Create application**. Review its stored vacancy and advisory match; either open an existing attempt or explicitly create a separate one. **New manual** permits tracking without a canonical vacancy, match, or description.
- Use **Preparation** for full or quick generation. Review the selected evidence, style references, model and settings using **Preflight**. A successful preflight is read-only. **Review and run** presents the exact frozen plan and new-request ceiling; Decline is the default. Changing inputs or selection invalidates the plan. Registration after execution is optional and separately indicated in confirmation.
- **Run history** presents durable outcomes and request/token metadata; select a run to inspect its stages, verify retained artifacts, register available documents, review a linked resume or inspect/reconcile interrupted checkpoints. Reconciliation does not regenerate content. A resume is a new linked run; it can require zero new requests, or explicitly authorised new requests.
- **Documents** lists immutable versions and their lineage. Select a version to inspect integrity, preview verified text, open its folder, create an editable working copy, compile a verified TeX source or approve exact bytes. In **Working copies**, open the separately captured copy in an editor, register an edited version, or for a cover letter register an annotated version and select its P10 finalisation action. Originals and prior versions are retained. Historical import is explicit; it does not imply actual submission.
- PDF compilation is optional. Only a trusted local MiKTeX pdfLaTeX installation and reviewed permitted source are supported; acknowledgement is required. Compiler availability is not a successful compilation. The restrictions are not a complete OS filesystem sandbox. Editor/optional compiler settings may be remembered privately in `user_data/application_tools.json`.
- **Tracking** records actual submission and optional exact matching/document references, recruitment events, status corrections, notes and archive/restore. Generation and approval do not change submission. Use the actual date or explicitly mark a genuinely unknown historical date. Unsaved note drafts are retained per application within the session; save them before exit or restoring another database. Closing or replacing the database prompts for an explicit discard decision. Replacement clears temporary guidance, cached records and reviews rather than associating them with possibly reused numeric IDs.
- All longer operations share the global desktop task gate. Cancel is cooperative and an in-flight provider request may finish. Private application files are outside SQLite; back up both the canonical database and every private application storage parent (the default is `Applications/`). A database-only restore does not restore documents or resolve ambiguous historical folders.

The compact Applications summary uses canonical metadata; Settings and Prompt Manager are available from the heading cog. Some wide tables require horizontal scrolling at the minimum window width; resize or collapse the review pane to give the selected table more space. Cancelling an optional evidence-file picker leaves the previous selection intact; use Clear to remove that role's selection. Run history shows the selected application's durable stage accounting, with uncertain or unavailable token totals labelled accordingly. If approval warnings change after review, inspect and confirm again.

## Preparing private application materials

The desktop workflow uses `My_Profile/Master_CV.tex` as its primary factual source; replace the fictional starter with your actual CV. Optional `My_Profile/Transferable_Skills_Evidence_Bank.txt`, `prompts/Candidate_Profile.txt`, and additional private factual files are included only when deliberately selected. `prompts/Search_Preferences.txt` can be selected as preferences, not experience. Previous letters (`.txt`, `.tex` or `.md`) must be explicitly selected for style analysis; deliberately vet and select a letter separately if it should also supply factual evidence. Keep additional private evidence in `My_Profile/`, `application_materials/` or another private location outside Git. Known examples and obvious placeholders are excluded even when copied/renamed; this does not verify that every selected claim is true.

Keep the actual letter layout in `My_Profile/Cover_Letter_Template.tex`. The established article-based template uses recipient, job and body fields; a structurally compatible letter-class template is also supported. The CV's P04 revision macro is added only to a derived in-memory source if missing, with colour support if required; the actual CV is not changed. No compiler is needed for local preparation, and structural checks are not a compilation test.

Put recurring wording preferences/corrections in private `My_Profile/Feedback_Notes.txt` (optional; do not use the unedited example as feedback). In the desktop Preparation tab, enter application-specific guidance (the backend also supports a separately selected guidance file or applicant comments). Keep personal wording constraints in these private materials. The new service resolves each P01–P10 instruction from `prompts/application_pipeline/<bundled filename>` when a local override exists; otherwise it uses the matching `examples/application_pipeline/` default. Create the private override directory only if needed. An invalid override is reported rather than silently replaced. The three older private writing prompts are not concatenated into the new workflow.

Application settings use an explicit selected model, then `APPLICATION_MODEL` from the process environment, then project `.env`, then the established default `gpt-6.1-terra`. Local preparation does not require credentials, but paid execution will. Model/credential presence and structural checks do not verify external compatibility. Application output paths are planned within the private `Applications/` root by default; no directory or generated file is created by preparation. P01–P10 execution requires a reviewed frozen plan and explicit authorisation.

## Application documents and optional compilation (backend, Phase 6E)

The managed application folder contains immutable generation runs, registered document versions, independent editable working copies and isolated compilation directories. A manual edit is registered deliberately as a new version; never edit a registered source in place. Annotated cover letters can be registered and explicitly selected for P10 finalisation. Earlier versions and submitted-document references remain unchanged. Review generated content and revision markers before approving a version.

The optional compiler service initially supports directly configured MiKTeX `pdflatex` only. No compiler or editor is required for tracking or generation. Compiler presence is not evidence that compilation works; verify with a harmless synthetic document before relying on it. The local compiler and packages must already be installed and trusted. Compilation uses a restricted self-contained LaTeX subset, disables shell escape and package installation, uses bounded passes/time and isolates the working directory. It is **not an operating-system filesystem sandbox**; explicit safety acknowledgement is required. External assets, arbitrary command strings, XeLaTeX, LuaLaTeX and latexmk are not supported in this phase. Compiler diagnostics and temporary files remain private. The installed MiKTeX could not be successfully invoked in the managed development sandbox, so native successful compilation remains to be verified.

Back up both the SQLite database and the associated managed application folders. A database-only backup does not contain generated documents, working copies, PDFs, logs or frozen inputs. Restoring an older database can leave unmatched private folders; do not rename, delete or automatically adopt them by employer/title label. Recovery verifies canonical storage identities and fingerprints and only settles explicitly authorised recoverable publication. For coordinated backups and relocation use **Settings > Backup & storage** (Round 6B).

## Historical application-generation pipeline (reference only)

The following describes the existing script functionality retained as source material for the desktop replacement. These terminal entry points are **not supported for ongoing operations**; the desktop is the sole supported workflow. In particular, the legacy generator does not register canonical applications or prevent overwriting existing output files.

From the `Find_jobs.py` menu, choose option 6 for the full application workflow or option 7 for quick generation. You can also run `.venv\Scripts\python.exe application_pipeline.py` for the full workflow or `.venv\Scripts\python.exe application_pipeline.py --quick` for quick generation. The pipeline uses the files in `My_Profile/`:

- `Master_CV.tex`: your original factual CV.
- `Transferable_Skills_Evidence_Bank.txt`: examples supporting your transferable skills.
- `Cover_Letter_Template.tex`: your LaTeX letter template.
- `Previous_Cover_Letters/`: optional previous letters in plain-text `.txt` format.
- `Feedback_Notes.txt`: optional recurring feedback and writing preferences. Copy the blank `Feedback_Notes.example.txt` starter and keep your working file private.

The script asks you to select a job-description `.txt` or `.md` file, choose an output folder and enter any vacancy-specific instructions. The full workflow runs the analysis, evidence, writing-style, feedback, strategy, CV-tailoring and cover-letter stages. An independent critic reviews **both the tailored CV and cover letter** before the cover letter is revised. Quick mode keeps the essential job analysis, candidate evidence, strategy, CV tailoring and cover-letter generation, but skips the separate writing-style and feedback analyses, independent critique and revision stages.

Review `Tailored_CV.tex` and `Cover_Letter_For_Your_Review.tex` in the generated application folder. Add your own LaTeX comments to the cover letter. You can finalise it at any later time: choose option 8 in the `Find_jobs.py` menu, or run `.venv\Scripts\python.exe application_pipeline.py --finalise`, then select the annotated file to produce `Final_Cover_Letter.tex`. Finalisation is independent of generating a new application.

The pipeline uses the configured `APPLICATION_MODEL` and requires a valid OpenAI API key in `.env`. It does not perform live employer web research; P01 only uses information supplied in the job description or by the user. Generated intermediate analyses are retained in the application folder for traceability.

## Folder guide

- `My_Profile/`: public `.example` starter files plus your local working CV, transferable-skills evidence, cover-letter template and optional previous letters. The working files are the normal application-generation inputs and are Git-ignored.
- `defaults/example_profile/`: protected John Smith example files used to restore missing starter files and for demonstrations.
- `prompts/`: local prompt instructions.
- `searches/` and `filters/`: personal search and filtering settings.
- `Applications/`: generated application folders.
- `Output/`: databases and logs.
- `Debugging/`: diagnostic output and history.
- `linkedin_profile/`: persistent browser session data.

## The John Smith example profile

John Smith is fictional. His CV, education, employment, skills, publications, contact details and previous letters are invented. The Bell Labs advert is also fictional. These materials are provided to demonstrate the structure and intended use of the tool; they are not genuine credentials and must never be submitted as a real application.

The repository contains a protected copy under `defaults/example_profile/` and matching `.example` copies under `My_Profile/`. Running setup creates the working files from the protected defaults. If a working file is missing, setup restores it and prints a warning. A restored example is not evidence about the person using the tool. Working files are Git-ignored so replacing them does not publish personal information.

Previous cover letters are optional. If none are available, leave `My_Profile/Previous_Cover_Letters/` empty or retain the supplied demonstration file until you are ready to replace it.

## Existing installations

Run `.venv\Scripts\python.exe setup_local.py` after updating the repository. The setup process migrates legacy application materials into `My_Profile/` only when the new destination is absent. Existing personal files are never overwritten.

## Privacy

The public John Smith files are fictional examples. Replace them locally with your own material. Never commit personal CVs, cover letters, skills evidence, API keys, databases, generated applications, logs or browser-session data. Review GitHub Desktop's Changes list before every commit.

Respect LinkedIn's terms, rate limits and applicable laws. This project is not affiliated with LinkedIn.

## Analytics backend (Phase 7A)

The canonical database now supports read-only statistical reports through the
Qt-independent Analytics service. See [the statistical metric catalogue](ANALYTICS_METRICS.md)
for the API, denominators, archive/date conventions, imported-data limitations
and token coverage. Schema remains version 5. Alpha round 5A adds the operational
Dashboard and submission chart. Round 5B adds the detailed Analytics workspace.
All reports use recorded facts, not predictions or
automatic changes to filters/matching, and never invoke paid AI or submit
applications.

## Workspace readiness and configuration shortcuts

The coloured status beside the application heading summarises local setup and
external compatibility. Click it to see individual workflow status and refresh
local checks. **Files ready** means the relevant files are locally valid but
one or more external services have not yet been verified for the active
configuration. Previous successful verification remains green when the
configuration still agrees and is explicitly distinguished from current
verification. The programme records genuine successful workflow activity,
not a paid connectivity test; it never contacts LinkedIn or OpenAI merely to
check readiness. An actual blocking failure is distinguished from temporary
failure or cancellation. A fresh launch labels retained verification as historical, not a new live test.

In Find jobs > Filtering, use **Filter terms** (opens the integrated exclusion editor),
**Filter prompt** and **Search preferences**. In Matching > Evidence, use
**Open files** for the matching prompt, candidate profile and optional CV,
skills evidence and applicant comments. Local files take precedence over
bundled examples; a fallback is identified. Edit the personal working files through Settings or externally
using your existing tools and reload configuration. These shortcuts do not
enable optional evidence, edit files automatically or move prompts. The
workspace-readiness.json metadata beside your database is private and
Git-ignored; it contains no API key or raw evidence.


## Alpha round 4: using private application folders and tracking interviews

- Select a vacancy and **Create application**. Creating a separate attempt
  immediately reserves its own readable folder and exports `Job_Description.txt`;
  this is local work, not document generation or submission. **Folder parent**
  changes the existing private destination for future folders only. The default
  remains `Applications/`. Existing applications and registered files stay put.
- Use **Open application folder** in Overview. The adjacent action menu can
  open the original exported description or vacancy URL, and **Prepare folder /
  export description** retries a failed export for the same application. It also
  explicitly prepares an older/manual record without existing managed storage;
  do this before generation to use the chosen new parent. An existing edited
  description is preserved. Never rename or relocate a managed directory by hand.
- Each new folder contains `identity.json`, `Job_Description.txt`, and, as used,
  `runs/<run-id>/`, `documents/`, `working/<copy-id>/` and `compilation/`.
  Use the Documents workspace to register edited versions rather than altering an
  immutable original; new working-copy TeX files have readable names `CV.tex`
  and `Cover_Letter.tex`. Back up the canonical database and every private parent.
- In **Tracking**, record actual submission separately. Record an interview as
  scheduled or completed with its actual/appointment date and explicit round;
  reschedule or complete with the same number. Select an original interview event
  to correct its round and supply a reason. Mark recruitment explicitly ongoing
  when appropriate. Historical unknown dates/rounds are not guessed.
- When eligible, **Review inactive applications** shows unresolved cases with two
  elapsed calendar months since submission or latest reliable recruitment activity.
  Review/check the intended cases before confirming; unchecked and ineligible
  cases are untouched. This records a presumed unsuccessful outcome, never a real
  rejection date. A subsequent actual response can reopen the case. Nothing is
  marked automatically or submitted externally.
- Last-known successful workspace readiness can remain green across restarts,
  with its previous verification date shown. It does not mean another live test
  occurred. A changed configuration, missing credentials or a known blocking
  failure changes readiness; a different present credential across restart is
  not detectable without compromising the no-stored-fingerprint policy.

## Using Analytics (Alpha round 5B)

Select **Analytics** to inspect application activity, recruitment outcomes,
matching effectiveness, scraping and screening, or AI usage. The selected tab
loads in the background; wait for its current report before drilling down or
exporting. The reporting period defaults to All time; choose a date range and
aggregation, or use Reset to clear all filters. Relevant tabs also offer exact
company/location, outcome, submission age, score origin/range, or funnel
threshold filters. Enable remembering them in Settings > Appearance & preferences if desired.

Hover over charts for counts, open **Definitions and coverage** for methodology,
and scroll to **Supporting tables** for exact values and denominators. Click
linked cards or select a supported table row and open its population in the
existing workspace; clear the Analytics selection there to return to normal.
Export the selected aggregate table to CSV using the explicit file picker.

Actual submissions, not created applications, count towards application activity.
Current inventory is independent of reporting dates. Previous matching scores
captured at submission are distinct from today's usable scores; imported scores
are separately labelled. Recorded responses and interview/offer rates are
observations, not predictions. Unknown dates and tokens remain unavailable;
AI usage is known recorded accounting, not a billing statement or cost estimate.
Analytics never launches scraping, AI, application generation or submission.


## Alpha round 6A: Settings and Prompt Manager

Click the **Settings cog** in the heading when no workflow is active. No setup
wizard is required. Settings uses the existing private files and local-first
resolvers; it never copies every shipped example or changes canonical records.

- **General** shows the database/schema, configuration root, readiness and
  parent for new application folders. Changing the parent affects future folders
  only. Open the directories directly; validated database relocation is in Backup & storage.
- **Scraping** manages the existing search triples (name, country, full LinkedIn
  search URL) and browser-profile path. Duplicate/edit/reorder/remove searches;
  the URL retains its supported query parameters. Profile settings use
  `LINKEDIN_PROFILE_DIR`; saving does not start Chrome.
- **Filtering** edits the four ordered exclusion lists, including rejection
  reasons. Add/edit/remove, paste one term per line (optional tab and reason),
  search and move terms. Duplicate normalised terms and empty rows are marked in
  the count. Custom Python is not rewritten; continue to edit it externally.
- **Matching** exposes prompt, factual profile, optional CV/skills/guidance and
  current-session evidence selections. These require explicit opt-in; changing
  a file alone never enables it. The same choices remain in Find jobs > Matching.
- **Applications** selects default Master CV, cover-letter template, optional
  skills, archive and feedback paths, and trusted external editor/compiler
  configuration. Originals open externally, rather than editing LaTeX in a new
  IDE. Optional evidence and style letters still require explicit selection
  in Preparation. No document generation or compilation is triggered.
- **AI configuration** independently configures screening, matching and
  application-generation defaults. Existing environment values take precedence
  over `.env`, then defaults. Environment-controlled values are read-only here;
  explicit per-run application options are still supported. The API key is never
  shown; set it externally as before. No compatibility check is a paid request.
- **Prompt Manager** selects the actual screening/matching prompts, preferences,
  candidate profile, applicant guidance and P01–P10, with search, word/character
  counts, structural validation, external opening, revert and restore default.
  The example source is read-only; explicitly confirm creation of a private
  override. Existing personal prompt contents are not rewritten automatically.
- **Appearance & preferences** opts in to remembering ordinary database filters,
  Dashboard periods and Analytics periods/filters at the next launch. Existing
  Job Database column settings are retained. Reset restores those defaults.
  Explicit selections, paid approvals and advanced reassessment are never saved.

Save explicitly. Editors check external changes before overwrite, retain failed
unsaved drafts, and create timestamped backups in ignored `user_data/cfg_backups/`.
For text/literal files, use **Backup history** to load a previous draft and save
it deliberately. Older Round 6A dotenv backups may contain the API key; new
Round 6B backups retain supported non-secret settings only. Protect the old
backups directory along with `.env`. Closing or
switching a dirty editor asks before discarding. Saving changes readiness and
expires affected reviews without running or reassessing anything. Full
configuration precedence and supported keys are in DESKTOP_APP_SPEC.md.

## Alpha round 6B: coordinated backup and storage

Open **Settings > Backup & storage** or **Database > Backup & storage** to create
database-only, configuration-only or complete workspace `.jobtool.zip` archives,
verify them, and inspect backup history. Complete backups include recognised
managed folders across their stored application roots; missing required files
are explicitly reported. Archives are unencrypted and contain private material;
protect the destination. API credentials, raw `.env`, browser sessions and
unrelated files are excluded. Automatic backup is opt-in, runs only while idle,
and retains only the configured number of successful automatic backups within
its own destination/type group.

Restore to unused database and storage destinations, review configuration
conflicts and explicitly accept the validated copy. Original database and
application folders remain in place. Database and managed-folder relocation
also use copy/verify/activate rather than moving or deleting originals. A durable
maintenance journal blocks normal processing after interrupted activation; use
the recovery action in Backup & storage. See [BACKUP_AND_RECOVERY.md](BACKUP_AND_RECOVERY.md)
for the complete privacy, transfer, recovery and format guide. No Windows installer
is introduced in this round.

## Portable Windows beta (end users)

Extract the complete Windows x64 portable release folder and launch `LinkedInJobTool.exe`. Python and administrator rights are not required. Choose your existing source repository as the private workspace to reuse all configuration, active database pointers, recovery journals and application associations without copying; for a genuinely new installation, select the new private workspace. Programme resources are read-only and separate from user data. Existing source launch commands remain supported for development.

See [PORTABLE_WINDOWS.md](PORTABLE_WINDOWS.md) for precise installation, optional Chrome/LaTeX prerequisites, migration and upgrade instructions, private diagnostics, and the reproducible PyInstaller build/release process. This beta is unsigned, and public redistribution requires third-party licensing review. No live external service verification or public publication is implied.

For the private beta.2 acceptance procedure see [BETA_TESTING.md](BETA_TESTING.md), [RELEASE_NOTES_beta.2.md](RELEASE_NOTES_beta.2.md) and [DEPENDENCY_LICENSING.md](DEPENDENCY_LICENSING.md).

### Private beta.3 candidate

The existing source/portable launch and private workspace rules remain unchanged.
For new or newly prepared applications, generation automatically registers verified
CV and letter versions and publishes named editable files. Existing edited files
remain intact; review Run history to recover saved generation outputs without AI.
Use Tasks to review another queued application after the active processing task,
then explicitly confirm its own paid plan. Individual LinkedIn vacancy import and
clearer historical score wording are available. See RELEASE_NOTES_beta.3.md and
PACKAGED_ACCEPTANCE_REPORT.md for the candidate's actual limitations.

### Private Beta.4 candidate

Use **Applications → Export to Excel** for agency-ready application history
(English/German, submission-date range or current filters; actual submissions
by default). During a long task, prepare another application's generation or
another workflow, confirm its exact plan and manage the serial queue in
**Tasks**. Changed inputs require a new review. Pending approvals are never
restored after exit. For a managed UUID-prefixed folder, choose **Convert
historical folder name** in Application Overview; review the target and
validated database copy before activation. Original files remain intact.
See [RELEASE_NOTES_beta.4.md](RELEASE_NOTES_beta.4.md) and
[BETA_TESTING.md](BETA_TESTING.md). Schema 5 and the existing private workspace
remain supported; retain the independently versioned Beta.3 ZIP.
