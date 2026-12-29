# -*- coding: utf-8 -*-
"""
Core backend for Antigravity Limits overlay:
- Isolated 5-slot DPAPI-encrypted credential storage in %USERPROFILE%\\.antigravity-slots\\ (outside git repo)
- Transactional credential+metadata commits with rollback on disk failure and per-slot generation guards
- Transaction-scoped fresh backup/restore (never restores a stale prior backup over unknown live state)
- Active Windows Credential Manager target: gemini:antigravity (Type=1, Persist=2, UserName="antigravity")
- Active slot quota: local loopback ConnectRPC to language_server.exe (only PID-verified live hubs, no redirects)
- Inactive slots quota (Option B): OAuth refresh + Cloud Code API strictly via fail-closed local relay 127.0.0.1:8586
  (ignores NO_PROXY/proxy_bypass, no redirects, distinguishes fresh vs cached windows)
- Exclusive O_EXCL SwitchLock coordination with start_antigravity.pyw
"""

from __future__ import annotations

import copy
import ctypes
import ctypes.wintypes as wt
import glob
import hashlib
import json
import math
import os
import re
import secrets
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

GMT5_TZ = timezone(timedelta(hours=5))

CREATE_NO_WINDOW = 0x08000000
MAX_SLOTS = 5
DEFAULT_REFRESH_INTERVAL_SEC = 900
DEFAULT_INACTIVE_REFRESH_INTERVAL_SEC = 1800
PLAN_TYPE_CACHE_TTL_SEC = 86400.0
DEFAULT_SWITCH_LOCK_TTL_SEC = 35.0
DEFAULT_X_OFFSET_FROM_RIGHT = 314
DEFAULT_Y_OFFSET_FROM_TOP = 19
_LEGACY_DEFAULT_BADGE_POSITIONS = {(188, 6), (278, 19), (278, 21), (314, 21)}
DEFAULT_RELAY_API_PORT = 8585
DEFAULT_RELAY_PROXY_PORT = 8586
DEFAULT_PROXY_URL = f"http://127.0.0.1:{DEFAULT_RELAY_PROXY_PORT}"
# When True (portable Option A mode), inactive slots show cached quotas only and never read oauth_client.json or call :8586
OPTION_A_CACHE_ONLY = False
CRED_TARGET = "gemini:antigravity"
CRED_USERNAME = "antigravity"
CRED_TARGET_UNIFIED = "gemini:antigravity-unified"
CRED_USERNAME_UNIFIED = "antigravity-unified"
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
CRYPTPROTECT_UI_FORBIDDEN = 0x1
MAX_LOG_BYTES = 256 * 1024

DEFAULT_LABELS = [
    "Antigravity (основной)",
    "Antigravity (2)",
    "Antigravity (3)",
    "Antigravity (4)",
    "Antigravity (5)",
]

OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
CLOUD_CODE_BASE = "https://daily-cloudcode-pa.googleapis.com"
LS_USER_AGENT = "antigravity/2.34.0 windows/amd64"

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_BEARER_RE = re.compile(r"((?:Bearer|Basic)\s+)[^\s,;\"']+", re.IGNORECASE)
_AUTH_HDR_RE = re.compile(r"(Authorization\s*:\s*)[^\r\n,;\"']+", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\b")
_GOOG_SECRET_RE = re.compile(r"\b(?:ya29\.[A-Za-z0-9_\-\.]+|1//[A-Za-z0-9_\-]+|GOCSPX-[A-Za-z0-9_\-]+)\b")
_STRUCTURED_SECRET_RE = re.compile(
    r'(["\']?\b(?:refresh_token|access_token|id_token|token|client_secret|secret|password|'
    r'api_key|apikey|authorization|csrf_token|csrftoken|writer_id|project|cloudaicompanionproject|'
    r'account_id|user_id|session_id|email|id_token_email)\b["\']?'
    r'\s*[:=]\s*)(?:"(?:\\.|[^"\\])*(?:"|$)|\'(?:\\.|[^\'\\])*(?:\'|$)|[^\s,;}&]+)',
    re.IGNORECASE,
)
_FP_HEX_RE = re.compile(r"^[0-9a-f]{1,32}$")
_LOG_LOCK = threading.Lock()
_TOKEN_CACHE_LOCK = threading.Lock()
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}  # fingerprint -> (access_token, expires_at_epoch)
_PLAN_CACHE: dict[str, tuple[str, float]] = {}  # fingerprint -> (plan_type, expires_at_epoch)


def sanitize_text(text: str, max_len: int = 140) -> str:
    if not text:
        return ""
    s = str(text).strip()
    s = re.sub(r"[\r\n\t]+", " ", s)
    s = _AUTH_HDR_RE.sub(r"\1<redacted>", s)
    s = _BEARER_RE.sub(r"\1<redacted>", s)
    s = _JWT_RE.sub("<redacted-jwt>", s)
    s = _GOOG_SECRET_RE.sub("<redacted-secret>", s)
    s = _EMAIL_RE.sub("<redacted-email>", s)
    s = _STRUCTURED_SECRET_RE.sub(r"\1<redacted>", s)
    s = re.sub(r"\s+", " ", s)
    if len(s) > max_len:
        s = s[: max_len - 1] + "…"
    return s


SUPPORTED_LANGUAGES = ("ru", "en")
DEFAULT_LANGUAGE = "en"


def normalize_language(lang: str | None) -> str:
    low = (lang or "").strip().lower()
    return low if low in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE


_BACKEND_MSG_EN = {
    "Ошибка чтения лимитов": "Failed to read rate limits",
    "Требуется повторный вход": "Sign-in required",
    "Неверный OAuth-клиент": "OAuth client mismatch",
    "Превышен лимит запросов": "Rate limit exceeded",
    "Таймаут запроса лимитов": "Rate limit request timed out",
    "Прокси :8586 недоступен": "Proxy :8586 unavailable",
    "Ошибка сети при опросе лимитов": "Network error reading limits",
    "Некорректный ответ сервера": "Invalid server response",
    "Требуется восстановление (pending_tx.json)": "Recovery required (pending_tx.json)",
    "Требуется восстановление незавершённой операции (pending_tx.json)": "Recovery required after incomplete operation (pending_tx.json)",
    "Активный аккаунт изменился": "Active account changed",
    "кэш (нет oauth_client.json)": "cached (Option A)",
    "кэш (локальный режим)": "cached (local mode)",
    "Переключитесь для чтения лимитов": "Switch to read quotas",
    "Нет oauth_client.json": "No oauth_client.json",
    "кэш (нет oauth_client_unified.json)": "cached (no oauth_client_unified.json)",
    "Нет oauth_client_unified.json": "No oauth_client_unified.json",
    "Не удалось расшифровать слот": "Failed to decrypt slot",
    "не удалось сохранить обновлённый токен": "failed to save rotated token",
    "неделя Gemini из кэша": "Gemini weekly from cache",
    "Переключение уже выполняется": "Another switch is already in progress",
    "Не найден Antigravity.exe": "Antigravity.exe not found",
    "Лаунчер завершился до запуска релея :8585/:8586": "Launcher exited before relay :8585/:8586 started",
    "Релей :8585/:8586 не поднялся вовремя": "Relay :8585/:8586 did not start in time",
    "Релей :8585/:8586 не запущен": "Relay :8585/:8586 is not running",
    "Слот пуст или повреждён": "Slot is empty or corrupted",
    "Переключение отменено": "Switch cancelled",
    "Не удалось закрыть все процессы Antigravity.exe / language_server.exe": "Failed to close all Antigravity.exe / language_server.exe processes",
    "Потеряна блокировка переключения": "Switch lock was lost",
    "Текущий вход повреждён — переключение отменено для защиты данных": "Current sign-in is corrupted — switch cancelled to protect data",
    "Текущий вход повреждён — вход в новый слот отменён для защиты данных": "Current sign-in is corrupted — sign-in cancelled to protect data",
    "Не удалось прочитать текущий вход в Credential Manager": "Failed to read current login from Credential Manager",
    "Токен слота обновился во время переключения — повторите": "Slot token rotated during switch — please retry",
    "Ошибка переключения аккаунта": "Account switch failed",
    "Не удалось закрыть Antigravity перед входом": "Failed to close Antigravity before sign-in",
    "Не удалось очистить прежний вход перед авторизацией": "Failed to clear previous login before sign-in",
    "Вход отменён": "Sign-in cancelled",
    "Время ожидания входа истекло": "Sign-in timed out",
    "Ошибка входа в аккаунт": "Sign-in failed",
    "Не удалось переключить аккаунт.": "Failed to switch account.",
}

_BACKEND_MSG_PATTERNS_EN = (
    (re.compile(r"^Antigravity\.exe завершился сразу после запуска \(код (.+)\)$"), r"Antigravity.exe exited immediately (code \1)"),
)


def translate_backend_message(message: str, lang: str = DEFAULT_LANGUAGE) -> str:
    if not message or normalize_language(lang) != "en":
        return message
    direct = _BACKEND_MSG_EN.get(message)
    if direct is not None:
        return direct
    for pattern, repl in _BACKEND_MSG_PATTERNS_EN:
        if pattern.match(message):
            return pattern.sub(repl, message)
    return message


def classify_error(message: str, fallback: str = "Ошибка чтения лимитов") -> str:
    low = (message or "").lower()
    if any(k in low for k in ("unauthorized_client", "invalid_client")):
        return "Неверный OAuth-клиент"
    if any(k in low for k in ("invalid_grant", "unauthorized", "401", "revoked", "unauthenticated", "expired")):
        return "Требуется повторный вход"
    if any(k in low for k in ("429", "rate limit", "too many requests", "resource_exhausted")):
        return "Превышен лимит запросов"
    if any(k in low for k in ("timeout", "timed out")):
        return "Таймаут запроса лимитов"
    if "proxy" in low or "8586" in low:
        return "Прокси :8586 недоступен"
    if any(k in low for k in ("connection", "network", "dns", "refused", "unreachable", "offline", "eof")):
        return "Ошибка сети при опросе лимитов"
    if any(k in low for k in ("json", "parse", "decode")):
        return "Некорректный ответ сервера"
    return fallback


def hash_identifier(value: str | None) -> str:
    if not value:
        return ""
    norm = str(value).strip().lower().encode("utf-8", errors="ignore")
    return hashlib.sha256(norm).hexdigest()[:16]


def default_slots_root() -> str:
    return os.path.join(os.path.expanduser("~"), ".antigravity-slots")


def default_daemon_dir() -> str:
    return os.path.join(os.path.expanduser("~"), ".gemini", "antigravity", "daemon")


def default_log_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "limits.log")


