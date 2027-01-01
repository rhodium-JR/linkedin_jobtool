# Job Tool — backup, recovery and storage (Alpha round 6B)

## Everyday backup

1. Finish or cancel running workflows, save application notes and external
   document edits, and close other instances of Job Tool and external editors.
2. Open **Settings > Backup & storage**, also available from **Database >
   Backup & storage**. Choose an existing, private destination. Use a short
   path on an access-restricted or encrypted drive you control.
3. Select the backup type and **Create backup**. Review the inventory and
   exclusions before accepting. The programme creates its own unique filename;
   it does not overwrite a previous backup.
4. Check the result. **Verified** means the archive, its file hashes, database
   and supported managed references were checked. **Verified archive; incomplete
   coverage** means archived bytes are sound but some source data was missing,
   unsafe or unsupported. Do not rely on it as a complete recovery copy. Inspect
   the reported omissions and make another backup after resolving them.
5. Use **Verify** or **Verify selected** at any time. History lists recognised
   archives in the selected directory (not subdirectories); verification status
   is local to this installation and is invalidated by changed size/time.

| Type | Includes | Important limitation |
| --- | --- | --- |
| Database only | Complete schema-5 canonical database and history, including document registration metadata | Does not contain external document bytes |
| Configuration only | Supported private search/filter definitions, prompts, preferences, candidate profile, configured Master CV, skills, cover template, feedback, tool and UI settings | Does not copy the database or managed applications |
| Complete workspace | Database, supported configuration, all recognised managed application directories across their canonical roots, including original description exports where present, runs, documents, working copies, compilation outputs and publication/recovery metadata | Unmanaged historical/external registrations and unavailable or corrupt registered files are reported, not silently adopted |

The optional previous-letter archive is copied only when explicitly checked for
a manual configuration/complete backup. It is a flat, bounded inventory of
supported `.txt`, `.tex` and `.md` files, excluding marked example filenames.
It does not enable their factual or style use. Other supplementary evidence
that is not a configured standard material is not discovered recursively; keep
your own separate backup of it and external LaTeX assets. Bundled public defaults
are supplied by the application release, not copied as private overrides.
Unsupported custom Python search/filter scripts are excluded (review and back
them up separately); the programme never executes archived scripts to inspect
or restore them. Missing required material or excluded private configuration is
reported as incomplete coverage. The canonical vacancy snapshot remains in the
database even for legacy folders without an exported job description.

## Privacy and storage

**Archives are unencrypted ZIPs.** SHA-256 checks detect corruption, not authorship
or a maliciously rewritten archive. Only restore a backup you trust. Git ignore
rules are not encryption or access control. Never send a private archive to a
public issue, commit, shared folder or untrusted recipient. The programme uses no
cloud backup service or custom encryption.

Raw `.env`, API credentials, authentication/session files, browser profiles and
cookies, Git, virtual environments, dependency caches, unrelated logs/directories,
old Settings backups and readiness verification are not exported. Model and
request options are parsed from the supported allowlist; configured material
paths become portable project-relative destinations. Arbitrary variables and
interpolation containing credentials are not copied. Known API credentials in
configuration text cause exclusion; no general secret scanner can guarantee that
an unrelated secret was not pasted into your personal materials. Review your
inventory and protect all archives as sensitive.

Round 6B changes the Settings `.env` backup to a JSON record of supported
non-secret settings. Older `user_data/cfg_backups/dotenv_*.bak` may still hold raw
credentials from Round 6A; they are neither copied nor deleted. Protect these
alongside `.env`. Maintenance originals and the local journal live privately in
`user_data/maint/`; failed or declined staging copies are deliberately retained
for inspection, not automatically deleted. Do not publish those files either.

## Optional automatic backups

Choose an existing destination; check **Enable automatic backups**, select
Daily/Weekly/Monthly, type and retention count, and **Save backup schedule**.
The default selection is weekly complete workspace with five successful backups.
Automatic backups are off until explicitly enabled. They run at the next idle
opportunity (checked shortly after launch and once per minute); no Windows
service runs while Job Tool is closed. The first successful backup establishes
the interval; monthly intervals use calendar months, clipping to month end.
No automatic work interrupts a running or confirming workflow or an open
Settings editor. Failure or cancellation does not advance last success; retries
are throttled for an hour. Check the indicated error/last success and create or
verify a manual backup whenever needed.

After a new complete, verified automatic archive, retention considers only
recorded automatic identities in the same configured destination, type and
retention group. It verifies the newest and deletion candidates again, never
deletes the latest valid automatic copy, and leaves manual/unknown/corrupt or
redirected files alone. Changing destination/type starts a new retention group;
old backups are not removed. Cleanup failure is reported separately from backup
success. History is bounded to 200 archive rows, not a comprehensive file index.

## Restore or transfer to another computer

