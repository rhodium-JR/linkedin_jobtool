"""Explicit public-resource inventory, build metadata and release audit."""
from pathlib import Path
from importlib.metadata import distribution
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from jobtool.runtime_paths import VERSION

# No traversal of private project directories. Only these public files are copied.
PUBLIC = (
    'LICENSE', '.env.example', 'resources/jobtool.ico',
    'examples/searches/Search_list.py', 'examples/filters/Basic_filters.py',
    'examples/prompts/01_Filter_prompt.txt', 'examples/prompts/02_Matching_prompt.txt',
    'examples/prompts/Candidate_Profile.txt', 'examples/prompts/Search_Preferences.txt',
    'examples/application_pipeline/P01.txt', 'examples/application_pipeline/P02.txt',
    'examples/application_pipeline/P03.txt', 'examples/application_pipeline/P04.txt',
    'examples/application_pipeline/P05.txt', 'examples/application_pipeline/P06_Feedback_Profile_Analyst.txt',
    'examples/application_pipeline/P07.txt', 'examples/application_pipeline/P08_Independent_Application_Critic.txt',
    'examples/application_pipeline/P09_Cover_Letter_Revision.txt',
    'examples/application_pipeline/P10_Apply_Candidate_LaTeX_Comments.txt',
    'defaults/example_profile/Cover_Letter_Template.tex', 'defaults/example_profile/Example_Job_Description.txt',
    'defaults/example_profile/Master_CV.tex', 'defaults/example_profile/Transferable_Skills_Evidence_Bank.txt',
    'defaults/example_profile/Previous_Cover_Letters/Example_Letters.txt',
)


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def prepare():
    if sys.platform != 'win32' or platform.machine().lower() not in ('amd64','x86_64'):
        raise SystemExit('Build on Windows x64 using the project virtual environment.')
    meta = ROOT / 'build' / 'metadata'
    meta.mkdir(parents=True, exist_ok=True)
    try:
        head = subprocess.check_output(['git','rev-parse','--short=12','HEAD'],cwd=ROOT,text=True).strip()
        dirty = bool(subprocess.check_output(['git','status','--porcelain'],cwd=ROOT,text=True).strip())
        build = head + ('-dirty' if dirty else '')
    except (OSError, subprocess.SubprocessError):
        build = 'source-unverified'
    (meta / 'BUILD_ID.txt').write_text(build,encoding='ascii')
    # Windows numeric file version, while ProductVersion preserves the beta label.
    numeric = tuple(map(int, VERSION.split('-')[0].split('.'))) + (int(VERSION.rsplit('.',1)[1]),)
    (meta/'version-info.txt').write_text(f'''VSVersionInfo(ffi=FixedFileInfo(filevers={numeric},prodvers={numeric},mask=0x3f,flags=0x2,OS=0x40004,fileType=0x1,subtype=0,date=(0,0)),kids=[StringFileInfo([StringTable('040904b0',[StringStruct('CompanyName','Independent project'),StringStruct('FileDescription','LinkedIn Job Tool'),StringStruct('FileVersion','{VERSION}'),StringStruct('ProductName','LinkedIn Job Tool'),StringStruct('ProductVersion','{VERSION}'),StringStruct('LegalCopyright','Copyright (c) 2026 JR')])]),VarFileInfo([VarStruct('Translation',[1033,1200])])])''',encoding='utf-8')
    notices=meta/'third-party';notices.mkdir(exist_ok=True)
    rows=['Third-party build-environment inventory (installed distribution metadata; see individual notices).',
          'Qt Charts and Qt Virtual Keyboard are excluded from this build; the final binary inventory is checked separately.',
          'Qt/PySide/Shiboken source: https://code.qt.io/cgit/ and https://download.qt.io/official_releases/qt/',
          'Local beta evaluation only. Public redistribution requires reviewing all applicable licence/source obligations; project MIT licence unchanged.', '']
    for licence in (ROOT/'packaging/licenses').glob('*.txt'):
        shutil.copyfile(licence, notices/licence.name)
    names=[line.split('==')[0] for line in (ROOT/'packaging/build-constraints.txt').read_text(encoding='utf-8-sig').splitlines() if '==' in line]
    for name in names:
        dist=distribution(name)
        rows.append(f'{dist.metadata["Name"]} {dist.version}: {dist.metadata.get("License-Expression") or (dist.metadata.get("License") or "See project metadata").splitlines()[0]}')
        for file in dist.files or []:
            if any(part.lower() in ('licenses','licences') for part in file.parts) or re.match(r'(?i)^(licen[cs]e|copying|notice|copyright)([._-]|$)',file.name):
                path=Path(dist.locate_file(file))
                if path.is_file() and path.stat().st_size <= 2_000_000 and path.suffix.lower() not in ('.py','.pyc','.dll','.pyd'):
                    dest=notices/name/str(file).replace('..','_').replace(':','_')
                    dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(path,dest)
    python_license=Path(sys.base_prefix)/'LICENSE.txt'
    if python_license.is_file():shutil.copyfile(python_license, notices/'Python-LICENSE.txt')
    (notices/'NOTICE.txt').write_text('\n'.join(rows)+'\n',encoding='utf-8')
    # Validate that public project resources match the checked-in snapshot, rather
    # than including unreviewed local edits or links.
    for name in PUBLIC:
        path=ROOT/name
        if path.is_symlink() or not path.is_file():raise SystemExit(f'Missing or linked public resource: {name}')
        if name!='resources/jobtool.ico':
            checked=subprocess.check_output(['git','show',f'HEAD:{name}'],cwd=ROOT)
            if path.read_bytes().replace(b'\r\n',b'\n')!=checked.replace(b'\r\n',b'\n'):
                raise SystemExit(f'Public resource differs from reviewed Git baseline: {name}')
    (meta/'resource-manifest.json').write_text(json.dumps({name:digest(ROOT/name) for name in PUBLIC},indent=2),encoding='utf-8')


