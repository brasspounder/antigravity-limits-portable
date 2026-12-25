# -*- coding: utf-8 -*-
"""
Portable Windows entrypoint for Antigravity Limits & Account Switcher (Option A, no relay).

Modes:
- Default (no --overlay): launches Antigravity.exe directly (no proxy/relay), spawns `--overlay`,
  monitors Antigravity exit with SwitchLock protection, cooperatively stops the overlay via
  `overlay.shutdown`, and terminates orphaned trusted Antigravity/language_server processes
  (unless --allow-tray is passed). In frozen mode, creates/updates the Desktop shortcut
  "Antigravity (Full Exit).lnk" automatically on first launch or when moved.
- --overlay: runs the PySide6 floating limits overlay in Option A mode (live quotas for the
  active slot via local language_server.exe; cached quotas only for inactive slots; lazy-imports
  Qt only in this mode).
- --smoke-test / --standalone: forwarded directly to the overlay mode.
- --create-shortcut [--desktop-dir DIR]: creates/updates the Desktop shortcut and exits.
- --print-paths: prints resolved portable paths as JSON and exits.

Hybrid portable storage rule:
- If `<exe_dir>\\data\\` directory exists OR `<exe_dir>\\portable` marker file exists,
  all slots, switch.lock, backups, shortcut state, overlay.shutdown, and logs live in `<exe_dir>\\data\\`.
- If `<exe_dir>\\data` exists with the wrong file type or as a reparse point/symlink,
  or `<exe_dir>\\portable` is a non-file/reparse point, fails closed with RuntimeError
  instead of silently switching storage modes.
- Otherwise falls back to `%USERPROFILE%\\.antigravity-slots\\` (logs next to the executable).
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import importlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from types import ModuleType
from typing import Any, Callable

APP_SHORTCUT_NAME = "Antigravity (Full Exit).lnk"
SHORTCUT_DESCRIPTION = "Google Antigravity (Full Exit + Limits Overlay)"
LAUNCHER_MUTEX_NAME = "Local\\RedmiBook_AntigravityPortableLauncher"
DATA_DIR_NAME = "data"
PORTABLE_MARKER_NAME = "portable"
SHORTCUT_STATE_FILENAME = "shortcut_state.json"
SHUTDOWN_FLAG_FILENAME = "overlay.shutdown"
CREATE_NO_WINDOW = 0x08000000
MAX_LOG_BYTES = 256 * 1024
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_LOG_LOCK = threading.Lock()
GMT5_TZ = timezone(timedelta(hours=5))


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


# FOLDERID_Desktop: {B4BFCC3A-DB2C-424C-B029-7FE99A87C641}
_FOLDERID_DESKTOP = _GUID(
    0xB4BFCC3A,
    0xDB2C,
    0x424C,
    (ctypes.c_ubyte * 8)(0xB0, 0x29, 0x7F, 0xE9, 0x9A, 0x87, 0xC6, 0x41),
)


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_app_dir(executable: str | None = None, file_path: str | None = None, frozen: bool | None = None) -> str:
    use_frozen = is_frozen() if frozen is None else frozen
    if use_frozen:
        return os.path.dirname(os.path.abspath(executable or sys.executable))
    return os.path.dirname(os.path.abspath(file_path or __file__))


def _lstat_if_exists(path: str) -> os.stat_result | None:
    """
    Distinguish genuine absence (`FileNotFoundError` -> None) from metadata errors
    (raises `RuntimeError` so callers never silently switch storage modes).
    """
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise RuntimeError(f"Cannot inspect path metadata for '{path}': {type(exc).__name__}") from exc


def _is_reparse_point_stat(st: os.stat_result) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)


def _is_reparse_point(path: str) -> bool:
    """Return True if `path` is a symlink or Windows NTFS reparse point/junction."""
    try:
        if os.path.islink(path):
            return True
        st = os.lstat(path)
        return _is_reparse_point_stat(st)
    except FileNotFoundError:
        return False
    except OSError:
        # Fail closed when entry metadata cannot be verified
        return True


def _assert_no_reparse_in_chain(path: str) -> None:
    """Verify `path` and every existing ancestor up to the drive root are not reparse points."""
    cur = os.path.abspath(path)
    seen: set[str] = set()
    while cur and cur not in seen:
        seen.add(cur)
        st = _lstat_if_exists(cur)
        if st is not None and _is_reparse_point_stat(st):
            raise RuntimeError(f"Path or ancestor must not be a symlink/reparse point: {cur}")
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent


def _is_direct_child_path(parent: str, child: str) -> bool:
    parent_real = os.path.normcase(os.path.realpath(parent))
    child_parent_real = os.path.normcase(os.path.realpath(os.path.dirname(os.path.abspath(child))))
    return parent_real == child_parent_real


def resolve_data_dir(app_dir: str, fallback_dir: str | None = None) -> tuple[str, bool]:
    """
    Return `(data_dir, is_portable)` using the hybrid `data\\` / `portable` marker rule.
    Fails closed (raises RuntimeError) if metadata cannot be read, or if `data` / `portable`
    exists with an unexpected type or as a symlink/reparse point.
    """
    base_dir = os.path.abspath(app_dir)
    _assert_no_reparse_in_chain(base_dir)

    portable_data = os.path.join(base_dir, DATA_DIR_NAME)
    portable_marker = os.path.join(base_dir, PORTABLE_MARKER_NAME)

    marker_stat = _lstat_if_exists(portable_marker)
    if marker_stat is not None:
        if _is_reparse_point_stat(marker_stat) or not stat.S_ISREG(marker_stat.st_mode):
            raise RuntimeError(f"Portable marker must be a regular file inside app dir: {portable_marker}")

    data_stat = _lstat_if_exists(portable_data)
    if data_stat is not None:
        if _is_reparse_point_stat(data_stat):
            raise RuntimeError(f"Portable data path must not be a symlink/reparse point: {portable_data}")
        if not stat.S_ISDIR(data_stat.st_mode):
            raise RuntimeError(f"Portable data path exists but is not a directory: {portable_data}")
        if not _is_direct_child_path(base_dir, portable_data):
            raise RuntimeError(f"Portable data directory escapes app directory: {portable_data}")
        return portable_data, True

    if marker_stat is not None:
        os.makedirs(portable_data, exist_ok=True)
        created_stat = _lstat_if_exists(portable_data)
        if created_stat is None or _is_reparse_point_stat(created_stat) or not stat.S_ISDIR(created_stat.st_mode):
            raise RuntimeError(f"Created portable data directory failed validation: {portable_data}")
        return portable_data, True

    fallback = fallback_dir or os.path.join(os.path.expanduser("~"), ".antigravity-slots")
    return fallback, False


def resolve_log_path(app_dir: str, data_dir: str, is_portable: bool, filename: str) -> str:
    base = data_dir if is_portable else app_dir
    return os.path.join(base, filename)


def resolve_paths(app_dir: str | None = None, fallback_dir: str | None = None) -> dict[str, Any]:
    base_dir = os.path.abspath(app_dir or get_app_dir())
    data_dir, portable = resolve_data_dir(base_dir, fallback_dir=fallback_dir)
    return {
        "app_dir": base_dir,
        "data_dir": data_dir,
        "is_portable": portable,
        "limits_log": resolve_log_path(base_dir, data_dir, portable, "limits.log"),
        "launcher_log": resolve_log_path(base_dir, data_dir, portable, "launcher.log"),
        "switch_lock": os.path.join(data_dir, "switch.lock"),
        "shutdown_flag": os.path.join(data_dir, SHUTDOWN_FLAG_FILENAME),
        "shortcut_state": os.path.join(data_dir, SHORTCUT_STATE_FILENAME),
        "frozen": is_frozen(),
    }


def _atomic_write_json(path: str, payload: dict[str, Any]) -> None:
    """Atomically write JSON with mandatory flush + fsync; never reports success on fsync failure."""
    parent = os.path.dirname(os.path.abspath(path))
    if _is_reparse_point(parent):
        raise RuntimeError(f"Refusing to write JSON into symlink/reparse directory: {parent}")
    os.makedirs(parent, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def log_launcher(message: str, log_path: str) -> None:
    ts = datetime.now(GMT5_TZ).strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts} GMT+5] [Launcher] {message}\n"
    with _LOG_LOCK:
        try:
            parent = os.path.dirname(os.path.abspath(log_path))
            if parent and not _is_reparse_point(parent):
                os.makedirs(parent, exist_ok=True)
                if os.path.isfile(log_path) and os.path.getsize(log_path) > MAX_LOG_BYTES:
                    keep_bytes = MAX_LOG_BYTES // 2
                    with open(log_path, "rb") as rf:
                        size = os.path.getsize(log_path)
                        start = max(0, size - keep_bytes)
                        rf.seek(start)
                        tail = rf.read()
                    # Advance past any partial leading UTF-8 line so rotated logs stay valid UTF-8
                    if start > 0:
                        nl = tail.find(b"\n")
                        if nl != -1 and nl + 1 < len(tail):
                            tail = tail[nl + 1 :]
                        else:
                            # Skip leading UTF-8 continuation bytes (0b10xxxxxx)
                            idx = 0
                            while idx < len(tail) and (tail[idx] & 0xC0) == 0x80:
                                idx += 1
                            tail = tail[idx:]
                    tail_text = tail.decode("utf-8", errors="ignore")
                    fd, tmp_log = tempfile.mkstemp(prefix=".tmp-log-", suffix=".log", dir=parent)
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as wf:
                            wf.write(tail_text)
                            wf.flush()
                            os.fsync(wf.fileno())
                        os.replace(tmp_log, log_path)
                    except Exception:
                        try:
                            os.remove(tmp_log)
                        except OSError:
                            pass
                        raise
                with open(log_path, "a", encoding="utf-8", newline="\n") as f:
                    f.write(line)
        except OSError:
            pass


def get_desktop_dir() -> str | None:
    """Resolve current user's Desktop folder (handles OneDrive redirection)."""
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        p_path = wt.LPWSTR()
        shell32.SHGetKnownFolderPath.argtypes = [
            ctypes.POINTER(_GUID),
            wt.DWORD,
            wt.HANDLE,
            ctypes.POINTER(wt.LPWSTR),
        ]
        shell32.SHGetKnownFolderPath.restype = ctypes.c_long
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole32.CoTaskMemFree.restype = None
        hr = shell32.SHGetKnownFolderPath(ctypes.byref(_FOLDERID_DESKTOP), 0, None, ctypes.byref(p_path))
        if hr == 0 and p_path.value:
            try:
                return str(p_path.value)
            finally:
                ole32.CoTaskMemFree(p_path)
    except Exception:
        pass
    fallback = os.path.join(os.path.expanduser("~"), "Desktop")
    return fallback if os.path.isdir(fallback) else None


