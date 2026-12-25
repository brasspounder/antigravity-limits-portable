# -*- coding: utf-8 -*-
"""Isolated unit and negative tests for windows-version portable entrypoint (Antigravity Option A)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
WIN_DIR = os.path.dirname(THIS_DIR)
if WIN_DIR not in sys.path:
    sys.path.insert(0, WIN_DIR)

import app_entry


class _FakeStat:
    def __init__(self, st_mode: int, st_file_attributes: int = 0) -> None:
        self.st_mode = st_mode
        self.st_file_attributes = st_file_attributes


class TestPortableStorageAndPaths(unittest.TestCase):
    def test_hybrid_data_dir_and_marker_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fb = os.path.join(td, "fallback")
            app_dir = os.path.join(td, "app")
            os.makedirs(app_dir)

            # Neither data\ nor portable marker -> fallback mode
            d, portable = app_entry.resolve_data_dir(app_dir, fallback_dir=fb)
            self.assertEqual(d, fb)
            self.assertFalse(portable)
            paths = app_entry.resolve_paths(app_dir=app_dir, fallback_dir=fb)
            self.assertEqual(paths["limits_log"], os.path.join(app_dir, "limits.log"))
            self.assertEqual(paths["launcher_log"], os.path.join(app_dir, "launcher.log"))

            # portable marker file -> auto-creates data\ and enables portable mode
            with open(os.path.join(app_dir, "portable"), "w", encoding="utf-8") as f:
                f.write("")
            d2, portable2 = app_entry.resolve_data_dir(app_dir, fallback_dir=fb)
            self.assertEqual(d2, os.path.join(app_dir, "data"))
            self.assertTrue(portable2)
            self.assertTrue(os.path.isdir(d2))

            paths2 = app_entry.resolve_paths(app_dir=app_dir, fallback_dir=fb)
            self.assertEqual(paths2["limits_log"], os.path.join(d2, "limits.log"))
            self.assertEqual(paths2["shutdown_flag"], os.path.join(d2, "overlay.shutdown"))

    def test_data_as_file_and_metadata_oserror_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = os.path.join(td, "app")
            os.makedirs(app_dir)
            with open(os.path.join(app_dir, "data"), "w", encoding="utf-8") as f:
                f.write("not a dir")
            with self.assertRaises(RuntimeError):
                app_entry.resolve_data_dir(app_dir)

            # Simulate PermissionError on lstat -> must raise RuntimeError, never fall back
            real_lstat = os.lstat

            def deny_data(path):
                if os.path.basename(path) == "data":
                    raise PermissionError("access denied")
                return real_lstat(path)

            with patch.object(app_entry.os, "lstat", side_effect=deny_data):
                with self.assertRaises(RuntimeError):
                    app_entry.resolve_data_dir(app_dir)

    def test_reparse_point_marker_or_ancestor_rejected(self) -> None:
        import stat as _stat

        with tempfile.TemporaryDirectory() as td:
            app_dir = os.path.join(td, "app")
            os.makedirs(app_dir)
            target_marker = os.path.join(app_dir, "portable")
            real_lstat = os.lstat

            def fake_reparse(path):
                if os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(target_marker)):
                    return _FakeStat(_stat.S_IFREG, st_file_attributes=0x0400)
                return real_lstat(path)

            with patch.object(app_entry.os, "lstat", side_effect=fake_reparse):
                with self.assertRaises(RuntimeError):
                    app_entry.resolve_data_dir(app_dir)

            def fake_ancestor_reparse(path):
                if os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(app_dir)):
                    return _FakeStat(_stat.S_IFDIR, st_file_attributes=0x0400)
                return real_lstat(path)

            with patch.object(app_entry.os, "lstat", side_effect=fake_ancestor_reparse):
                with self.assertRaises(RuntimeError):
                    app_entry.resolve_data_dir(app_dir)

    def test_atomic_write_json_propagates_fsync_failure_and_cleans_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "shortcut_state.json")
            with patch.object(app_entry.os, "fsync", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    app_entry._atomic_write_json(target, {"target": "x"})
            self.assertFalse(os.path.exists(target))
            self.assertEqual(os.listdir(td), [])


class TestShortcutsAndOwnership(unittest.TestCase):
    def test_shortcut_ownership_requires_matching_target(self) -> None:
        exe = r"C:\Apps\AG\AntigravityFullExit.exe"
        prev = r"C:\Old\AG\AntigravityFullExit.exe"
        # Description alone must NEVER grant ownership
        self.assertFalse(
            app_entry.is_owned_shortcut(
                {"TargetPath": r"C:\Evil\Other.exe", "Description": app_entry.SHORTCUT_DESCRIPTION},
                exe,
                previous_target=prev,
            )
        )
        self.assertTrue(app_entry.is_owned_shortcut({"TargetPath": exe}, exe))
        self.assertTrue(app_entry.is_owned_shortcut({"TargetPath": prev}, exe, previous_target=prev))
        self.assertFalse(app_entry.is_owned_shortcut(None, exe))

    def test_ensure_shortcut_respects_unowned_and_reports_state_save_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            desktop = os.path.join(td, "Desktop")
            os.makedirs(desktop)
            exe = os.path.join(td, "AntigravityFullExit.exe")
            with open(exe, "wb") as f:
                f.write(b"MZ")
            state_path = os.path.join(td, "shortcut_state.json")
            existing_lnk = os.path.join(desktop, app_entry.APP_SHORTCUT_NAME)
            with open(existing_lnk, "wb") as f:
                f.write(b"lnk")

            creator = Mock(return_value=existing_lnk)
            res = app_entry.ensure_desktop_shortcut_detailed(
                target_exe=exe,
                working_dir=td,
                state_path=state_path,
                desktop_dir=desktop,
                creator=creator,
                inspector=lambda _p: {"TargetPath": r"C:\Other\App.exe", "Description": app_entry.SHORTCUT_DESCRIPTION},
            )
            self.assertFalse(res["created"])
            self.assertEqual(res["reason"], "existing_shortcut_unowned")
            creator.assert_not_called()

            # State save failure reported separately even when shortcut creation succeeded
            res2 = app_entry.ensure_desktop_shortcut_detailed(
                target_exe=exe,
                working_dir=td,
                state_path=state_path,
                desktop_dir=desktop,
                force=True,
                creator=creator,
                state_writer=lambda _p, _d: (_ for _ in ()).throw(OSError("fsync failed")),
            )
            self.assertTrue(res2["created"])
            self.assertFalse(res2["state_saved"])
            self.assertEqual(res2["reason"], "state_save_failed")

    def test_real_shortcut_roundtrip_with_cyrillic_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            desktop = os.path.join(td, "Рабочий стол тест")
            os.makedirs(desktop)
            exe = os.path.join(td, "AntigravityFullExit.exe")
            with open(exe, "wb") as f:
                f.write(b"MZ")
            lnk = app_entry.create_desktop_shortcut(exe, td, desktop_dir=desktop)
            self.assertIsNotNone(lnk)
            info = app_entry.inspect_shortcut(lnk)
            self.assertIsNotNone(info)
            self.assertTrue(app_entry.is_owned_shortcut(info, exe))


class TestOptionAPatchingAndLauncherLifecycle(unittest.TestCase):
    def test_configure_core_paths_enables_option_a_and_redirects_logs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = os.path.join(td, "data")
            os.makedirs(data_dir)
            paths = app_entry.resolve_paths(app_dir=td)
            seen: list[tuple[str, str | None]] = []
            core_stub = types.SimpleNamespace(
                OPTION_A_CACHE_ONLY=False,
                default_slots_root=lambda: "orig",
                default_log_path=lambda: "orig.log",
                log_event=lambda msg, log_path=None: seen.append((msg, log_path)),
            )
            app_entry.configure_core_paths(core_stub, paths)
            self.assertTrue(core_stub.OPTION_A_CACHE_ONLY)
            self.assertEqual(core_stub.default_slots_root(), data_dir)
            self.assertEqual(core_stub.default_log_path(), paths["limits_log"])
            core_stub.log_event("hello")
            self.assertEqual(seen, [("hello", paths["limits_log"])])

    def test_launcher_waits_for_switch_lock_and_cleans_up_on_exit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = os.path.join(td, "data")
            os.makedirs(data_dir)
            paths = app_entry.resolve_paths(app_dir=td)

            events: list[str] = []
            lock_state = {"ticks": 0, "acquired": 0}

            class _FakeProc:
                def __init__(self, pid: int, exit_after: int | None = None):
                    self.pid = pid
                    self._calls = 0
                    self._exit_after = exit_after

                def poll(self):
                    self._calls += 1
                    if self._exit_after is not None and self._calls >= self._exit_after:
                        return 0
                    return None

            ag_proc = _FakeProc(101, exit_after=2)
            ov_proc = _FakeProc(202, exit_after=2)

            def fake_popen(cmd, **kwargs):
                events.append(f"popen:{os.path.basename(cmd[0])}:{'--overlay' in cmd}")
                return ov_proc if "--overlay" in cmd else ag_proc

            class _FakeLock:
                def __init__(self, path):
                    self.path = path

                def acquire(self):
                    lock_state["acquired"] += 1
                    events.append("sd_lock_acquire")

                def release(self):
                    events.append("sd_lock_release")

            # Tick 1: app running; Tick 2: switch active (must NOT exit); Tick 3+: app gone
            switch_seq = iter([False, True, False, False, False, False, False])
            pid_seq = iter([{101}, set(), set(), set(), set(), set()])
            clock = [0.0]

            def fake_sleep(sec: float):
                clock[0] += sec

            core_stub = types.SimpleNamespace(
                OPTION_A_CACHE_ONLY=False,
                default_slots_root=lambda: "",
                default_log_path=lambda: "",
                log_event=lambda *_a, **_k: None,
                find_antigravity_exe=lambda: r"C:\Apps\Antigravity.exe",
                is_switch_lock_active=lambda _p: next(switch_seq, False),
                SwitchLock=_FakeLock,
            )
            tracker_stub = types.SimpleNamespace(
                acquire_single_instance_mutex=lambda _n: 999,
                release_mutex=lambda _h: events.append("release_mutex"),
                get_antigravity_desktop_pids=lambda: next(pid_seq, set()),
                terminate_antigravity_processes=lambda timeout_sec=6.0: (events.append("terminate_trusted") or True),
            )

            rc = app_entry.run_portable_launcher(
                paths,
                [],
                core_mod=core_stub,
                tracker_mod=tracker_stub,
                popen_fn=fake_popen,
                sleep_fn=fake_sleep,
                clock_fn=lambda: clock[0],
                close_grace_sec=1.0,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.isfile(paths["shutdown_flag"]))
            self.assertIn("terminate_trusted", events)
            self.assertIn("sd_lock_acquire", events)
            self.assertIn("sd_lock_release", events)
            self.assertIn("release_mutex", events)

    def test_secondary_launch_skips_when_switch_lock_busy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = os.path.join(td, "data")
            os.makedirs(data_dir)
            paths = app_entry.resolve_paths(app_dir=td)
            popen = Mock()

            class _BusyLock:
                def __init__(self, _p):
                    pass

                def acquire(self):
                    raise RuntimeError("busy")

                def release(self):
                    pass

            core_stub = types.SimpleNamespace(
                OPTION_A_CACHE_ONLY=False,
                default_slots_root=lambda: "",
                default_log_path=lambda: "",
                log_event=lambda *_a, **_k: None,
                find_antigravity_exe=lambda: r"C:\Apps\Antigravity.exe",
                SwitchLock=_BusyLock,
            )
            tracker_stub = types.SimpleNamespace(
                acquire_single_instance_mutex=lambda _n: None,
            )
            rc = app_entry.run_portable_launcher(
                paths,
                [],
                core_mod=core_stub,
                tracker_mod=tracker_stub,
                popen_fn=popen,
            )
            self.assertEqual(rc, 1)
            popen.assert_not_called()

    def test_log_rotation_remains_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_path = os.path.join(td, "launcher.log")
            unit = "Проверка UTF-8 ротации журнала — строка 🔒 тест\n"
            payload = (unit * ((app_entry.MAX_LOG_BYTES // len(unit.encode("utf-8"))) + 50)).encode("utf-8")
            with open(log_path, "wb") as f:
                f.write(payload)
            self.assertGreater(os.path.getsize(log_path), app_entry.MAX_LOG_BYTES)

            app_entry.log_launcher("Последняя запись ✅", log_path)
            with open(log_path, "rb") as f:
                raw = f.read()
            decoded = raw.decode("utf-8", errors="strict")
            self.assertIn("Последняя запись ✅", decoded)
            first_line = decoded.splitlines()[0]
            self.assertTrue(first_line.startswith("Проверка UTF-8"), f"Corrupt rotated head: {first_line!r}")

    def test_assert_staged_bundle_clean_blocks_leaks_and_unexpected_entries(self) -> None:
        import subprocess

        build_ps1 = os.path.join(WIN_DIR, "build_portable.ps1")
        with open(build_ps1, "r", encoding="utf-8") as f:
            src = f.read()
        funcs = src.split("$winDir = Split-Path", 1)[0]

        with tempfile.TemporaryDirectory() as td:
            bundle = os.path.join(td, "AntigravityFullExit")
            os.makedirs(os.path.join(bundle, "_internal"))
            os.makedirs(os.path.join(bundle, "data"))
            for name in ("AntigravityFullExit.exe", "README.txt", "README_RU.txt"):
                with open(os.path.join(bundle, name), "wb") as f:
                    f.write(b"ok")

            def run_guard() -> int:
                script = (
                    funcs
                    + "\nAssert-StagedBundleClean -Root $env:TEST_ROOT -BundleDir $env:TEST_BUNDLE -ExeName 'AntigravityFullExit.exe'\n"
                )
                env = os.environ.copy()
                env["TEST_ROOT"] = td
                env["TEST_BUNDLE"] = bundle
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", script],
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=15,
                )
                return res.returncode

            self.assertEqual(run_guard(), 0)

            leak = os.path.join(bundle, "data", "slots.json")
            with open(leak, "w", encoding="utf-8") as f:
                f.write("{}")
            self.assertNotEqual(run_guard(), 0)
            os.remove(leak)

            extra = os.path.join(bundle, "debug.tmp")
            with open(extra, "w", encoding="utf-8") as f:
                f.write("x")
            self.assertNotEqual(run_guard(), 0)
            os.remove(extra)

            nested_leak = os.path.join(bundle, "_internal", "credential.dpapi")
            with open(nested_leak, "wb") as f:
                f.write(b"secret")
            self.assertNotEqual(run_guard(), 0)
            os.remove(nested_leak)

            self.assertEqual(run_guard(), 0)

    def test_assert_clean_published_bundle_blocks_reparse_junction_and_leaks(self) -> None:
        import subprocess

        check_ps1 = os.path.join(WIN_DIR, "scripts", "check.ps1")
        with open(check_ps1, "r", encoding="utf-8") as f:
            src = f.read()
        start = src.index("function Assert-NoReparseInAncestors")
        end = src.index('$dataDir = Join-Path $portableDir "data"')
        funcs = src[start:end]

        with tempfile.TemporaryDirectory() as td:
            root = os.path.join(td, "root")
            bundle = os.path.join(root, "dist", "AntigravityLimits-Portable")
            outside = os.path.join(td, "outside")
            os.makedirs(os.path.join(bundle, "_internal"))
            os.makedirs(os.path.join(bundle, "data"))
            os.makedirs(outside)
            for name in ("AntigravityFullExit.exe", "README.txt", "README_RU.txt"):
                with open(os.path.join(bundle, name), "wb") as f:
                    f.write(b"ok")

            def run_pub_guard(target_root: str = root, target_bundle: str = bundle) -> int:
                script = (
                    "Set-StrictMode -Version Latest; $ErrorActionPreference = 'Stop';\n"
                    + funcs
                    + "\nAssert-CleanPublishedBundle -Root $env:TEST_ROOT -BundleDir $env:TEST_BUNDLE\n"
                )
                env = os.environ.copy()
                env["TEST_ROOT"] = target_root
                env["TEST_BUNDLE"] = target_bundle
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", script],
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=15,
                )
                return res.returncode

            # Clean bundle inside root passes
            self.assertEqual(run_pub_guard(), 0)

            # Outside-root bundle fails boundary check
            self.assertNotEqual(run_pub_guard(target_root=os.path.join(td, "other_root")), 0)

            # Real NTFS junction inside _internal\ must be rejected without traversing outside target
            junc = os.path.join(bundle, "_internal", "linked_dir")
            mk = subprocess.run(["cmd", "/c", "mklink", "/J", junc, outside], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(mk.returncode, 0, f"mklink /J failed: {mk.stderr!r}")
            try:
                self.assertNotEqual(run_pub_guard(), 0)
            finally:
                subprocess.run(["cmd", "/c", "rmdir", junc], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            # Clean again after junction removal
            self.assertEqual(run_pub_guard(), 0)

            # Nested forbidden artifact fails
            leak = os.path.join(bundle, "_internal", "limits.log")
            with open(leak, "w", encoding="utf-8") as f:
                f.write("x")
            self.assertNotEqual(run_pub_guard(), 0)
            os.remove(leak)
            self.assertEqual(run_pub_guard(), 0)


if __name__ == "__main__":
    unittest.main()
