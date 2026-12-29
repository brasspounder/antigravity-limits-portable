# -*- coding: utf-8 -*-
"""Isolated unit, negative, and regression tests for standalone antigravity-limits (Option A)."""

from __future__ import annotations

import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import urllib.response
from io import BytesIO
from unittest.mock import Mock, patch

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJ_DIR = os.path.dirname(THIS_DIR)
REPO_ROOT = os.path.dirname(PROJ_DIR)
if PROJ_DIR not in sys.path:
    sys.path.insert(0, PROJ_DIR)
import antigravity_limits_core as core
import window_tracker as wt


def make_cred_blob(email: str = "user@example.com", rt: str = "1//valid_refresh_token_123456") -> bytes:
    return json.dumps(
        {
            "token": {
                "access_token": "ya29.fake_access_token",
                "token_type": "Bearer",
                "refresh_token": rt,
                "expiry": "2026-12-22T12:00:00Z",
                "expires_in": 3599,
            },
            "auth_method": "consumer",
            "id_token_email": email,
            "writer_id": "writer-test-id",
        }
    ).encode("utf-8")


class FakeCredVault:
    def __init__(self, initial: bytes | None = None) -> None:
        self.blob = initial

    def read(self) -> bytes | None:
        return self.blob

    def write(self, data: bytes) -> None:
        self.blob = data

    def delete(self) -> bool:
        existed = self.blob is not None
        self.blob = None
        return existed


def fake_protect(data: bytes) -> bytes:
    return b"ENC:" + data[::-1]


def fake_unprotect(data: bytes) -> bytes:
    if not data.startswith(b"ENC:"):
        raise ValueError("Corrupt encrypted blob")
    return data[4:][::-1]


class TestSanitizeAndErrors(unittest.TestCase):
    def test_sanitize_strips_tokens_emails_secrets(self) -> None:
        raw = (
            "Authorization: Bearer ya29.abc.def email=secret@example.com "
            'refresh_token="1//xyz_secret_123" client_secret=GOCSPX-secretVal123'
        )
        out = core.sanitize_text(raw, max_len=240)
        self.assertNotIn("ya29.abc", out)
        self.assertNotIn("secret@example.com", out)
        self.assertNotIn("1//xyz_secret_123", out)
        self.assertNotIn("GOCSPX-secretVal123", out)

    def test_sanitize_escaped_quotes_json(self) -> None:
        out = core.sanitize_text(r'{"client_secret":"abc\"SYNTHETIC_TAIL"}', 500)
        self.assertNotIn("SYNTHETIC_TAIL", out)

    def test_classify_error_mappings(self) -> None:
        self.assertEqual(core.classify_error("401 invalid_grant"), "Требуется повторный вход")
        self.assertEqual(core.classify_error("HTTP 429 RESOURCE_EXHAUSTED"), "Превышен лимит запросов")
        self.assertEqual(core.classify_error("proxy :8586 refused"), "Прокси :8586 недоступен")
        self.assertEqual(core.classify_error("timed out"), "Таймаут запроса лимитов")


class TestCredentialValidationAndDPAPI(unittest.TestCase):
    def test_validate_credential_blob_edge_cases(self) -> None:
        ok, obj, _ = core.validate_credential_blob(make_cred_blob())
        self.assertTrue(ok)
        self.assertIsNotNone(obj)
        self.assertEqual(len(core.fingerprint_from_cred(obj)), 16)

        for bad in (None, b"", b"not-json", b"[]", b"{}", json.dumps({"token": {"refresh_token": "short"}}).encode()):
            ok, obj, err = core.validate_credential_blob(bad)
            self.assertFalse(ok)
            self.assertIsNone(obj)
            self.assertTrue(err)

    def test_real_windows_dpapi_roundtrip(self) -> None:
        sample = make_cred_blob("dpapi-test@example.com", "1//dpapi_rt_9876543210")
        enc = core.dpapi_protect(sample)
        self.assertNotEqual(enc, sample)
        self.assertNotIn(b"dpapi-test@example.com", enc)
        self.assertEqual(core.dpapi_unprotect(enc), sample)
        with self.assertRaises(OSError):
            core.dpapi_unprotect(b"garbage-ciphertext")


