# -*- coding: utf-8 -*-
"""
Win32 helpers for attaching the floating Antigravity Limits badge to Antigravity.exe:
- Fast Toolhelp32 process enumeration (no PowerShell polling overhead)
- Exact installation directory validation under %LOCALAPPDATA%\\Programs\\Antigravity\\ (no substring match, no PID-reuse kill)
- 3-state discovery: returns None (fail-closed) if enumeration or path query fails for a candidate process
- DWM extended frame bounds for crisp positioning on Windows 11
- Per-monitor DPI scaling
- Visibility & occlusion check (hides when Antigravity is minimized, hidden, or covered)
- Single-instance mutex
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import time

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
ERROR_ALREADY_EXISTS = 183
ERROR_NO_MORE_FILES = 18

DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMWCP_ROUND = 2
DWMSBT_TRANSIENTWINDOW = 3  # Acrylic

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

HWND_TOPMOST = wt.HWND(-1)
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010

GW_HWNDPREV = 3
MAX_PATH = 260

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", ctypes.c_wchar * MAX_PATH),
    ]


kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE

kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = wt.BOOL

kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = wt.BOOL

kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE

kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wt.BOOL

kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CloseHandle.restype = wt.BOOL

kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
kernel32.CreateMutexW.restype = wt.HANDLE

kernel32.GetLastError.argtypes = []
kernel32.GetLastError.restype = wt.DWORD

kernel32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
kernel32.TerminateProcess.restype = wt.BOOL

user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindow.restype = wt.BOOL

user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL

user32.IsIconic.argtypes = [wt.HWND]
user32.IsIconic.restype = wt.BOOL

user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetWindowRect.restype = wt.BOOL

user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int

user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wt.HWND

user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.SetForegroundWindow.restype = wt.BOOL

user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
user32.GetWindow.restype = wt.HWND

user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int

user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.SetWindowPos.restype = wt.BOOL

user32.GetDpiForWindow.argtypes = [wt.HWND]
user32.GetDpiForWindow.restype = wt.UINT

EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user32.EnumWindows.argtypes = [EnumWindowsProc, wt.LPARAM]
user32.EnumWindows.restype = wt.BOOL

dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

dwmapi.DwmSetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

_GetWindowLongPtrW = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
_GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
_GetWindowLongPtrW.restype = ctypes.c_ssize_t

_SetWindowLongPtrW = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
_SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
_SetWindowLongPtrW.restype = ctypes.c_ssize_t


def acquire_single_instance_mutex(name: str) -> wt.HANDLE | None:
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return None
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def release_mutex(handle: wt.HANDLE | None) -> None:
    if handle:
        try:
            kernel32.CloseHandle(handle)
        except Exception:
            pass


def _expected_install_dirs() -> list[str]:
    dirs: list[str] = []
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        dirs.append(os.path.normcase(os.path.normpath(os.path.join(local_app_data, "Programs", "Antigravity"))))
    user_profile = os.environ.get("USERPROFILE", "")
    if user_profile:
        cand = os.path.normcase(os.path.normpath(os.path.join(user_profile, "AppData", "Local", "Programs", "Antigravity")))
        if cand not in dirs:
            dirs.append(cand)
    return dirs


def _is_trusted_antigravity_path(path: str | None, *, desktop_only: bool = False, ls_only: bool = False) -> bool:
    """Strictly match exact Antigravity installation binaries (no substring match)."""
    if not path:
        return False
    norm = os.path.normcase(os.path.normpath(path))
    parent = os.path.dirname(norm)
    base = os.path.basename(norm)
    install_dirs = _expected_install_dirs()
    if not install_dirs:
        return False
    valid_ag = any(parent == d for d in install_dirs) and base == "antigravity.exe"
    valid_ls_dirs = set()
    for d in install_dirs:
        valid_ls_dirs.add(os.path.normcase(os.path.normpath(os.path.join(d, "resources"))))
        valid_ls_dirs.add(os.path.normcase(os.path.normpath(os.path.join(d, "resources", "bin"))))
    valid_ls = parent in valid_ls_dirs and base == "language_server.exe"
    if ls_only:
        return valid_ls
    if desktop_only:
        return valid_ag
    return valid_ag or valid_ls


def _query_handle_image_path(handle: wt.HANDLE) -> str | None:
    buf = ctypes.create_unicode_buffer(1024)
    size = wt.DWORD(len(buf))
    if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
        return buf.value
    return None


def _query_image_path(pid: int) -> str | None:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        return _query_handle_image_path(h)
    finally:
        kernel32.CloseHandle(h)


def _enum_antigravity_pids(*, desktop_only: bool = False, ls_only: bool = False) -> set[int] | None:
    """
    3-state discovery:
    - returns set[int] when all candidate processes were inspected successfully;
    - returns None (fail-closed) when snapshot or inspecting a candidate fails.
    """
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return None
    pids: set[int] = set()
    self_pid = os.getpid()
    uncertain = False
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            return None
        while True:
            pid = int(pe.th32ProcessID)
            exe_low = pe.szExeFile.lower()
            if pid != self_pid and exe_low in ("antigravity.exe", "language_server.exe"):
                if ls_only and exe_low != "language_server.exe":
                    pass
                elif desktop_only and exe_low != "antigravity.exe":
                    pass
                else:
                    img = _query_image_path(pid)
                    if img is None:
                        uncertain = True
                    elif _is_trusted_antigravity_path(img, desktop_only=desktop_only, ls_only=ls_only):
                        pids.add(pid)
            if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                err = kernel32.GetLastError()
                if err not in (0, ERROR_NO_MORE_FILES):
                    return None
                break
    finally:
        kernel32.CloseHandle(snap)
    if uncertain:
        return None
    return pids


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]


kernel32.GetProcessTimes.argtypes = [
    wt.HANDLE,
    ctypes.POINTER(_FILETIME),
    ctypes.POINTER(_FILETIME),
    ctypes.POINTER(_FILETIME),
    ctypes.POINTER(_FILETIME),
]
kernel32.GetProcessTimes.restype = wt.BOOL


def get_process_start_epoch(pid: int) -> float | None:
    """Return process creation time as Unix epoch seconds, or None if unavailable."""
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return None
    try:
        ct, et, kt, ut = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
        if not kernel32.GetProcessTimes(h, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
            return None
        filetime = (ct.dwHighDateTime << 32) | ct.dwLowDateTime
        return (filetime - 116444736000000000) / 10_000_000.0
    finally:
        kernel32.CloseHandle(h)


def get_antigravity_desktop_pids() -> set[int] | None:
    return _enum_antigravity_pids(desktop_only=True)


def get_language_server_pids() -> set[int] | None:
    return _enum_antigravity_pids(ls_only=True)


def get_antigravity_related_pids() -> set[int] | None:
    return _enum_antigravity_pids()


def terminate_antigravity_processes(timeout_sec: float = 6.0) -> bool:
    """
    Safely terminate Antigravity.exe and language_server.exe under exact installation directory.
    - Returns False (fail-closed) if process discovery fails (None) or any candidate cannot be inspected.
    - Re-validates image path on the SAME OpenProcess handle before terminating (no PID-reuse kill).
    """
    deadline = time.monotonic() + max(1.0, timeout_sec)
    while time.monotonic() < deadline:
        pids = get_antigravity_related_pids()
        if pids is None:
            return False
        if not pids:
            return True
        for pid in pids:
            h = kernel32.OpenProcess(PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if h:
                try:
                    img = _query_handle_image_path(h)
                    if img and _is_trusted_antigravity_path(img):
                        kernel32.TerminateProcess(h, 0)
                finally:
                    kernel32.CloseHandle(h)
        time.sleep(0.25)
    remaining = get_antigravity_related_pids()
    return remaining is not None and not bool(remaining)


def get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    if not hwnd or not user32.IsWindow(hwnd):
        return None
    r = wt.RECT()
    hr = dwmapi.DwmGetWindowAttribute(
        hwnd,
        DWMWA_EXTENDED_FRAME_BOUNDS,
        ctypes.byref(r),
        ctypes.sizeof(r),
    )
    if hr != 0:
        if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
    return (int(r.left), int(r.top), int(r.right), int(r.bottom))


def _is_rects_overlapping(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def _get_class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value


def is_window_cloaked(hwnd: int) -> bool:
    if not hwnd:
        return False
    cloaked = wt.DWORD(0)
    hr = dwmapi.DwmGetWindowAttribute(
        hwnd,
        DWMWA_CLOAKED,
        ctypes.byref(cloaked),
        ctypes.sizeof(cloaked),
    )
    return hr == 0 and bool(cloaked.value)


def is_region_occluded(
    target_hwnd: int,
    badge_rect: tuple[int, int, int, int],
    own_hwnds: set[int],
    target_pids: set[int] | None = None,
) -> bool:
    if not target_hwnd or not user32.IsWindow(target_hwnd):
        return True
    cur = user32.GetWindow(target_hwnd, GW_HWNDPREV)
    steps = 0
    while cur and steps < 120:
        steps += 1
        cur_int = int(cur)
        if cur_int not in own_hwnds and user32.IsWindowVisible(cur) and not user32.IsIconic(cur):
            if is_window_cloaked(cur_int):
                cur = user32.GetWindow(cur, GW_HWNDPREV)
                continue
            if target_pids:
                c_pid = wt.DWORD()
                user32.GetWindowThreadProcessId(cur, ctypes.byref(c_pid))
                if int(c_pid.value) in target_pids:
                    cur = user32.GetWindow(cur, GW_HWNDPREV)
                    continue
            cls = _get_class_name(cur_int)
            if cls not in (
                "tooltips_class32",
                "IME",
                "MSCTFIME UI",
                "Windows.UI.Core.CoreWindow",
                "ApplicationFrameWindow",
            ):
                r = get_window_rect(cur_int)
                if r and (r[2] - r[0]) > 40 and (r[3] - r[1]) > 24:
                    if _is_rects_overlapping(r, badge_rect):
                        return True
        cur = user32.GetWindow(cur, GW_HWNDPREV)
    return False


def compute_badge_geometry(
    win_rect: tuple[int, int, int, int],
    dpi_scale: float,
    badge_w_phys: int,
    badge_h_phys: int,
    x_offset_from_right: int,
    y_offset_from_top: int,
) -> tuple[int, int, int, int]:
    left, top, right, _bottom = win_rect
    x = right - round(x_offset_from_right * dpi_scale) - badge_w_phys
    y = top + round(y_offset_from_top * dpi_scale)
    available_w = right - left
    if available_w <= badge_w_phys:
        x = left
    else:
        min_x = left + min(round(12 * dpi_scale), available_w - badge_w_phys)
        max_x = right - badge_w_phys
        x = max(min_x, min(x, max_x))
    return (x, y, x + badge_w_phys, y + badge_h_phys)


def physical_to_logical(x_phys: int, y_phys: int, dpr: float) -> tuple[int, int]:
    scale = dpr if dpr and dpr > 0 else 1.0
    return (round(x_phys / scale), round(y_phys / scale))


def raise_topmost_keep_geom(hwnd: int) -> None:
    if not hwnd:
        return
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


def set_foreground_window(hwnd: int) -> bool:
    if not hwnd:
        return False
    try:
        return bool(user32.SetForegroundWindow(hwnd))
    except Exception:
        return False


def apply_overlay_exstyle(hwnd: int) -> None:
    if not hwnd:
        return
    ex = _GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    ex |= WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    _SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex)


def apply_win11_round_and_acrylic(hwnd: int, acrylic: bool = True) -> None:
    if not hwnd:
        return
    try:
        corner = ctypes.c_int(DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(corner),
            ctypes.sizeof(corner),
        )
    except Exception:
        pass
    if acrylic:
        try:
            backdrop = ctypes.c_int(DWMSBT_TRANSIENTWINDOW)
            dwmapi.DwmSetWindowAttribute(
                hwnd,
                DWMWA_SYSTEMBACKDROP_TYPE,
                ctypes.byref(backdrop),
                ctypes.sizeof(backdrop),
            )
        except Exception:
            pass


def get_window_dpi_scale(hwnd: int) -> float:
    if not hwnd:
        return 1.0
    try:
        dpi = user32.GetDpiForWindow(hwnd)
        if dpi and dpi > 0:
            return float(dpi) / 96.0
    except Exception:
        pass
    return 1.0


class AntigravityWindowTracker:
    """Tracks the primary visible Antigravity.exe window."""

    def __init__(self) -> None:
        self._last_hwnd: int = 0
        self._last_pid_refresh: float = 0.0
        self._cached_pids: set[int] = set()
        self._pid_refresh_interval: float = 1.5

    def get_pids(self, force: bool = False) -> set[int]:
        now = time.monotonic()
        if force or (now - self._last_pid_refresh) >= self._pid_refresh_interval:
            found = get_antigravity_desktop_pids()
            if found is not None:
                self._cached_pids = found
            self._last_pid_refresh = now
        return set(self._cached_pids)

    def _is_valid_antigravity_window(self, hwnd: int, pids: set[int]) -> bool:
        if not hwnd or not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
            return False
        if is_window_cloaked(hwnd):
            return False
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if int(pid.value) not in pids:
            return False
        r = get_window_rect(hwnd)
        if not r or (r[2] - r[0]) < 320 or (r[3] - r[1]) < 240:
            return False
        cls = _get_class_name(hwnd)
        return cls == "Chrome_WidgetWin_1" or user32.GetWindowTextLengthW(hwnd) > 0

    def find_window(self) -> tuple[int, tuple[int, int, int, int], bool, bool, set[int]]:
        """
        Return (hwnd, rect, is_minimized, is_foreground, pids).
        hwnd == 0 when no Antigravity window exists.
        """
        pids = self.get_pids()
        if not pids:
            self._last_hwnd = 0
            return (0, (0, 0, 0, 0), False, False, set())

        hwnd = 0
        if self._last_hwnd and self._is_valid_antigravity_window(self._last_hwnd, pids):
            hwnd = self._last_hwnd
        else:
            candidates: list[tuple[int, int]] = []

            def cb(h, _lparam):
                hi = int(h)
                if self._is_valid_antigravity_window(hi, pids):
                    r = get_window_rect(hi)
                    area = (r[2] - r[0]) * (r[3] - r[1]) if r else 0
                    candidates.append((area, hi))
                return True

            user32.EnumWindows(EnumWindowsProc(cb), 0)
            if candidates:
                candidates.sort(reverse=True)
                hwnd = candidates[0][1]
            self._last_hwnd = hwnd

        if not hwnd:
            return (0, (0, 0, 0, 0), False, False, pids)

        is_min = bool(user32.IsIconic(hwnd))
        rect = get_window_rect(hwnd) or (0, 0, 0, 0)
        fg = int(user32.GetForegroundWindow() or 0)
        is_fg = fg == hwnd
        return (hwnd, rect, is_min, is_fg, pids)
