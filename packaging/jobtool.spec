# -*- mode: python ; coding: utf-8 -*-
# Separate console-subsystem worker; shared one-folder runtime.
from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

root = Path(SPECPATH).parent
sys.path.insert(0, str(root/'packaging'))
from release_tools import PUBLIC
meta = root/'build'/'metadata'
datas = [(str(root/name), str(Path(name).parent)) for name in PUBLIC]
datas += [(str(meta/'BUILD_ID.txt'), '.'), (str(meta/'resource-manifest.json'), '.'), (str(meta/'third-party'), 'third-party')]
datas += collect_data_files('langdetect', includes=['profiles/*'])
datas += collect_data_files('certifi')
datas += collect_data_files('selenium', includes=['webdriver/common/windows/selenium-manager.exe'])
datas += copy_metadata('openai')
# Runtime dependencies discovered statically plus dynamic OpenAI resources.
hidden = ['custom_linkedin_scraper', 'profile_config', 'PySide6.QtCharts']
excluded = ['pytest','_pytest','pluggy','iniconfig','pywinauto','comtypes','IPython','tkinter','matplotlib','numpy','pandas','PySide6.QtWebEngineCore','PySide6.QtWebEngineWidgets','PySide6.QtPdf','PySide6.QtPdfWidgets']
options = dict(pathex=[str(root),str(root/'src')], hiddenimports=hidden, excludes=excluded, noarchive=False)
a = Analysis([str(root/'launch_jobtool.py')], datas=datas, **options)
b = Analysis([str(root/'launch_scrape_worker.py')], datas=[], **options)
pyz = PYZ(a.pure)
worker_pyz = PYZ(b.pure)
exe = EXE(pyz,a.scripts,[],exclude_binaries=True,name='LinkedInJobTool',console=False,icon=str(root/'resources/jobtool.ico'),version=str(meta/'version-info.txt'),upx=False)
worker = EXE(worker_pyz,b.scripts,[],exclude_binaries=True,name='LinkedInJobToolWorker',console=True,icon=str(root/'resources/jobtool.ico'),version=str(meta/'version-info.txt'),upx=False)
coll = COLLECT(exe,worker,a.binaries,a.datas,b.binaries,b.datas,strip=False,upx=False,name='LinkedInJobTool')
