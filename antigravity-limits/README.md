# antigravity-limits (Standalone Option A)

Floating PySide6 overlay and 5-slot DPAPI-encrypted account switcher for Google Antigravity IDE on Windows.

- Compact top-right titlebar pill badge (`AG free/total · %`) that hides when Antigravity is minimized, closed, or occluded.
- 5 isolated slots (`credential.dpapi`, Windows DPAPI bound to current user) switching `gemini:antigravity` in Windows Credential Manager with transactional backup/rollback and exclusive `SwitchLock`.
- `⋯` settings menu between `↻` and `×` for `Remaining % / Used %` and `English (EN) / Русский (RU)` (default: `en`).
- Option A local mode: active slot reads live Gemini & Claude/GPT 5h/weekly quotas from local `language_server.exe` via PID-verified loopback ConnectRPC; inactive slots show cached quotas only.
- Run standalone verification: `powershell -NoProfile -ExecutionPolicy Bypass -File "antigravity-limits\scripts\check.ps1"`.