def _norm_path_key(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def inspect_shortcut(shortcut_path: str) -> dict[str, str] | None:
    """Read TargetPath, WorkingDirectory, IconLocation, and Description from an existing .lnk file."""
    if not shortcut_path or not os.path.isfile(shortcut_path) or _is_reparse_point(shortcut_path):
        return None
    env = os.environ.copy()
    env["AG_SC_READ_PATH"] = os.path.abspath(shortcut_path)
    ps_script = (
        "$ErrorActionPreference = 'Stop'; "
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        "$ws = New-Object -ComObject WScript.Shell; "
        "try { "
        "$sc = $ws.CreateShortcut($env:AG_SC_READ_PATH); "
        "try { "
        "[pscustomobject]@{ TargetPath=$sc.TargetPath; WorkingDirectory=$sc.WorkingDirectory; "
        "IconLocation=$sc.IconLocation; Description=$sc.Description; Arguments=$sc.Arguments } | "
        "ConvertTo-Json -Compress "
        "} finally { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($sc) } "
        "} finally { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($ws) }"
    )
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps_script],
            env=env,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            timeout=15,
        ).decode("utf-8", errors="strict").strip()
        if not out:
            return None
        data = json.loads(out)
        if not isinstance(data, dict):
            return None
        return {k: str(data.get(k) or "") for k in ("TargetPath", "WorkingDirectory", "IconLocation", "Description", "Arguments")}
    except Exception:
        return None


