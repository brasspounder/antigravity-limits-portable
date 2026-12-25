# Antigravity Limits (Windows Portable & Python)

English | [Русский](README_RU.md)

A lightweight floating **rate-limit overlay and 5-slot DPAPI-encrypted account switcher** for **Google Antigravity IDE** on Windows 10/11 (x64), with **1-click account switching**, **EN / RU UI** (English by default), and **full exit cleanup**.

Available in two forms:
1. **Windows Portable (`.zip`)** — PyInstaller `--onedir --windowed` bundle (`AntigravityFullExit.exe`), no Python or Qt installation required.
2. **Pure Python (`antigravity-limits/`)** — lightweight source install (~100 KB) with `requirements.txt`.

> **Regional / Network Note (Option A — No Relay):** This public build launches `Antigravity.exe` directly with **no proxy or relay** and requires **no `oauth_client.json`**. Active slot quotas are read locally from `language_server.exe` (loopback ConnectRPC), and inactive slots display the last cached quotas captured while active. In regions where Antigravity cannot reach Google directly without a VPN/proxy, live quota reading requires your own connectivity setup.

![Antigravity Limits overlay attached to Antigravity IDE](assets/screenshot.jpg)

## Features

- **Attached Titlebar Pill Badge**: Docks cleanly next to Antigravity's minimize button (`AG free/total · %`), tracks DWM frame bounds & per-monitor DPI scaling, and hides automatically when Antigravity is minimized, hidden, closed, or occluded.
- **Up to 5 Isolated Account Slots (Windows DPAPI)**:
  - Automatically imports the current Windows Credential Manager login (`gemini:antigravity`) into **Slot 1** (`Antigravity (main)`) on first run.
  - Add more accounts via Google sign-in right inside Antigravity.
  - Switch between accounts in 1 click with transactional backup/rollback (`pending_tx.json`), dead-PID-safe `switch.lock`, and `heartbeat()` retry.
  - Rename slots, re-authenticate, or clear inactive slots via each card's `⋯` menu.
- **Gemini & Claude/GPT Bars**: Shows 5-hour and weekly windows with reset ETAs and cached-quota indicators.
- **Settings Menu (`⋯` between `↻` and `×`)**:
  - Toggle **Remaining %** / **Used %**.
  - Switch UI language live between **English (EN)** *(default)* and **Russian (RU)** (persisted in `slots.json`).
- **True Portable Mode (No Installer, No Registry, No Autostart)**:
  - When `data\` (or a `portable` marker file) exists next to `AntigravityFullExit.exe`, all slots, backups, locks, shortcut state, and sanitized logs stay strictly inside `data\`.
  - Automatically creates/updates the `Antigravity (Full Exit)` Desktop shortcut on first launch or after moving the folder (never overwrites an unrelated same-name shortcut).
  - Uninstall = close Antigravity → delete the Desktop shortcut → delete the folder.

## Option 1 — Quick Start (Windows Portable `.exe`)

1. Download `AntigravityLimits-Portable.zip` from [Releases](https://github.com/brasspounder/antigravity-limits-portable/releases).
2. Extract **`AntigravityLimits-Portable`** to a user-writable directory (for example `C:\Apps\AntigravityLimits-Portable\`). Avoid `Program Files`.
3. Double-click **`AntigravityFullExit.exe`**.
   - On first run, an `Antigravity (Full Exit)` shortcut is created on your Desktop using the embedded icon.
   - Your existing `gemini:antigravity` login is copied into `data\slot-1\` (DPAPI-encrypted for your Windows user).
4. Use the **`Antigravity (Full Exit)`** shortcut going forward.

Both English (`README.txt`) and Russian (`README_RU.txt`) guides are included inside the portable `.zip`.

### Portable CLI Flags

```text
AntigravityFullExit.exe --create-shortcut   Create or refresh the Desktop shortcut and exit
AntigravityFullExit.exe --no-shortcut       Skip automatic Desktop shortcut creation
AntigravityFullExit.exe --no-limits         Launch Antigravity without the floating limits overlay
AntigravityFullExit.exe --allow-tray        Skip orphaned helper cleanup on exit
AntigravityFullExit.exe --standalone        Run only the overlay (standalone badge)
AntigravityFullExit.exe --print-paths       Print resolved portable paths as JSON and exit
AntigravityFullExit.exe --smoke-test        Instantiate the UI offscreen and exit
```

## Option 2 — Run from Python Source

Prerequisites: Windows 10/11 (x64), Python 3.12+ (`python` in `PATH`), installed Google Antigravity IDE.

```powershell
git clone https://github.com/brasspounder/antigravity-limits-portable.git
cd antigravity-limits-portable

