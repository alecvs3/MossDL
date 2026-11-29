"""ctypes bindings for the isolation layer (Windows only): desktops, job objects,
CreateProcessW with ``lpDesktop``, and window enumeration.

Nothing here is called on import; ``harness.isolation`` decides what to use.
Every failing Win32 call raises ``OSError`` with the Win32 error code.
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes as w

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

CREATE_SUSPENDED = 0x4
CREATE_UNICODE_ENVIRONMENT = 0x400
EXTENDED_STARTUPINFO_PRESENT = 0x80000
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x20002
JOB_OBJECT_LIMIT_AFFINITY = 0x10
JOB_OBJECT_LIMIT_PRIORITY_CLASS = 0x20
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_EXTENDED_LIMIT_INFORMATION = 9
JOB_BASIC_PROCESS_ID_LIST = 3
GENERIC_ALL = 0x10000000
PRIORITY_CLASSES = {"idle": 0x40, "below_normal": 0x4000, "normal": 0x20,
                    "above_normal": 0x8000, "high": 0x80}


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR), ("lpTitle", w.LPWSTR),
                ("dwX", w.DWORD), ("dwY", w.DWORD), ("dwXSize", w.DWORD), ("dwYSize", w.DWORD),
                ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
                ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE),
                ("hStdError", w.HANDLE)]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE), ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]


class _BasicLimits(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("Basic", _BasicLimits), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _declare() -> None:
    k, u = kernel32, user32
    k.CreateProcessW.argtypes = [w.LPCWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, w.BOOL, w.DWORD,
                                 ctypes.c_void_p, w.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(PROCESS_INFORMATION)]
    k.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    k.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, w.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                            ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    k.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    k.CreateJobObjectW.restype = w.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    k.ResumeThread.argtypes = [w.HANDLE]
    k.ResumeThread.restype = w.DWORD
    k.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
    k.CloseHandle.argtypes = [w.HANDLE]
    u.CreateDesktopW.restype = w.HANDLE
    u.CreateDesktopW.argtypes = [w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.c_void_p]
    u.OpenDesktopW.restype = w.HANDLE
    u.OpenDesktopW.argtypes = [w.LPCWSTR, w.DWORD, w.BOOL, w.DWORD]
    u.CloseDesktop.argtypes = [w.HANDLE]
    u.EnumDesktopWindows.argtypes = [w.HANDLE, ctypes.c_void_p, w.LPARAM]
    u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    u.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    u.IsWindowVisible.argtypes = [w.HWND]
    u.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]


_declare()
_WNDENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)


def _check(ok, what: str):
    if not ok:
        error = ctypes.get_last_error()
        raise OSError(None, f"{what}: {ctypes.FormatError(error)}", None, error)
    return ok


# ---- desktops ------------------------------------------------------------------
def create_desktop(name: str) -> int:
    """Create (or open, if it exists) a desktop in the caller's window station (WinSta0).

    It is never switched to, so nothing on it is ever shown on the operator's screen.
    The handle must stay open while processes run on it."""
    return _check(user32.CreateDesktopW(name, None, None, 0, GENERIC_ALL, None), f"CreateDesktopW({name})")


def close_desktop(handle: int) -> None:
    _check(user32.CloseDesktop(handle), "CloseDesktop")


def desktop_windows(name: str, visible_only: bool = True) -> list[dict]:
    """Top-level windows on a desktop of WinSta0 ('Default' is the operator's)."""
    handle = _check(user32.OpenDesktopW(name, 0, False, 0x0001 | 0x0040), f"OpenDesktopW({name})")  # READOBJECTS|ENUMERATE
    found: list[dict] = []

    def visit(hwnd, _lparam):
        if visible_only and not user32.IsWindowVisible(hwnd):
            return True
        title, cls, pid = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(128), w.DWORD()
        user32.GetWindowTextW(hwnd, title, 256)
        user32.GetClassNameW(hwnd, cls, 128)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        found.append({"hwnd": hwnd, "pid": pid.value, "title": title.value, "class": cls.value})
        return True

    try:
        ctypes.set_last_error(0)  # FALSE with error 0 just means "no windows"
        _check(user32.EnumDesktopWindows(handle, _WNDENUMPROC(visit), 0) or not ctypes.get_last_error(),
               f"EnumDesktopWindows({name})")
    finally:
        user32.CloseDesktop(handle)
    return found


# ---- job objects -----------------------------------------------------------------
def create_job(priority: str | None, cpus: list[int] | None) -> int:
    """A job whose limits bind every process in it and every descendant (children
    join automatically), so priority and affinity apply to the whole tree and cannot
    be changed by the client. KILL_ON_JOB_CLOSE: no orphaned invisible clients if the
    harness dies."""
    limits = _ExtendedLimits()
    limits.Basic.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if priority:
        limits.Basic.LimitFlags |= JOB_OBJECT_LIMIT_PRIORITY_CLASS
        limits.Basic.PriorityClass = PRIORITY_CLASSES[priority]
    if cpus:
        limits.Basic.LimitFlags |= JOB_OBJECT_LIMIT_AFFINITY
        limits.Basic.Affinity = sum(1 << cpu for cpu in cpus)
    job = _check(kernel32.CreateJobObjectW(None, None), "CreateJobObjectW")
    _check(kernel32.SetInformationJobObject(job, JOB_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits),
                                            ctypes.sizeof(limits)), "SetInformationJobObject")
    return job