def log_event(message: str, log_path: str | None = None) -> None:
    path = log_path or default_log_path()
    ts = datetime.now(GMT5_TZ).strftime("%Y-%m-%d %H:%M:%S")
    safe = sanitize_text(message, 260)
    line = f"[{ts} GMT+5] {safe}\n"
    with _LOG_LOCK:
        try:
            if os.path.isfile(path) and os.path.getsize(path) >= MAX_LOG_BYTES:
                bak = path + ".old"
                try:
                    if os.path.isfile(bak):
                        os.remove(bak)
                    os.replace(path, bak)
                except OSError:
                    pass
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass


def find_antigravity_exe() -> str | None:
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    candidates = []
    if local_app_data:
        candidates.append(os.path.join(local_app_data, "Programs", "Antigravity", "Antigravity.exe"))
    candidates.append(os.path.join(os.path.expanduser("~"), "AppData", "Local", "Programs", "Antigravity", "Antigravity.exe"))
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def is_tcp_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def is_relay_alive(api_port: int = DEFAULT_RELAY_API_PORT, proxy_port: int = DEFAULT_RELAY_PROXY_PORT) -> bool:
    return is_tcp_port_open("127.0.0.1", api_port, 0.2) and is_tcp_port_open("127.0.0.1", proxy_port, 0.2)


def build_antigravity_launch_spec(
    exe_path: str,
    api_port: int = DEFAULT_RELAY_API_PORT,
    proxy_port: int = DEFAULT_RELAY_PROXY_PORT,
    base_env: dict[str, str] | None = None,
) -> tuple[list[str], dict[str, str]]:
    env = dict(base_env if base_env is not None else os.environ)
    proxy = f"http://127.0.0.1:{proxy_port}"
    api = f"http://127.0.0.1:{api_port}"
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "AG_LS_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env[key] = proxy
    env["CLOUD_CODE_URL"] = api
    env["NO_PROXY"] = "localhost,127.0.0.1,::1"
    env["no_proxy"] = "localhost,127.0.0.1,::1"
    cmd = [
        exe_path,
        f"--cloud_code_endpoint={api}",
        f"--proxy-server={proxy}",
        "--proxy-bypass-list=<local>;localhost;127.0.0.1;::1",
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost, EXCLUDE ::1, EXCLUDE [::1]",
        "--disable-quic",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--lang=en-US",
    ]
    return cmd, env


# ---------------------------------------------------------------------------
# Windows DPAPI (CryptProtectData / CryptUnprotectData)
# ---------------------------------------------------------------------------

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wt.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_crypt32.CryptProtectData.argtypes = [
    ctypes.POINTER(_DATA_BLOB),
    wt.LPCWSTR,
    ctypes.POINTER(_DATA_BLOB),
    ctypes.c_void_p,
    ctypes.c_void_p,
    wt.DWORD,
    ctypes.POINTER(_DATA_BLOB),
]
_crypt32.CryptProtectData.restype = wt.BOOL
_crypt32.CryptUnprotectData.argtypes = [
    ctypes.POINTER(_DATA_BLOB),
    ctypes.c_void_p,
    ctypes.POINTER(_DATA_BLOB),
    ctypes.c_void_p,
    ctypes.c_void_p,
    wt.DWORD,
    ctypes.POINTER(_DATA_BLOB),
]
_crypt32.CryptUnprotectData.restype = wt.BOOL
_kernel32.LocalFree.argtypes = [ctypes.c_void_p]
_kernel32.LocalFree.restype = ctypes.c_void_p


def dpapi_protect(plaintext: bytes) -> bytes:
    if not plaintext:
        raise ValueError("Cannot DPAPI-protect empty bytes")
    raw_buf = (ctypes.c_ubyte * len(plaintext)).from_buffer_copy(plaintext)
    blob_in = _DATA_BLOB(len(plaintext), raw_buf)
    blob_out = _DATA_BLOB()
    if not _crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "AntigravitySlot",
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    ):
        err = ctypes.get_last_error()
        raise OSError(err, f"CryptProtectData failed (err={err})")
    try:
        return bytes(ctypes.string_at(blob_out.pbData, blob_out.cbData))
    finally:
        if blob_out.pbData:
            _kernel32.LocalFree(blob_out.pbData)


def dpapi_unprotect(ciphertext: bytes) -> bytes:
    if not ciphertext:
        raise ValueError("Cannot DPAPI-unprotect empty bytes")
    raw_buf = (ctypes.c_ubyte * len(ciphertext)).from_buffer_copy(ciphertext)
    blob_in = _DATA_BLOB(len(ciphertext), raw_buf)
    blob_out = _DATA_BLOB()
    if not _crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    ):
        err = ctypes.get_last_error()
        raise OSError(err, f"CryptUnprotectData failed (err={err})")
    try:
        return bytes(ctypes.string_at(blob_out.pbData, blob_out.cbData))
    finally:
        if blob_out.pbData:
            _kernel32.LocalFree(blob_out.pbData)


# ---------------------------------------------------------------------------
# Windows Credential Manager (advapi32.dll)
# ---------------------------------------------------------------------------

class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wt.DWORD),
        ("Type", wt.DWORD),
        ("TargetName", wt.LPWSTR),
        ("Comment", wt.LPWSTR),
        ("LastWritten", wt.FILETIME),
        ("CredentialBlobSize", wt.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wt.DWORD),
        ("AttributeCount", wt.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wt.LPWSTR),
        ("UserName", wt.LPWSTR),
    ]


_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_advapi32.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(ctypes.POINTER(_CREDENTIALW))]
_advapi32.CredReadW.restype = wt.BOOL
_advapi32.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), wt.DWORD]
_advapi32.CredWriteW.restype = wt.BOOL
_advapi32.CredDeleteW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD]
_advapi32.CredDeleteW.restype = wt.BOOL
_advapi32.CredFree.argtypes = [ctypes.c_void_p]
_advapi32.CredFree.restype = None


def _cred_read_single(target: str) -> bytes | None:
    pcred = ctypes.POINTER(_CREDENTIALW)()
    if not _advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
        err = ctypes.get_last_error()
        if err == 1168:  # ERROR_NOT_FOUND
            return None
        raise OSError(err, f"CredReadW failed (err={err})")
    try:
        c = pcred.contents
        if not c.CredentialBlob or c.CredentialBlobSize == 0:
            return b""
        return bytes(ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize))
    finally:
        _advapi32.CredFree(pcred)


def _cred_write_single(
    blob: bytes,
    target: str,
    username: str,
    persist: int = CRED_PERSIST_LOCAL_MACHINE,
) -> None:
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = _CREDENTIALW()
    cred.Flags = 0
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.Comment = None
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = persist
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = None
    cred.UserName = username
    if not _advapi32.CredWriteW(ctypes.byref(cred), 0):
        err = ctypes.get_last_error()
        raise OSError(err, f"CredWriteW failed (err={err})")


def _cred_delete_single(target: str) -> bool:
    if _advapi32.CredDeleteW(target, CRED_TYPE_GENERIC, 0):
        return True
    err = ctypes.get_last_error()
    if err == 1168:  # ERROR_NOT_FOUND
        return False
    raise OSError(err, f"CredDeleteW failed (err={err})")


def _resolve_cred_write_target(blob: bytes) -> tuple[str, str]:
    """Pick gemini:antigravity-unified when active or indicated by blob, else legacy gemini:antigravity."""
    if _cred_read_single(CRED_TARGET_UNIFIED) is not None:
        return (CRED_TARGET_UNIFIED, CRED_USERNAME_UNIFIED)
    try:
        obj = json.loads(blob.decode("utf-8"))
        if isinstance(obj, dict) and obj.get("unified") is True:
            return (CRED_TARGET_UNIFIED, CRED_USERNAME_UNIFIED)
    except Exception:
        pass
    return (CRED_TARGET, CRED_USERNAME)


def read_credential(target: str | None = None) -> bytes | None:
    if target is not None:
        return _cred_read_single(target)
    # Antigravity 2.43+ uses gemini:antigravity-unified; fall back to legacy gemini:antigravity.
    unified = _cred_read_single(CRED_TARGET_UNIFIED)
    if unified is not None:
        return unified
    return _cred_read_single(CRED_TARGET)


def write_credential(
    blob: bytes,
    target: str | None = None,
    username: str | None = None,
    persist: int = CRED_PERSIST_LOCAL_MACHINE,
) -> None:
    if not blob:
        raise ValueError("Refusing to write empty credential blob")
    if target is not None:
        eff_target = target
        eff_user = username if username is not None else CRED_USERNAME
    else:
        eff_target, auto_user = _resolve_cred_write_target(blob)
        eff_user = username if username is not None else auto_user
    _cred_write_single(blob, eff_target, eff_user, persist)


def delete_credential(target: str | None = None) -> bool:
    if target is not None:
        return _cred_delete_single(target)
    del_unified = _cred_delete_single(CRED_TARGET_UNIFIED)
    del_legacy = _cred_delete_single(CRED_TARGET)
    return bool(del_unified or del_legacy)


def validate_credential_blob(blob: bytes | None) -> tuple[bool, dict[str, Any] | None, str]:
    """Validate Antigravity credential JSON without exposing any secret values."""
    if not blob:
        return False, None, "Пустой файл учётных данных"
    try:
        obj = json.loads(blob.decode("utf-8"))
    except Exception:
        return False, None, "Некорректный формат учётных данных"
    if not isinstance(obj, dict):
        return False, None, "Некорректная структура учётных данных"
    tok = obj.get("token")
    if not isinstance(tok, dict):
        return False, None, "В данных нет блока token"
    rt = tok.get("refresh_token")
    if not isinstance(rt, str) or len(rt.strip()) < 10:
        return False, None, "В данных нет refresh_token"
    return True, obj, ""


def fingerprint_from_cred(obj: dict[str, Any] | None) -> str:
    if not isinstance(obj, dict):
        return ""
    email = obj.get("id_token_email")
    if isinstance(email, str) and email.strip():
        return hash_identifier(email)
    tok = obj.get("token")
    if isinstance(tok, dict):
        rt = tok.get("refresh_token")
        if isinstance(rt, str) and rt.strip():
            return hash_identifier(rt)
    return ""


# ---------------------------------------------------------------------------
# Data Models & Formatting
# ---------------------------------------------------------------------------

def _is_finite_number(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _parse_iso_to_epoch(ts: str | None) -> int | None:
    if not ts or not isinstance(ts, str):
        return None
    s = ts.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return None


def _fraction_to_used_percent(remaining_fraction: Any) -> int | None:
    """Convert remainingFraction [0..1] to used_percent [0..100], or None if invalid/missing."""
    if remaining_fraction is None or isinstance(remaining_fraction, bool):
        return None
    try:
        rem = float(remaining_fraction)
    except (OverflowError, TypeError, ValueError):
        return None
    if not math.isfinite(rem):
        return None
    rem = max(0.0, min(1.0, rem))
    return max(0, min(100, round((1.0 - rem) * 100.0)))


@dataclass
class LimitWindow:
    used_percent: int
    window_kind: str  # "5h" or "weekly"
    resets_at: int | None = None
    cached: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "used_percent": max(0, min(100, int(self.used_percent))),
            "window_kind": self.window_kind,
            "resets_at": int(self.resets_at) if self.resets_at is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Any, cached: bool = True) -> LimitWindow | None:
        if not isinstance(data, dict):
            return None
        raw_used = data.get("used_percent")
        if not _is_finite_number(raw_used):
            return None
        used = max(0, min(100, int(round(float(raw_used)))))
        kind = str(data.get("window_kind") or "5h")
        if kind not in ("5h", "weekly"):
            kind = "5h"
        ra = data.get("resets_at")
        resets_at = int(ra) if _is_finite_number(ra) else None
        return cls(used_percent=used, window_kind=kind, resets_at=resets_at, cached=cached)


