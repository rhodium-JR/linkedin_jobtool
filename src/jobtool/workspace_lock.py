"""Windows kernel locks shared by source and frozen GUI/child processes.

Conservatively serialise all workspaces for the Windows machine, including
those with shared application parents. Mutex handles close on process death.
"""
from __future__ import annotations
import ctypes
from ctypes import wintypes
import os
import re
import secrets


WORKER_AUTH_ENV = 'JOBTOOL_WORKER_AUTH'
_worker_authorisation = None


def worker_authorisation():
    """Only the active GUI may supply the capability to its QProcess child."""
    return _worker_authorisation


class WorkspaceBusy(RuntimeError):
    pass


class WorkspaceLock:
    def __init__(self, *, worker=False):
        self.worker = worker
        self.handle = None
        self.kernel = None
        self.parent_handle = None
        self.owner_handle = None
        self.owner_token = None

    def __enter__(self):
        global _worker_authorisation
        if os.name != 'nt':
            return self
        kernel = self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        kernel.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.OpenMutexW.restype = wintypes.HANDLE
        name = r'Global\LinkedInJobTool.workspace.v1.'
        role = 'worker' if self.worker else 'gui'
        self.handle = kernel.CreateMutexW(None, False, name + role)
        already_exists = ctypes.get_last_error() == 183
        if not self.handle or already_exists:
            self.__exit__()
            raise WorkspaceBusy('Another Job Tool instance is active, or the workspace lock is unavailable. Close it normally and retry.')
        if self.worker:
            # The Windows venv launcher can add an intermediate process, so
            # a parent PID is not reliable. Require the current GUI's random
            # capability, delivered only in its child environment, and consume
            # it before Selenium can inherit that environment. This is a
            # cooperative lock, not a boundary against arbitrary same-user code.
            token = os.environ.pop(WORKER_AUTH_ENV, '')
            owner = (kernel.OpenMutexW(0x00100000, False, name + 'owner.' + token)
                     if re.fullmatch(r'[0-9a-f]{64}', token) else None)
            self.parent_handle = kernel.OpenMutexW(0x00100000, False, name + 'gui')
            if owner:
                kernel.CloseHandle(owner)
            if not owner or not self.parent_handle:
                self.__exit__()
                raise WorkspaceBusy('Scraping worker must be started by the active Job Tool GUI.')
        else:
            # Refuse a new GUI if a scraping child survived an aborted parent.
            handle = kernel.CreateMutexW(None, False, name + 'worker')
            conflict = not handle or ctypes.get_last_error() == 183
            if handle:
                kernel.CloseHandle(handle)
            if conflict:
                self.__exit__()
                raise WorkspaceBusy('A previous scraping worker is still active. Wait for its cleanup before restarting.')
            self.owner_token = secrets.token_hex(32)
            self.owner_handle = kernel.CreateMutexW(None, False, name + 'owner.' + self.owner_token)
            if not self.owner_handle or ctypes.get_last_error() == 183:
                self.__exit__()
                raise WorkspaceBusy('Cannot establish the GUI worker ownership marker.')
            _worker_authorisation = self.owner_token
        return self

    def __exit__(self, *_):
        global _worker_authorisation
        if self.owner_handle:
            self.kernel.CloseHandle(self.owner_handle)
            self.owner_handle = None
        if self.owner_token is not None and _worker_authorisation == self.owner_token:
            _worker_authorisation = None
        if self.parent_handle:
            self.kernel.CloseHandle(self.parent_handle)
            self.parent_handle = None
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None