class TestSlotStoreAndRollback(unittest.TestCase):
    def _make_store(self, tmp: str, vault: FakeCredVault) -> core.SlotStore:
        return core.SlotStore(
            slots_root=tmp,
            protect_fn=fake_protect,
            unprotect_fn=fake_unprotect,
            cred_read_fn=vault.read,
            cred_write_fn=vault.write,
            cred_delete_fn=vault.delete,
        )

    def test_first_run_import_metadata_has_no_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = FakeCredVault(make_cred_blob("owner@example.com", "1//super_secret_rt_111"))
            store = self._make_store(tmp, vault)
            self.assertTrue(store.import_live_auth_if_needed())
            self.assertTrue(store.has_slot_auth(1))
            self.assertEqual(store.get_active_slot(), 1)
            self.assertFalse(store.import_live_auth_if_needed())
            with open(store.meta_path, "r", encoding="utf-8") as f:
                raw_meta = f.read()
            self.assertNotIn("owner@example.com", raw_meta)
            self.assertNotIn("super_secret_rt_111", raw_meta)
            self.assertNotIn("ya29.", raw_meta)

    def test_backup_restore_and_clear_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orig = make_cred_blob("first@example.com", "1//first_rt_000000")
            vault = FakeCredVault(orig)
            store = self._make_store(tmp, vault)
            store.import_live_auth_if_needed()
            self.assertTrue(store.backup_live_credential())
            store.delete_live_credential()
            self.assertIsNone(vault.blob)
            self.assertTrue(store.restore_backup_credential())
            self.assertEqual(vault.blob, orig)

            with self.assertRaises(ValueError):
                store.clear_slot(1)

            store.save_slot_blob(2, make_cred_blob("second@example.com", "1//second_rt_111111"))
            store.clear_slot(2)
            self.assertFalse(store.has_slot_auth(2))

    def test_metadata_write_failure_rolls_back_slot_blob(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = FakeCredVault(make_cred_blob("a@example.com", "1//first_rt_aaaaaa"))
            store = self._make_store(tmp, vault)
            prior = make_cred_blob("b@example.com", "1//second_rt_bbbbbb")
            store.save_slot_blob(2, prior)
            with patch.object(core, "_atomic_write_json", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    store.save_slot_blob(2, make_cred_blob("c@example.com", "1//third_rt_cccccc"))
            self.assertEqual(store.load_slot_blob(2), prior)

    def test_unknown_live_account_clears_active_pointer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = FakeCredVault(make_cred_blob("a@example.com", "1//first_rt_aaaaaa"))
            store = self._make_store(tmp, vault)
            store.save_slot_blob(1, vault.blob)
            vault.blob = make_cred_blob("unknown@example.com", "1//unknown_rt_zzzzzz")
            store.sync_active_slot_with_live()
            self.assertEqual(store.get_active_slot(), 0)

    def test_corrupt_metadata_and_nonfinite_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = FakeCredVault(make_cred_blob("a@example.com", "1//first_rt_aaaaaa"))
            store = self._make_store(tmp, vault)
            with open(store.meta_path, "w", encoding="utf-8") as f:
                json.dump({"slots": [{"id": []}]}, f)
            loaded = store._load_metadata()
            self.assertEqual(len(loaded["slots"]), core.MAX_SLOTS)
            self.assertIsNone(core.LimitWindow.from_dict({"used_percent": float("inf")}))
            self.assertIsNone(core.LimitWindow.from_dict({"used_percent": float("nan")}))
            self.assertIsNone(core.LimitWindow.from_dict({"used_percent": True}))

    def test_inflight_refresh_does_not_resurrect_cleared_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = FakeCredVault(make_cred_blob("a@example.com", "1//first_rt_aaaaaa"))
            store = self._make_store(tmp, vault)
            store.save_slot_blob(1, vault.blob)
            store.save_slot_blob(2, make_cred_blob("b@example.com", "1//second_rt_bbbbbb"))
            store.get_oauth_client_config = lambda: ("cid", "csec")

            def fake_query(*_a, **_k):
                store.clear_slot(2)
                return True, {}, "", "", "1//rotated_should_not_resurrect"

            with patch.object(core, "query_slot_via_cloud", side_effect=fake_query):
                core.query_slot(store, 2, is_active=False)
            self.assertFalse(store.has_slot_auth(2))

    def test_duplicate_markers_and_summary(self) -> None:
        s1 = core.SlotStatus(
            slot_id=1,
            label="A",
            signed_in=True,
            is_active=True,
            gemini_5h=core.LimitWindow(used_percent=85, window_kind="5h"),
            account_fingerprint="abcdef0123456789",
        )
        s2 = core.SlotStatus(
            slot_id=2,
            label="B",
            signed_in=True,
            gemini_5h=core.LimitWindow(used_percent=10, window_kind="5h"),
            account_fingerprint="abcdef0123456789",
        )
        core.apply_duplicate_markers([s1, s2])
        self.assertIsNone(s1.duplicate_of)
        self.assertEqual(s2.duplicate_of, 1)
        summary = core.compute_summary([s1, s2], display_mode="remaining")
        self.assertEqual(summary["signed_count"], 2)
        self.assertEqual(summary["free_count"], 1)
        self.assertEqual(summary["active_pct"], 15)
        self.assertEqual(summary["badge_state"], "warn")


class TestQuotaParsingAndOptionB(unittest.TestCase):
    def test_parse_ls_quota_summary_and_invalid_fraction(self) -> None:
        payload = {
            "response": {
                "groups": [
                    {
                        "displayName": "Gemini Models",
                        "buckets": [
                            {"bucketId": "gemini-weekly", "window": "weekly", "remainingFraction": 0.65, "resetTime": "2026-12-29T07:19:28Z"},
                            {"bucketId": "gemini-5h", "window": "5h", "remainingFraction": "NaN"},
                        ],
                    },
                    {
                        "displayName": "Claude and GPT models",
                        "buckets": [
                            {"bucketId": "3p-weekly", "window": "weekly", "remainingFraction": 1},
                            {"bucketId": "3p-5h", "window": "5h", "remainingFraction": 0.5},
                        ],
                    },
                ]
            }
        }
        w = core.parse_ls_quota_summary(payload)
        self.assertEqual(w["gemini_weekly"].used_percent, 35)
        self.assertIsNone(w["gemini_5h"])
        self.assertEqual(w["claude_weekly"].used_percent, 0)
        self.assertEqual(w["claude_5h"].used_percent, 50)

    def test_discover_ls_hubs_rejects_stale_pid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "hub_old.json"), "w", encoding="utf-8") as f:
                json.dump({"httpPort": 12345, "csrfToken": "dummy", "pid": 88}, f)
            self.assertEqual(core.discover_ls_hubs(tmp, {99}), [])
            self.assertEqual(core.discover_ls_hubs(tmp, set()), [])

    def test_proxy_ignores_no_proxy_bypass(self) -> None:
        import http.client
        seen = []

        class FakeConn:
            def __init__(self, host, port, timeout=None, context=None):
                seen.append(("conn", host, port))
            def set_tunnel(self, host, port=None):
                seen.append(("tunnel", host, port))
            def request(self, method, path, body=None, headers=None):
                seen.append(("req", method, path))
            def getresponse(self):
                return types.SimpleNamespace(status=200, reason="OK", headers={}, read=lambda: b'{"ok":true}')
            def close(self):
                seen.append(("close",))

        import types
        with patch.dict(os.environ, {"no_proxy": "example.invalid", "NO_PROXY": "example.invalid"}, clear=True), \
             patch.object(http.client, "HTTPSConnection", FakeConn), \
             patch.object(socket, "create_connection", side_effect=AssertionError("direct socket forbidden")):
            res = core._proxy_post("https://example.invalid/token?a=1", b"x=1", {}, "http://127.0.0.1:8586")
        self.assertEqual(res, {"ok": True})
        self.assertEqual(
            seen,
            [
                ("conn", "127.0.0.1", 8586),
                ("tunnel", "example.invalid", 443),
                ("req", "POST", "/token?a=1"),
                ("close",),
            ],
        )

        # Redirects (302) must NOT be followed
        class RedirectConn(FakeConn):
            def getresponse(self):
                return types.SimpleNamespace(status=302, reason="Found", headers={"Location": "https://evil.invalid"}, read=lambda: b"")

        with patch.object(http.client, "HTTPSConnection", RedirectConn):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                core._proxy_post("https://example.invalid/token", b"", {}, "http://127.0.0.1:8586")
        self.assertEqual(ctx.exception.code, 302)

    def test_option_b_fail_closed_when_proxy_down(self) -> None:
        core.clear_token_cache()
        called = False

        def boom_post(*_args, **_kwargs):
            nonlocal called
            called = True
            return {}

        ok, _wins, _plan, err, _rot = core.query_slot_via_cloud(
            json.loads(make_cred_blob("proxy-down@example.com", "1//rt_proxy_down")),
            ("cid", "csec"),
            port_check_fn=lambda _h, _p, _t: False,
            http_post_fn=boom_post,
        )
        self.assertFalse(ok)
        self.assertFalse(called)
        self.assertIn("8586", err)

    def test_option_b_cache_only_does_not_mask_401(self) -> None:
        core.clear_token_cache()
        cached = {"gemini_5h": core.LimitWindow(40, "5h", cached=True)}

        def fake_post(url: str, *_args):
            if url == core.OAUTH_TOKEN_URL:
                return {"access_token": "ya29.fake", "expires_in": 3600}
            raise urllib.error.HTTPError(url, 401, "unauthorized", {}, None)

        ok, _wins, _plan, err, _rot = core.query_slot_via_cloud(
            json.loads(make_cred_blob("stale401@example.com", "1//rt_stale_401_123456")),
            ("cid", "csec"),
            cached_fallback=cached,
            port_check_fn=lambda _h, _p, _t: True,
            http_post_fn=fake_post,
        )
        self.assertFalse(ok)
        self.assertEqual(err, "Требуется повторный вход")

    def test_option_b_happy_path_and_cached_weekly_fallback(self) -> None:
        core.clear_token_cache()
        cached = {"gemini_weekly": core.LimitWindow(used_percent=42, window_kind="weekly", resets_at=1900000000, cached=True)}
        seen_urls: list[str] = []

        def fake_post(url: str, _data: bytes, _hdrs: dict[str, str], proxy_url: str, _timeout: float):
            self.assertEqual(proxy_url, core.DEFAULT_PROXY_URL)
            seen_urls.append(url)
            if "oauth2.googleapis.com/token" in url:
                return {"access_token": "ya29.fresh", "expires_in": 3600}
            if "loadCodeAssist" in url:
                return {"paidTier": {"name": "Google AI Pro"}}
            if "retrieveUserQuotaSummary" in url:
                return {
                    "groups": [
                        {
                            "displayName": "Claude and GPT models",
                            "buckets": [
                                {"bucketId": "3p-weekly", "window": "weekly", "remainingFraction": 0.9},
                                {"bucketId": "3p-5h", "window": "5h", "remainingFraction": 1.0},
                            ],
                        }
                    ]
                }
            return {
                "buckets": [
                    {"modelId": "gemini-4-hydrogen-sonar", "remainingFraction": 0.25, "resetTime": "2026-12-22T20:00:00Z"},
                    {"modelId": "claude-opus-5-5-high", "remainingFraction": 1.0},
                ]
            }

        ok, wins, plan, err, rot = core.query_slot_via_cloud(
            json.loads(make_cred_blob("cloud@example.com", "1//rt_cloud_ok_123456")),
            ("cid", "csec"),
            cached_fallback=cached,
            port_check_fn=lambda _h, _p, _t: True,
            http_post_fn=fake_post,
        )
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertIsNone(rot)
        self.assertEqual(plan, "Google AI Pro")
        self.assertEqual(wins["gemini_5h"].used_percent, 75)
        self.assertFalse(wins["gemini_5h"].cached)
        self.assertEqual(wins["gemini_weekly"].used_percent, 42)
        self.assertTrue(wins["gemini_weekly"].cached)
        self.assertEqual(wins["claude_weekly"].used_percent, 10)
        self.assertEqual(len(seen_urls), 4)

    def test_option_b_invalid_grant_returns_relogin_error(self) -> None:
        core.clear_token_cache()

        def fail_400(url: str, *_args, **_kwargs):
            err = urllib.error.HTTPError(url, 400, "Bad Request", {}, BytesIO(b'{"error":"invalid_grant"}'))
            raise err

        ok, _wins, _plan, err, _rot = core.query_slot_via_cloud(
            json.loads(make_cred_blob("bad@example.com", "1//rt_bad_grant_123456")),
            ("cid", "csec"),
            port_check_fn=lambda _h, _p, _t: True,
            http_post_fn=fail_400,
        )
        self.assertFalse(ok)
        self.assertEqual(err, "Требуется повторный вход")

    def test_option_b_caches_plan_type_for_24h(self) -> None:
        core.clear_token_cache()
        cred = json.loads(make_cred_blob("plan@example.com", "1//rt_plan_cache_123456"))
        lca_calls = [0]

        def fake_post(url: str, *_args, **_kwargs):
            if "oauth2.googleapis.com/token" in url:
                return {"access_token": "ya29.fake_plan", "expires_in": 3600}
            if "loadCodeAssist" in url:
                lca_calls[0] += 1
                return {"paidTier": {"name": "Google AI Pro"}}
            if "retrieveUserQuotaSummary" in url:
                return {"groups": []}
            if "retrieveUserQuota" in url:
                return {"buckets": [{"modelId": "gemini-3-flash", "remainingFraction": 0.5, "resetTime": "2030-01-01T00:00:00Z"}]}
            return {}

        ok1, _w1, p1, _e1, _r1 = core.query_slot_via_cloud(
            cred, ("cid", "csec"), port_check_fn=lambda _h, _p, _t: True, http_post_fn=fake_post
        )
        ok2, _w2, p2, _e2, _r2 = core.query_slot_via_cloud(
            cred, ("cid", "csec"), port_check_fn=lambda _h, _p, _t: True, http_post_fn=fake_post
        )
        self.assertTrue(ok1 and ok2)
        self.assertEqual(p1, "Google AI Pro")
        self.assertEqual(p2, "Google AI Pro")
        self.assertEqual(lca_calls[0], 1)

        core.clear_token_cache(core.fingerprint_from_cred(cred))
        ok3, _w3, p3, _e3, _r3 = core.query_slot_via_cloud(
            cred, ("cid", "csec"), port_check_fn=lambda _h, _p, _t: True, http_post_fn=fake_post
        )
        self.assertTrue(ok3)
        self.assertEqual(p3, "Google AI Pro")
        self.assertEqual(lca_calls[0], 2)

    def test_refresh_intervals_and_auto_throttle(self) -> None:
        import ast
        import types
        from pathlib import Path
        self.assertEqual(core.DEFAULT_REFRESH_INTERVAL_SEC, 900)
        self.assertEqual(core.DEFAULT_INACTIVE_REFRESH_INTERVAL_SEC, 1800)

        src = Path(__file__).resolve().parents[1] / "antigravity_limits.pyw"
        tree = ast.parse(src.read_bytes())
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "OverlayController")
        fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "start_refresh")
        spawned: list[object] = []

        class _Worker:
            def __init__(self, store, gen, slot_ids=None):
                spawned.append(slot_ids)
                self.slotUpdated = Mock()
                self.allDone = Mock()
            def start(self):
                pass

        clock = [1000.0]
        ns = dict(
            DEFAULT_INACTIVE_REFRESH_INTERVAL_SEC=1800,
            RefreshWorker=_Worker,
            time=types.SimpleNamespace(monotonic=lambda: clock[0]),
        )
        exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])), str(src), "exec"), ns)
        ctrl = types.SimpleNamespace(
            _shutting_down=False,
            _refresh_busy=False,
            _switch_busy=False,
            _login_workers={},
            _last_inactive_refresh_ts=None,
            _refresh_generation=0,
            store=types.SimpleNamespace(get_active_slot=lambda: 3),
            _render=lambda: None,
            _on_slot_updated=lambda *a: None,
            _on_refresh_done=lambda *a: None,
            _track_thread=lambda w: None,
        )
        # First auto call refreshes all (None)
        ns["start_refresh"](ctrl, auto=True)
        self.assertEqual(spawned, [None])
        # Within 30 min -> active slot only ([3])
        ctrl._refresh_busy = False
        clock[0] = 1900.0  # +15 min
        ns["start_refresh"](ctrl, auto=True)
        self.assertEqual(spawned, [None, [3]])
        # Manual call refreshes all immediately even inside 30 min
        ctrl._refresh_busy = False
        ns["start_refresh"](ctrl, auto=False)
        self.assertEqual(spawned, [None, [3], None])
        # After 30 min from last full refresh -> refreshes all (None)
        ctrl._refresh_busy = False
        clock[0] = 1900.0 + 1801.0
        ns["start_refresh"](ctrl, auto=True)
        self.assertEqual(spawned, [None, [3], None, None])