@dataclass
class SlotStatus:
    slot_id: int
    label: str
    signed_in: bool = False
    is_active: bool = False
    plan_type: str = ""
    gemini_5h: LimitWindow | None = None
    gemini_weekly: LimitWindow | None = None
    claude_5h: LimitWindow | None = None
    claude_weekly: LimitWindow | None = None
    account_fingerprint: str = ""
    updated_at: float | None = None
    source: str = ""  # "ls", "cloud", "cache", ""
    error: str = ""
    note: str = ""
    loading: bool = False
    logging_in: bool = False
    duplicate_of: int | None = None

    @property
    def has_any_window(self) -> bool:
        return any(w is not None for w in (self.gemini_5h, self.gemini_weekly, self.claude_5h, self.claude_weekly))

    @property
    def state(self) -> str:
        if self.logging_in:
            return "logging_in"
        if not self.signed_in:
            return "empty"
        if self.error and not self.has_any_window:
            return "error"
        if not self.has_any_window:
            return "unknown"
        vals = [w.used_percent for w in (self.gemini_5h, self.gemini_weekly) if w is not None]
        if not vals:
            vals = [w.used_percent for w in (self.claude_5h, self.claude_weekly) if w is not None]
        worst = max(vals) if vals else 0
        if worst >= 100:
            return "exhausted"
        if worst >= 80:
            return "warn"
        return "free"