1. On the new computer install the same or a compatible Job Tool release and
   launch using the normal environment. Keep your current workspace and backup
   archive. On the original computer close other Job Tool windows and editors.
2. Open **Settings > Backup & storage > Restore**, select a `.jobtool.zip` and
   wait for verification. Review coverage and exclusions. A complete archive
   with missing/invalid required files cannot be activated as a complete restore;
   recover the missing source files and make a new archive if possible.
3. For a database/complete archive, select a **new unused** `.sqlite3` or `.db`
   filename. Complete restoration also needs an existing, short application
   parent directory. Job Tool creates a unique `Restored-<id>` child and short
   groups per logical origin; original readable application names are retained.
   Existing directories and databases are not silently overwritten. Configuration
   restores into the current installation's supported private destinations;
   a different installation root is supported by launching Job Tool there.
4. A configuration-only archive may be restored as a coherent set or by the
   displayed category (directory/category group). Existing files are compared
   with the staged plan and backed up privately before activation. Supported
   non-secret settings are merged; current credential values and higher-priority
   environment variables are retained. This does not erase unrelated settings
   absent from the archive or arbitrary private files. External executables are
   cleared on tool-settings restore: reselect trusted editor/compiler paths.
5. Accept preparation only if the plan is appropriate. This extracts into
   disposable staging, validates the database and supported configuration, copies
   files to new destinations, and verifies managed records and file identities.
   Cancellation during preparation leaves active data unchanged. Review the
   final **Confirm workspace activation** dialogue and its detailed file conflicts.
   Cancel is the default. Declining leaves original data active and the staged
   copies are not adopted.
6. Confirm activation. This critical phase cannot be cancelled. It preserves
   the original active database/folders, keeps original configuration copies and
   writes the new database location preference atomically as the final routing
   change. The programme clears stale selections, plans and service instances,
   increments the database-generation guard, and recalculates readiness. It
   never treats backup contents as proof of external service compatibility.
   Inspect applications, stored documents and configuration before using paid or
   live tasks. Set your API key externally, sign in to LinkedIn yourself and
   verify local external-tool paths on the new computer.

There is no database merge or arbitrary partial application-artefact restore.
Use a separate database-only archive for database-only recovery, or the existing
Database > Restore backup action for older standalone SQLite backups (v4/v5).
Database-only restores cannot make missing external documents reappear. Never
rename or adopt a historical folder solely because a readable label matches.

## Relocation

- **Relocate database** uses a consistent SQLite copy to an unused destination,
  validates it and checks that the source has not changed before activation.
  The original remains in place; next launch uses the private
  `user_data/active_database.json` path preference. It does not move application
  folders. Missing/invalid preferred database locations are not silently replaced
  with a newly initialised database.
- **Relocate existing applications** makes a protective complete archive of the
  database and recognised managed artefacts under `user_data/backups/` (not
  private configuration), stages a coherent new database and folder hierarchy,
  verifies both the copy and its source before activation, and switches to them
  together. Old folders and DB remain untouched. This supported operation requires
  complete managed-document coverage; unmanaged historical/ambiguous files need
  separate manual recovery. It does not automatically delete original files.
- **Change parent for new applications** remains the ordinary General setting;
  it is not relocation. It leaves all existing storage associations intact.

Use accessible local directories. Links, junctions, aliases, existing target
files and paths exceeding the managed Windows path limit are refused. Available
space must accommodate temporary extraction, new copies and protective data.

## Interrupted maintenance recovery

During staging the active workspace is unchanged. Activation is **not** a single
multi-filesystem atomic transaction. A durable `user_data/maintenance_pending.json`
record names the already-authorised plan in `user_data/maint/<id>/plan.json`.
Configuration targets have before/after hashes and original backups; `.env`
activation retains credentials in the current file and journals only supported
non-secret setting changes, not the raw original or its replacement. The active
database pointer is written last. A completed marker precedes clearing the
pending record. New copies and the original DB/folders are retained throughout.

If a crash or failure interrupts activation:

1. Stop other Job Tool instances and external file editing. Do **not** delete the
   pending record, stage, old database/folders or new copies.
2. Restart Job Tool. Normal processing is blocked when a pending journal exists.
   Open **Settings > Backup & storage > Recover interrupted maintenance**.
3. Review and accept the previously authorised roll-forward. The programme
   checks the staged data and target hashes and resumes only outstanding changes.
4. If an external edit conflicts, recovery stops instead of overwriting it.
   Preserve both copies. Seek review of the local plan, original `oN` files,
   staged `nN` files and the selected archive. Resolve the external conflict
   deliberately before attempting recovery again. Automated rollback of arbitrary
   conflicting edits is not supported; never delete the journal just to unblock
   writes. If a persisted database pointer cannot locate a database without a
   pending journal, preserve the pointer and identify the original validated
   database before repairing it manually.