class TestSwitchLockAndLauncher(unittest.TestCase):
    def test_switch_lock_exclusive_and_stale_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lp = os.path.join(tmp, "switch.lock")
            a = core.SwitchLock(lp)
            b = core.SwitchLock(lp)
            with a:
                self.assertTrue(core.is_switch_lock_active(lp, ttl_sec=35.0))
                with self.assertRaises(RuntimeError):
                    b.acquire()
                b.release()
                self.assertTrue(os.path.exists(lp))
            self.assertFalse(os.path.exists(lp))

            with open(lp, "w", encoding="utf-8") as f:
                json.dump({"ts": time.time() - 120.0, "owner": "dead"}, f)
            self.assertFalse(core.is_switch_lock_active(lp, ttl_sec=35.0))
            self.assertFalse(os.path.exists(lp))

            with open(lp, "w", encoding="utf-8") as f:
                json.dump({"ts": time.time() + 120.0, "owner": "live"}, f)
            self.assertTrue(core.is_switch_lock_active(lp, ttl_sec=35.0))
            self.assertTrue(os.path.exists(lp))

    def test_trusted_path_exact_installation_only(self) -> None:
        local = os.environ.get("LOCALAPPDATA", r"C:\Users\u\AppData\Local")
        good_ag = os.path.join(local, "Programs", "Antigravity", "Antigravity.exe")
        good_ls = os.path.join(local, "Programs", "Antigravity", "resources", "language_server.exe")
        good_ls_bin = os.path.join(local, "Programs", "Antigravity", "resources", "bin", "language_server.exe")
        evil_tmp = r"C:\Temp\Antigravity.exe"
        evil_sub = r"C:\Other\Programs\Antigravity\language_server.exe"
        evil_res = os.path.join(local, "Programs", "Antigravity", "resources", "other", "language_server.exe")
        self.assertTrue(wt._is_trusted_antigravity_path(good_ag, desktop_only=True))
        self.assertFalse(wt._is_trusted_antigravity_path(good_ls, desktop_only=True))
        self.assertTrue(wt._is_trusted_antigravity_path(good_ls, ls_only=True))
        self.assertTrue(wt._is_trusted_antigravity_path(good_ls_bin, ls_only=True))
        self.assertFalse(wt._is_trusted_antigravity_path(evil_tmp))
        self.assertFalse(wt._is_trusted_antigravity_path(evil_sub))
        self.assertFalse(wt._is_trusted_antigravity_path(evil_res))


