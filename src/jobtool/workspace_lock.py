"""Windows kernel locks shared by source and frozen GUI/child processes.

Conservatively serialise all workspaces for the Windows machine, including
those with shared application parents. Mutex handles close on process death.
"""
from __future__ import annotations
import ctypes
from ctypes import wintypes
import os


class WorkspaceBusy(RuntimeError):
    pass


class WorkspaceLock:
    def __init__(self, *, worker=False):
        self.worker = worker
        self.handle = None
        self.kernel = None
        self.parent_handle = None

    def __enter__(self):
        if os.name != 'nt':
            return self
        kernel = self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        name = r'Global\LinkedInJobTool.workspace.v1.'
        role = 'worker' if self.worker else 'gui'
        self.handle = kernel.CreateMutexW(None, False, name + role)
        already_exists = ctypes.get_last_error() == 183
        if not self.handle or already_exists:
            self.__exit__()
            raise WorkspaceBusy('Another Job Tool instance is active, or the workspace lock is unavailable. Close it normally and retry.')
        if self.worker:
            # Retain the GUI mutex object while this child is alive, even if
            # the parent process exits unexpectedly.
            kernel.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
            kernel.OpenMutexW.restype = wintypes.HANDLE
            self.parent_handle = kernel.OpenMutexW(0x00100000, False, name + 'gui')
        else:
            # Refuse a new GUI if a scraping child survived an aborted parent.
            handle = kernel.CreateMutexW(None, False, name + 'worker')
            conflict = not handle or ctypes.get_last_error() == 183
            if handle:
                kernel.CloseHandle(handle)
            if conflict:
                self.__exit__()
                raise WorkspaceBusy('A previous scraping worker is still active. Wait for its cleanup before restarting.')
        return self

    def __exit__(self, *_):
        if self.parent_handle:
            self.kernel.CloseHandle(self.parent_handle)
            self.parent_handle = None
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None