The journal assumes one Job Tool instance and no hostile same-account process.
File replacements are individually atomic where supported, with flushed file
contents; there is no guarantee against disk/OS failure or deliberate concurrent
tampering. Keep independent backups.

## Portable format v1

The standard Deflate/Stored ZIP ending `.jobtool.zip` contains:

- `manifest.json` — UTF-8 JSON with `version`, `id` (32 hex characters), UTC
  `created_at`, `type`, `build` (`alpha-6B`), `schema` (5 for database archives),
  `automatic_group` (null for manual), `configuration_categories`, `applications`,
  `files`, `missing`, and `excluded`. Each file maps its relative path to byte
  `size` and SHA-256 `sha256`. Each application association records canonical
  numeric `id`, stable `key`, readable `directory` and logical `root_hash`.
- `database.sqlite3` — standalone SQLite backup made via SQLite's online backup
  API including committed WAL data. Contains canonical metadata; some original
  absolute paths are inherently private. They are never trusted as restoration
  destinations. Relocation changes only the staged DB's storage association;
  `logical_root_hash` keeps prior immutable generation/document provenance
  valid while the actual root points to a verified copy.
- `config/<known relative path>` — supported private configuration; synthetic
  `config/settings.json` contains allowlisted non-secret model/request and
  portable material settings; `config/columns.ini` is the database's local UI
  column preferences. No raw `.env`.
- `apps/<storage key>/identity.json`, `Job_Description.txt`, and known managed
  `runs/`, `documents/`, `working/` and `compilation/` subtrees as present. Run
  manifests, snapshots, stage intents and retained output hashes are checked
  against canonical records; registered document bytes are hash-checked.

Format version 1 supports schema 5 only. Limits: 100,000 file entries, 2 GiB per
entry, 20 GiB aggregate uncompressed, 32 MiB manifest, 1 MiB per supported config
file and Windows managed path bounds. Extraction validates relative paths,
duplicate/case-colliding entries, file/directory collisions, reserved filenames,
links/reparse points, entry types and sizes before copying into a fresh stage;
the archive inventory and extracted SHA-256 hashes must agree. Archive manifests
are not signed. An interrupted `.jobtool-partial` is never a successful archive.

Packaging, encrypted archive generation, cloud synchronisation, arbitrary
external folder restoration, automatic cleanup of old relocation copies and
live service compatibility verification are outside Round 6B.

## Packaged beta compatibility

The archive format remains version 1 and schema 5. New manifests' `build` field records the application version rather than `alpha-6B`; existing archives retain their original metadata and remain supported. The packaged programme uses the selected private configuration root, not the PyInstaller resource directory. Select the original source workspace to discover existing pointers and recovery journals unchanged. Close all old versions and external editors before maintenance; the source and packaged beta GUIs share a Windows machine-wide instance lock, with a separate surviving-worker guard. See PORTABLE_WINDOWS.md.

Beta.2 also requires a transient GUI-issued worker capability. This is cooperative exclusion, not a security boundary against arbitrary external writers. The archive/schema formats are unchanged. Use the private beta first-use procedure in BETA_TESTING.md.

## Beta.3 editable main documents

Validated generation can publish two named working copies at the associated root:
`CV.tex` and `Cover_Letter.tex`. Complete backups include these two allowlisted
files plus their working-copy identity metadata and immutable versions. Restore
retains manual bytes and logical root identity. Other arbitrary root files do not
become managed documents. Beta.2 archives remain readable; a beta.3 archive with
new root entries should be restored using beta.3, not assumed compatible with an
older application. Close external editors before backup/relocation/publication.

## Individual historical application folder conversion (Beta.4)

This does not rename a live referenced folder or import manually maintained
folders. With no pending/running task, close external editors and select an
application whose managed directory has its stable UUID prefix. From
Applications → Overview, choose **Convert historical folder name** and Go.
Review the original, proposed readable name, actual document/run counts and
any conflict. An unused numbered sibling can be explicitly approved; an
existing folder is never overwritten, merged or adopted.

The first confirmation stages an exclusive verified folder copy and an unused
database in the workspace's private user_data directory. It does not activate
either. The next confirmation changes the active database pointer through the
same maintenance journal; the original database and folder are retained.
The new binding resolves immutable legacy document reservations to the
validated current folder, with original hashes and IDs intact. Only the
selected association changes; the default parent for future applications
does not. Unmanaged files within the identified folder are copied as files,
not registered as application evidence; existing complete-backup scope
remains unchanged (keep separate backups of unmanaged material).

Conflicts, unsafe paths/links, modified registered originals, changed source
files or any verification failure prevent activation. Staged partial copies
may remain for manual inspection; do not delete the original. If activation
was interrupted and maintenance recovery is pending, use Settings → Backup &
storage → Recover interrupted maintenance. Do not alter the private journal
or active pointer manually. Verify a new complete backup after conversion.
No AI generation or submission is triggered.
