# CODEX Handoff

_Reviewed: 2026-12-17_

## Direction

The project is being planned as a local-first Windows desktop application. The consolidated requirements and proposed architecture, data model, migration principles, risk assessment, and staged roadmap are in [DESKTOP_APP_SPEC.md](DESKTOP_APP_SPEC.md). No desktop functionality has been implemented as part of this planning work.

## Verified current checkout

- Python script application; terminal launcher in `Find_jobs.py`.
- Selenium scraper split between orchestration/persistence in `scraper.py` and browser/extraction implementation in `custom_linkedin_scraper.py`.
- `Filter.py` screens jobs; `matching.py` assesses accepted jobs; `application_pipeline.py` performs staged document generation.
- `database.py` declares `Output/all_jobs.db` and `Output/jobs.db`, both with a `jobs` table; the latter also contains match columns. They are synchronized through separate operations, not one transaction.
- Tkinter imports are in `application_pipeline.py` for file/folder dialogs and text input.
- Configuration paths are project-relative in `config.py`; local settings/profile/data are stored under project folders, with `.env` support and optional `LINKEDIN_PROFILE_DIR`.
- `setup_local.py` creates folders and copies/migrates files only when destinations are absent.
- Updated spec now defines application-document version history, conservative job identity/deduplication, two-database reconciliation, and a dry-run/idempotent migration contract.
- Requirements declare `openai`, `selenium`, `langdetect`, and `python-dotenv`; README names Python 3.10+ and Chrome.
- No test directory, test configuration, or CI workflow was found in the inspected tree. `maintenance/testing.py` was not run.
- The local `main` checkout reported in sync with `origin/main` and clean at audit time. No fetch or live service execution was performed in this planning task.

## Recommended next work

Phase 1 should deliver a working PySide6 shell with workflow readiness, a basic job list, a reviewed safe import, and GUI backup/restore. Automated tests begin in Phase 1. Exercise dry-run/import/rollback/idempotency and backup recovery against copies of representative real SQLite databases. Preserve source DBs untouched until successful validation and explicit user acceptance. User-selected data folders and any permanent deletion choices are handled explicitly in the UI; default lifecycle is archive/preserve. Keep GUI modules out of business services and do not perform live LinkedIn/API calls in routine tests.

## Agreed data decisions

- One canonical SQLite database; legacy two-database import retains source originals.
- Stable internal job identity; prefer LinkedIn numeric ID, then canonical URL; use conservative exact fingerprints when identifiers are absent. Fuzzy matches are review candidates, never automatic merges. Reposts with new IDs remain distinct related vacancy episodes.
- Screening/matching runs and job versions are historical records. Application history is independent of vacancy updates/archive. Multiple applications may refer to a vacancy; manual applications need no job link.
- `application_documents` tracks CV/cover-letter/other file path, version, generation date/mode, and non-secret metadata. Files remain on disk; document versions may be linked from application events. Generation never marks submission.
- OpenAI is the initial provider behind a small provider-independent interface; no multi-provider system planned now.
- Application DB/settings/logs/backups live in per-user app data; candidate/generated files stay in user-selected locations; browser profile and credentials have separate protected locations. GUI backup/restore includes linked files only when selected and reports missing/excluded files.
- Default is archive/preserve. Permanent deletion is an explicit user action and must not cascade into application/event/document history.

## Privacy

Treat CVs, candidate prompts, feedback, generated documents, databases, logs, `.env`, API keys, and browser profiles as private. Preserve fictional example materials as examples only. Do not commit credentials or personal data. Keep application submission an explicit user-recorded action; document generation must never imply submission.