def is_owned_shortcut(
    info: dict[str, str] | None,
    expected_target: str,
    previous_target: str | None = None,
) -> bool:
    """
    Return True only when an existing shortcut's confirmed TargetPath matches this app's
    current or previously recorded executable path. Description text alone is never sufficient.
    """
    if not isinstance(info, dict):
        return False
    cur_target = str(info.get("TargetPath") or "").strip()
    if not cur_target:
        return False
    try:
        norm_cur = _norm_path_key(cur_target)
        if norm_cur == _norm_path_key(expected_target):
            return True
        if previous_target and norm_cur == _norm_path_key(previous_target):
            return True
    except Exception:
        return False
    return False


def create_desktop_shortcut(
    target_exe: str,
    working_dir: str,
    desktop_dir: str | None = None,
    shortcut_name: str = APP_SHORTCUT_NAME,
    icon_path: str | None = None,
    description: str = SHORTCUT_DESCRIPTION,
) -> str | None:
    """Create or update a Windows .lnk shortcut via PowerShell WScript.Shell safely (env-passed args)."""
    if not target_exe or not os.path.isfile(target_exe):
        return None
    if not working_dir or not os.path.isdir(working_dir):
        return None

    custom_desktop = desktop_dir is not None
    resolved_desktop = desktop_dir if custom_desktop else get_desktop_dir()
    if not resolved_desktop or not os.path.isdir(resolved_desktop) or _is_reparse_point(resolved_desktop):
        return None

    shortcut_path = os.path.join(resolved_desktop, shortcut_name)
    if os.path.lexists(shortcut_path) and _is_reparse_point(shortcut_path):
        return None
    resolved_icon = icon_path if icon_path is not None else f"{os.path.abspath(target_exe)},0"

    env = os.environ.copy()
    env["AG_SC_PATH"] = shortcut_path
    env["AG_SC_TARGET"] = os.path.abspath(target_exe)
    env["AG_SC_WORKDIR"] = os.path.abspath(working_dir)
    env["AG_SC_ICON"] = resolved_icon
    env["AG_SC_DESC"] = description
    env["AG_SC_NOTIFY"] = "0" if custom_desktop else "1"

    ps_script = (
        "$ErrorActionPreference = 'Stop'; "
        "$ws = New-Object -ComObject WScript.Shell; "
        "try { "
        "$sc = $ws.CreateShortcut($env:AG_SC_PATH); "
        "try { "
        "$sc.TargetPath = $env:AG_SC_TARGET; "
        "$sc.Arguments = ''; "
        "$sc.WorkingDirectory = $env:AG_SC_WORKDIR; "
        "if ($env:AG_SC_ICON) { $sc.IconLocation = $env:AG_SC_ICON }; "
        "$sc.Description = $env:AG_SC_DESC; "
        "$sc.Save(); "
        "} finally { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($sc) } "
        "} finally { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($ws) }; "
        "if ($env:AG_SC_NOTIFY -eq '1') { "
        "try { "
        "Add-Type -Namespace Win32 -Name ShellNotify -MemberDefinition "
        "'[System.Runtime.InteropServices.DllImport(\"shell32.dll\")] "
        "public static extern void SHChangeNotify(int wEventId, int uFlags, System.IntPtr dwItem1, System.IntPtr dwItem2);' "
        "-ErrorAction Stop; "
        "[Win32.ShellNotify]::SHChangeNotify(0x08000000, 0x0000, [IntPtr]::Zero, [IntPtr]::Zero) "
        "} catch {} }"
    )

    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            timeout=15,
            check=False,
        )
        if res.returncode != 0 or not os.path.isfile(shortcut_path):
            return None
        return shortcut_path
    except Exception:
        return None