def release():
    dist=ROOT/'dist'/'LinkedInJobTool'; out=ROOT/'release';out.mkdir(exist_ok=True)
    if not (dist/'LinkedInJobTool.exe').is_file() or not (dist/'LinkedInJobToolWorker.exe').is_file():
        raise SystemExit('Missing executables; build first.')
    manifest=json.loads((ROOT/'build/metadata/resource-manifest.json').read_text())
    internal=dist/'_internal'
    for name,expected in manifest.items():
        if digest(internal/name)!=expected:raise SystemExit(f'Resource mismatch: {name}')
    # Include the public guides in the same privacy audit as programme files.
    for file in ('PORTABLE_WINDOWS.md','LICENSE','BETA_TESTING.md','DEPENDENCY_LICENSING.md',f'RELEASE_NOTES_{VERSION.split("-",1)[1]}.md'):
        shutil.copyfile(ROOT/file, dist/file)
    bad=[]
    # Inspect the actual embedded bytecode archive, not just the visible tree.
    from PyInstaller.archive.readers import CArchiveReader
    import types
    forbidden=('tests.', 'pytest', '_pytest', 'pywinauto', 'comtypes', 'test_', 'setup_local', 'config.local', 'frozen_acceptance', 'PySide6.QtCharts', 'PySide6.QtPdf', 'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtWebEngine')
    embedded_inventory={}
    def inspect_code(code):
        if not isinstance(code,types.CodeType):return
        if str(ROOT).casefold() in code.co_filename.casefold():bad.append('absolute project code filename')
        for value in code.co_consts:
            if isinstance(value,types.CodeType):inspect_code(value)
            elif isinstance(value,str) and str(ROOT).casefold() in value.casefold():bad.append('absolute project path literal')
    for exe in (dist/'LinkedInJobTool.exe',dist/'LinkedInJobToolWorker.exe'):
        embedded=CArchiveReader(exe).open_embedded_archive('PYZ.pyz')
        embedded_inventory[exe.name]=sorted(embedded.toc)
        for name in embedded.toc:
            if name.startswith(forbidden):bad.append('embedded '+name)
            if name.startswith('jobtool.') or name in ('custom_linkedin_scraper','profile_config'):
                inspect_code(embedded.extract(name))
        if exe.name == 'LinkedInJobToolWorker.exe':
            for name in ('selenium.webdriver.chrome.webdriver','selenium.webdriver.chrome.service'):
                if name not in embedded.toc:bad.append('missing worker import '+name)
    for file in dist.rglob('*'):
        if not file.is_file(): continue
        rel=file.relative_to(dist).as_posix().lower()
        if file.name.lower().startswith(('qt6charts','qtcharts.','qt6virtualkeyboard','qtvirtualkeyboard','qt6qml','qt6quick','qt6pdf','qpdf.dll','qt6webengine')) and file.suffix.lower() in ('.dll','.pyd'):
            bad.append(rel+' (unused Qt component)')
        if any(part in ('my_profile','user_data','applications','application_materials','linkedin_profile','output','debugging','.git','.venv','tests') for part in Path(rel).parts) or file.name.lower()=='.env' or file.suffix.lower() in ('.sqlite3','.db','.sqlite','.log') or rel.endswith('.jobtool.zip'):
            bad.append(rel)
        if file.suffix.lower() in ('.txt','.tex','.md','.json','.ini','.py') and file.stat().st_size<2_000_000:
            if re.search(rb'\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}',file.read_bytes()):bad.append(rel+' (credential-like text)')
    if bad:raise SystemExit('Unexpected content: '+', '.join(bad))
    # Actual executable module and binary inventory, distinct from installed
    # wheel metadata. No file paths from the private workspace are collected.
    inventory={'version':VERSION,'embedded_modules':embedded_inventory,
               'binaries':sorted(p.relative_to(dist).as_posix() for p in dist.rglob('*') if p.is_file() and p.suffix.lower() in ('.exe','.dll','.pyd'))}
    (internal/'third-party'/'bundled-inventory.json').write_text(json.dumps(inventory,indent=2),encoding='utf-8')
    archive=out/f'LinkedInJobTool-v{VERSION}-windows-x64.zip'
    if archive.exists(): raise SystemExit('Release archive already exists; preserve or remove it deliberately before rebuilding.')
    partial=archive.with_suffix('.partial')
    with zipfile.ZipFile(partial,'x',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
        for file in sorted(dist.rglob('*')):
            if file.is_file(): z.write(file, file.relative_to(dist.parent).as_posix())
    with zipfile.ZipFile(partial) as z:
        if z.testzip() is not None:raise SystemExit('ZIP integrity check failed')
    partial.rename(archive)
    checksum=digest(archive)
    archive.with_suffix('.zip.sha256').write_text(f'{checksum}  {archive.name}\n',encoding='ascii')
    print(f'{archive}: {archive.stat().st_size:,} bytes, SHA-256 {checksum}')
    print(f'Distribution: {sum(p.stat().st_size for p in dist.rglob("*") if p.is_file()):,} bytes')


if __name__=='__main__':
    {'prepare':prepare,'release':release}[sys.argv[1]]()
