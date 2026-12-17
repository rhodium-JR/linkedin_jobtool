# AGENTS.md

## Project purpose
This repository contains a local Python workflow for collecting LinkedIn job listings, filtering and matching them, and preparing tailored CV and cover-letter documents.

## Technology and architecture
- Python 3.10+.
- Selenium-controlled Chrome for LinkedIn browsing and scraping.
- SQLite for the scraped-job database and accepted-job/matching database.
- OpenAI Responses API for AI filtering, matching, and application-document stages.
- Tkinter file/folder/dialog prompts in the application pipeline.
- LaTeX is used for CV and cover-letter source documents.

## Main entry points
- `Find_jobs.py`: interactive launcher for scraping, filtering, matching, maintenance, and application generation.
- `scraper.py`: scraper orchestration, event callbacks, extraction persistence, language detection, and scrape statistics.
- `Filter.py`: basic and AI screening.
- `matching.py`: AI assessment of accepted jobs against candidate evidence.
- `application_pipeline.py`: staged CV and cover-letter generation, including quick and finalisation modes.
- `setup_local.py`: creates local runtime folders and initialises/migrates personal profile files.

## Important modules and data flow
- `custom_linkedin_scraper.py`: Selenium scraper implementation and event/query data structures.
- `config.py`: project paths, local/example configuration selection, and model settings.
- `database.py`: SQLite schemas, connections, and synchronisation helpers.
- `progress_tracker.py`: terminal progress and local runtime history.
- Scraping writes discovered jobs to `Output/all_jobs.db`.
- Filtering updates screening state in the master database and synchronises accepted jobs to `Output/jobs.db`.
- Matching stores scores and explanations in the accepted-jobs database.
- Application generation reads candidate material from `My_Profile/` and prompt stages from `examples/application_pipeline/`, then writes generated documents under `Applications/`.

## Local/private data and security
- Never commit `.env`, API keys, LinkedIn browser-session data, personal candidate material, generated applications, databases, logs, or other user-specific data.
- Respect the existing `.gitignore`; inspect it before changing privacy-related paths.
- Do not replace or migrate over existing personal files. Preserve the no-overwrite behaviour in `setup_local.py`.
- Treat public John Smith example materials as fictional demonstration data, never as the user's credentials.
- Do not log secrets or include private candidate content in public documentation, issues, or commits.
- LinkedIn automation must respect applicable terms, rate limits, and law.

## Development conventions
- Keep changes focused and compatible with the existing script-based architecture.
- Reuse the shared configuration and database helpers rather than duplicating paths or schemas.
- Preserve existing database records and schema compatibility. Do not perform destructive migrations without explicit approval and a backup plan.
- Keep personal configuration separate from public example defaults.
- Do not claim live LinkedIn or OpenAI integration tests have passed unless they were actually run.

## Setup and execution
- Install dependencies with `python -m pip install -r requirements.txt`.
- Initialise local folders and example profile files with `python setup_local.py`.
- Add a valid `OPENAI_API_KEY` to the root `.env` file.
- Launch the interactive workflow with `python Find_jobs.py`.
- Run the application pipeline with `python application_pipeline.py`, `python application_pipeline.py --quick`, or `python application_pipeline.py --finalise`.

## Dependencies
The declared runtime dependencies in `requirements.txt` are:
- `openai`
- `selenium`
- `langdetect`
- `python-dotenv`

Chrome is also required for the Selenium workflow. Use a compatible installed Chrome/ChromeDriver setup.

## Testing
No automated test suite or test command has yet been verified in this repository. Before changes, inspect for tests and CI workflows. At minimum, run Python syntax compilation on changed Python files and relevant focused checks. Do not run live scraping or API calls as routine tests.

## Documentation and handoff
Keep `README.md` accurate for user-facing setup and operation. Update `CODEX_HANDOFF.md` after substantial development work with verified status, decisions, risks, and next steps.
