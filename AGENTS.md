# AGENTS.md

## Project purpose
This repository is transitioning to a standalone local desktop application for collecting LinkedIn job listings, screening and matching jobs, and preparing application materials. The canonical database is the sole supported store for ongoing application operations.

## Technology and architecture
- Python 3.10+.
- Selenium-controlled Chrome for LinkedIn browsing and scraping.
- SQLite canonical database for all ongoing desktop operations; the two legacy databases are read-only import sources.
- OpenAI Responses API for AI filtering, matching, and application-document stages.
- Tkinter file/folder/dialog prompts in the application pipeline.
- LaTeX is used for CV and cover-letter source documents.

## Main entry points
- `launch_jobtool.py`: PySide6 desktop application entry point.
- `Find_jobs.py`, `scraper.py`, `Filter.py`, `matching.py`, and `application_pipeline.py`: historical script workflows retained during the staged desktop replacement; they are not supported for ongoing application operations.
- `setup_local.py`: creates local runtime folders and initialises/migrates personal profile files.

## Important modules and data flow
- `custom_linkedin_scraper.py`: Selenium scraper implementation and event/query data structures.
- `config.py`: project paths, local/example configuration selection, and model settings.
- `database.py`: SQLite schemas, connections, and synchronisation helpers.
- `progress_tracker.py`: terminal progress and local runtime history.
- Ongoing desktop operations use the canonical SQLite database behind services and repositories.
- `Output/all_jobs.db` and `Output/jobs.db` are historical import sources only. Do not use them for new application operations, write to them, or overwrite/delete them.
- Retain the manual import path for one-off historical migration. Preserve import review, backups, validation, canonical schema migrations, and recovery safeguards.
- Candidate files and generated documents remain local and are accessed only by the workflow that needs them.

## Local/private data and security
- Never commit `.env`, API keys, LinkedIn browser-session data, personal candidate material, generated applications, databases, logs, or other user-specific data.
- Respect the existing `.gitignore`; inspect it before changing privacy-related paths.
- Do not replace or migrate over existing personal files. Preserve the no-overwrite behaviour in `setup_local.py`.
- Treat public John Smith example materials as fictional demonstration data, never as the user's credentials.
- Do not log secrets or include private candidate content in public documentation, issues, or commits.
- LinkedIn automation must respect applicable terms, rate limits, and law.

## Development conventions
- Keep changes focused and aligned with the standalone desktop and canonical-service architecture. Do not preserve legacy CLI interfaces solely for backward compatibility.
- Reuse the shared configuration and database helpers rather than duplicating paths or schemas.
- Preserve imported historical records and canonical database compatibility. Do not perform destructive migrations without explicit approval, a backup, and a recovery plan. Never modify or delete original legacy database files.
- Keep personal configuration separate from public example defaults.
- Do not claim live LinkedIn or OpenAI integration tests have passed unless they were actually run.

## Setup and execution
- **Interpreter rule:** use only the repository `.venv\Scripts\python.exe` for Python, pip, tests, scripts, and development tools. Never use bare `python`, `py`, or global pip after `.venv` is established.
- Create the environment once with an installed compatible runtime, for example `py -3.12 -m venv .venv` (this bootstrap is only used when `.venv` does not exist).
- Install dependencies with `.venv\Scripts\python.exe -m pip install -r requirements.txt`.
- Initialise local folders and example profile files with `.venv\Scripts\python.exe setup_local.py`.
- Configure API access only for desktop workflows that need it; secrets must remain in local environment/configuration and must never be logged or committed.
- Launch the supported desktop application with `.venv\Scripts\python.exe launch_jobtool.py`.
- Historical script entry points are not supported for ongoing operations. Keep them only as source material until replacement desktop workflows are implemented; do not make a broad removal exercise part of an unrelated change.
- Run automated tests with `.venv\Scripts\python.exe -m pytest`.
- For Codex tasks, pass the explicit `.venv\Scripts\python.exe` path in every command. Desktop Codex has no repository setting documented here that guarantees automatic interpreter selection.

## Dependencies
The declared runtime dependencies in `requirements.txt` are:
- `openai`
- `selenium`
- `langdetect`
- `python-dotenv`

Chrome is also required for the Selenium workflow. Use a compatible installed Chrome/ChromeDriver setup.

## Testing
Automated tests are under `tests/` and are run with `.venv\Scripts\python.exe -m pytest`. Use temporary databases and synthetic fixtures; mock browser and API dependencies. Do not run live scraping or API calls as routine tests.

## Documentation and handoff
Keep `README.md` accurate for user-facing setup and operation. Update `CODEX_HANDOFF.md` after substantial development work with verified status, decisions, risks, and next steps.
