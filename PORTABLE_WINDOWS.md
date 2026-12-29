# LinkedIn Job Tool — Windows portable beta

**Version:** the executable's About dialogue and Windows file properties are authoritative. Canonical schema remains 5.

## Install and start

Extract the complete ZIP into a short, ordinary local directory (for example `C:\Tools\LinkedInJobTool`). Keep the executable, worker and `_internal` directory together. Double-click `LinkedInJobTool.exe`. No Python installation, administrator privileges or installer are required. The beta is unsigned; verify the SHA-256 checksum and the source of the archive before running it. Windows may show a SmartScreen warning. Do not disable security protections. This is a local beta evaluation build, not a publicly released or production-certified distribution.

Windows x64 is required; tested on Windows 11 using Python 3.12.1 and Qt 6.12.1. Windows 10 compatibility has not been independently verified. An installed compatible Chrome browser is needed for scraping; Selenium Manager is bundled and may obtain a compatible driver on first use (network access may be required). No browser session is included. OpenAI API access, credentials and model availability are separate prerequisites for paid workflows. A separately installed LaTeX editor and compatible TeX distribution are required for external editing/compilation; MiKTeX and TeXstudio are not bundled. The built-in compiler remains optional with its existing restrictions.

## Private workspace and migration

The programme is portable; **private data are not stored beside it**. First launch offers **Use existing workspace…** or **New private workspace**, with Cancel as the default. Existing users should select the original repository directory, not its `src` or `My_Profile` subdirectory. This directly reuses the original configuration, relative material paths, browser profile, preferences, backup schedule and recovery records, without copying files or automatically relocating anything. The default database remains `%LOCALAPPDATA%\LinkedInJobTool\jobtool.sqlite3`; an existing workspace's `user_data/active_database.json` takes precedence. Missing relocated databases are not silently replaced. Existing application associations retain their original absolute paths.

The path selection is remembered under `%LOCALAPPDATA%\LinkedInJobTool\workspace-location.json`. To deliberately use another existing workspace for one launch, run `LinkedInJobTool.exe --workspace "C:\Path\To\ExistingWorkspace"` from a shortcut or PowerShell. Cancel if you are unsure where the original workspace is. If a saved location is unavailable, correct it by selecting the existing directory with `--workspace`; do not recreate or delete missing data. For permanent selection after a deliberate workspace change, back up and review the location preference before resetting it while the programme is closed.

New workspace defaults to `%LOCALAPPDATA%\LinkedInJobTool\workspace`; only private directories are created, not fictional candidate evidence or a raw credential file. The default canonical database is reused if it exists. To use an older relocated database, select the original configuration root before continuing. Missing inputs block only their applicable workflows, not Dashboard or database browsing.

Use Settings to configure searches, deterministic filters, prompts, LinkedIn browser profile and materials. Supply credentials privately in the selected workspace's `.env` (see shipped `_internal\.env.example`) or process environment. Never copy the fictional materials into factual evidence. Use the existing readiness checks before paid execution. Use Settings > Backup & storage to restore portable backups; do not overwrite originals. See the project guide BACKUP_AND_RECOVERY.md for the recovery process.

## Upgrade and troubleshooting

Close the programme and its worker. Make a verified workspace backup and retain the prior programme folder. Extract a new version into a separate directory and launch it using the same private workspace; replacing programme files does not replace private data. Do not run older and newer instances simultaneously. Removing a portable programme folder removes only programme files. The app refuses programme directories and their descendants as private workspaces; an existing source repository may be an ancestor of its built distribution. No uninstaller is provided.

Source and packaged launches use a conservative machine-wide Windows mutex: only one GUI instance is allowed even with different database paths, plus its authenticated scraping worker (an ephemeral capability issued by the GUI). Direct or stale worker launches are refused. A surviving worker also blocks a new GUI until cleanup. Kernels release mutex handles after process exit. Do not terminate the other process automatically; close it normally. External editors, old pre-beta builds and unrelated processes do not participate. Close them during backup/maintenance. No distributed multi-machine locking is provided.

Use Settings > General > Open logs location for bounded private startup diagnostics under `%LOCALAPPDATA%\LinkedInJobTool\logs`. Logs record version and exception type, not prompts, credentials or evidence. If normal writes are blocked by interrupted maintenance, follow Settings > Backup & storage recovery; preserve the journal, original database/folders and staging copy. If launch fails, check access to the selected workspace and the log. The programme does not automatically clear recovery state.

## Build and release

From the repository, install build dependencies using `.venv\Scripts\python.exe -m pip install -r requirements-build.txt`; run `.\build_windows.ps1`. This uses the maintained `packaging/jobtool.spec` and exact tested dependency constraints. Outputs are `dist\LinkedInJobTool` (one folder, separate GUI and console-subsystem JSONL worker) and build metadata beneath `build`. The worker is invoked internally by Qt using pipes, not by the user. Source development remains `launch_jobtool.bat` or `.venv\Scripts\python.exe launch_jobtool.py`.

After verifying the actual executable and worker, run `.venv\Scripts\python.exe packaging\release_tools.py release`. It checks the public resource manifest, scans the distribution tree for known private paths and credential-like text, creates the ZIP and validates it; a SHA-256 sidecar is generated. It refuses to overwrite an existing archive. Check the actual ZIP and all testing limitations. Automated scans cannot guarantee that no secret exists. Do not share production data or binary artefacts in Git. For a future GitHub Release, commit reviewed source to main, build that exact clean commit, repeat acceptance/privacy checks, then manually create a release for the version and attach the ZIP and checksum only after explicit approval and licence review.

## Licences

The repository retains its MIT licence (included). The `_internal\third-party` inventory contains available installed package notices and Python's licence. Qt/PySide6/Shiboken have separate terms. Beta.2 excludes unused Qt Charts, Virtual Keyboard and QML/Quick/PDF/WebEngine components. See DEPENDENCY_LICENSING.md and the actual bundled inventory; full third-party licence/source obligations remain an open public-redistribution gate. No licence change or code signing is implied. LinkedIn Job Tool is independently maintained, not affiliated with LinkedIn or OpenAI.
