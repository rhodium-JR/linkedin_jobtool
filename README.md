# LinkedIn Job Scraping and Application Tool

A local Python workflow for collecting job listings, filtering them, assessing suitability and preparing application documents.

## First-time setup

1. Install Python 3.10+, Chrome and the dependencies with `pip install -r requirements.txt`.
2. Run `python setup_local.py`.
3. Add your OpenAI API key to the root `.env` file.
4. Replace the working files created in `My_Profile/` with your own information. The public `.example` files are starter copies; your working files are Git-ignored.
5. Run `python Find_jobs.py` to start the job-search workflow.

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

Run `python setup_local.py` after updating the repository. The setup process migrates legacy application materials into `My_Profile/` only when the new destination is absent. Existing personal files are never overwritten.

## Privacy

The public John Smith files are fictional examples. Replace them locally with your own material. Never commit personal CVs, cover letters, skills evidence, API keys, databases, generated applications, logs or browser-session data. Review GitHub Desktop's Changes list before every commit.

Respect LinkedIn's terms, rate limits and applicable laws. This project is not affiliated with LinkedIn.
