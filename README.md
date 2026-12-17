# LinkedIn Job Scraping and Application Tool

A local Python workflow for collecting job listings, filtering them, assessing suitability and preparing application documents.

## First-time setup

1. Install Python 3.10+ and Chrome. Create the project-only virtual environment from an installed Python launcher/runtime: `py -3.12 -m venv .venv` (or replace `3.12` with an installed compatible version). This is the only setup command that uses the system Python; all subsequent Python and pip commands must use `.venv\Scripts\python.exe`.
2. Install project dependencies with `.venv\Scripts\python.exe -m pip install -r requirements.txt`.
3. Run `.venv\Scripts\python.exe setup_local.py`.
4. Add your OpenAI API key to the root `.env` file.
5. Replace the working files created in `My_Profile/` with your own information. The public `.example` files are starter copies; your working files are Git-ignored.
6. Run `.venv\Scripts\python.exe Find_jobs.py` to start the job-search workflow.

### Project Python environment

The repository uses only `.venv/`; it is excluded from Git. In PowerShell, activate it with `\.venv\Scripts\Activate.ps1` if desired, but commands and scripts should still use the explicit interpreter path so they do not depend on shell activation or PATH. Install packages only with `.venv\Scripts\python.exe -m pip`. Run tests with `.venv\Scripts\python.exe -m pytest` (after installing the test dependencies). If `.venv` is missing, create it using an installed compatible Python 3.10+ runtime, then install requirements. Do not silently fall back to a global interpreter.

Codex and other coding agents should follow the same rule from `AGENTS.md`. Codex desktop does not expose a documented project setting that forces every terminal command to a particular Python interpreter; project instructions are the reliable repository-level control. IDEs may additionally be pointed at `.venv\Scripts\python.exe` in their interpreter settings.

For desktop development and tests, install `.venv\Scripts\python.exe -m pip install -r requirements-dev.txt`. Start the Phase 1 desktop shell with `.venv\Scripts\python.exe launch_jobtool.py`; run its tests with `.venv\Scripts\python.exe -m pytest`.

## Generate a tailored CV and cover letter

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
