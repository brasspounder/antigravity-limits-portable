# Windows Portable Bundle (`windows-version`)

PyInstaller `--onedir --windowed` build packaging `antigravity-limits` with a direct Option A launcher (no proxy/relay, no installer, no registry entries).

## Layout
- `app_entry.py` — Unified entrypoint (direct `Antigravity.exe` launcher, `--overlay`, `--smoke-test`, `--standalone`, `--create-shortcut`, `--print-paths`).
- `build_portable.ps1` — Isolated staging build with boundary/reparse-point checks, 3-point empty-`data\` verification, atomic swap with rollback, and embedded `antigravity.ico`. Outputs both `README.txt` (EN) and `README_RU.txt` (RU).
- `scripts/check.ps1` — Runs `py_compile`, isolated unit/negative tests, source offscreen smoke test, and (when built) frozen `.exe` verification with concurrent stream draining and bounded timeouts.
- `tests/test_portable.py` — Unit and negative tests for hybrid storage, reparse fail-closed checks, shortcut ownership, `os.fsync()` error handling, Option A core patching, and launcher `SwitchLock` teardown lifecycle.

## Build & Verify
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "windows-version\scripts\check.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -File "windows-version\build_portable.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -File "windows-version\scripts\check.ps1" -RequireExe
```

## Notes
- **No relay / no `oauth_client.json`:** `app_entry.py` sets `OPTION_A_CACHE_ONLY = True` and `DIRECT_LAUNCH_MODE = True`. Active quotas come from local `language_server.exe`; inactive slots show cached quotas captured while active.
- **DPAPI binding:** `credential.dpapi` is encrypted for the current Windows user and cannot be copied across users or PCs.
