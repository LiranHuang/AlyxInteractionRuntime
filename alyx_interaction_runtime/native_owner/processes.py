"""Windows process quiescence for the native owner's exclusive desktop lease."""
from __future__ import annotations

import ctypes
import contextlib
import hashlib
import json
import os
import subprocess
from ctypes import wintypes
from typing import Any

from plugins.arsenal.arsenal_session_lifecycle import bootstrap_process_identity


@contextlib.contextmanager
def recovery_guard(database: str):
    """Serialize Windows reapers so a stale one cannot touch the next task."""
    if os.name != 'nt':
        yield
        return
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    name = 'Local\\AlyxNativeRecovery-' + hashlib.sha256(database.lower().encode()).hexdigest()[:24]
    handle = kernel.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    acquired = False
    try:
        acquired = kernel.WaitForSingleObject(handle, 30000) in (0, 0x80)
        if not acquired:
            raise RuntimeError('native_recovery_already_running')
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def inventory() -> list[dict[str, Any]]:
    if os.name != 'nt':
        raise RuntimeError('native_recovery_requires_windows')
    result = subprocess.run(
        ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
         'Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress'],
        capture_output=True, text=True, check=True, timeout=20,
    )
    rows = json.loads(result.stdout)
    found = []
    for row in rows if isinstance(rows, list) else [rows]:
        try:
            identity = bootstrap_process_identity(int(row['ProcessId']))
        except RuntimeError:
            # System processes may deny query access; never select those.
            if str(row['Name']).lower() in {'python.exe', 'pythonw.exe', 'wotblitz.exe', 'worldoftanksblitz.exe'}:
                raise RuntimeError('native_recovery_process_identity_unavailable')
            continue
        found.append(dict(row, **identity))
    return found


def terminate(identity: dict[str, Any]) -> None:
    """Check birth time and terminate using the SAME handle, preventing PID reuse."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    kernel.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x100001 | 0x1000, False, int(identity['pid']))
    if not handle:
        if ctypes.get_last_error() == 87:  # Already exited.
            return
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(x) for x in times)):
            raise ctypes.WinError(ctypes.get_last_error())
        birth = str((int(times[0].dwHighDateTime) << 32) | int(times[0].dwLowDateTime))
        if birth != str(identity['start_ticks']):
            return
        if not kernel.TerminateProcess(handle, 1):
            # An already signalled process is also quiescent.
            if kernel.WaitForSingleObject(handle, 0) != 0:
                raise ctypes.WinError(ctypes.get_last_error())
        if kernel.WaitForSingleObject(handle, 5000) != 0:
            raise RuntimeError('native_executor_termination_unconfirmed')
    finally:
        kernel.CloseHandle(handle)


def quiesce(task: dict[str, Any], invocations: list[dict[str, Any]]) -> dict[str, Any]:
    roots = [json.loads(x.get('executor_json') or '{}') for x in invocations]
    roots = [x for x in roots if x.get('pid') and int(x['pid']) != os.getpid()]
    # Games are launched by Steam, outside Python's process tree. The exclusive
    # task owns only games born after its admission, never an older user window.
    birth_floor = (int(task['created_at_ms']) + 11644473600000) * 10000
    parents = {int(x['pid']): int(x['start_ticks']) for x in roots}
    stopped = []
    for _ in range(3):
        rows = inventory()
        selected = {int(x['pid']): x for x in roots}
        for row in rows:
            command = str(row.get('CommandLine') or '')
            if (int(row['pid']) != os.getpid() and row['Name'].lower() in {'python.exe', 'pythonw.exe'}
                    and any(name in command for name in ('native_owner.bridge', 'qqma_recharge', 'arsenal_catalog_update'))
                    and '--maintenance-only' not in command):
                if row['pid'] not in selected and not any(
                    value and value in command for value in (task['task_id'], task['business_id'])
                ):
                    raise RuntimeError('native_recovery_unidentified_runner_present')
                selected[int(row['pid'])] = row
                parents[int(row['pid'])] = int(row['start_ticks'])
        games = [x for x in rows if x['Name'].lower() in {'wotblitz.exe', 'worldoftanksblitz.exe'}]
        if any(int(x['start_ticks']) < birth_floor for x in games):
            raise RuntimeError('native_recovery_unowned_game_present')
        for game in games:
            selected[int(game['pid'])] = game
        changed = True
        while changed:
            changed = False
            for row in rows:
                pid, parent = int(row['pid']), int(row['ParentProcessId'])
                if pid not in selected and parent in parents and int(row['start_ticks']) >= parents[parent]:
                    selected[pid] = row
                    parents[pid] = int(row['start_ticks'])
                    changed = True
        live = {(int(x['pid']), str(x['start_ticks'])) for x in rows}
        targets = [x for x in selected.values() if (int(x['pid']), str(x['start_ticks'])) in live]
        if not targets:
            return {'source': 'windows_native_timeout_reaper', 'stopped': stopped, 'quiescent': True}
        for identity in targets:
            terminate(identity)
            stopped.append({k: identity[k] for k in ('pid', 'start_ticks', 'boot_id')})
        roots = targets
        parents.update({int(x['pid']): int(x['start_ticks']) for x in targets})
    raise RuntimeError('native_recovery_processes_still_active')
