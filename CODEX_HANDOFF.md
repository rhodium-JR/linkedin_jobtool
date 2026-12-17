# CODEX Handoff

_Updated: 2026-12-17_

## Current direction and Phase 1 status

The consolidated product requirements remain in [DESKTOP_APP_SPEC.md](DESKTOP_APP_SPEC.md). Phase 1 now has an initial PySide6 desktop shell, canonical local SQLite database, readiness summary, job list, legacy database dry-run/import workflow, and GUI backup/restore. This is foundation work only; scraping, filtering, matching, and application generation are not yet integrated into the new shell.

## Phase 1 implementation

- `src/jobtool/data.py`: schema version 1, repository connection management, legacy source inspection, identity/deduplication, conflict resolution, ledger-backed idempotent import, SQLite backup, and staged restore with pre-restore backup.
- `src/jobtool/readiness.py`: limited per-workflow local checks. OpenAI key presence is reported as present/untested, not validated.
- `src/jobtool/ui.py`, `launch_jobtool.py`: dark Qt Widgets shell, readiness panel, basic sortable job table, import, backup, and restore.
- `tests/test_data.py`, `pyproject.toml`: Phase 1 automated migration and recovery tests.
- `.venv/` already existed and is ignored by Git. Development commands must invoke `.venv\Scripts\python.exe` explicitly. PySide6 and pytest were installed in that environment.

## Migration and safety notes

Legacy databases are read-only sources. The UI previews counts, duplicate groups, field conflicts, and possible matches; conflicting fields require a user-selected value. It makes integrity-checked copies before import and writes to the canonical DB with a ledger. Restore validates the backup, backs up the active DB, and replaces it only after staging validation. Sources remain untouched. Continue to test with representative real database copies before any user-approved data import.

Stable LinkedIn IDs/canonical URLs and exact fingerprints are used as automatic identities; likely matches based on title/company are warnings only. Historical screening/matching fields are imported as assessment records. Do not silently relax the conservative merge policy.

## Verification

- `.venv\Scripts\python.exe -m pytest`: 5 passing tests.
- `.venv\Scripts\python.exe -m compileall -q src tests launch_jobtool.py`: passed.
- PySide6 offscreen window smoke check: opened with an empty database/job list.
- No live LinkedIn/API calls were made; no existing project databases were imported or modified.

## Next steps

Review migration behavior with copies of representative user databases, improve source-row field validation/reporting if those schemas expose edge cases, and extend tests to cover larger duplicate/conflict matrices. Then add focused GUI tests. Phase 2 can introduce a task framework; only after that should scraper/filter/matching services be connected.

## Privacy

Canonical DB, settings, logs, task history, and backups belong under per-user application data. Candidate documents/prompts and generated files remain user-selected files; browser data and credentials remain separately protected. Do not commit credentials, private data, generated applications, or runtime DB files. The fictional John Smith profile remains example material only.
