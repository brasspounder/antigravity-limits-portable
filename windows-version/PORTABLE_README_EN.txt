Antigravity (Full Exit + Limits Overlay) — Portable for Windows 10/11 (x64)
==========================================================================

Requirements
------------
- Windows 10 or Windows 11 (64-bit)
- Installed Google Antigravity IDE (%LOCALAPPDATA%\Programs\Antigravity\Antigravity.exe)
- Python and Qt are NOT required

How to Run
----------
1. Extract this folder to a user-writable directory
   (for example: C:\Apps\AntigravityLimits-Portable\). Do NOT place it in Program Files.
2. Double-click AntigravityFullExit.exe.
3. On first launch (and whenever you move the folder to a new path), a Desktop
   shortcut named "Antigravity (Full Exit)" is created automatically — unless an
   unrelated shortcut with the same name already exists.
4. Going forward, launch Antigravity via that shortcut. A floating rate-limit pill
   badge attaches to the top-right titlebar of the Antigravity window.
   Closing Antigravity exits both the IDE helpers and the overlay cleanly.

Local Mode (Option A — No Relay)
--------------------------------
This portable build launches Antigravity.exe directly with no local proxy or relay
and requires NO oauth_client.json:
- Active account: live Gemini & Claude/GPT 5h / weekly quotas read locally from
  Antigravity's own language_server.exe (loopback ConnectRPC, no redirects).
- Inactive accounts: display the last cached quotas captured while that slot was
  active (switch to a slot once to refresh its quotas).

Where Data Is Stored (Portable Mode)
------------------------------------
A data\ folder sits next to AntigravityFullExit.exe. While it exists, everything is
stored strictly inside it:
- slots.json                — slot labels, active slot, offsets, mode, language, cached quotas
- slot-1\ .. slot-5\        — DPAPI-encrypted account credentials (credential.dpapi)
- last_active_backup.dpapi  — recovery backup of the previous active login
- pending_tx.json           — crash-recovery marker for interrupted transactions
- switch.lock               — lock coordinating account switching with the launcher
- overlay.shutdown          — cooperative shutdown flag for the overlay
- shortcut_state.json       — last target path for Desktop shortcut management
- limits.log, launcher.log  — sanitized operational logs

IMPORTANT:
- After signing in, do NOT share this folder with data\ inside — slot-*\credential.dpapi
  contains your encrypted Google/Antigravity credentials.
- DPAPI encryption binds credential.dpapi to the CURRENT Windows user account on this PC.
  Copying data\ to another Windows user or another PC will NOT transfer logins.
- The active live credential in Windows Credential Manager is target `gemini:antigravity`.

If you delete data\ (and there is no "portable" marker file), the app switches to
fallback mode and stores slots in %USERPROFILE%\.antigravity-slots\ (logs next to .exe).

If "data" exists as a regular file or symlink/junction, the app stops with an error
instead of silently switching storage modes.

Useful CLI Flags
----------------
- AntigravityFullExit.exe --create-shortcut  — create or refresh the Desktop shortcut
- AntigravityFullExit.exe --no-shortcut      — skip automatic Desktop shortcut creation
- AntigravityFullExit.exe --no-limits        — launch Antigravity without the overlay
- AntigravityFullExit.exe --allow-tray       — skip orphaned helper cleanup on exit
- AntigravityFullExit.exe --standalone       — run only the overlay (standalone badge)

How to Uninstall Completely
---------------------------
1. Close Antigravity (and the overlay, if running standalone).
2. Delete the "Antigravity (Full Exit)" shortcut from your Desktop.
3. Delete this folder.

Note: If you ran in fallback mode (without data\), deleting this folder does NOT delete
%USERPROFILE%\.antigravity-slots\. The active login in Windows Credential Manager
(`gemini:antigravity`) is never deleted automatically.

No registry entries, Windows services, or autostart items are created.