def _read_shortcut_state(state_path: str) -> dict[str, Any] | None:
    if not os.path.isfile(state_path) or _is_reparse_point(state_path):
        return None
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def ensure_desktop_shortcut_detailed(
    target_exe: str,
    working_dir: str,
    state_path: str,
    desktop_dir: str | None = None,
    force: bool = False,
    creator: Callable[..., str | None] = create_desktop_shortcut,
    inspector: Callable[[str], dict[str, str] | None] = inspect_shortcut,
    state_writer: Callable[[str, dict[str, Any]], None] = _atomic_write_json,
) -> dict[str, Any]:
    """
    Create/update the Desktop shortcut on first run or after the portable folder moves.
    - Respects manual deletion when `state_path` already records the same `target_exe` (unless `force=True`).
    - Refuses to overwrite an existing same-name shortcut whose ownership cannot be confirmed (unless `force=True`).
    - Reports shortcut creation and state persistence separately so fsync/write failures are never hidden.
    """
    norm_target = _norm_path_key(target_exe)
    state = _read_shortcut_state(state_path)
    prev_target = state.get("target") if (state and isinstance(state.get("target"), str)) else None

    if not force and prev_target:
        if _norm_path_key(prev_target) == norm_target:
            existing = state.get("shortcut_path") if state else None
            return {
                "created": False,
                "shortcut_path": existing if isinstance(existing, str) else None,
                "state_saved": True,
                "reason": "already_initialized",
                "error": "",
            }

    resolved_desktop = desktop_dir if desktop_dir is not None else get_desktop_dir()
    if not resolved_desktop or not os.path.isdir(resolved_desktop) or _is_reparse_point(resolved_desktop):
        return {
            "created": False,
            "shortcut_path": None,
            "state_saved": False,
            "reason": "desktop_unavailable",
            "error": "Desktop directory is missing or unsafe",
        }

    candidate_lnk = os.path.join(resolved_desktop, APP_SHORTCUT_NAME)
    if not force and os.path.lexists(candidate_lnk):
        existing_info = inspector(candidate_lnk)
        if not is_owned_shortcut(existing_info, target_exe, previous_target=prev_target):
            return {
                "created": False,
                "shortcut_path": candidate_lnk,
                "state_saved": False,
                "reason": "existing_shortcut_unowned",
                "error": "Existing shortcut does not belong to this portable app",
            }

    shortcut_path = creator(
        target_exe=os.path.abspath(target_exe),
        working_dir=os.path.abspath(working_dir),
        desktop_dir=resolved_desktop,
    )
    if not shortcut_path:
        return {
            "created": False,
            "shortcut_path": None,
            "state_saved": False,
            "reason": "create_failed",
            "error": "Failed to create Desktop shortcut",
        }

    try:
        state_writer(
            state_path,
            {
                "target": os.path.abspath(target_exe),
                "shortcut_path": shortcut_path,
            },
        )
        return {
            "created": True,
            "shortcut_path": shortcut_path,
            "state_saved": True,
            "reason": "ok",
            "error": "",
        }
    except Exception as exc:
        return {
            "created": True,
            "shortcut_path": shortcut_path,
            "state_saved": False,
            "reason": "state_save_failed",
            "error": f"{type(exc).__name__}",
        }