class TestI18nAndSettingsMenu(unittest.TestCase):
    def test_default_language_and_persistence(self) -> None:
        self.assertEqual(core.DEFAULT_LANGUAGE, "en")
        self.assertEqual(core.normalize_language(None), "en")
        self.assertEqual(core.normalize_language("RU"), "ru")
        self.assertEqual(core.normalize_language("fr"), "en")

        with tempfile.TemporaryDirectory() as td:
            slots_path = os.path.join(td, "slots.json")
            # Legacy file without language field -> falls back to "en"
            legacy = {
                "version": 1,
                "active_slot": 1,
                "slots": [{"id": i, "label": core.DEFAULT_LABELS[i - 1]} for i in range(1, core.MAX_SLOTS + 1)],
                "ui": {"display_mode": "remaining"},
            }
            with open(slots_path, "w", encoding="utf-8") as f:
                json.dump(legacy, f)
            vault = FakeCredVault()
            store = core.SlotStore(
                slots_root=td,
                protect_fn=fake_protect,
                unprotect_fn=fake_unprotect,
                cred_read_fn=vault.read,
                cred_write_fn=vault.write,
                cred_delete_fn=vault.delete,
            )
            self.assertEqual(store.get_ui_config()["language"], "en")

            # Explicit "ru" persists across reloads
            store.update_ui_config(language="ru")
            store2 = core.SlotStore(
                slots_root=td,
                protect_fn=fake_protect,
                unprotect_fn=fake_unprotect,
                cred_read_fn=vault.read,
                cred_write_fn=vault.write,
                cred_delete_fn=vault.delete,
            )
            self.assertEqual(store2.get_ui_config()["language"], "ru")

            # Invalid value normalizes back to "en"
            store2.update_ui_config(language="de")
            self.assertEqual(store2.get_ui_config()["language"], "en")

    def test_format_reset_eta_and_translate_backend_message(self) -> None:
        now = 1_700_000_000.0
        self.assertEqual(core.format_reset_eta(int(now + 3600 * 2 + 60 * 15), now=now, lang="en"), "resets 2h 15m")
        self.assertEqual(core.format_reset_eta(int(now + 3600 * 2 + 60 * 15), now=now, lang="ru"), "сброс 2ч 15м")
        self.assertEqual(core.format_reset_eta(int(now + 86400 * 3 + 3600 * 5), now=now, lang="en"), "resets 3d 5h")
        self.assertEqual(core.translate_backend_message("Прокси :8586 недоступен", "en"), "Proxy :8586 unavailable")
        self.assertEqual(core.translate_backend_message("Прокси :8586 недоступен", "ru"), "Прокси :8586 недоступен")
        self.assertEqual(
            core.translate_backend_message("Antigravity.exe завершился сразу после запуска (код 42)", "en"),
            "Antigravity.exe exited immediately (code 42)",
        )
        self.assertEqual(core.translate_backend_message("custom unknown error", "en"), "custom unknown error")

    def test_switch_lock_heartbeat_retries_and_owner_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lock_path = os.path.join(td, "switch.lock")
            lock = core.SwitchLock(lock_path)
            lock.acquire()
            try:
                calls = {"n": 0}
                real_atomic = core._atomic_write_json

                def flaky_atomic(path, obj):
                    calls["n"] += 1
                    if calls["n"] < 3:
                        raise PermissionError("transient lock")
                    return real_atomic(path, obj)

                with patch.object(core, "_atomic_write_json", side_effect=flaky_atomic):
                    self.assertTrue(lock.heartbeat(retries=5, retry_delay_sec=0.01))
                self.assertEqual(calls["n"], 3)

                # Owner mismatch invalidates lock immediately
                with open(lock_path, "w", encoding="utf-8") as f:
                    json.dump({"ts": time.time(), "owner": "other:deadbeef", "pid": os.getpid()}, f)
                self.assertFalse(lock.heartbeat(retries=3, retry_delay_sec=0.01))
            finally:
                lock.release()

    def test_is_switch_lock_active_reaps_dead_pid_and_keeps_live_pid(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as td:
            lock_path = os.path.join(td, "switch.lock")
            # Spawn and wait for a disposable subprocess to guarantee a dead PID
            proc = subprocess.Popen([sys.executable, "-c", "pass"])
            proc.wait(timeout=5)
            dead_pid = proc.pid
            with open(lock_path, "w", encoding="utf-8") as f:
                json.dump({"ts": time.time(), "owner": f"{dead_pid}:dead", "pid": dead_pid}, f)
            self.assertFalse(core.is_switch_lock_active(lock_path, ttl_sec=60.0))
            self.assertFalse(os.path.exists(lock_path))

            # Current process PID is live -> lock stays active
            with open(lock_path, "w", encoding="utf-8") as f:
                json.dump({"ts": time.time(), "owner": f"{os.getpid()}:live", "pid": os.getpid()}, f)
            self.assertTrue(core.is_switch_lock_active(lock_path, ttl_sec=60.0))
            self.assertTrue(os.path.exists(lock_path))

    def test_ui_settings_menu_order_and_i18n_switching(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        import antigravity_limits as ui

        app = QApplication.instance() or QApplication([])
        badge = ui.BadgeWindow()
        panel = ui.LimitsPanel()
        self.assertFalse(hasattr(panel, "mode_btn"))

        hdr = panel.layout().itemAt(0).layout()
        hdr_widgets = [hdr.itemAt(i).widget() for i in range(hdr.count()) if hdr.itemAt(i).widget() is not None]
        self.assertEqual(hdr_widgets[-3:], [panel.refresh_btn, panel.settings_btn, panel.close_btn])

        now = time.time()
        statuses = [
            core.SlotStatus(
                slot_id=1,
                label="Antigravity (основной)",
                signed_in=True,
                is_active=True,
                plan_type="Google AI Pro",
                gemini_5h=core.LimitWindow(used_percent=20, window_kind="5h", resets_at=int(now + 3600)),
                gemini_weekly=core.LimitWindow(used_percent=30, window_kind="weekly", resets_at=int(now + 100000), cached=True),
            ),
            core.SlotStatus(slot_id=2, label="My Custom Slot", signed_in=False),
        ] + [core.SlotStatus(slot_id=i, label=f"Antigravity ({i})") for i in range(3, core.MAX_SLOTS + 1)]
        summary = core.compute_summary(statuses, display_mode="remaining")

        panel.update_view(statuses, summary, now, refreshing=False, switching=False, display_mode="remaining", lang="en")
        badge.update_summary({"badge_state": "empty", "signed_count": 0, "free_count": 0, "active_pct": None}, lang="en")
        self.assertEqual(panel.title_lbl.text(), "Antigravity Limits")
        self.assertEqual(panel.cards[1].title_lbl.text(), "Antigravity (main)")
        self.assertEqual(panel.cards[2].title_lbl.text(), "My Custom Slot")
        self.assertIn("cache", panel.cards[1].row_gw.eta_lbl.text())
        self.assertIn("local LS", panel.footer_lbl.text())
        self.assertEqual(badge.height(), ui.BADGE_HEIGHT)
        self.assertGreaterEqual(badge.width(), ui.BADGE_MIN_WIDTH)
        self.assertEqual(badge.display_text, "--")
        self.assertEqual(badge.summary_text, "AG 0 acc")
        self.assertIn("AG 0 acc", badge.toolTip())

        badge.update_summary({"badge_state": "free", "signed_count": 4, "free_count": 4, "active_pct": 98}, lang="en")
        self.assertEqual(badge.display_text, "98%")
        self.assertIn("AG 4/4 · 98%", badge.toolTip())

        # Switch to RU
        panel.update_view(statuses, summary, now, refreshing=False, switching=False, display_mode="used", lang="ru")
        badge.update_summary({"badge_state": "empty", "signed_count": 0, "free_count": 0, "active_pct": None}, lang="ru")
        self.assertEqual(panel.title_lbl.text(), "Лимиты Antigravity")
        self.assertEqual(panel.cards[1].title_lbl.text(), "Antigravity (основной)")
        self.assertIn("кэш", panel.cards[1].row_gw.eta_lbl.text())
        self.assertEqual(badge.summary_text, "AG 0 акк")
        self.assertEqual(badge.display_text, "--")
        self.assertIn("AG 0 акк", badge.toolTip())

        # Relay footer text still renders if DIRECT_LAUNCH_MODE is explicitly disabled
        with patch.object(ui, "DIRECT_LAUNCH_MODE", False):
            panel.update_view(statuses, summary, now, refreshing=False, switching=False, display_mode="remaining", lang="en")
            self.assertIn("relay :8586", panel.footer_lbl.text())

        menu, mapping = panel._build_settings_menu()
        self.assertEqual(set(mapping.values()), {("mode", "remaining"), ("mode", "used"), ("lang", "ru"), ("lang", "en")})
        menu.deleteLater()
        app.processEvents()


    def test_option_a_cache_only_never_reads_oauth_or_proxy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vault = FakeCredVault(make_cred_blob("a@example.com", "1//rt_option_a_12345678"))
            store = core.SlotStore(
                slots_root=td,
                protect_fn=fake_protect,
                unprotect_fn=fake_unprotect,
                cred_read_fn=vault.read,
                cred_write_fn=vault.write,
                cred_delete_fn=vault.delete,
            )
            store.import_live_auth_if_needed()
            with patch.object(core, "OPTION_A_CACHE_ONLY", True), \
                 patch.object(store, "get_oauth_client_config", side_effect=AssertionError("must not read oauth_client.json")), \
                 patch.object(core, "query_slot_via_cloud", side_effect=AssertionError("must not call proxy")):
                st = core.query_slot(store, 1, is_active=False)
                self.assertEqual(st.error, "Переключитесь для чтения лимитов")
                self.assertEqual(core.translate_backend_message(st.error, "en"), "Switch to read quotas")

                now = time.time()
                store.save_cached_quotas(
                    1,
                    {"gemini_5h": core.LimitWindow(used_percent=25, window_kind="5h", resets_at=int(now + 3600))},
                    plan_type="Google AI Pro",
                    updated_at=now,
                    expected_fp=store.get_slots()[0]["fingerprint"],
                    expected_gen=store.get_slot_generation(1),
                )
                st2 = core.query_slot(store, 1, is_active=False)
                self.assertEqual(st2.error, "")
                self.assertEqual(st2.source, "cache")
                self.assertEqual(st2.note, "кэш (локальный режим)")
                self.assertEqual(core.translate_backend_message(st2.note, "en"), "cached (local mode)")

    def test_unified_credential_target_read_write_delete(self) -> None:
        unified_blob = json.dumps({
            "token": {"access_token": "u1", "refresh_token": "refresh_token_unified_123"},
            "auth_method": "consumer",
            "unified": True,
            "id_token_email": "u@example.com",
        }).encode("utf-8")
        legacy_blob = json.dumps({
            "token": {"access_token": "l1", "refresh_token": "refresh_token_legacy_123"},
            "auth_method": "consumer",
            "id_token_email": "l@example.com",
        }).encode("utf-8")

        store_map: dict[str, bytes] = {
            core.CRED_TARGET: legacy_blob,
            core.CRED_TARGET_UNIFIED: unified_blob,
        }
        writes: list[tuple[str, str, bytes]] = []
        deletes: list[str] = []

        def fake_read(t: str) -> bytes | None:
            return store_map.get(t)

        def fake_write(b: bytes, t: str, u: str, p: int = core.CRED_PERSIST_LOCAL_MACHINE) -> None:
            writes.append((t, u, b))
            store_map[t] = b

        def fake_delete(t: str) -> bool:
            deletes.append(t)
            return store_map.pop(t, None) is not None

        with (
            patch.object(core, "_cred_read_single", side_effect=fake_read),
            patch.object(core, "_cred_write_single", side_effect=fake_write),
            patch.object(core, "_cred_delete_single", side_effect=fake_delete),
        ):
            self.assertEqual(core.read_credential(), unified_blob)
            self.assertEqual(core.read_credential(core.CRED_TARGET), legacy_blob)
            core.write_credential(legacy_blob)
            self.assertEqual(writes[-1], (core.CRED_TARGET_UNIFIED, core.CRED_USERNAME_UNIFIED, legacy_blob))
            self.assertTrue(core.delete_credential())
            self.assertEqual(deletes, [core.CRED_TARGET_UNIFIED, core.CRED_TARGET])
            self.assertIsNone(core.read_credential())
            self.assertFalse(core.delete_credential())
            core.write_credential(unified_blob)
            self.assertEqual(writes[-1], (core.CRED_TARGET_UNIFIED, core.CRED_USERNAME_UNIFIED, unified_blob))
            store_map.clear()
            core.write_credential(legacy_blob)
            self.assertEqual(writes[-1], (core.CRED_TARGET, core.CRED_USERNAME, legacy_blob))
            with self.assertRaises(ValueError):
                core.write_credential(b"")

        with (
            patch.object(core, "_cred_read_single", side_effect=OSError(5, "access denied")),
            patch.object(core, "_cred_write_single") as mw,
        ):
            with self.assertRaises(OSError):
                core.write_credential(legacy_blob)
            mw.assert_not_called()

    def test_oauth_client_mismatch_unified_routing_and_403_fallback(self) -> None:
        import urllib.error

        self.assertEqual(
            core.classify_error('401 {"error":"unauthorized_client","error_description":"secret"}'),
            "Неверный OAuth-клиент",
        )
        self.assertEqual(core.classify_error('401 {"error":"invalid_client"}'), "Неверный OAuth-клиент")
        self.assertEqual(core.translate_backend_message("Неверный OAuth-клиент", "en"), "OAuth client mismatch")
        self.assertEqual(
            core.translate_backend_message("кэш (нет oauth_client_unified.json)", "en"),
            "cached (no oauth_client_unified.json)",
        )
        self.assertEqual(
            core._extract_oauth_error_code('{"error":"unauthorized_client","error_description":"leaked@x.com"}'),
            "unauthorized_client",
        )
        self.assertEqual(core._extract_oauth_error_code('{"error":"ya29.super-secret-token"}'), "http_error")
        self.assertEqual(core._extract_oauth_error_code("not-json"), "non_json")
        self.assertEqual(core._extract_oauth_error_code(""), "empty")

        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "oauth_client.json"), "w", encoding="utf-8") as f:
                json.dump({"client_id": "leg-id", "client_secret": "leg-sec"}, f)
            store = core.SlotStore(slots_root=td, protect_fn=lambda b: b, unprotect_fn=lambda b: b)
            self.assertEqual(store.get_oauth_client_for_cred({"token": {"refresh_token": "x" * 20}}), ("leg-id", "leg-sec"))
            self.assertIsNone(store.get_oauth_client_for_cred({"unified": True, "token": {"refresh_token": "x" * 20}}))

            unified_blob = json.dumps({"unified": True, "token": {"refresh_token": "u" * 20}}).encode("utf-8")
            store.save_slot_blob(1, unified_blob, set_active=False)
            with patch.object(core, "query_slot_via_cloud") as mq:
                st = core.query_slot(store, 1, is_active=False)
                mq.assert_not_called()
            self.assertEqual(st.error, "Нет oauth_client_unified.json")

            with open(os.path.join(td, "oauth_client_unified.json"), "w", encoding="utf-8") as f:
                json.dump({"client_id": "uni-id", "client_secret": "uni-sec"}, f)
            with patch.object(core, "query_slot_via_cloud", return_value=(False, {}, "", "Неверный OAuth-клиент", None)) as mq:
                st2 = core.query_slot(store, 1, is_active=False)
                mq.assert_called_once()
                self.assertEqual(mq.call_args.args[1], ("uni-id", "uni-sec"))
                self.assertEqual(st2.error, "Неверный OAuth-клиент")

        cred = {"unified": True, "id_token_email": "u@example.com", "token": {"refresh_token": "r" * 24}}
        cached = {"gemini_weekly": core.LimitWindow(used_percent=12, window_kind="weekly", resets_at=1900000000, cached=True)}
        calls = []

        def fake_post(url, body, headers, proxy_url, timeout):
            calls.append(url)
            if url == core.OAUTH_TOKEN_URL:
                return {"access_token": "at-test", "expires_in": 3600}
            if url.endswith(":loadCodeAssist"):
                return {"currentTier": {"name": "Antigravity"}}
            if url.endswith(":retrieveUserQuota") or url.endswith(":retrieveUserQuotaSummary"):
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
            if url.endswith(":fetchAvailableModels"):
                return {
                    "models": {
                        "gemini-2.5-pro": {"quotaInfo": {"remainingFraction": 0.75, "resetTime": "2026-12-29T10:00:00Z"}},
                        "gemini-3.1-flash-image": {"quotaInfo": {"remainingFraction": 0.1}},
                    }
                }
            raise AssertionError(f"Unexpected URL: {url}")

        ok, wins, plan, err, rot = core.query_slot_via_cloud(
            cred, ("cid", "csec"), cached_fallback=cached, port_check_fn=lambda h, p, t: True, http_post_fn=fake_post
        )
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertEqual(plan, "Antigravity")
        self.assertIsNone(rot)
        self.assertEqual(wins["gemini_5h"].used_percent, 25)
        self.assertTrue(wins["gemini_weekly"].cached)
        self.assertIsNone(wins["claude_5h"])
        self.assertTrue(any(u.endswith(":fetchAvailableModels") for u in calls))

        calls2 = []
        core.clear_token_cache(core.fingerprint_from_cred(cred))

        def fake_429(url, body, headers, proxy_url, timeout):
            calls2.append(url)
            if url == core.OAUTH_TOKEN_URL:
                return {"access_token": "at-test-2", "expires_in": 3600}
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)

        ok2, _w2, _p2, err2, _r2 = core.query_slot_via_cloud(
            cred, ("cid", "csec"), port_check_fn=lambda h, p, t: True, http_post_fn=fake_429
        )
        self.assertFalse(ok2)
        self.assertEqual(err2, "Превышен лимит запросов")
        self.assertFalse(any(u.endswith(":fetchAvailableModels") for u in calls2))


if __name__ == "__main__":
    unittest.main()
