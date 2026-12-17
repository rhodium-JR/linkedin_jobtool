# CODEX Handoff

_Updated: 2026-12-17_

## Phase 1 status

The Phase 1 shell and database foundation are implemented. The scope remains intentionally limited to configuration readiness, a basic job list, safe legacy import, and GUI backup/restore. Scraping, filtering, matching, generation, and Phase 2 task orchestration are not integrated.

## Implemented

- `src/jobtool/data.py`: versioned canonical SQLite schema; strict application identity/version/table/column/integrity/FK validation; read-only legacy inspection; source schema/type/date/field reports; separate LinkedIn IDs, canonical URLs, and URL-derived IDs; explicit mismatch selection applied to stored job identity and aliases; collision table that preserves conflicting identifiers without merging or dropping them; conservative fingerprints; staged import, comparison reports, changed/removed source detection, explicit keep/replace, validated activation, backup and restore with active recovery copy.
- Legacy schema was checked against declarations in `database.py`: shared scraped/screening columns in both `jobs` tables and seven matching columns on shortlist `jobs.db`. Screening is imported from `all_jobs.db` only; matching from `jobs.db` only. Distinct imported source observations are preserved even when result/status match; unchanged source rows are idempotently skipped by row ledger. Legacy declarations do not contain prompt/model identifiers, so these are left null rather than fabricated; `last_processed`/`matched_at`, source path, row ID, and source hash are retained.
- `src/jobtool/ui.py`: dark PySide6 shell, workflow readiness, jobs list, import dry-run review, collision/conflict reporting, explicit activation acceptance, and background QThread operations. Closing during work prompts to wait; the active operation completes before shutdown, preventing thread destruction or concurrent DB replacement.
- `tests/test_data.py` and `tests/test_ui_shutdown.py`: temporary DB and offscreen Qt tests for dry-run non-mutation, conflicts, idempotency, changed/removed records, master/shortlist reconciliation, both identifier mismatch choices, collisions/aliases, invalid schemas/fields, interrupted staging, invalid backup/candidate, restore recovery, activation recovery, distinct assessments, and close-while-worker-running behavior.
- `.venv` is the only project Python environment; PySide6 and pytest are installed there. `README.md` and `CODEX_HANDOFF.md` describe use and status.

## Safety boundaries

No original user DB files were opened, imported, copied, overwritten, or modified during this review. Tests used generated temporary databases. Import reads selected source files read-only, writes a separate staging DB, validates it, presents a detailed report, and activates only after explicit user acceptance. Previous active canonical DB is retained in backup. Removed source rows are marked in the ledger and never delete canonical jobs. Changed source rows require explicit keep/replace. Reposts and fingerprint-only matches are not auto-merged.

Restore requires the application identity marker, supported schema version, required tables and columns, SQLite integrity, and foreign-key validation. It preserves the current active DB before replacement.

## Verification

- `.venv\Scripts\python.exe -m pytest`: **19 passed**.
- `.venv\Scripts\python.exe -m compileall -q src tests launch_jobtool.py`: passed.
- PySide6 offscreen shell smoke check: window created, readiness rendered, and six-column job list initialized.
- No live LinkedIn/OpenAI activity. No Phase 2 work started.

## Known limitations and next work

- Migration reconciliation has only been exercised against synthetic copies shaped from declared schemas. Before any real import, obtain user-approved copies of representative databases and review dry-run reports, especially duplicate IDs, URL changes, mixed timestamps, and conflicted assessment states.
- Source deletion is reported and ledger-marked; canonical records remain preserved. A full source provenance UI is future work.
- The shell uses background QThreads for lengthy file/database operations; cancellation is intentionally not offered for atomic import/backup/restore. Closing waits for the operation.
- Add CI after reviewing available project hosting settings. Keep tests offline with fixtures and temporary databases.

## Privacy

Canonical DB/settings/logs/backups belong under per-user app data. Candidate documents/prompts and generated files remain user-selected; browser data and credentials remain separate/protected. Never commit secrets, candidate data, generated applications, or runtime DBs. The John Smith profile is fictional example material only.