def format_plan_label(plan: str) -> str:
    raw = (plan or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if "ultra" in low:
        return "Ultra"
    if "pro" in low:
        return "Pro"
    if "free" in low:
        return "Free"
    if "enterprise" in low:
        return "Enterprise"
    if "team" in low or "business" in low:
        return "Team"
    return raw[:14]


def format_updated_time(ts: float | None) -> str:
    if not ts or not _is_finite_number(ts):
        return ""
    try:
        return datetime.fromtimestamp(float(ts), tz=GMT5_TZ).strftime("%H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


def format_reset_eta(resets_at: int | None, now: float | None = None, lang: str = DEFAULT_LANGUAGE) -> str:
    if resets_at is None or not _is_finite_number(resets_at):
        return ""
    is_en = normalize_language(lang) == "en"
    cur = time.time() if now is None else float(now)
    diff = int(resets_at - cur)
    if diff <= 0:
        return "resets now" if is_en else "сброс сейчас"
    if diff < 60:
        return f"resets {diff}s" if is_en else f"сброс {diff}с"
    mins = diff // 60
    if mins < 60:
        return f"resets {mins}m" if is_en else f"сброс {mins} мин"
    hours = mins // 60
    rem_mins = mins % 60
    if hours < 24:
        if is_en:
            return f"resets {hours}h {rem_mins}m" if rem_mins else f"resets {hours}h"
        return f"сброс {hours}ч {rem_mins}м" if rem_mins else f"сброс {hours}ч"
    days = hours // 24
    rem_hours = hours % 24
    if is_en:
        return f"resets {days}d {rem_hours}h" if rem_hours else f"resets {days}d"
    return f"сброс {days}д {rem_hours}ч" if rem_hours else f"сброс {days}д"


def compute_summary(statuses: list[SlotStatus], display_mode: str = "remaining") -> dict[str, Any]:
    signed = [s for s in statuses if s.signed_in]
    free_count = sum(1 for s in signed if s.state == "free")
    warn_count = sum(1 for s in signed if s.state == "warn")
    exhausted_count = sum(1 for s in signed if s.state == "exhausted")
    active = next((s for s in statuses if s.is_active and s.signed_in), None)
    active_pct: int | None = None
    active_state = "empty"
    if active is not None:
        active_state = active.state
        win = active.gemini_5h or active.gemini_weekly or active.claude_5h or active.claude_weekly
        if win is not None:
            active_pct = (100 - win.used_percent) if display_mode == "remaining" else win.used_percent
    if not signed:
        badge_state = "empty"
    elif active_state in ("free", "warn", "exhausted", "error", "logging_in"):
        badge_state = active_state
    elif free_count > 0:
        badge_state = "free"
    elif warn_count > 0:
        badge_state = "warn"
    elif exhausted_count > 0:
        badge_state = "exhausted"
    else:
        badge_state = "unknown"
    return {
        "signed_count": len(signed),
        "free_count": free_count,
        "warn_count": warn_count,
        "exhausted_count": exhausted_count,
        "active_pct": active_pct,
        "badge_state": badge_state,
    }


def apply_duplicate_markers(statuses: list[SlotStatus]) -> None:
    seen: dict[str, int] = {}
    for st in sorted(statuses, key=lambda x: x.slot_id):
        st.duplicate_of = None
        if st.signed_in and st.account_fingerprint and _FP_HEX_RE.match(st.account_fingerprint):
            if st.account_fingerprint in seen:
                st.duplicate_of = seen[st.account_fingerprint]
            else:
                seen[st.account_fingerprint] = st.slot_id


# ---------------------------------------------------------------------------
# Quota Parsers
# ---------------------------------------------------------------------------

def parse_ls_quota_summary(data: Any) -> dict[str, LimitWindow | None]:
    result: dict[str, LimitWindow | None] = {
        "gemini_5h": None,
        "gemini_weekly": None,
        "claude_5h": None,
        "claude_weekly": None,
    }
    if not isinstance(data, dict):
        return result
    resp = data.get("response") if isinstance(data.get("response"), dict) else data
    groups = resp.get("groups")
    if not isinstance(groups, list):
        return result
    for grp in groups:
        if not isinstance(grp, dict):
            continue
        buckets = grp.get("buckets")
        if not isinstance(buckets, list):
            continue
        for b in buckets:
            if not isinstance(b, dict):
                continue
            used = _fraction_to_used_percent(b.get("remainingFraction"))
            if used is None:
                continue
            bid = str(b.get("bucketId") or "").lower()
            window_kind = str(b.get("window") or "").lower()
            resets_at = _parse_iso_to_epoch(b.get("resetTime"))
            if bid == "gemini-5h":
                result["gemini_5h"] = LimitWindow(used_percent=used, window_kind="5h", resets_at=resets_at, cached=False)
            elif bid == "gemini-weekly":
                result["gemini_weekly"] = LimitWindow(used_percent=used, window_kind="weekly", resets_at=resets_at, cached=False)
            elif bid == "3p-5h":
                result["claude_5h"] = LimitWindow(used_percent=used, window_kind="5h", resets_at=resets_at, cached=False)
            elif bid == "3p-weekly":
                result["claude_weekly"] = LimitWindow(used_percent=used, window_kind="weekly", resets_at=resets_at, cached=False)
            elif "gemini" in str(grp.get("displayName") or "").lower():
                key = "gemini_weekly" if window_kind == "weekly" else "gemini_5h"
                if result[key] is None:
                    result[key] = LimitWindow(
                        used_percent=used,
                        window_kind="weekly" if key.endswith("weekly") else "5h",
                        resets_at=resets_at,
                        cached=False,
                    )
            elif "claude" in str(grp.get("displayName") or "").lower() or "gpt" in str(grp.get("displayName") or "").lower():
                key = "claude_weekly" if window_kind == "weekly" else "claude_5h"
                if result[key] is None:
                    result[key] = LimitWindow(
                        used_percent=used,
                        window_kind="weekly" if key.endswith("weekly") else "5h",
                        resets_at=resets_at,
                        cached=False,
                    )
    return result


def parse_available_models_quota(
    models_data: Any,
    cached_fallback: dict[str, LimitWindow | None] | None = None,
) -> dict[str, LimitWindow | None]:
    """Extract worst 5h quota per model family from v1internal:fetchAvailableModels."""
    result: dict[str, LimitWindow | None] = {
        "gemini_5h": None,
        "gemini_weekly": None,
        "claude_5h": None,
        "claude_weekly": None,
    }
    models = models_data.get("models") if isinstance(models_data, dict) else None
    if isinstance(models, dict):
        for raw_id, meta in models.items():
            if not isinstance(meta, dict):
                continue
            qi = meta.get("quotaInfo")
            if not isinstance(qi, dict):
                continue
            used = _fraction_to_used_percent(qi.get("remainingFraction"))
            if used is None:
                continue
            model_id = str(raw_id or "").lower()
            resets_at = _parse_iso_to_epoch(qi.get("resetTime"))
            win = LimitWindow(used_percent=used, window_kind="5h", resets_at=resets_at, cached=False)
            if model_id.startswith("gemini-") and "image" not in model_id:
                cur = result["gemini_5h"]
                if cur is None or win.used_percent > cur.used_percent or (
                    win.used_percent == cur.used_percent and cur.resets_at is None and win.resets_at is not None
                ):
                    result["gemini_5h"] = win
            elif model_id.startswith("claude-"):
                cur = result["claude_5h"]
                if cur is None or win.used_percent > cur.used_percent or (
                    win.used_percent == cur.used_percent and cur.resets_at is None and win.resets_at is not None
                ):
                    result["claude_5h"] = win
    if cached_fallback:
        for k in ("gemini_5h", "gemini_weekly", "claude_5h", "claude_weekly"):
            if result[k] is None and cached_fallback.get(k) is not None:
                c = cached_fallback[k]
                if c is not None:
                    result[k] = LimitWindow(
                        used_percent=c.used_percent,
                        window_kind=c.window_kind,
                        resets_at=c.resets_at,
                        cached=True,
                    )
    return result


def parse_cloud_quota(
    buckets_data: Any,
    summary_data: Any = None,
    cached_fallback: dict[str, LimitWindow | None] | None = None,
) -> dict[str, LimitWindow | None]:
    result = parse_ls_quota_summary(summary_data) if summary_data else {
        "gemini_5h": None,
        "gemini_weekly": None,
        "claude_5h": None,
        "claude_weekly": None,
    }
    buckets = buckets_data.get("buckets") if isinstance(buckets_data, dict) else None
    if isinstance(buckets, list):
        gemini_worst: LimitWindow | None = None
        claude_worst: LimitWindow | None = None
        for b in buckets:
            if not isinstance(b, dict):
                continue
            model_id = str(b.get("modelId") or "").lower()
            used = _fraction_to_used_percent(b.get("remainingFraction"))
            if used is None:
                continue
            resets_at = _parse_iso_to_epoch(b.get("resetTime"))
            win = LimitWindow(used_percent=used, window_kind="5h", resets_at=resets_at, cached=False)
            if model_id.startswith("gemini-") and "flash-image" not in model_id:
                if gemini_worst is None or win.used_percent > gemini_worst.used_percent:
                    gemini_worst = win
            elif model_id.startswith("claude-"):
                if claude_worst is None or win.used_percent > claude_worst.used_percent:
                    claude_worst = win
        if result["gemini_5h"] is None and gemini_worst is not None:
            result["gemini_5h"] = gemini_worst
        if result["claude_5h"] is None and claude_worst is not None:
            result["claude_5h"] = claude_worst

    if cached_fallback:
        for k in ("gemini_5h", "gemini_weekly", "claude_5h", "claude_weekly"):
            if result[k] is None and cached_fallback.get(k) is not None:
                c = cached_fallback[k]
                if c is not None:
                    result[k] = LimitWindow(
                        used_percent=c.used_percent,
                        window_kind=c.window_kind,
                        resets_at=c.resets_at,
                        cached=True,
                    )
    return result


# ---------------------------------------------------------------------------
# Atomic JSON / Binary Storage & SlotStore
# ---------------------------------------------------------------------------

def _atomic_write_bytes(path: str, data: bytes) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def _atomic_write_json(path: str, obj: dict[str, Any]) -> None:
    raw = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write_bytes(path, raw)


def _default_metadata() -> dict[str, Any]:
    return {
        "version": 1,
        "active_slot": 1,
        "ui": {
            "x_offset_from_right": DEFAULT_X_OFFSET_FROM_RIGHT,
            "y_offset_from_top": DEFAULT_Y_OFFSET_FROM_TOP,
            "display_mode": "remaining",
            "language": DEFAULT_LANGUAGE,
        },
        "slots": [
            {
                "id": i,
                "label": DEFAULT_LABELS[i - 1],
                "fingerprint": "",
                "plan_type": "",
                "updated_at": None,
                "cached_quotas": {},
            }
            for i in range(1, MAX_SLOTS + 1)
        ],
    }


def clear_token_cache(fingerprint: str | None = None) -> None:
    with _TOKEN_CACHE_LOCK:
        if fingerprint is None:
            _TOKEN_CACHE.clear()
            _PLAN_CACHE.clear()
        else:
            _TOKEN_CACHE.pop(fingerprint, None)
            _PLAN_CACHE.pop(fingerprint, None)


class SlotStore:
    """DPAPI-encrypted 5-slot Antigravity credential store outside the git repository."""

    def __init__(
        self,
        slots_root: str | None = None,
        protect_fn: Callable[[bytes], bytes] = dpapi_protect,
        unprotect_fn: Callable[[bytes], bytes] = dpapi_unprotect,
        cred_read_fn: Callable[[], bytes | None] = read_credential,
        cred_write_fn: Callable[[bytes], None] = write_credential,
        cred_delete_fn: Callable[[], bool] = delete_credential,
    ) -> None:
        self.slots_root = slots_root or default_slots_root()
        self._protect = protect_fn
        self._unprotect = unprotect_fn
        self._cred_read = cred_read_fn
        self._cred_write = cred_write_fn
        self._cred_delete = cred_delete_fn
        self._lock = threading.RLock()
        self._recovery_blocked = False
        self._slot_generations: dict[int, int] = {i: 0 for i in range(1, MAX_SLOTS + 1)}
        os.makedirs(self.slots_root, exist_ok=True)
        self._meta = self._load_metadata()

    @property
    def meta_path(self) -> str:
        return os.path.join(self.slots_root, "slots.json")

    @property
    def backup_path(self) -> str:
        return os.path.join(self.slots_root, "last_active_backup.dpapi")

    @property
    def oauth_client_path(self) -> str:
        return os.path.join(self.slots_root, "oauth_client.json")

    @property
    def oauth_client_unified_path(self) -> str:
        return os.path.join(self.slots_root, "oauth_client_unified.json")

    @property
    def switch_lock_path(self) -> str:
        return os.path.join(self.slots_root, "switch.lock")

    @property
    def shutdown_flag_path(self) -> str:
        return os.path.join(self.slots_root, "overlay.shutdown")

    def slot_dir(self, slot_id: int) -> str:
        if not (isinstance(slot_id, int) and not isinstance(slot_id, bool) and 1 <= slot_id <= MAX_SLOTS):
            raise ValueError(f"Invalid slot_id: {slot_id}")
        return os.path.join(self.slots_root, f"slot-{slot_id}")

    def slot_cred_path(self, slot_id: int) -> str:
        return os.path.join(self.slot_dir(slot_id), "credential.dpapi")

    def get_slot_generation(self, slot_id: int) -> int:
        with self._lock:
            return int(self._slot_generations.get(slot_id, 0))

    @property
    def pending_tx_path(self) -> str:
        return os.path.join(self.slots_root, "pending_tx.json")

    def is_recovery_blocked(self) -> bool:
        return bool(self._recovery_blocked) or os.path.isfile(self.pending_tx_path)

    def _assert_writable(self) -> None:
        if self.is_recovery_blocked():
            raise RuntimeError("Требуется восстановление незавершённой операции (pending_tx.json)")

    def _recover_pending_tx(self) -> None:
        """
        Fail-closed crash recovery for pending_tx.json.
        - Matches exact encrypted payload SHA-256 (never account fingerprint alone).
        - On ANY read/decrypt/write failure or corrupt marker, preserves pending_tx.json
          and sets self._recovery_blocked=True so later mutations cannot overwrite it.
        """
        tx_path = self.pending_tx_path
        if not os.path.isfile(tx_path):
            return
        try:
            with open(tx_path, "r", encoding="utf-8") as f:
                tx = json.load(f)
            if not isinstance(tx, dict):
                self._recovery_blocked = True
                return
            sid = tx.get("slot_id")
            op = tx.get("op")
            next_meta = tx.get("next_meta")
            if not (isinstance(sid, int) and not isinstance(sid, bool) and 1 <= sid <= MAX_SLOTS) or not isinstance(next_meta, dict):
                self._recovery_blocked = True
                return
            cred_path = self.slot_cred_path(sid)
            if op == "save":
                new_enc_sha = str(tx.get("new_enc_sha256") or "")
                new_plain_sha = str(tx.get("new_plain_sha256") or "")
                if not new_enc_sha:
                    self._recovery_blocked = True
                    return
                if not os.path.isfile(cred_path):
                    prev_enc_sha = str(tx.get("prev_enc_sha256") or "")
                    if prev_enc_sha:
                        # A previous blob existed before this tx; missing file is unexpected loss!
                        self._recovery_blocked = True
                        return
                    # Brand-new slot blob was never written -> prior slots.json matches disk cleanly
                    os.remove(tx_path)
                    return
                with open(cred_path, "rb") as f:
                    raw_enc = f.read()
                disk_enc_sha = hashlib.sha256(raw_enc).hexdigest()
                # Also verify decryptability before clearing the journal
                plain = self._unprotect(raw_enc)
                disk_plain_sha = hashlib.sha256(plain).hexdigest()
                if disk_enc_sha == new_enc_sha and (not new_plain_sha or disk_plain_sha == new_plain_sha):
                    _atomic_write_json(self.meta_path, next_meta)
                    os.remove(tx_path)
                    return
                prev_enc_sha = str(tx.get("prev_enc_sha256") or "")
                if prev_enc_sha and disk_enc_sha == prev_enc_sha:
                    # Crash occurred BEFORE replacing cred_path -> prior slots.json is intact
                    os.remove(tx_path)
                    return
                # Unknown state on disk: block further mutations and keep journal intact
                self._recovery_blocked = True
                return
            if op == "clear":
                if not os.path.isfile(cred_path):
                    _atomic_write_json(self.meta_path, next_meta)
                    os.remove(tx_path)
                    return
                prev_enc_sha = str(tx.get("prev_enc_sha256") or "")
                if prev_enc_sha:
                    with open(cred_path, "rb") as f:
                        disk_enc_sha = hashlib.sha256(f.read()).hexdigest()
                    if disk_enc_sha == prev_enc_sha:
                        os.remove(tx_path)
                        return
                self._recovery_blocked = True
                return
            self._recovery_blocked = True
        except Exception:
            # Transient DPAPI/IO error: preserve pending_tx.json and block mutations
            self._recovery_blocked = True

    def _load_metadata(self) -> dict[str, Any]:
        self._recover_pending_tx()
        has_any_blob = any(os.path.isfile(self.slot_cred_path(i)) for i in range(1, MAX_SLOTS + 1))
        if not os.path.isfile(self.meta_path):
            merged = _default_metadata()
            if has_any_blob:
                merged["active_slot"] = 0
            return merged
        try:
            with open(self.meta_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                merged = _default_metadata()
                if has_any_blob:
                    merged["active_slot"] = 0
                return merged
        except Exception:
            merged = _default_metadata()
            if has_any_blob:
                merged["active_slot"] = 0
            return merged
        merged = _default_metadata()
        act = data.get("active_slot")
        if isinstance(act, int) and not isinstance(act, bool) and 0 <= act <= MAX_SLOTS:
            merged["active_slot"] = act
        ui = data.get("ui")
        if isinstance(ui, dict):
            xr = ui.get("x_offset_from_right")
            yt = ui.get("y_offset_from_top")
            dm = ui.get("display_mode")
            xr_ok = isinstance(xr, int) and not isinstance(xr, bool)
            yt_ok = isinstance(yt, int) and not isinstance(yt, bool)
            if not (xr_ok and yt_ok and (xr, yt) in _LEGACY_DEFAULT_BADGE_POSITIONS):
                if xr_ok and 40 <= xr <= 2000:
                    merged["ui"]["x_offset_from_right"] = xr
                if yt_ok and 0 <= yt <= 600:
                    merged["ui"]["y_offset_from_top"] = yt
            if dm in ("remaining", "used"):
                merged["ui"]["display_mode"] = dm
            merged["ui"]["language"] = normalize_language(str(ui.get("language") or DEFAULT_LANGUAGE))
        raw_slots = data.get("slots")
        if isinstance(raw_slots, list):
            by_id = {s["id"]: s for s in merged["slots"]}
            for item in raw_slots:
                if not isinstance(item, dict):
                    continue
                sid = item.get("id")
                if not (isinstance(sid, int) and not isinstance(sid, bool) and sid in by_id):
                    continue
                lbl = sanitize_text(str(item.get("label") or by_id[sid]["label"]), 40)
                fp = str(item.get("fingerprint") or "").lower()
                if fp and not _FP_HEX_RE.match(fp):
                    fp = ""
                plan = sanitize_text(str(item.get("plan_type") or ""), 28)
                upd = item.get("updated_at")
                upd_val = float(upd) if _is_finite_number(upd) else None
                cq_raw = item.get("cached_quotas")
                cq: dict[str, Any] = {}
                if isinstance(cq_raw, dict):
                    for k in ("gemini_5h", "gemini_weekly", "claude_5h", "claude_weekly"):
                        w = LimitWindow.from_dict(cq_raw.get(k), cached=True)
                        if w is not None:
                            cq[k] = w.to_dict()
                by_id[sid].update(
                    {
                        "label": lbl or DEFAULT_LABELS[sid - 1],
                        "fingerprint": fp,
                        "plan_type": plan,
                        "updated_at": upd_val,
                        "cached_quotas": cq,
                    }
                )
        return merged

    def _save_metadata(self) -> None:
        _atomic_write_json(self.meta_path, self._meta)

    def _slot_meta(self, slot_id: int) -> dict[str, Any]:
        for s in self._meta["slots"]:
            if s["id"] == slot_id:
                return s
        raise ValueError(f"Unknown slot_id: {slot_id}")

    def get_slots(self) -> list[dict[str, Any]]:
        with self._lock:
            return [copy.deepcopy(s) for s in self._meta["slots"]]

    def get_active_slot(self) -> int:
        with self._lock:
            return int(self._meta["active_slot"])

    def set_active_slot(self, slot_id: int) -> None:
        if not (isinstance(slot_id, int) and not isinstance(slot_id, bool) and 0 <= slot_id <= MAX_SLOTS):
            raise ValueError(f"Invalid slot_id: {slot_id}")
        with self._lock:
            self._assert_writable()
            prev = self._meta["active_slot"]
            self._meta["active_slot"] = slot_id
            try:
                self._save_metadata()
            except Exception:
                self._meta["active_slot"] = prev
                raise

    def get_ui_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._meta["ui"])

    def update_ui_config(self, **kwargs: Any) -> None:
        with self._lock:
            self._assert_writable()
            prev = copy.deepcopy(self._meta)
            ui = self._meta["ui"]
            if "x_offset_from_right" in kwargs:
                ui["x_offset_from_right"] = max(40, min(2000, int(kwargs["x_offset_from_right"])))
            if "y_offset_from_top" in kwargs:
                ui["y_offset_from_top"] = max(0, min(600, int(kwargs["y_offset_from_top"])))
            if "display_mode" in kwargs and kwargs["display_mode"] in ("remaining", "used"):
                ui["display_mode"] = kwargs["display_mode"]
            if "language" in kwargs:
                ui["language"] = normalize_language(str(kwargs["language"]))
            try:
                self._save_metadata()
            except Exception:
                self._meta = prev
                raise

    def rename_slot(self, slot_id: int, new_label: str) -> str:
        clean = sanitize_text(new_label, 40)
        if not clean:
            clean = DEFAULT_LABELS[slot_id - 1]
        with self._lock:
            self._assert_writable()
            prev = copy.deepcopy(self._meta)
            self._slot_meta(slot_id)["label"] = clean
            try:
                self._save_metadata()
            except Exception:
                self._meta = prev
                raise
        return clean

    def has_slot_auth(self, slot_id: int) -> bool:
        return os.path.isfile(self.slot_cred_path(slot_id))

    def _write_meta_dict(self, meta_dict: dict[str, Any]) -> None:
        # Delegate to _save_metadata so tests patching _save_metadata intercept cleanly
        prev = self._meta
        self._meta = meta_dict
        try:
            self._save_metadata()
        except BaseException:
            self._meta = prev
            raise

    def save_slot_blob(self, slot_id: int, plaintext_blob: bytes, *, set_active: bool = False) -> str:
        """
        Fail-closed crash-consistent journaled commit for encrypted credential blob + metadata.
        - Refuses to proceed if pending_tx.json already exists (unresolved recovery).
        - Refuses to touch cred_path if pending_tx.json cannot be written.
        - Tracks exact SHA-256 of encrypted & plaintext payloads (never fingerprint alone).
        - Keeps pending_tx.json on disk and blocks further writes if rollback fails.
        """
        ok, obj, err = validate_credential_blob(plaintext_blob)
        if not ok or obj is None:
            raise ValueError(err)
        fp = fingerprint_from_cred(obj)
        enc = self._protect(plaintext_blob)
        new_enc_sha = hashlib.sha256(enc).hexdigest()
        new_plain_sha = hashlib.sha256(plaintext_blob).hexdigest()
        cred_path = self.slot_cred_path(slot_id)
        with self._lock:
            self._assert_writable()
            next_meta = copy.deepcopy(self._meta)
            next_slot = next(s for s in next_meta["slots"] if s["id"] == slot_id)
            old_fp = next_slot.get("fingerprint") or ""
            if old_fp and old_fp != fp:
                next_slot["cached_quotas"] = {}
                next_slot["plan_type"] = ""
                next_slot["updated_at"] = None
            next_slot["fingerprint"] = fp
            if set_active:
                next_meta["active_slot"] = slot_id

            prev_blob: bytes | None = None
            prev_enc_sha = ""
            if os.path.isfile(cred_path):
                with open(cred_path, "rb") as f:
                    prev_blob = f.read()
                prev_enc_sha = hashlib.sha256(prev_blob).hexdigest()

            # Mandatory journal write — propagate failure BEFORE mutating cred_path
            _atomic_write_json(
                self.pending_tx_path,
                {
                    "op": "save",
                    "slot_id": slot_id,
                    "new_fp": fp,
                    "new_enc_sha256": new_enc_sha,
                    "new_plain_sha256": new_plain_sha,
                    "prev_enc_sha256": prev_enc_sha,
                    "next_meta": next_meta,
                },
            )

            try:
                _atomic_write_bytes(cred_path, enc)
            except Exception:
                try:
                    os.remove(self.pending_tx_path)
                except OSError:
                    self._recovery_blocked = True
                raise

            try:
                self._write_meta_dict(next_meta)
            except Exception:
                rollback_ok = False
                try:
                    if prev_blob is not None:
                        _atomic_write_bytes(cred_path, prev_blob)
                    elif os.path.isfile(cred_path):
                        os.remove(cred_path)
                    rollback_ok = True
                except OSError:
                    rollback_ok = False
                if rollback_ok:
                    try:
                        os.remove(self.pending_tx_path)
                    except OSError:
                        self._recovery_blocked = True
                else:
                    # Keep pending_tx.json intact so restart knows recovery is still required
                    self._recovery_blocked = True
                raise

            try:
                os.remove(self.pending_tx_path)
            except OSError:
                self._recovery_blocked = True
            if old_fp and old_fp != fp:
                clear_token_cache(old_fp)
            self._slot_generations[slot_id] = self._slot_generations.get(slot_id, 0) + 1
        return fp

    def commit_login_slot(self, slot_id: int, plaintext_blob: bytes) -> str:
        """Atomically save a newly signed-in slot credential and set active_slot=slot_id in one journaled tx."""
        return self.save_slot_blob(slot_id, plaintext_blob, set_active=True)

    def commit_rotated_refresh_token(
        self,
        slot_id: int,
        *,
        expected_fp: str,
        expected_gen: int,
        new_rt: str,
    ) -> int | None:
        """
        Persist a rotated refresh token ONLY if the slot has not been cleared or replaced.
        Returns the new slot generation atomically on commit, or None if skipped.
        """
        if not new_rt or len(new_rt.strip()) < 10:
            return None
        with self._lock:
            if not self.has_slot_auth(slot_id):
                return None
            if self._slot_generations.get(slot_id, 0) != expected_gen:
                return None
            meta = self._slot_meta(slot_id)
            if (meta.get("fingerprint") or "") != expected_fp:
                return None
            blob = self.load_slot_blob(slot_id)
            ok, obj, _err = validate_credential_blob(blob)
            if not ok or obj is None:
                return None
            obj["token"]["refresh_token"] = new_rt.strip()
            self.save_slot_blob(slot_id, json.dumps(obj).encode("utf-8"))
            return int(self._slot_generations.get(slot_id, 0))

    def load_slot_blob(self, slot_id: int) -> bytes | None:
        path = self.slot_cred_path(slot_id)
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as f:
            enc = f.read()
        return self._unprotect(enc)

    def clear_slot(self, slot_id: int) -> None:
        with self._lock:
            self._assert_writable()
            if slot_id == self._meta["active_slot"]:
                raise ValueError("Нельзя очистить активный слот")
            path = self.slot_cred_path(slot_id)
            next_meta = copy.deepcopy(self._meta)
            next_slot = next(s for s in next_meta["slots"] if s["id"] == slot_id)
            old_fp = next_slot.get("fingerprint") or ""
            next_slot["fingerprint"] = ""
            next_slot["plan_type"] = ""
            next_slot["updated_at"] = None
            next_slot["cached_quotas"] = {}

            prev_blob: bytes | None = None
            prev_enc_sha = ""
            if os.path.isfile(path):
                with open(path, "rb") as f:
                    prev_blob = f.read()
                prev_enc_sha = hashlib.sha256(prev_blob).hexdigest()

            # Mandatory journal write — propagate failure BEFORE deleting cred_path
            _atomic_write_json(
                self.pending_tx_path,
                {
                    "op": "clear",
                    "slot_id": slot_id,
                    "prev_enc_sha256": prev_enc_sha,
                    "next_meta": next_meta,
                },
            )

            if os.path.isfile(path):
                try:
                    os.remove(path)
                except Exception:
                    try:
                        os.remove(self.pending_tx_path)
                    except OSError:
                        self._recovery_blocked = True
                    raise

            try:
                self._write_meta_dict(next_meta)
            except Exception:
                rollback_ok = False
                try:
                    if prev_blob is not None:
                        _atomic_write_bytes(path, prev_blob)
                    rollback_ok = True
                except OSError:
                    rollback_ok = False
                if rollback_ok:
                    try:
                        os.remove(self.pending_tx_path)
                    except OSError:
                        self._recovery_blocked = True
                else:
                    self._recovery_blocked = True
                raise

            try:
                os.remove(self.pending_tx_path)
            except OSError:
                self._recovery_blocked = True
            if old_fp:
                clear_token_cache(old_fp)
            self._slot_generations[slot_id] = self._slot_generations.get(slot_id, 0) + 1

    def save_cached_quotas(
        self,
        slot_id: int,
        windows: dict[str, LimitWindow | None],
        plan_type: str = "",
        updated_at: float | None = None,
        *,
        expected_fp: str | None = None,
        expected_gen: int | None = None,
    ) -> bool:
        with self._lock:
            if self.is_recovery_blocked():
                return False
            if expected_gen is not None and self._slot_generations.get(slot_id, 0) != expected_gen:
                return False
            meta = self._slot_meta(slot_id)
            if expected_fp is not None and (meta.get("fingerprint") or "") != expected_fp:
                return False
            prev_meta = copy.deepcopy(self._meta)
            cq = dict(meta.get("cached_quotas") or {})
            for k in ("gemini_5h", "gemini_weekly", "claude_5h", "claude_weekly"):
                w = windows.get(k)
                if w is not None and not w.cached:
                    cq[k] = w.to_dict()
            meta["cached_quotas"] = cq
            if plan_type:
                meta["plan_type"] = sanitize_text(plan_type, 28)
            if updated_at is not None and _is_finite_number(updated_at):
                meta["updated_at"] = float(updated_at)
            try:
                self._save_metadata()
            except Exception:
                self._meta = prev_meta
                raise
            return True

    def load_cached_windows(self, slot_id: int) -> dict[str, LimitWindow | None]:
        with self._lock:
            cq = self._slot_meta(slot_id).get("cached_quotas") or {}
            return {
                k: LimitWindow.from_dict(cq.get(k), cached=True)
                for k in ("gemini_5h", "gemini_weekly", "claude_5h", "claude_weekly")
            }

    @staticmethod
    def _read_oauth_client_file(path: str) -> tuple[str, str] | None:
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            cid = str(data.get("client_id") or "").strip()
            csec = str(data.get("client_secret") or "").strip()
            if cid and csec:
                return (cid, csec)
        except Exception:
            pass
        return None

    def get_oauth_client_config(self) -> tuple[str, str] | None:
        return self._read_oauth_client_file(self.oauth_client_path)

    def get_oauth_client_unified_config(self) -> tuple[str, str] | None:
        return self._read_oauth_client_file(self.oauth_client_unified_path)

    def get_oauth_client_for_cred(self, cred_obj: dict[str, Any] | None) -> tuple[str, str] | None:
        if isinstance(cred_obj, dict) and cred_obj.get("unified"):
            return self.get_oauth_client_unified_config()
        return self.get_oauth_client_config()

    def read_live_credential(self) -> bytes | None:
        return self._cred_read()

    def inspect_live_credential(self) -> tuple[str, bytes | None, dict[str, Any] | None]:
        """Return (status, raw_blob, parsed_obj) where status is 'ok'|'missing'|'corrupt'|'error'."""
        try:
            live = self._cred_read()
        except Exception:
            return ("error", None, None)
        if live is None:
            return ("missing", None, None)
        ok, obj, _err = validate_credential_blob(live)
        if not ok or obj is None:
            return ("corrupt", live, None)
        return ("ok", live, obj)

    def write_live_credential(self, blob: bytes) -> None:
        self._assert_writable()
        ok, _obj, err = validate_credential_blob(blob)
        if not ok:
            raise ValueError(err)
        self._cred_write(blob)

    def write_slot_to_live_atomic(self, slot_id: int) -> tuple[bytes, int]:
        """
        Atomically read target slot's latest credential blob & generation and write it to live
        while holding self._lock so no concurrent refresh rotation can slip in between.
        """
        with self._lock:
            self._assert_writable()
            for _ in range(4):
                gen_before = self._slot_generations.get(slot_id, 0)
                blob = self.load_slot_blob(slot_id)
                gen_after = self._slot_generations.get(slot_id, 0)
                if gen_after != gen_before:
                    continue
                ok, _obj, err = validate_credential_blob(blob)
                if not ok or blob is None:
                    raise ValueError(err or "Целевой слот пуст или повреждён")
                self._cred_write(blob)
                return (blob, gen_after)
            raise RuntimeError("Слот постоянно изменяется — повторите переключение")

    def delete_live_credential(self) -> bool:
        self._assert_writable()
        return self._cred_delete()

    def backup_live_credential(self) -> bool:
        """Persist a fresh backup of the current VALID live credential; returns False otherwise."""
        self._assert_writable()
        status, live, _obj = self.inspect_live_credential()
        if status != "ok" or live is None:
            return False
        enc = self._protect(live)
        _atomic_write_bytes(self.backup_path, enc)
        return True

    def capture_transaction_backup(self) -> tuple[str, bytes | None]:
        """
        Capture a fresh per-transaction DPAPI backup of live credential.
        Returns (status, encrypted_snapshot_or_None). Never reuses a prior backup file.
        """
        self._assert_writable()
        status, live, _obj = self.inspect_live_credential()
        if status == "ok" and live is not None:
            enc = self._protect(live)
            _atomic_write_bytes(self.backup_path, enc)
            return ("ok", enc)
        return (status, None)

    def restore_transaction_backup(self, enc_snapshot: bytes | None, orig_status: str) -> bool:
        """Restore strictly the snapshot captured for THIS transaction."""
        self._assert_writable()
        if orig_status == "ok" and enc_snapshot:
            blob = self._unprotect(enc_snapshot)
            ok, _obj, _err = validate_credential_blob(blob)
            if not ok:
                return False
            self._cred_write(blob)
            return True
        if orig_status == "missing":
            try:
                deleted = bool(self._cred_delete())
                if not deleted:
                    return False
                post_status, _live, _obj = self.inspect_live_credential()
                return post_status == "missing"
            except Exception:
                return False
        return False

    def restore_backup_credential(self) -> bool:
        self._assert_writable()
        if not os.path.isfile(self.backup_path):
            return False
        with open(self.backup_path, "rb") as f:
            enc = f.read()
        blob = self._unprotect(enc)
        ok, _obj, _err = validate_credential_blob(blob)
        if not ok:
            return False
        self._cred_write(blob)
        return True

    def import_live_auth_if_needed(self) -> bool:
        """On first run (no slots have auth yet), snapshot active gemini:antigravity into slot 1."""
        if self.is_recovery_blocked():
            return False
        if any(self.has_slot_auth(i) for i in range(1, MAX_SLOTS + 1)):
            self.sync_active_slot_with_live()
            return False
        status, live, _obj = self.inspect_live_credential()
        if status != "ok" or live is None:
            return False
        self.commit_login_slot(1, live)
        log_event("Первый запуск: текущий вход Antigravity сохранён в слот 1")
        return True

    def sync_active_slot_with_live(self) -> None:
        """Keep active_slot accurate; missing/corrupt/error/unknown live sets active_slot=0."""
        self._assert_writable()
        status, live, obj = self.inspect_live_credential()
        if status != "ok" or live is None or obj is None:
            with self._lock:
                self._assert_writable()
                if int(self._meta["active_slot"]) != 0:
                    prev = self._meta["active_slot"]
                    self._meta["active_slot"] = 0
                    try:
                        self._save_metadata()
                    except Exception:
                        self._meta["active_slot"] = prev
                        raise
            return
        live_fp = fingerprint_from_cred(obj)
        if not live_fp:
            return
        with self._lock:
            act = int(self._meta["active_slot"])
            if 1 <= act <= MAX_SLOTS and self._slot_meta(act).get("fingerprint") == live_fp:
                try:
                    self.save_slot_blob(act, live)
                except Exception:
                    pass
                return
            for s in self._meta["slots"]:
                if s.get("fingerprint") == live_fp and self.has_slot_auth(s["id"]):
                    prev = self._meta["active_slot"]
                    self._meta["active_slot"] = s["id"]
                    try:
                        self._save_metadata()
                    except Exception:
                        self._meta["active_slot"] = prev
                        raise
                    return
            # Unknown live account: clear active_slot pointer instead of claiming an unrelated slot is active
            if act != 0:
                prev = self._meta["active_slot"]
                self._meta["active_slot"] = 0
                try:
                    self._save_metadata()
                except Exception:
                    self._meta["active_slot"] = prev
                    raise


# ---------------------------------------------------------------------------
# Exclusive O_EXCL switch.lock coordination with antigravity-relay/start_antigravity.pyw
# ---------------------------------------------------------------------------

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_INVALID_PARAMETER = 87
_STILL_ACTIVE = 259


def _is_pid_dead(pid: int | None) -> bool:
    """Return True only when Windows positively confirms `pid` no longer exists or has exited."""
    if pid is None or isinstance(pid, bool) or int(pid) <= 0:
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel32.OpenProcess.restype = wt.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
        kernel32.GetExitCodeProcess.restype = wt.BOOL
        kernel32.CloseHandle.argtypes = [wt.HANDLE]
        kernel32.CloseHandle.restype = wt.BOOL
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ctypes.get_last_error() == _ERROR_INVALID_PARAMETER
        try:
            exit_code = wt.DWORD(_STILL_ACTIVE)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value != _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def _parse_switch_lock_record(lock_path: str) -> tuple[float | None, str, int | None]:
    with open(lock_path, "r", encoding="utf-8") as f:
        raw = f.read().strip()
    if not raw:
        return os.path.getmtime(lock_path), "", None
    if raw.startswith("{"):
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return None, "", None
        ts = float(parsed["ts"]) if "ts" in parsed else os.path.getmtime(lock_path)
        if not math.isfinite(ts):
            return None, "", None
        owner = str(parsed.get("owner") or "")
        pid_raw = parsed.get("pid")
        pid: int | None = None
        if pid_raw is not None and not isinstance(pid_raw, bool):
            try:
                iv = int(pid_raw)
                if iv > 0:
                    pid = iv
            except (TypeError, ValueError):
                pid = None
        return ts, owner, pid
    ts = float(raw)
    if not math.isfinite(ts):
        return None, "", None
    return ts, "", None


def _parse_switch_lock(lock_path: str) -> tuple[float | None, str]:
    ts, owner, _pid = _parse_switch_lock_record(lock_path)
    return ts, owner


def is_switch_lock_active(lock_path: str, ttl_sec: float = DEFAULT_SWITCH_LOCK_TTL_SEC) -> bool:
    if not os.path.exists(lock_path):
        return False
    try:
        ts, owner, pid = _parse_switch_lock_record(lock_path)
        if ts is None:
            return False
    except FileNotFoundError:
        return False
    except Exception:
        try:
            ts, owner, pid = os.path.getmtime(lock_path), "", None
        except OSError:
            return False
    dead_owner = pid is not None and _is_pid_dead(pid)
    age = time.time() - ts
    # Backward clock jump (age < 0) is treated as active so live locks are never deleted prematurely
    if not dead_owner and age <= ttl_sec:
        return True
    try:
        cur_ts, cur_owner, cur_pid = _parse_switch_lock_record(lock_path)
        if cur_ts == ts and cur_owner == owner and cur_pid == pid:
            os.remove(lock_path)
    except OSError:
        pass
    return False


class SwitchLock:
    """Exclusive cross-process lock using atomic O_CREAT|O_EXCL file creation and owner checks."""

    def __init__(self, lock_path: str, ttl_sec: float = DEFAULT_SWITCH_LOCK_TTL_SEC) -> None:
        self.lock_path = lock_path
        self.ttl_sec = ttl_sec
        self.owner = f"{os.getpid()}:{secrets.token_hex(8)}"
        self._active = False

    def _write_exclusive(self) -> bool:
        payload = json.dumps({"ts": time.time(), "owner": self.owner, "pid": os.getpid()}).encode("utf-8")
        try:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            return True
        except Exception:
            try:
                os.remove(self.lock_path)
            except OSError:
                pass
            raise

    def acquire(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.lock_path)), exist_ok=True)
        for attempt in range(2):
            if self._write_exclusive():
                self._active = True
                return
            if attempt == 0 and not is_switch_lock_active(self.lock_path, ttl_sec=self.ttl_sec):
                # Stale lock was just reaped; retry once exclusively
                continue
            raise RuntimeError("Переключение уже выполняется")
        raise RuntimeError("Переключение уже выполняется")

    def heartbeat(self, retries: int = 5, retry_delay_sec: float = 0.05) -> bool:
        if not self._active:
            return False
        attempts = max(1, int(retries))
        for attempt in range(attempts):
            try:
                _ts, owner = _parse_switch_lock(self.lock_path)
                if owner != self.owner:
                    self._active = False
                    return False
                _atomic_write_json(self.lock_path, {"ts": time.time(), "owner": self.owner, "pid": os.getpid()})
                return True
            except OSError:
                if attempt + 1 < attempts:
                    time.sleep(retry_delay_sec)
                    continue
                self._active = False
                return False
            except Exception:
                self._active = False
                return False
        self._active = False
        return False

    def release(self) -> None:
        if not self._active:
            return
        self._active = False
        try:
            if os.path.exists(self.lock_path):
                _ts, owner = _parse_switch_lock(self.lock_path)
                if owner == self.owner:
                    os.remove(self.lock_path)
        except OSError:
            pass

    def __enter__(self) -> SwitchLock:
        self.acquire()
        return self

    def __exit__(self, *_exc) -> None:
        self.release()


