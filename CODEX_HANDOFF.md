# CODEX Handoff

_Last reviewed: 2026-12-17_

## Project
Local Python LinkedIn job workflow: scrape vacancies, apply basic/AI filters, assess candidate fit, and generate tailored CV and cover-letter documents.

Repository: `rhodium-JR/linkedin_jobtool`  
Default branch: `main`

## Verified architecture
- Python 3.10+ script-based application.
- Selenium/Chrome scraper in `custom_linkedin_scraper.py`, orchestrated by `scraper.py`.
- SQLite storage managed by `database.py`: master scraped jobs in `Output/all_jobs.db`, accepted/matched jobs in `Output/jobs.db`.
- `Filter.py` applies configurable basic filters followed by OpenAI screening.
- `matching.py` assesses accepted jobs with the OpenAI API.
- `application_pipeline.py` generates CV and cover-letter documents using staged prompts in `examples/application_pipeline/`.
- `Find_jobs.py` is the interactive launcher.
- `config.py` centralises paths, local/example settings, and model configuration.
- `setup_local.py` creates local folders and migrates/initialises personal profile files without overwriting existing destinations.
- `progress_tracker.py` records local timing history.

## Main user workflows
1. Run `python setup_local.py` for local setup.
2. Configure `.env` with `OPENAI_API_KEY`.
3. Configure local search/filter settings and candidate profile material.
4. Run `python Find_jobs.py`:
   - scrape, filter, and match jobs;
   - generate a full or quick application;
   - finalise an annotated cover letter.
5. Review generated LaTeX documents before using them.

The full application pipeline includes job analysis, candidate evidence analysis, optional writing-style and feedback analysis, strategy, CV tailoring, initial letter generation, independent critique, and letter revision. Quick mode omits the separate style/feedback analysis and critique/revision stages. Finalisation is a separate mode.

## Privacy boundaries
Personal files, credentials, browser-session data, databases, logs, and generated applications are intended to remain local and are covered by `.gitignore`. Public John Smith materials are fictional examples. Preserve the setup script's no-overwrite behaviour.

## Repository and workspace status
- GitHub repository is public; default branch is `main`.
- Branch search returned `main` and `feature/headless-filter-language-cleanup`.
- Root `AGENTS.md` and `CODEX_HANDOFF.md` did not exist when inspected; these onboarding documents have now been added.
- No local Git checkout is mounted in this session. Therefore local branch checkout, uncommitted changes, and working-tree cleanliness cannot be determined.
- The uploaded `Job_Scraping.zip` is an older snapshot with a different layout and retired files. Do not use it to overwrite or infer the live repository.
- No automated tests or CI test workflow have yet been verified.
- No live LinkedIn scrape or OpenAI API integration test has been run as part of onboarding.

## Known limitations and risks to investigate
- LinkedIn page structure and authentication behaviour can change; Selenium scraping needs live validation.
- OpenAI calls require a valid key, network access, and suitable model identifiers.
- The application pipeline uses desktop Tkinter dialogs and therefore expects a graphical desktop session.
- SQLite schemas and processing statuses are shared across scraping, filtering, and matching; changes must preserve state and existing records.
- Current code review has only covered the primary workflow modules, not every repository file or every execution path.

## Next steps
1. Inspect the complete current repository tree, existing CI/workflows, and any tests.
2. Review scraper orchestration versus `custom_linkedin_scraper.py` for duplicated responsibilities and lifecycle/error handling; do not remove either without dependency analysis.
3. Audit database state transitions and synchronisation between the two SQLite databases.
4. Audit OpenAI response validation, retry/error handling, and model configuration.
5. Review maintenance utilities, imports, and documentation against the live tree.
6. Establish a safe local test strategy using fixtures/mocked browser and API responses; avoid real LinkedIn/API calls.
7. Update this handoff after verified implementation or test work.