python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt

# Launch the floating overlay directly (stores DPAPI slots in %USERPROFILE%\.antigravity-slots\)
.venv\Scripts\pythonw antigravity-limits\antigravity_limits.pyw

# Or launch via the unified Option A entrypoint (direct Antigravity.exe + overlay + full exit)
.venv\Scripts\pythonw windows-version\app_entry.py
```

## Controls

- **Left-click badge** — toggle the limits panel
- **`Shift` + drag badge** — reposition along the titlebar (saved automatically)
- **Right-click badge** — show/hide panel, refresh limits, reset position, quit widget
- **`↻`** — refresh quotas now (auto-refresh defaults: `15 min` active / `30 min` background)
- **`⋯` (panel header)** — switch `Remaining % / Used %` and `English (EN) / Русский (RU)`

## Storage & Privacy

| File / Folder | Contents |
| :--- | :--- |
| `slots.json` | Slot labels, active slot ID, offsets, display mode, language, cached quotas, and short SHA-256 fingerprints *(no tokens or emails)* |
| `slot-1\` .. `slot-5\` | DPAPI-encrypted account credentials (`credential.dpapi`) |
| `last_active_backup.dpapi` | Recovery backup of the previous active login |
| `pending_tx.json` | Crash-recovery marker for interrupted transactions |
| `switch.lock` | Exclusive ownership-checked lock coordinating account switches with the launcher |
| `overlay.shutdown` | Cooperative shutdown flag for the overlay |
| `shortcut_state.json` | Last target path used for Desktop shortcut management *(portable mode)* |
| `limits.log`, `launcher.log` | Sanitized operational logs (emails, JWTs, OAuth tokens, and auth headers are redacted) |

> **Security & DPAPI warning:**
> - **Never share `data\`** (or `%USERPROFILE%\.antigravity-slots\`) after signing in.
> - Windows DPAPI binds `credential.dpapi` to the **current Windows user account on this PC** — copying `data\` to another user or PC will **not** transfer logins.
> - The active login in Windows Credential Manager (`gemini:antigravity`) is never deleted automatically on uninstall.

## Building & Verification

```powershell
# Run verification suites
powershell -NoProfile -ExecutionPolicy Bypass -File .\antigravity-limits\scripts\check.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\windows-version\scripts\check.ps1

# Build clean portable bundle -> windows-version\dist\AntigravityLimits-Portable\
powershell -NoProfile -ExecutionPolicy Bypass -File .\windows-version\build_portable.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\windows-version\scripts\check.ps1 -RequireExe
```

`build_portable.ps1` uses isolated staging directories, verifies physical path boundaries and NTFS reparse points, enforces an exact top-level allowlist and empty `data\` before publication, and swaps in the new build atomically with rollback.

## Repository Layout

- `antigravity-limits/` — pure Python PySide6 overlay (`antigravity_limits.pyw`), DPAPI 5-slot backend (`antigravity_limits_core.py`), Win32 window tracker (`window_tracker.py`), tests, and `scripts/check.ps1`
- `windows-version/` — unified Option A portable Windows entrypoint (`app_entry.py`), hardened PyInstaller builder (`build_portable.ps1`), bilingual end-user READMEs (`PORTABLE_README_EN.txt`, `PORTABLE_README.txt`), `antigravity.ico`, tests, and `scripts/check.ps1`
- `requirements.txt` — Python dependency (`PySide6>=6.6`)
- `assets/screenshot.jpg` — UI screenshot

## Notes

- Because the portable package is built with PyInstaller (`--onedir --windowed`), Windows Defender / SmartScreen may prompt on first run if unsigned.
- Google Antigravity is a separate third-party product; this repository only provides a local quota viewer and Credential Manager slot switcher.