# ---------------------------------------------------------------------------
# Quota Querying: Local language_server RPC (Active) + Cloud Code via :8586 (Inactive / Option B)
# ---------------------------------------------------------------------------

class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"Redirect blocked ({code})", headers, fp)


class _StrictLoopbackProxyHandler(urllib.request.BaseHandler):
    """Force every HTTP/HTTPS request through the approved loopback proxy, ignoring NO_PROXY."""

    def __init__(self, proxy_hostport: str) -> None:
        self._proxy_hostport = proxy_hostport

    def http_open(self, req):
        req.set_proxy(self._proxy_hostport, "http")
        return None

    def https_open(self, req):
        req.set_proxy(self._proxy_hostport, "https")
        return None

    # Ensure proxy runs BEFORE HTTPHandler / HTTPSHandler
    handler_order = 100


def _validate_loopback_proxy_url(proxy_url: str) -> tuple[str, int]:
    parsed = urllib.parse.urlparse(proxy_url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "http"
        or host not in ("127.0.0.1", "localhost", "::1")
        or parsed.port != DEFAULT_RELAY_PROXY_PORT
    ):
        raise ValueError(f"Разрешён только утверждённый локальный прокси 127.0.0.1:{DEFAULT_RELAY_PROXY_PORT}")
    return (host, int(parsed.port))