def job_pids(job: int) -> list[int]:
    class _List(ctypes.Structure):
        _fields_ = [("Assigned", w.DWORD), ("InList", w.DWORD), ("Ids", ctypes.c_size_t * 1024)]
    data = _List()
    _check(kernel32.QueryInformationJobObject(job, JOB_BASIC_PROCESS_ID_LIST, ctypes.byref(data),
                                              ctypes.sizeof(data), None), "QueryInformationJobObject")
    return [int(data.Ids[i]) for i in range(data.InList)]


def close_handle(handle: int) -> None:
    _check(kernel32.CloseHandle(handle), "CloseHandle")


# ---- process creation --------------------------------------------------------------
def _environment_block(env: dict) -> ctypes.Array:
    items = sorted((str(k), str(v)) for k, v in env.items())
    items.sort(key=lambda kv: kv[0].upper())
    return ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in items) + "\0")


def create_process(executable, command_line, inherit, flags, env, cwd, startupinfo, *,
                   desktop: str | None, job: int | None) -> tuple[int, int, int, int]:
    """Drop-in for ``_winapi.CreateProcess`` (same arguments and result) that also sets
    ``lpDesktop`` and puts the child in ``job`` before its first instruction runs."""
    info = STARTUPINFOEXW()
    info.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
    info.StartupInfo.lpDesktop = desktop
    info.StartupInfo.dwFlags = startupinfo.dwFlags
    info.StartupInfo.wShowWindow = startupinfo.wShowWindow
    for field in ("hStdInput", "hStdOutput", "hStdError"):
        setattr(info.StartupInfo, field, int(getattr(startupinfo, field) or 0) or None)
    handles = list((startupinfo.lpAttributeList or {}).get("handle_list") or [])
    attributes = handle_array = None
    if handles:
        size = ctypes.c_size_t()
        kernel32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        _check(kernel32.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)), "InitAttrList")
        handle_array = (ctypes.c_void_p * len(handles))(*handles)
        _check(kernel32.UpdateProcThreadAttribute(attributes, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, handle_array,
                                                  ctypes.sizeof(handle_array), None, None), "UpdateProcThreadAttribute")
        info.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
        flags |= EXTENDED_STARTUPINFO_PRESENT
    caller_suspended = bool(flags & CREATE_SUSPENDED)
    flags |= CREATE_UNICODE_ENVIRONMENT | (CREATE_SUSPENDED if job else 0)
    block = _environment_block(env) if env is not None else None
    process = PROCESS_INFORMATION()
    try:
        _check(kernel32.CreateProcessW(executable, ctypes.create_unicode_buffer(command_line), None, None,
                                       bool(inherit), flags, block, os.fsdecode(cwd) if cwd else None,
                                       ctypes.byref(info), ctypes.byref(process)), "CreateProcessW")
    finally:
        if attributes is not None:
            kernel32.DeleteProcThreadAttributeList(attributes)
    if job:
        try:
            _check(kernel32.AssignProcessToJobObject(job, process.hProcess), "AssignProcessToJobObject")
        except OSError:
            kernel32.TerminateProcess(process.hProcess, 1)  # never leave a suspended orphan
            kernel32.CloseHandle(process.hThread)
            kernel32.CloseHandle(process.hProcess)
            raise
        if not caller_suspended:
            _check(kernel32.ResumeThread(process.hThread) != 0xFFFFFFFF, "ResumeThread")
    return process.hProcess, process.hThread, process.dwProcessId, process.dwThreadId