def _load_module_by_name_or_path(module_name: str, fallback_paths: list[str]) -> ModuleType:
    try:
        return importlib.import_module(module_name)
    except ImportError:
        for path in fallback_paths:
            if os.path.isfile(path):
                parent = os.path.dirname(path)
                if parent not in sys.path:
                    sys.path.insert(0, parent)
                spec = importlib.util.spec_from_file_location(module_name, path)
                if spec and spec.loader:
                    mod = importlib.util.module_from_spec(spec)
                    sys.modules[module_name] = mod
                    spec.loader.exec_module(mod)
                    return mod
        raise ImportError(f"Could not locate module '{module_name}' in {fallback_paths}")


def _repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_core_module() -> ModuleType:
    repo = _repo_root()
    return _load_module_by_name_or_path(
        "antigravity_limits_core",
        [os.path.join(repo, "antigravity-limits", "antigravity_limits_core.py")],
    )


def load_tracker_module() -> ModuleType:
    repo = _repo_root()
    return _load_module_by_name_or_path(
        "window_tracker",
        [os.path.join(repo, "antigravity-limits", "window_tracker.py")],
    )


def load_overlay_module() -> ModuleType:
    repo = _repo_root()
    load_tracker_module()
    return _load_module_by_name_or_path(
        "antigravity_limits_app",
        [os.path.join(repo, "antigravity-limits", "antigravity_limits.pyw")],
    )