def discover_ls_hubs(
    daemon_dir: str | None = None,
    live_pids: set[int] | None = None,
    *,
    max_age_sec: float = 86400.0,
    proc_start_fn: Callable[[int], float | None] | None = None,
) -> list[dict[str, Any]]:
    """Return ONLY fresh hub_*.json files whose PID matches a verified running language_server.exe."""
    if not live_pids:
        return []
    d = daemon_dir or default_daemon_dir()
    files = sorted(glob.glob(os.path.join(d, "hub_*.json")), key=lambda p: os.path.getmtime(p), reverse=True)
    now = time.time()
    matched: list[dict[str, Any]] = []
    for p in files[:30]:
        try:
            mtime = os.path.getmtime(p)
            if (now - mtime) > max_age_sec or mtime > (now + 300.0):
                continue
            with open(p, "r", encoding="utf-8") as f:
                hub = json.load(f)
            port = int(hub.get("httpPort") or 0)
            csrf = str(hub.get("csrfToken") or "")
            pid = int(hub.get("pid") or 0)
            if port <= 0 or not csrf or pid not in live_pids:
                continue
            if proc_start_fn is not None:
                p_start = proc_start_fn(pid)
                if p_start is None or mtime < (p_start - 5.0):
                    continue
            matched.append({"httpPort": port, "csrfToken": csrf, "pid": pid})
        except Exception:
            continue
    return matched


