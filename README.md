# LinkedIn Job Scraping and Application Tool

A local Python workflow for collecting job listings, filtering them, assessing suitability and preparing application documents.

## First-time setup

1. Install Python 3.10+ and Chrome. Create the project-only virtual environment from an installed Python launcher/runtime: `py -3.12 -m venv .venv` (or replace `3.12` with an installed compatible version). This is the only setup command that uses the system Python; all subsequent Python and pip commands must use `.venv\Scripts\python.exe`.
2. Install project dependencies with `.venv\Scripts\python.exe -m pip install -r requirements.txt`.
3. Run `.venv\Scripts\python.exe setup_local.py`.
4. Add your OpenAI API key to the root `.env` file.
5. Replace the working files created in `My_Profile/` with your own information. The public `.example` files are starter copies; your working files are Git-ignored.
6. Run `.venv\Scripts\python.exe launch_jobtool.py` to start the supported desktop job-search workflow.

### Project Python environment

The repository uses only `.venv/`; it is excluded from Git. In PowerShell, activate it with `\.venv\Scripts\Activate.ps1` if desired, but commands and scripts should still use the explicit interpreter path so they do not depend on shell activation or PATH. Install packages only with `.venv\Scripts\python.exe -m pip`. Run tests with `.venv\Scripts\python.exe -m pytest` (after installing the test dependencies). If `.venv` is missing, create it using an installed compatible Python 3.10+ runtime, then install requirements. Do not silently fall back to a global interpreter.

Codex and other coding agents should follow the same rule from `AGENTS.md`. Codex desktop does not expose a documented project setting that forces every terminal command to a particular Python interpreter; project instructions are the reliable repository-level control. IDEs may additionally be pointed at `.venv\Scripts\python.exe` in their interpreter settings.

For desktop development and tests, install `.venv\Scripts\python.exe -m pip install -r requirements-dev.txt`. Start the desktop application with `.venv\Scripts\python.exe launch_jobtool.py`; run its tests with `.venv\Scripts\python.exe -m pytest`.

## Canonical database upgrade and recovery

The desktop application uses schema version 5. On opening a supported older canonical database it reserves the application task gate, creates a timestamped integrity-checked backup beside the database, and upgrades in a background worker. Existing data and historical source databases are preserved. Keep the backup until you have verified the upgrade. If the upgrade fails, the original transaction rolls back; the application reports the failure and does not substitute an empty database. Close other processes using the database before upgrading, activating or restoring it.

The existing Restore control accepts valid version 4 or 5 canonical backups. Version 4 is upgraded in a separate staging copy; the selected backup is not modified and the active database is only replaced after validation and preservation of the prior active database. Database backups do not include external application documents. Version 5 application storage identities survive backup/restore; a restored pre-v5 record has no original v5 storage identity and is assigned one during its migration. Historical folder reconciliation remains a later, deliberate workflow.

Phase 6B implements local application tracking, document metadata and generation persistence services. Phase 6C adds local, read-only preparation of application materials, prompts, templates, settings and provenance. They are not yet exposed in an Applications workspace. No paid application generation, file publication, external editing, PDF compilation or historical document import is enabled by these stages.

## Preparing private application materials

The upcoming desktop workflow uses `My_Profile/Master_CV.tex` as its primary factual source; replace the fictional starter with your actual CV. Optional `My_Profile/Transferable_Skills_Evidence_Bank.txt`, `prompts/Candidate_Profile.txt`, and additional private factual files are included only when deliberately selected. `prompts/Search_Preferences.txt` can be selected as preferences, not experience. Previous letters (`.txt`, `.tex` or `.md`) must be explicitly selected for style analysis; deliberately vet and select a letter separately if it should also supply factual evidence. Keep additional private evidence in `My_Profile/`, `application_materials/` or another private location outside Git. Known examples and obvious placeholders are excluded even when copied/renamed; this does not verify that every selected claim is true.

Keep the actual letter layout in `My_Profile/Cover_Letter_Template.tex`. The established article-based template uses recipient, job and body fields; a structurally compatible letter-class template is also supported. The CV's P04 revision macro is added only to a derived in-memory source if missing, with colour support if required; the actual CV is not changed. No compiler is needed for local preparation, and structural checks are not a compilation test.

Put recurring wording preferences/corrections in private `My_Profile/Feedback_Notes.txt` (optional; do not use the unedited example as feedback). Explicitly select `prompts/Applicant_comments.txt`, another private guidance file, or enter application-specific guidance. Keep personal wording constraints in these private materials. The new service resolves each P01–P10 instruction from `prompts/application_pipeline/<bundled filename>` when a local override exists; otherwise it uses the matching `examples/application_pipeline/` default. Create the private override directory only if needed. An invalid override is reported rather than silently replaced. The three older private writing prompts are not concatenated into the new workflow.

Application settings use an explicit selected model, then `APPLICATION_MODEL` from the process environment, then project `.env`, then the established default `gpt-6.1-terra`. Local preparation does not require credentials, but eventual paid execution will. Model/credential presence and structural checks do not verify external compatibility. Application output paths are planned within the private `Applications/` root by default; no directory or generated file is created by preparation. P01–P10 execution and publication are later stages.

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