def configure_core_paths(core_mod: ModuleType, paths: dict[str, Any]) -> Callable[[str, str | None], None]:
    """Patch antigravity_limits_core for Option A portable paths (data\\, logs, cache-only)."""
    data_dir = paths["data_dir"]
    default_log = paths["limits_log"]

    orig_log_event = core_mod.log_event

    def _patched_default_slots_root() -> str:
        return data_dir

    def _patched_default_log_path() -> str:
        return default_log

    def _patched_log_event(message: str, log_path: str | None = None) -> None:
        orig_log_event(message, log_path=log_path or default_log)

    core_mod.OPTION_A_CACHE_ONLY = True
    core_mod.default_slots_root = _patched_default_slots_root
    core_mod.default_log_path = _patched_default_log_path
    core_mod.log_event = _patched_log_event
    return _patched_log_event


def build_overlay_command(extra_args: list[str] | None = None, frozen: bool | None = None) -> list[str]:
    use_frozen = is_frozen() if frozen is None else frozen
    args = list(extra_args or [])
    if use_frozen:
        return [sys.executable, "--overlay", *args]
    return [sys.executable, os.path.abspath(__file__), "--overlay", *args]


def stop_overlay_cooperatively(
    overlay_proc: subprocess.Popen | None,
    shutdown_flag_path: str,
    timeout_sec: float = 10.0,
) -> bool:
    """Signal overlay via `overlay.shutdown` and wait for clean exit (no hard kill during active switch)."""
    if overlay_proc is None:
        return True
    if overlay_proc.poll() is not None:
        return True
    try:
        parent = os.path.dirname(os.path.abspath(shutdown_flag_path))
        if parent and not _is_reparse_point(parent):
            os.makedirs(parent, exist_ok=True)
            with open(shutdown_flag_path, "w", encoding="utf-8") as f:
                f.write(str(time.time()))
    except OSError:
        pass
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if overlay_proc.poll() is not None:
            return True
        time.sleep(0.2)
    return overlay_proc.poll() is not None