def _local_rpc_post(port: int, csrf: str, method: str, timeout: float = 5.0) -> dict[str, Any]:
    if not (1 <= int(port) <= 65535):
        raise ValueError("Invalid local RPC port")
    url = f"http://127.0.0.1:{int(port)}/exa.language_server_pb.LanguageServerService/{method}"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "X-Codeium-Csrf-Token": csrf,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _default_proc_start_epoch(pid: int) -> float | None:
    """Query Windows process creation epoch via GetProcessTimes without circular imports."""
    try:
        class _FT(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k32.OpenProcess.restype = wt.HANDLE
        k32.GetProcessTimes.argtypes = [wt.HANDLE, ctypes.POINTER(_FT), ctypes.POINTER(_FT), ctypes.POINTER(_FT), ctypes.POINTER(_FT)]
        k32.GetProcessTimes.restype = wt.BOOL
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL

        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return None
        try:
            ct, et, kt, ut = _FT(), _FT(), _FT(), _FT()
            if not k32.GetProcessTimes(h, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
                return None
            filetime = (ct.dwHighDateTime << 32) | ct.dwLowDateTime
            return (filetime - 116444736000000000) / 10_000_000.0
        finally:
            k32.CloseHandle(h)
    except Exception:
        return None


def query_active_slot_via_ls(
    daemon_dir: str | None = None,
    live_pids: set[int] | None = None,
    rpc_fn: Callable[[int, str, str, float], dict[str, Any]] = _local_rpc_post,
    proc_start_fn: Callable[[int], float | None] | None = None,
) -> tuple[bool, dict[str, LimitWindow | None], str, str]:
    guard_fn = proc_start_fn or globals().get("_default_proc_start_epoch")
    hubs = discover_ls_hubs(daemon_dir=daemon_dir, live_pids=live_pids, proc_start_fn=guard_fn)
    if not hubs:
        return False, {}, "", "language_server.exe не запущен"
    last_err = "Нет ответа от language_server"
    for hub in hubs:
        try:
            q_resp = rpc_fn(hub["httpPort"], hub["csrfToken"], "RetrieveUserQuotaSummary", 5.0)
            windows = parse_ls_quota_summary(q_resp)
            plan_type = ""
            try:
                u_resp = rpc_fn(hub["httpPort"], hub["csrfToken"], "GetUserStatus", 5.0)
                us = u_resp.get("userStatus") if isinstance(u_resp, dict) else None
                if isinstance(us, dict):
                    ut = us.get("userTier")
                    if isinstance(ut, dict) and ut.get("name"):
                        plan_type = str(ut["name"])
                    elif isinstance(us.get("planStatus"), dict):
                        pi = us["planStatus"].get("planInfo")
                        if isinstance(pi, dict) and pi.get("planName"):
                            plan_type = str(pi["planName"])
            except Exception:
                pass
            if any(v is not None for v in windows.values()):
                return True, windows, plan_type, ""
        except Exception as exc:
            last_err = classify_error(str(exc), "Нет ответа от language_server")
    return False, {}, "", last_err


def _proxy_post(
    url: str,
    data: bytes,
    headers: dict[str, str],
    proxy_url: str,
    timeout: float = 12.0,
) -> dict[str, Any]:
    import http.client
    import io
    import ssl

    p_host, p_port = _validate_loopback_proxy_url(proxy_url)
    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "https").lower()
    if scheme not in ("https", "http") or not parsed.hostname:
        raise ValueError("Unsupported target URL for proxy POST")
    path_and_query = parsed.path or "/"
    if parsed.query:
        path_and_query = f"{path_and_query}?{parsed.query}"
    req_headers = dict(headers)
    if scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            p_host, p_port, timeout=timeout, context=ssl.create_default_context()
        )
        conn.set_tunnel(parsed.hostname, parsed.port or 443)
        target = path_and_query
    else:
        conn = http.client.HTTPConnection(p_host, p_port, timeout=timeout)
        target = url
    try:
        conn.request("POST", target, body=data, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status < 200 or resp.status >= 300:
            raise urllib.error.HTTPError(
                url,
                resp.status,
                resp.reason or "",
                resp.headers,
                io.BytesIO(raw),
            )
        return json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


_OAUTH_ERROR_CODE_RE = re.compile(r"^[a-z0-9_]{1,40}$")
_CLOUD_LOG_CTX = threading.local()


def _extract_oauth_error_code(err_body: str) -> str:
    """Return a strict allowlisted OAuth error enum (never raw body/description/tokens)."""
    if not err_body:
        return "empty"
    try:
        parsed = json.loads(err_body)
    except Exception:
        return "non_json"
    if isinstance(parsed, dict):
        raw_err = parsed.get("error")
        if isinstance(raw_err, str):
            code = raw_err.strip().lower()
            if _OAUTH_ERROR_CODE_RE.fullmatch(code):
                return code
        elif isinstance(raw_err, dict):
            raw_status = raw_err.get("status")
            if isinstance(raw_status, str):
                code = raw_status.strip().lower()
                if _OAUTH_ERROR_CODE_RE.fullmatch(code):
                    return code
    return "http_error"


def query_slot_via_cloud(
    cred_obj: dict[str, Any],
    oauth_cfg: tuple[str, str],
    proxy_url: str = DEFAULT_PROXY_URL,
    cached_fallback: dict[str, LimitWindow | None] | None = None,
    port_check_fn: Callable[[str, int, float], bool] = is_tcp_port_open,
    http_post_fn: Callable[[str, bytes, dict[str, str], str, float], dict[str, Any]] = _proxy_post,
) -> tuple[bool, dict[str, LimitWindow | None], str, str, str | None]:
    """
    Option B: refresh OAuth access token in-memory and query Cloud Code quota APIs
    STRICTLY via the fail-closed local loopback proxy (127.0.0.1:8586).
    Returns (ok_fresh, windows, plan_type, error, rotated_refresh_token_or_None).
    ok_fresh is True ONLY when at least one non-cached window was returned from the server.
    """
    try:
        p_host, p_port = _validate_loopback_proxy_url(proxy_url)
    except ValueError as exc:
        return False, cached_fallback or {}, "", str(exc), None

    if not port_check_fn(p_host, p_port, 0.25):
        return False, cached_fallback or {}, "", "Прокси :8586 недоступен", None

    tok_block = cred_obj.get("token") if isinstance(cred_obj.get("token"), dict) else {}
    rt = str(tok_block.get("refresh_token") or "").strip()
    if not rt:
        return False, cached_fallback or {}, "", "Требуется повторный вход", None

    fp = fingerprint_from_cred(cred_obj) or hash_identifier(rt)
    access_token = ""
    rotated_rt: str | None = None

    with _TOKEN_CACHE_LOCK:
        cached_tok = _TOKEN_CACHE.get(fp)
        if cached_tok and time.time() < cached_tok[1]:
            access_token = cached_tok[0]

    if not access_token:
        cid, csec = oauth_cfg
        form = urllib.parse.urlencode(
            {
                "client_id": cid,
                "client_secret": csec,
                "refresh_token": rt,
                "grant_type": "refresh_token",
            }
        ).encode("utf-8")
        try:
            t_resp = http_post_fn(
                OAUTH_TOKEN_URL,
                form,
                {"Content-Type": "application/x-www-form-urlencoded"},
                proxy_url,
                12.0,
            )
            at = str(t_resp.get("access_token") or "").strip()
            if not at:
                _sid = getattr(_CLOUD_LOG_CTX, "slot_id", "?")
                log_event(f"OAuth refresh slot={_sid} empty_access_token fp={fp[:8]}")
                return False, cached_fallback or {}, "", "Требуется повторный вход", None
            expires_in = int(t_resp.get("expires_in") or 3600)
            access_token = at
            with _TOKEN_CACHE_LOCK:
                _TOKEN_CACHE[fp] = (at, time.time() + max(60, expires_in - 60))
            new_rt = t_resp.get("refresh_token")
            if isinstance(new_rt, str) and new_rt.strip() and new_rt.strip() != rt:
                rotated_rt = new_rt.strip()
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="ignore")
            except Exception:
                pass
            _sid = getattr(_CLOUD_LOG_CTX, "slot_id", "?")
            log_event(f"OAuth refresh slot={_sid} http={exc.code} code={_extract_oauth_error_code(err_body)} fp={fp[:8]}")
            return False, cached_fallback or {}, "", classify_error(f"{exc.code} {err_body}"), None
        except Exception as exc:
            _sid = getattr(_CLOUD_LOG_CTX, "slot_id", "?")
            log_event(f"OAuth refresh slot={_sid} err={type(exc).__name__} fp={fp[:8]}")
            return False, cached_fallback or {}, "", classify_error(str(exc)), None

    hdrs = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "User-Agent": LS_USER_AGENT,
    }
    plan_type = ""
    with _TOKEN_CACHE_LOCK:
        cached_plan = _PLAN_CACHE.get(fp)
    if cached_plan and cached_plan[1] > time.time():
        plan_type = cached_plan[0]
    else:
        try:
            lca = http_post_fn(
                f"{CLOUD_CODE_BASE}/v1internal:loadCodeAssist",
                json.dumps({"metadata": {"ideType": "ANTIGRAVITY"}}).encode("utf-8"),
                hdrs,
                proxy_url,
                12.0,
            )
            tier = lca.get("paidTier") or lca.get("currentTier")
            if isinstance(tier, dict) and tier.get("name"):
                plan_type = str(tier["name"])
                with _TOKEN_CACHE_LOCK:
                    _PLAN_CACHE[fp] = (plan_type, time.time() + PLAN_TYPE_CACHE_TTL_SEC)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                clear_token_cache(fp)
        except Exception:
            pass

    buckets_data: dict[str, Any] = {}
    summary_data: dict[str, Any] = {}
    last_err = ""
    got_403 = False
    try:
        buckets_data = http_post_fn(
            f"{CLOUD_CODE_BASE}/v1internal:retrieveUserQuota",
            b"{}",
            hdrs,
            proxy_url,
            12.0,
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            clear_token_cache(fp)
        elif exc.code == 403:
            got_403 = True
        last_err = classify_error(f"{exc.code}")
    except Exception as exc:
        last_err = classify_error(str(exc))

    try:
        summary_data = http_post_fn(
            f"{CLOUD_CODE_BASE}/v1internal:retrieveUserQuotaSummary",
            b"{}",
            hdrs,
            proxy_url,
            12.0,
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            clear_token_cache(fp)
        elif exc.code == 403:
            got_403 = True
        if not last_err:
            last_err = classify_error(f"{exc.code}")
    except Exception as exc:
        if not last_err:
            last_err = classify_error(str(exc))

    windows = parse_cloud_quota(buckets_data, summary_data=summary_data, cached_fallback=cached_fallback)
    has_fresh = any(v is not None and not v.cached for v in windows.values())
    if not has_fresh and got_403:
        # Unified/Vertex-only accounts get 403 SUBSCRIPTION_REQUIRED on retrieveUserQuota*
        # while fetchAvailableModels still returns live per-model quotaInfo.
        try:
            models_data = http_post_fn(
                f"{CLOUD_CODE_BASE}/v1internal:fetchAvailableModels",
                b"{}",
                hdrs,
                proxy_url,
                12.0,
            )
            fb_windows = parse_available_models_quota(models_data, cached_fallback=cached_fallback)
            if any(v is not None and not v.cached for v in fb_windows.values()):
                windows = fb_windows
                has_fresh = True
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                clear_token_cache(fp)
            if not last_err:
                last_err = classify_error(f"{exc.code}")
        except Exception as exc:
            if not last_err:
                last_err = classify_error(str(exc))
    if not has_fresh:
        return False, windows, plan_type, last_err or "Нет данных о лимитах", rotated_rt
    return True, windows, plan_type, "", rotated_rt


def query_slot(
    store: SlotStore,
    slot_id: int,
    *,
    is_active: bool,
    ls_pids: set[int] | None = None,
    daemon_dir: str | None = None,
    proxy_url: str = DEFAULT_PROXY_URL,
) -> SlotStatus:
    meta = next(s for s in store.get_slots() if s["id"] == slot_id)
    has_auth = store.has_slot_auth(slot_id)
    start_gen = store.get_slot_generation(slot_id)
    start_fp = meta.get("fingerprint") or ""
    st = SlotStatus(
        slot_id=slot_id,
        label=meta["label"],
        signed_in=has_auth,
        is_active=is_active,
        plan_type=meta.get("plan_type") or "",
        account_fingerprint=start_fp,
        updated_at=meta.get("updated_at"),
    )
    if not has_auth:
        return st
    if store.is_recovery_blocked():
        st.error = "Требуется восстановление (pending_tx.json)"
        return st

    cached = store.load_cached_windows(slot_id)
    if is_active:
        ok, wins, plan, err = query_active_slot_via_ls(daemon_dir=daemon_dir, live_pids=ls_pids)
        if ok:
            if store.get_active_slot() != slot_id:
                st.source = "cache" if st.has_any_window else ""
                st.error = "Активный аккаунт изменился"
                return st
            now = time.time()
            st.gemini_5h = wins.get("gemini_5h")
            st.gemini_weekly = wins.get("gemini_weekly")
            st.claude_5h = wins.get("claude_5h")
            st.claude_weekly = wins.get("claude_weekly")
            st.plan_type = plan or st.plan_type
            st.updated_at = now
            st.source = "ls"
            store.save_cached_quotas(
                slot_id,
                wins,
                plan_type=st.plan_type,
                updated_at=now,
                expected_fp=start_fp,
                expected_gen=start_gen,
            )
            return st
        ls_err = err
    else:
        ls_err = ""

    if OPTION_A_CACHE_ONLY:
        st.gemini_5h = cached.get("gemini_5h")
        st.gemini_weekly = cached.get("gemini_weekly")
        st.claude_5h = cached.get("claude_5h")
        st.claude_weekly = cached.get("claude_weekly")
        st.source = "cache" if st.has_any_window else ""
        st.note = "кэш (локальный режим)" if st.has_any_window else ""
        st.error = "" if st.has_any_window else (ls_err or "Переключитесь для чтения лимитов")
        return st

    oauth_cfg_legacy = store.get_oauth_client_config()
    oauth_cfg_unified = store.get_oauth_client_unified_config()
    if oauth_cfg_legacy is None and oauth_cfg_unified is None:
        st.gemini_5h = cached.get("gemini_5h")
        st.gemini_weekly = cached.get("gemini_weekly")
        st.claude_5h = cached.get("claude_5h")
        st.claude_weekly = cached.get("claude_weekly")
        st.source = "cache" if st.has_any_window else ""
        st.note = "кэш (нет oauth_client.json)" if st.has_any_window else ""
        st.error = "" if st.has_any_window else (ls_err or "Нет oauth_client.json")
        return st

    try:
        blob = store.load_slot_blob(slot_id)
    except Exception:
        st.error = "Не удалось расшифровать слот"
        return st

    valid, obj, verr = validate_credential_blob(blob)
    if not valid or obj is None:
        st.error = verr
        return st

    is_unified_cred = bool(obj.get("unified"))
    oauth_cfg = oauth_cfg_unified if is_unified_cred else oauth_cfg_legacy
    if oauth_cfg is None:
        missing_name = "oauth_client_unified.json" if is_unified_cred else "oauth_client.json"
        st.gemini_5h = cached.get("gemini_5h")
        st.gemini_weekly = cached.get("gemini_weekly")
        st.claude_5h = cached.get("claude_5h")
        st.claude_weekly = cached.get("claude_weekly")
        st.source = "cache" if st.has_any_window else ""
        st.note = f"кэш (нет {missing_name})" if st.has_any_window else ""
        st.error = "" if st.has_any_window else (ls_err or f"Нет {missing_name}")
        return st

    prev_sid = getattr(_CLOUD_LOG_CTX, "slot_id", None)
    _CLOUD_LOG_CTX.slot_id = slot_id
    try:
        ok, wins, plan, err, rotated_rt = query_slot_via_cloud(
            obj,
            oauth_cfg,
            proxy_url=proxy_url,
            cached_fallback=cached,
        )
    finally:
        if prev_sid is None:
            if hasattr(_CLOUD_LOG_CTX, "slot_id"):
                del _CLOUD_LOG_CTX.slot_id
        else:
            _CLOUD_LOG_CTX.slot_id = prev_sid
    rotation_note = ""
    if rotated_rt:
        try:
            new_gen = store.commit_rotated_refresh_token(
                slot_id,
                expected_fp=start_fp,
                expected_gen=start_gen,
                new_rt=rotated_rt,
            )
            if new_gen is not None:
                start_gen = new_gen
        except Exception:
            rotation_note = "не удалось сохранить обновлённый токен"

    st.gemini_5h = wins.get("gemini_5h")
    st.gemini_weekly = wins.get("gemini_weekly")
    st.claude_5h = wins.get("claude_5h")
    st.claude_weekly = wins.get("claude_weekly")
    if plan:
        st.plan_type = plan
    if ok:
        now = time.time()
        st.updated_at = now
        st.source = "cloud"
        has_cached_weekly = bool(st.gemini_weekly and st.gemini_weekly.cached)
        st.note = rotation_note or ("неделя Gemini из кэша" if has_cached_weekly else "")
        store.save_cached_quotas(
            slot_id,
            wins,
            plan_type=st.plan_type,
            updated_at=now,
            expected_fp=start_fp,
            expected_gen=start_gen,
        )
    else:
        st.source = "cache" if st.has_any_window else ""
        st.error = err or ls_err or "Ошибка чтения лимитов"
        if st.has_any_window:
            st.note = rotation_note or st.error
    return st
