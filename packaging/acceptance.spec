# -*- mode: python ; coding: utf-8 -*-
# Developer-only frozen runtime, physically separate from release distribution.
from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

root=Path(SPECPATH).parent
sys.path.insert(0,str(root/'packaging'))
from release_tools import PUBLIC
meta=root/'build'/'metadata'
datas=[(str(root/name),str(Path(name).parent)) for name in PUBLIC]
datas += [(str(meta/'BUILD_ID.txt'),'.')]
datas += collect_data_files('langdetect',includes=['profiles/*'])
datas += collect_data_files('certifi')
datas += collect_data_files('selenium',includes=['webdriver/common/windows/selenium-manager.exe'])
datas += copy_metadata('openai')
excluded=['pytest','_pytest','pluggy','iniconfig','pywinauto','comtypes','IPython','tkinter','matplotlib','numpy','pandas','PySide6.QtCharts','PySide6.QtWebEngineCore','PySide6.QtWebEngineWidgets','PySide6.QtPdf','PySide6.QtPdfWidgets']
a=Analysis([str(root/'packaging/frozen_acceptance.py')],pathex=[str(root),str(root/'src')],datas=datas,hiddenimports=['custom_linkedin_scraper','profile_config','selenium.webdriver.chrome.webdriver','selenium.webdriver.chrome.service'],excludes=excluded,noarchive=False)
unwanted=('qt6charts','qtcharts.','qt6virtualkeyboard','qtvirtualkeyboard','qt6qml','qt6quick','qt6pdf','qpdf.dll','qt6webengine')
a.binaries=[x for x in a.binaries if not Path(x[0]).name.lower().startswith(unwanted)]
a.datas=[x for x in a.datas if not Path(x[0]).name.lower().startswith(unwanted)]
pyz=PYZ(a.pure)
exe=EXE(pyz,a.scripts,[],exclude_binaries=True,name='LinkedInJobToolAcceptance',console=True,upx=False)
coll=COLLECT(exe,a.binaries,a.datas,strip=False,upx=False,name='LinkedInJobToolAcceptance')