def run_portable_launcher(
    paths: dict[str, Any],
    remaining_args: list[str],
    *,
    no_limits: bool = False,
    allow_tray: bool = False,
    core_mod: ModuleType | None = None,
    tracker_mod: ModuleType | None = None,
    popen_fn: Callable[..., subprocess.Popen] = subprocess.Popen,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
    startup_timeout_sec: float = 15.0,
    close_grace_sec: float = 1.5,
) -> int:
    """Launch Antigravity.exe directly (Option A, no relay) with overlay and safe full-exit lifecycle."""
    core_m = core_mod or load_core_module()
    tracker_m = tracker_mod or load_tracker_module()
    configure_core_paths(core_m, paths)
    log_path = paths["launcher_log"]
    switch_lock_path = paths["switch_lock"]
    shutdown_flag_path = paths["shutdown_flag"]

    mutex = tracker_m.acquire_single_instance_mutex(LAUNCHER_MUTEX_NAME)
    if mutex is None:
        exe = core_m.find_antigravity_exe()
        if not exe:
            log_launcher("[ERROR] Antigravity.exe not found on secondary launch.", log_path)
            return 1
        try:
            lock = core_m.SwitchLock(switch_lock_path)
            lock.acquire()
        except Exception:
            log_launcher("[WARN] Account switch in progress; secondary launch skipped.", log_path)
            return 1
        try:
            popen_fn([exe, *remaining_args], creationflags=CREATE_NO_WINDOW)
            return 0
        except Exception as exc:
            log_launcher(f"[ERROR] Failed to launch Antigravity.exe: {type(exc).__name__}", log_path)
            return 1
        finally:
            lock.release()

    overlay_proc: subprocess.Popen | None = None
    try:
        exe = core_m.find_antigravity_exe()
        if not exe:
            log_launcher("[ERROR] Antigravity.exe not found.", log_path)
            return 1

        try:
            if os.path.isfile(shutdown_flag_path):
                os.remove(shutdown_flag_path)
        except OSError:
            pass

        log_launcher(f"Launching Antigravity directly (Option A): {exe}", log_path)
        ag_proc = popen_fn([exe, *remaining_args], creationflags=CREATE_NO_WINDOW)

        if not no_limits:
            try:
                overlay_proc = popen_fn(
                    build_overlay_command(),
                    cwd=paths["app_dir"],
                    creationflags=CREATE_NO_WINDOW,
                )
                log_launcher(f"Overlay started (pid={overlay_proc.pid}).", log_path)
            except Exception as exc:
                log_launcher(f"[WARN] Failed to start overlay: {type(exc).__name__}", log_path)
                overlay_proc = None

        started_at = clock_fn()
        saw_running = False
        gone_since: float | None = None
        while True:
            sleep_fn(0.5)
            if core_m.is_switch_lock_active(switch_lock_path):
                gone_since = None
                continue
            pids = tracker_m.get_antigravity_desktop_pids()
            proc_alive = ag_proc.poll() is None
            if pids is None:
                if not saw_running and (clock_fn() - started_at) >= startup_timeout_sec and not proc_alive:
                    log_launcher("[ERROR] Antigravity startup timed out with unavailable process query.", log_path)
                    break
                continue
            if bool(pids) or proc_alive:
                saw_running = True
                gone_since = None
                continue
            if not saw_running:
                if (clock_fn() - started_at) >= startup_timeout_sec or not proc_alive:
                    log_launcher("[WARN] Antigravity exited before main window appeared.", log_path)
                    break
                continue
            if gone_since is None:
                gone_since = clock_fn()
            elif (clock_fn() - gone_since) >= close_grace_sec:
                # Exclusively acquire switch.lock before teardown to prevent racing a Switch/Login worker
                try:
                    sd_lock = core_m.SwitchLock(switch_lock_path)
                    sd_lock.acquire()
                except Exception:
                    gone_since = None
                    continue
                try:
                    recheck = tracker_m.get_antigravity_desktop_pids()
                    if recheck:
                        gone_since = None
                        continue
                    log_launcher("All Antigravity windows closed; stopping overlay.", log_path)
                    if stop_overlay_cooperatively(overlay_proc, shutdown_flag_path, timeout_sec=10.0):
                        overlay_proc = None
                    else:
                        log_launcher("[WARN] Overlay did not exit within timeout; skipping hard kill.", log_path)
                    if not allow_tray:
                        ok = tracker_m.terminate_antigravity_processes(timeout_sec=6.0)
                        log_launcher(f"Trusted process cleanup complete: {ok}", log_path)
                    break
                finally:
                    sd_lock.release()
        return 0
    finally:
        if overlay_proc is not None:
            stop_overlay_cooperatively(overlay_proc, shutdown_flag_path, timeout_sec=5.0)
        tracker_m.release_mutex(mutex)
        log_launcher("Session finished.", log_path)


def _ensure_safe_stdio() -> None:
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()


def _parse_entry_flags(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--overlay", action="store_true")
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("--standalone", action="store_true")
    parser.add_argument("--no-limits", action="store_true")
    parser.add_argument("--allow-tray", action="store_true")
    parser.add_argument("--create-shortcut", action="store_true")
    parser.add_argument("--ensure-shortcut", action="store_true")
    parser.add_argument("--no-shortcut", action="store_true")
    parser.add_argument("--desktop-dir", default=None)
    parser.add_argument("--print-paths", action="store_true")
    return parser.parse_known_args(argv)


def main(argv: list[str] | None = None) -> int:
    _ensure_safe_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    opts, remaining = _parse_entry_flags(raw_argv)
    try:
        paths = resolve_paths()
    except RuntimeError as exc:
        print(f"STORAGE_ERROR: {exc}", file=sys.stderr)
        return 2

    if opts.print_paths:
        print(json.dumps(paths, ensure_ascii=True, indent=2))
        return 0

    if opts.create_shortcut:
        res = ensure_desktop_shortcut_detailed(
            target_exe=sys.executable if is_frozen() else os.path.abspath(__file__),
            working_dir=paths["app_dir"],
            state_path=paths["shortcut_state"],
            desktop_dir=opts.desktop_dir,
            force=True,
        )
        if res["created"] and res["state_saved"] and res["shortcut_path"]:
            print(f"SHORTCUT_OK {res['shortcut_path']}")
            return 0
        if res["created"] and not res["state_saved"]:
            print(f"SHORTCUT_STATE_FAILED {res['error']}")
            return 2
        print(f"SHORTCUT_FAILED {res['reason']}")
        return 1

    # Overlay mode (or direct --smoke-test / --standalone invocation)
    if opts.overlay or opts.smoke_test or opts.standalone:
        if paths["is_portable"]:
            os.makedirs(paths["data_dir"], exist_ok=True)
        core_mod = load_core_module()
        configure_core_paths(core_mod, paths)
        overlay_mod = load_overlay_module()
        overlay_mod.DIRECT_LAUNCH_MODE = True
        overlay_argv = [sys.argv[0]]
        if opts.smoke_test:
            overlay_argv.append("--smoke-test")
        if opts.standalone:
            overlay_argv.append("--standalone")
        overlay_argv.extend(remaining)
        sys.argv = overlay_argv
        return int(overlay_mod.main())

    # Default: Launcher mode (starts Antigravity.exe directly + overlay, closes both safely)
    if paths["is_portable"]:
        os.makedirs(paths["data_dir"], exist_ok=True)

    should_ensure_shortcut = (is_frozen() or opts.ensure_shortcut) and not opts.no_shortcut
    if should_ensure_shortcut:
        target = sys.executable if is_frozen() else os.path.abspath(__file__)
        res = ensure_desktop_shortcut_detailed(
            target_exe=target,
            working_dir=paths["app_dir"],
            state_path=paths["shortcut_state"],
            desktop_dir=opts.desktop_dir,
            force=False,
        )
        if res["created"] and res["state_saved"] and res["shortcut_path"]:
            log_launcher(f"Shortcut created/updated: {res['shortcut_path']}", paths["launcher_log"])
        elif res["created"] and not res["state_saved"]:
            log_launcher(f"[WARN] Shortcut created but state save failed: {res['error']}", paths["launcher_log"])
        elif res["reason"] == "existing_shortcut_unowned":
            log_launcher(f"[WARN] Skipped shortcut update: unowned shortcut at {res['shortcut_path']}", paths["launcher_log"])

    return run_portable_launcher(
        paths,
        remaining,
        no_limits=opts.no_limits,
        allow_tray=opts.allow_tray,
    )


if __name__ == "__main__":
    raise SystemExit(main())
