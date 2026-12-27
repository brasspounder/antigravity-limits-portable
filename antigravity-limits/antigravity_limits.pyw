# -*- coding: utf-8 -*-
"""
Floating Antigravity Limits & Account Switcher overlay (PySide6) for Google Antigravity IDE.
- Compact clickable pill badge anchored to the top-right titlebar of Antigravity.exe (left of minimize)
- Hides automatically when Antigravity is minimized, hidden, closed, or covered by another window
- Frosted-dark card panel with 5 DPAPI-encrypted account slots, Gemini & Claude/GPT 5h/weekly bars,
  1-click account switching with backup/rollback, and browser sign-in into any slot
- Launched & closed together with Antigravity via the portable launcher (direct Antigravity.exe launch, Option A)
"""

from __future__ import annotations

import argparse
import os
import random
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

DIR_PATH = os.path.dirname(os.path.abspath(__file__))
if DIR_PATH not in sys.path:
    sys.path.insert(0, DIR_PATH)

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from antigravity_limits_core import (
    CREATE_NO_WINDOW,
    DEFAULT_INACTIVE_REFRESH_INTERVAL_SEC,
    DEFAULT_LANGUAGE,
    DEFAULT_REFRESH_INTERVAL_SEC,
    DEFAULT_X_OFFSET_FROM_RIGHT,
    DEFAULT_Y_OFFSET_FROM_TOP,
    MAX_SLOTS,
    LimitWindow,
    SlotStatus,
    SlotStore,
    SwitchLock,
    apply_duplicate_markers,
    build_antigravity_launch_spec,
    compute_summary,
    find_antigravity_exe,
    fingerprint_from_cred,
    format_plan_label,
    format_reset_eta,
    format_updated_time,
    is_relay_alive,
    log_event,
    normalize_language,
    query_slot,
    sanitize_text,
    translate_backend_message,
    validate_credential_blob,
)
from window_tracker import (
    AntigravityWindowTracker,
    acquire_single_instance_mutex,
    apply_overlay_exstyle,
    compute_badge_geometry,
    get_language_server_pids,
    get_window_dpi_scale,
    get_window_rect,
    is_region_occluded,
    physical_to_logical,
    raise_topmost_keep_geom,
    release_mutex,
    set_foreground_window,
    terminate_antigravity_processes,
)

MUTEX_NAME = "Local\\RedmiBook_AntigravityLimitsOverlay"
# Option A (standalone portable build): direct Antigravity.exe launch without any local relay
DIRECT_LAUNCH_MODE = True

COLOR_GREEN = "#32d74b"
COLOR_YELLOW = "#ffd60a"
COLOR_RED = "#ff5f57"
COLOR_GRAY = "#8e8e93"
COLOR_AMBER = "#ff9f0a"
COLOR_TEXT = "#f5f5f7"
COLOR_MUTED = "#a1a1aa"
COLOR_CLAUDE = "#c084fc"


def state_color(state: str) -> str:
    if state == "free":
        return COLOR_GREEN
    if state == "warn":
        return COLOR_YELLOW
    if state == "exhausted":
        return COLOR_RED
    if state == "logging_in":
        return "#64d2ff"
    if state == "error":
        return COLOR_AMBER
    return COLOR_GRAY


def pct_color(used_pct: int, is_claude: bool = False) -> str:
    if used_pct >= 100:
        return COLOR_RED
    if used_pct >= 80:
        return COLOR_YELLOW
    return COLOR_CLAUDE if is_claude else COLOR_GREEN


UI_TEXT: dict[str, dict[str, str]] = {
    "ru": {
        "panel_title": "Лимиты Antigravity",
        "loading": "загрузка…",
        "refreshing": "обновление…",
        "updated_at": "обновлено в {ts}",
        "never_updated": "не обновлялось",
        "refresh_tip": "Обновить сейчас",
        "settings_tip": "Настройки",
        "close_tip": "Свернуть панель",
        "mode_remaining": "Осталось %",
        "mode_used": "Израсходовано %",
        "lang_ru": "Русский (RU)",
        "lang_en": "English (EN)",
        "footer_relay": "Shift+перетаскивание значка  •  через релей :8586  •  авто 15м (фон 30м)",
        "footer_direct": "Shift+перетаскивание значка  •  локальный LS  •  авто 15м (фон 30м)",
        "badge_tooltip": "Лимиты и аккаунты Antigravity — клик открывает панель (Shift+перетаскивание меняет позицию)",
        "badge_empty": "AG 0 акк",
        "menu_toggle_panel": "Открыть / скрыть панель",
        "menu_refresh": "Обновить лимиты",
        "menu_reset_pos": "Сбросить позицию значка",
        "menu_quit": "Выход из виджета",
        "active": "Активен",
        "dup": "Дубль №{num}",
        "cache_tag": "кэш",
        "cap_g5": "Gemini 5ч",
        "cap_gw": "Gemini нед.",
        "cap_c5": "Claude 5ч",
        "cap_cw": "Claude нед.",
        "btn_cancel": "Отмена",
        "btn_login": "Войти",
        "btn_retry": "Повтор",
        "btn_switch": "Выбрать",
        "msg_logging_in": "Завершите вход в Google в окне Antigravity…",
        "msg_not_signed_in": "В этом слоте нет входа в аккаунт",
        "msg_loading_limits": "Загрузка лимитов…",
        "msg_no_data": "Нет данных о лимитах",
        "card_rename": "Переименовать слот…",
        "card_relogin": "Войти заново…",
        "card_clear": "Очистить слот",
        "note_waiting_refresh": "Ожидание завершения обновления лимитов…",
        "note_switching": "Переключение на слот {sid}…",
        "note_waiting_login": "Ожидание входа Google в слот {sid}…",
        "dlg_switch_title": "Antigravity — Переключение",
        "dlg_switch_failed": "Не удалось переключить аккаунт.",
        "dlg_login_title": "Antigravity — Вход",
        "dlg_rename_title": "Переименовать слот",
        "dlg_rename_label": "Новое название:",
        "dlg_wait_title": "Подождите",
        "dlg_wait_clear": "Нельзя очистить слот во время переключения или входа.",
        "dlg_clear_title": "Очистить слот",
        "dlg_clear_text": "Удалить сохранённый вход из слота «{label}»?",
        "dlg_err_title": "Ошибка",
    },
    "en": {
        "panel_title": "Antigravity Limits",
        "loading": "loading…",
        "refreshing": "refreshing…",
        "updated_at": "updated at {ts}",
        "never_updated": "not updated yet",
        "refresh_tip": "Refresh now",
        "settings_tip": "Settings",
        "close_tip": "Collapse panel",
        "mode_remaining": "Remaining %",
        "mode_used": "Used %",
        "lang_ru": "Русский (RU)",
        "lang_en": "English (EN)",
        "footer_relay": "Shift+drag badge to move  •  via relay :8586  •  auto 15m (bg 30m)",
        "footer_direct": "Shift+drag badge to move  •  local LS  •  auto 15m (bg 30m)",
        "badge_tooltip": "Antigravity Limits & accounts — click to open panel (Shift+drag to reposition)",
        "badge_empty": "AG 0 acc",
        "menu_toggle_panel": "Show / hide panel",
        "menu_refresh": "Refresh limits",
        "menu_reset_pos": "Reset badge position",
        "menu_quit": "Quit widget",
        "active": "Active",
        "dup": "Dup #{num}",
        "cache_tag": "cache",
        "cap_g5": "Gemini 5h",
        "cap_gw": "Gemini wk",
        "cap_c5": "Claude 5h",
        "cap_cw": "Claude wk",
        "btn_cancel": "Cancel",
        "btn_login": "Sign in",
        "btn_retry": "Retry",
        "btn_switch": "Switch",
        "msg_logging_in": "Finish signing in with Google in Antigravity…",
        "msg_not_signed_in": "Not signed in to this slot",
        "msg_loading_limits": "Loading limits…",
        "msg_no_data": "No limit data yet",
        "card_rename": "Rename slot…",
        "card_relogin": "Sign in again…",
        "card_clear": "Clear slot",
        "note_waiting_refresh": "Waiting for limits refresh to finish…",
        "note_switching": "Switching to slot {sid}…",
        "note_waiting_login": "Waiting for Google sign-in in slot {sid}…",
        "dlg_switch_title": "Antigravity — Switch",
        "dlg_switch_failed": "Failed to switch account.",
        "dlg_login_title": "Antigravity — Sign in",
        "dlg_rename_title": "Rename slot",
        "dlg_rename_label": "New name:",
        "dlg_wait_title": "Please wait",
        "dlg_wait_clear": "Cannot clear a slot while switching or signing in.",
        "dlg_clear_title": "Clear slot",
        "dlg_clear_text": "Remove saved sign-in from slot “{label}”?",
        "dlg_err_title": "Error",
    },
}


def tr(lang: str, key: str, **kwargs: Any) -> str:
    table = UI_TEXT[normalize_language(lang)]
    tmpl = table.get(key) or UI_TEXT["en"].get(key) or key
    return tmpl.format(**kwargs) if kwargs else tmpl


def display_slot_label(label: str, lang: str) -> str:
    if normalize_language(lang) == "en" and label == "Antigravity (основной)":
        return "Antigravity (main)"
    return label


def _menu_check_prefix(selected: bool) -> str:
    return "✓  " if selected else "    "


class ProgressBarWidget(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._percent = 0
        self._color = QColor(COLOR_GREEN)
        self._dim = False
        self.setFixedHeight(6)
        self.setMinimumWidth(96)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_value(self, percent: int, hex_color: str, dim: bool = False) -> None:
        clamped = max(0, min(100, int(percent)))
        c = QColor(hex_color)
        if clamped != self._percent or c != self._color or dim != self._dim:
            self._percent = clamped
            self._color = c
            self._dim = dim
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        h = self.height()
        r = h / 2.0
        track = QPainterPath()
        track.addRoundedRect(0, 0, w, h, r, r)
        painter.fillPath(track, QColor(255, 255, 255, 24))
        if self._percent > 0:
            fill_w = min(w, max(h, w * (self._percent / 100.0)))
            fill = QPainterPath()
            fill.addRoundedRect(0, 0, fill_w, h, r, r)
            col = QColor(self._color)
            if self._dim:
                col.setAlpha(155)
            painter.fillPath(fill, col)


class StatusDot(QWidget):
    def __init__(self, diameter: int = 8, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QColor(COLOR_GRAY)
        self._diameter = diameter
        self.setFixedSize(diameter + 2, diameter + 2)

    def set_color(self, hex_color: str) -> None:
        c = QColor(hex_color)
        if c != self._color:
            self._color = c
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self._color)
        d = self._diameter
        painter.drawEllipse((self.width() - d) / 2.0, (self.height() - d) / 2.0, d, d)


class LimitRowWidget(QWidget):
    def __init__(self, caption: str, is_claude: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._is_claude = is_claude
        self._window: LimitWindow | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.caption_lbl = QLabel(caption)
        self.caption_lbl.setFixedWidth(74)
        self.caption_lbl.setStyleSheet(f"color: {COLOR_MUTED}; font-size: 10.5px; background: transparent;")

        self.bar = ProgressBarWidget()

        self.pct_lbl = QLabel("0%")
        self.pct_lbl.setFixedWidth(36)
        self.pct_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.pct_lbl.setStyleSheet(f"color: {COLOR_GREEN}; font-size: 10.5px; font-weight: 600; background: transparent;")

        self.eta_lbl = QLabel("")
        self.eta_lbl.setFixedWidth(128)
        self.eta_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.eta_lbl.setStyleSheet(f"color: {COLOR_MUTED}; font-size: 10px; background: transparent;")

        layout.addWidget(self.caption_lbl)
        layout.addWidget(self.bar, 1)
        layout.addWidget(self.pct_lbl)
        layout.addWidget(self.eta_lbl)

    def _format_eta(self, window: LimitWindow, lang: str, now: float | None = None) -> str:
        eta = format_reset_eta(window.resets_at, now=now, lang=lang)
        if window.cached:
            tag = tr(lang, "cache_tag")
            return f"{tag} · {eta}" if eta else tag
        return eta

    def update_window(
        self,
        caption: str,
        window: LimitWindow | None,
        display_mode: str = "remaining",
        lang: str = DEFAULT_LANGUAGE,
        now: float | None = None,
    ) -> None:
        self._window = window
        if window is None:
            self.hide()
            return
        self.show()
        self.caption_lbl.setText(caption)
        col = pct_color(window.used_percent, is_claude=self._is_claude)
        shown = (100 - window.used_percent) if display_mode == "remaining" else window.used_percent
        self.bar.set_value(shown, col, dim=window.cached)
        self.pct_lbl.setText(f"{shown}%")
        self.pct_lbl.setStyleSheet(f"color: {col}; font-size: 10.5px; font-weight: 600; background: transparent;")
        self.eta_lbl.setText(self._format_eta(window, lang=lang, now=now))

    def refresh_eta_only(self, lang: str = DEFAULT_LANGUAGE, now: float | None = None) -> None:
        if self._window is not None and self.isVisible():
            self.eta_lbl.setText(self._format_eta(self._window, lang=lang, now=now))


class SlotCardWidget(QWidget):
    switchRequested = Signal(int)
    loginRequested = Signal(int)
    cancelLoginRequested = Signal(int)
    renameRequested = Signal(int)
    clearRequested = Signal(int)
    retryRequested = Signal(int)

    def __init__(self, slot_id: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.slot_id = slot_id
        self.setObjectName("SlotCard")
        self.setAttribute(Qt.WA_StyledBackground, True)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 9)
        root.setSpacing(4)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(7)

        self.dot = StatusDot(8)
        self.title_lbl = QLabel("")
        self.title_lbl.setStyleSheet(f"color: {COLOR_TEXT}; font-size: 12px; font-weight: 600; background: transparent;")

        self.active_chip = QLabel("Активен")
        self.active_chip.setStyleSheet(
            "color: #9be9a8; background: rgba(50, 215, 75, 0.16); "
            "border: 1px solid rgba(50, 215, 75, 0.35); border-radius: 6px; "
            "padding: 1px 6px; font-size: 10px; font-weight: 600;"
        )
        self.active_chip.hide()

        self.dup_chip = QLabel("")
        self.dup_chip.setStyleSheet(
            "color: #ffd60a; background: rgba(255, 214, 10, 0.14); "
            "border: 1px solid rgba(255, 214, 10, 0.32); border-radius: 6px; "
            "padding: 1px 6px; font-size: 10px;"
        )
        self.dup_chip.hide()

        self.plan_lbl = QLabel("")
        self.plan_lbl.setStyleSheet(f"color: {COLOR_MUTED}; font-size: 10.5px; background: transparent;")

        self.action_btn = QPushButton("")
        self.action_btn.setCursor(Qt.PointingHandCursor)
        self.action_btn.setFixedHeight(22)
        self.action_btn.clicked.connect(self._on_action_clicked)

        self.menu_btn = QPushButton("⋯")
        self.menu_btn.setCursor(Qt.PointingHandCursor)
        self.menu_btn.setFixedSize(22, 22)
        self.menu_btn.setStyleSheet(
            "QPushButton { color: #b4b4bc; background: transparent; border: none; border-radius: 6px; font-size: 13px; }"
            "QPushButton:hover { color: #ffffff; background: rgba(255,255,255,0.12); }"
        )
        self.menu_btn.clicked.connect(self._open_menu)

        header.addWidget(self.dot)
        header.addWidget(self.title_lbl)
        header.addWidget(self.active_chip)
        header.addWidget(self.dup_chip)
        header.addStretch(1)
        header.addWidget(self.plan_lbl)
        header.addWidget(self.action_btn)
        header.addWidget(self.menu_btn)

        self.row_g5 = LimitRowWidget("Gemini 5ч", is_claude=False)
        self.row_gw = LimitRowWidget("Gemini нед.", is_claude=False)
        self.row_c5 = LimitRowWidget("Claude 5ч", is_claude=True)
        self.row_cw = LimitRowWidget("Claude нед.", is_claude=True)

        self.msg_lbl = QLabel("")
        self.msg_lbl.setWordWrap(True)
        self.msg_lbl.setStyleSheet(f"color: {COLOR_MUTED}; font-size: 10.5px; background: transparent;")
        self.msg_lbl.hide()

        root.addLayout(header)
        root.addWidget(self.row_g5)
        root.addWidget(self.row_gw)
        root.addWidget(self.row_c5)
        root.addWidget(self.row_cw)
        root.addWidget(self.msg_lbl)

        self._mode = "empty"
        self._signed_in = False
        self._is_active = False
        self._lang = DEFAULT_LANGUAGE

    def _style_card(self, is_active: bool) -> None:
        if is_active:
            self.setStyleSheet(
                "#SlotCard { background: rgba(255, 255, 255, 0.085); "
                "border: 1px solid rgba(50, 215, 75, 0.42); border-radius: 12px; }"
            )
        else:
            self.setStyleSheet(
                "#SlotCard { background: rgba(255, 255, 255, 0.048); "
                "border: 1px solid rgba(255, 255, 255, 0.085); border-radius: 12px; }"
            )

    def _style_action_btn(self, kind: str) -> None:
        styles = {
            "switch": (
                "QPushButton { color: #f5f5f7; background: rgba(255,255,255,0.10); "
                "border: 1px solid rgba(255,255,255,0.16); border-radius: 6px; "
                "padding: 0 9px; font-size: 10.5px; font-weight: 500; }"
                "QPushButton:hover { background: rgba(255,255,255,0.19); }"
            ),
            "login": (
                "QPushButton { color: #e8f5ff; background: rgba(10,132,255,0.28); "
                "border: 1px solid rgba(100,180,255,0.45); border-radius: 6px; "
                "padding: 0 9px; font-size: 10.5px; font-weight: 600; }"
                "QPushButton:hover { background: rgba(10,132,255,0.42); }"
            ),
            "cancel": (
                "QPushButton { color: #ffd2d0; background: rgba(255,95,87,0.22); "
                "border: 1px solid rgba(255,95,87,0.42); border-radius: 6px; "
                "padding: 0 9px; font-size: 10.5px; font-weight: 600; }"
                "QPushButton:hover { background: rgba(255,95,87,0.34); }"
            ),
            "retry": (
                "QPushButton { color: #ffd60a; background: rgba(255,214,10,0.14); "
                "border: 1px solid rgba(255,214,10,0.30); border-radius: 6px; "
                "padding: 0 9px; font-size: 10.5px; }"
                "QPushButton:hover { background: rgba(255,214,10,0.25); }"
            ),
        }
        self.action_btn.setStyleSheet(styles[kind])

    def _hide_rows(self) -> None:
        self.row_g5.hide()
        self.row_gw.hide()
        self.row_c5.hide()
        self.row_cw.hide()

    def update_status(
        self,
        status: SlotStatus,
        busy_switching: bool = False,
        display_mode: str = "remaining",
        lang: str = DEFAULT_LANGUAGE,
        now: float | None = None,
    ) -> None:
        self._lang = normalize_language(lang)
        self._signed_in = status.signed_in
        self._is_active = status.is_active
        self._style_card(status.is_active)
        self.dot.set_color(state_color(status.state))
        self.title_lbl.setText(display_slot_label(status.label, self._lang))
        self.plan_lbl.setText(format_plan_label(status.plan_type) if status.signed_in else "")
        self.active_chip.setText(tr(self._lang, "active"))
        self.active_chip.setVisible(status.is_active and status.signed_in)
        if status.duplicate_of is not None:
            self.dup_chip.setText(tr(self._lang, "dup", num=status.duplicate_of))
            self.dup_chip.show()
        else:
            self.dup_chip.hide()

        self.action_btn.setEnabled(not busy_switching or status.logging_in)

        if status.logging_in:
            self._mode = "cancel"
            self.action_btn.setText(tr(self._lang, "btn_cancel"))
            self._style_action_btn("cancel")
            self.action_btn.show()
            self._hide_rows()
            self.msg_lbl.setText(tr(self._lang, "msg_logging_in"))
            self.msg_lbl.setStyleSheet("color: #8fd9ff; font-size: 10.5px; background: transparent;")
            self.msg_lbl.show()
            return

        if not status.signed_in:
            self._mode = "login"
            self.action_btn.setText(tr(self._lang, "btn_login"))
            self._style_action_btn("login")
            self.action_btn.show()
            self._hide_rows()
            self.msg_lbl.setText(tr(self._lang, "msg_not_signed_in"))
            self.msg_lbl.setStyleSheet(f"color: {COLOR_MUTED}; font-size: 10.5px; background: transparent;")
            self.msg_lbl.show()
            return

        if status.error and not status.has_any_window:
            self._mode = "retry"
            self.action_btn.setText(tr(self._lang, "btn_retry"))
            self._style_action_btn("retry")
            self.action_btn.show()
            self._hide_rows()
            self.msg_lbl.setText(sanitize_text(translate_backend_message(status.error, self._lang), 120))
            self.msg_lbl.setStyleSheet(f"color: {COLOR_AMBER}; font-size: 10.5px; background: transparent;")
            self.msg_lbl.show()
            return

        if not status.has_any_window:
            self._mode = "retry"
            self.action_btn.setText(tr(self._lang, "btn_retry"))
            self._style_action_btn("retry")
            self.action_btn.show()
            self._hide_rows()
            self.msg_lbl.setText(
                tr(self._lang, "msg_loading_limits" if status.loading else "msg_no_data")
            )
            self.msg_lbl.setStyleSheet(f"color: {COLOR_MUTED}; font-size: 10.5px; background: transparent;")
            self.msg_lbl.show()
            return

        if status.is_active:
            self._mode = "active"
            self.action_btn.hide()
        else:
            self._mode = "switch"
            self.action_btn.setText(tr(self._lang, "btn_switch"))
            self._style_action_btn("switch")
            self.action_btn.show()

        self.row_g5.update_window(tr(self._lang, "cap_g5"), status.gemini_5h, display_mode=display_mode, lang=self._lang, now=now)
        self.row_gw.update_window(tr(self._lang, "cap_gw"), status.gemini_weekly, display_mode=display_mode, lang=self._lang, now=now)
        self.row_c5.update_window(tr(self._lang, "cap_c5"), status.claude_5h, display_mode=display_mode, lang=self._lang, now=now)
        self.row_cw.update_window(tr(self._lang, "cap_cw"), status.claude_weekly, display_mode=display_mode, lang=self._lang, now=now)

        if status.note:
            self.msg_lbl.setText(sanitize_text(translate_backend_message(status.note, self._lang), 90))
            col = COLOR_AMBER if status.error else "#8a8a94"
            self.msg_lbl.setStyleSheet(f"color: {col}; font-size: 10px; background: transparent;")
            self.msg_lbl.show()
        else:
            self.msg_lbl.hide()

    def refresh_etas(self, lang: str = DEFAULT_LANGUAGE, now: float | None = None) -> None:
        eff_lang = normalize_language(lang)
        for row in (self.row_g5, self.row_gw, self.row_c5, self.row_cw):
            row.refresh_eta_only(lang=eff_lang, now=now)

    def _on_action_clicked(self) -> None:
        if self._mode == "switch":
            self.switchRequested.emit(self.slot_id)
        elif self._mode == "login":
            self.loginRequested.emit(self.slot_id)
        elif self._mode == "cancel":
            self.cancelLoginRequested.emit(self.slot_id)
        elif self._mode == "retry":
            self.retryRequested.emit(self.slot_id)

    def _open_menu(self) -> None:
        menu = QMenu(self)
        menu.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        menu.setStyleSheet(
            "QMenu { background: #26262b; color: #f5f5f7; border: 1px solid rgba(255,255,255,0.14); "
            "border-radius: 8px; padding: 4px; font-size: 12px; }"
            "QMenu::item { padding: 5px 14px; border-radius: 5px; }"
            "QMenu::item:selected { background: rgba(255,255,255,0.14); }"
            "QMenu::item:disabled { color: #6e6e77; }"
        )
        a_rename = menu.addAction(tr(self._lang, "card_rename"))
        a_relogin = menu.addAction(tr(self._lang, "card_relogin"))
        a_clear = menu.addAction(tr(self._lang, "card_clear"))
        a_clear.setEnabled(self._signed_in and not self._is_active)
        menu.adjustSize()
        menu_w = max(menu.sizeHint().width(), menu.width())
        anchor = self.menu_btn.mapToGlobal(QPoint(self.menu_btn.width() - menu_w, self.menu_btn.height() + 2))
        chosen = menu.exec(anchor)
        if chosen == a_rename:
            self.renameRequested.emit(self.slot_id)
        elif chosen == a_relogin:
            self.loginRequested.emit(self.slot_id)
        elif chosen == a_clear:
            self.clearRequested.emit(self.slot_id)


# ---------------------------------------------------------------------------
# Background Workers
# ---------------------------------------------------------------------------

def _launch_antigravity_relayed() -> tuple[bool, str]:
    exe = find_antigravity_exe()
    if not exe:
        return False, "Не найден Antigravity.exe"
    if DIRECT_LAUNCH_MODE:
        proc = subprocess.Popen([exe], creationflags=CREATE_NO_WINDOW)
        time.sleep(0.25)
        if proc.poll() is not None and proc.returncode != 0:
            return False, f"Antigravity.exe завершился сразу после запуска (код {proc.returncode})"
        return True, ""
    if not is_relay_alive():
        return False, "Релей :8585/:8586 не запущен"
    cmd, env = build_antigravity_launch_spec(exe)
    proc = subprocess.Popen(cmd, env=env, creationflags=CREATE_NO_WINDOW)
    time.sleep(0.25)
    if proc.poll() is not None and proc.returncode != 0:
        return False, f"Antigravity.exe завершился сразу после запуска (код {proc.returncode})"
    return True, ""


class RefreshWorker(QThread):
    slotUpdated = Signal(int, object)
    allDone = Signal(float)

    def __init__(self, store: SlotStore, generation: int, slot_ids: list[int] | None = None) -> None:
        super().__init__()
        self.store = store
        self.generation = generation
        self.slot_ids = slot_ids or list(range(1, MAX_SLOTS + 1))
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        if self._cancel.is_set():
            self.allDone.emit(time.time())
            return
        active_id = self.store.get_active_slot()
        ls_pids = get_language_server_pids()
        active_slots = [sid for sid in self.slot_ids if sid == active_id]
        inactive_slots = [sid for sid in self.slot_ids if sid != active_id]

        def _query_one(sid: int, is_active: bool) -> SlotStatus:
            try:
                return query_slot(
                    self.store,
                    sid,
                    is_active=is_active,
                    ls_pids=ls_pids,
                )
            except Exception as exc:
                meta = next(s for s in self.store.get_slots() if s["id"] == sid)
                return SlotStatus(
                    slot_id=sid,
                    label=meta["label"],
                    signed_in=self.store.has_slot_auth(sid),
                    is_active=is_active,
                    error=sanitize_text(str(exc), 120),
                )

        def _run_inactive_staggered() -> None:
            queried_signed_in = 0
            for sid in inactive_slots:
                if self._cancel.is_set():
                    break
                signed_in = self.store.has_slot_auth(sid)
                if signed_in and queried_signed_in > 0:
                    if self._cancel.wait(random.uniform(1.0, 2.0)):
                        break
                st = _query_one(sid, False)
                if signed_in:
                    queried_signed_in += 1
                if not self._cancel.is_set():
                    self.slotUpdated.emit(self.generation, st)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [pool.submit(_query_one, sid, True) for sid in active_slots]
            if inactive_slots:
                inact_fut = pool.submit(_run_inactive_staggered)
            else:
                inact_fut = None
            for fut in as_completed(futs):
                if self._cancel.is_set():
                    break
                st = fut.result()
                self.slotUpdated.emit(self.generation, st)
            if inact_fut is not None:
                inact_fut.result()
        self.allDone.emit(time.time())


class SwitchWorker(QThread):
    finishedSwitch = Signal(int, bool, str)

    def __init__(self, store: SlotStore, target_slot_id: int) -> None:
        super().__init__()
        self.store = store
        self.target_slot_id = target_slot_id
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def _rollback_switch(
        self,
        backup_bytes: bytes | None,
        backup_status: str,
        prev_active: int,
        lock: SwitchLock | None = None,
    ) -> bool:
        if lock is not None and not lock.heartbeat():
            log_event("Откат переключения отменён: потеряно владение switch.lock")
            return False
        try:
            stopped = terminate_antigravity_processes(timeout_sec=6.0)
        except Exception:
            stopped = False
        if not stopped:
            log_event("Откат переключения отложен: не удалось остановить процессы Antigravity")
            return False
        if lock is not None and not lock.heartbeat():
            log_event("Откат переключения отменён после остановки: потеряно владение switch.lock")
            return False
        restored = False
        try:
            restored = bool(self.store.restore_transaction_backup(backup_bytes, backup_status))
        except Exception:
            restored = False
        if restored:
            try:
                self.store.set_active_slot(prev_active)
            except Exception:
                pass
        return restored

    def run(self) -> None:
        if self.store.is_recovery_blocked():
            self.finishedSwitch.emit(
                self.target_slot_id,
                False,
                "Требуется восстановление незавершённой операции (pending_tx.json)",
            )
            return
        lock = SwitchLock(self.store.switch_lock_path)
        prev_active = self.store.get_active_slot()
        backup_status = "none"
        backup_bytes: bytes | None = None
        mutated_live = False
        lost_lock = False
        try:
            pre_blob = self.store.load_slot_blob(self.target_slot_id)
            ok, _obj, err = validate_credential_blob(pre_blob)
            if not ok or pre_blob is None:
                self.finishedSwitch.emit(self.target_slot_id, False, err or "Слот пуст или повреждён")
                return

            lock.acquire()
            if self._cancel.is_set():
                self.finishedSwitch.emit(self.target_slot_id, False, "Переключение отменено")
                return

            # Terminate processes FIRST so backup and target reload capture post-exit rotations
            if not terminate_antigravity_processes(timeout_sec=7.0):
                self.finishedSwitch.emit(
                    self.target_slot_id,
                    False,
                    "Не удалось закрыть все процессы Antigravity.exe / language_server.exe",
                )
                return

            if not lock.heartbeat():
                lost_lock = True
                self.finishedSwitch.emit(self.target_slot_id, False, "Потеряна блокировка переключения")
                return

            self.store.sync_active_slot_with_live()
            prev_active = self.store.get_active_slot()
            backup_status, backup_bytes = self.store.capture_transaction_backup()
            if backup_status in ("corrupt", "error"):
                msg = (
                    "Текущий вход повреждён — переключение отменено для защиты данных"
                    if backup_status == "corrupt"
                    else "Не удалось прочитать текущий вход в Credential Manager"
                )
                self.finishedSwitch.emit(self.target_slot_id, False, msg)
                return

            if self._cancel.is_set() or not lock.heartbeat():
                lost_lock = not lock._active
                self.finishedSwitch.emit(self.target_slot_id, False, "Переключение отменено")
                return

            # Atomically read latest target blob & generation and write live under store lock
            _written_blob, written_gen = self.store.write_slot_to_live_atomic(self.target_slot_id)
            mutated_live = True
            self.store.set_active_slot(self.target_slot_id)

            # Re-check if a late in-flight refresh updated target slot between live write & set_active_slot
            if self.store.get_slot_generation(self.target_slot_id) != written_gen:
                if not lock.heartbeat():
                    lost_lock = True
                    self.finishedSwitch.emit(self.target_slot_id, False, "Потеряна блокировка переключения")
                    return
                _written_blob, written_gen = self.store.write_slot_to_live_atomic(self.target_slot_id)

            launched, lerr = _launch_antigravity_relayed()
            if not launched:
                self._rollback_switch(backup_bytes, backup_status, prev_active, lock=lock)
                self.finishedSwitch.emit(self.target_slot_id, False, lerr)
                return

            log_event(f"Переключён аккаунт Antigravity на слот {self.target_slot_id}")
            time.sleep(1.5)
            if not lock.heartbeat():
                lost_lock = True
                log_event("Потеряна блокировка в конце переключения")
                self.finishedSwitch.emit(self.target_slot_id, False, "Потеряна блокировка переключения")
                return
            if self.store.get_slot_generation(self.target_slot_id) != written_gen:
                # Target slot rotated during launch: NEVER leave stale live advertised as active
                try:
                    if lock.heartbeat():
                        self.store.set_active_slot(0)
                except Exception:
                    pass
                log_event("Токен целевого слота обновился во время запуска — active_slot сброшен в 0 для безопасности")
                self.finishedSwitch.emit(
                    self.target_slot_id,
                    False,
                    "Токен слота обновился во время переключения — повторите",
                )
                return
            self.finishedSwitch.emit(self.target_slot_id, True, "")
        except Exception as exc:
            if mutated_live and not lost_lock and lock.heartbeat():
                restored = self._rollback_switch(backup_bytes, backup_status, prev_active, lock=lock)
                if restored:
                    try:
                        _launch_antigravity_relayed()
                    except Exception:
                        pass
            msg = sanitize_text(str(exc), 120) or "Ошибка переключения аккаунта"
            log_event(f"Ошибка переключения на слот {self.target_slot_id}: {msg}")
            self.finishedSwitch.emit(self.target_slot_id, False, msg)
        finally:
            lock.release()


class LoginWorker(QThread):
    finishedLogin = Signal(int, bool, str)

    def __init__(self, store: SlotStore, slot_id: int, timeout_sec: float = 300.0) -> None:
        super().__init__()
        self.store = store
        self.slot_id = slot_id
        self.timeout_sec = timeout_sec
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def _rollback(
        self,
        backup_bytes: bytes | None,
        backup_status: str,
        prev_active: int,
        lock: SwitchLock | None = None,
    ) -> bool:
        if lock is not None and not lock.heartbeat():
            log_event("Откат входа отменён: потеряно владение switch.lock")
            return False
        try:
            stopped = terminate_antigravity_processes(timeout_sec=6.0)
        except Exception:
            stopped = False
        if not stopped:
            log_event("Откат входа отложен: не удалось остановить процессы Antigravity")
            return False
        if lock is not None and not lock.heartbeat():
            log_event("Откат входа отменён после остановки: потеряно владение switch.lock")
            return False
        restored = False
        try:
            restored = bool(self.store.restore_transaction_backup(backup_bytes, backup_status))
        except Exception:
            restored = False
        if restored:
            try:
                self.store.set_active_slot(prev_active)
            except Exception:
                pass
            if backup_status == "ok":
                try:
                    _launch_antigravity_relayed()
                except Exception:
                    pass
        return restored

    def run(self) -> None:
        if self.store.is_recovery_blocked():
            self.finishedLogin.emit(
                self.slot_id,
                False,
                "Требуется восстановление незавершённой операции (pending_tx.json)",
            )
            return
        lock = SwitchLock(self.store.switch_lock_path)
        prev_active = self.store.get_active_slot()
        backup_status = "none"
        backup_bytes: bytes | None = None
        deleted = False
        entered_login = False
        lost_lock = False
        try:
            lock.acquire()
            if not terminate_antigravity_processes(timeout_sec=7.0):
                self.finishedLogin.emit(self.slot_id, False, "Не удалось закрыть Antigravity перед входом")
                return

            if not lock.heartbeat():
                lost_lock = True
                self.finishedLogin.emit(self.slot_id, False, "Потеряна блокировка переключения")
                return

            self.store.sync_active_slot_with_live()
            prev_active = self.store.get_active_slot()
            backup_status, backup_bytes = self.store.capture_transaction_backup()
            if backup_status in ("corrupt", "error"):
                msg = (
                    "Текущий вход повреждён — вход в новый слот отменён для защиты данных"
                    if backup_status == "corrupt"
                    else "Не удалось прочитать текущий вход в Credential Manager"
                )
                self.finishedLogin.emit(self.slot_id, False, msg)
                return

            if backup_status == "ok":
                del_ok = self.store.delete_live_credential()
                if del_ok:
                    deleted = True
                post_status, _post_live, _post_obj = self.store.inspect_live_credential()
                if not del_ok or post_status != "missing":
                    if deleted:
                        self._rollback(backup_bytes, backup_status, prev_active, lock=lock)
                    self.finishedLogin.emit(
                        self.slot_id,
                        False,
                        "Не удалось очистить прежний вход перед авторизацией",
                    )
                    return

            launched, lerr = _launch_antigravity_relayed()
            if not launched:
                if deleted:
                    self._rollback(backup_bytes, backup_status, prev_active, lock=lock)
                self.finishedLogin.emit(self.slot_id, False, lerr)
                return
            entered_login = True

            deadline = time.monotonic() + self.timeout_sec
            last_hb = time.monotonic()
            while time.monotonic() < deadline:
                if self._cancel.is_set():
                    if not lock.heartbeat():
                        lost_lock = True
                        self.finishedLogin.emit(self.slot_id, False, "Потеряна блокировка переключения")
                        return
                    log_event(f"Вход в слот {self.slot_id} отменён — откат")
                    self._rollback(backup_bytes, backup_status, prev_active, lock=lock)
                    self.finishedLogin.emit(self.slot_id, False, "Вход отменён")
                    return
                if time.monotonic() - last_hb >= 10.0:
                    if not lock.heartbeat():
                        lost_lock = True
                        log_event(f"Потеряна блокировка во время входа в слот {self.slot_id} — откат запрещён")
                        self.finishedLogin.emit(self.slot_id, False, "Потеряна блокировка переключения")
                        return
                    last_hb = time.monotonic()
                try:
                    live = self.store.read_live_credential()
                except Exception:
                    live = None
                ok, obj, _err = validate_credential_blob(live)
                if ok and live is not None and obj is not None:
                    time.sleep(1.0)
                    if self._cancel.is_set():
                        if not lock.heartbeat():
                            lost_lock = True
                            self.finishedLogin.emit(self.slot_id, False, "Потеряна блокировка переключения")
                            return
                        log_event(f"Вход в слот {self.slot_id} отменён после стабилизации — откат")
                        self._rollback(backup_bytes, backup_status, prev_active, lock=lock)
                        self.finishedLogin.emit(self.slot_id, False, "Вход отменён")
                        return
                    try:
                        live2 = self.store.read_live_credential()
                    except Exception:
                        live2 = None
                    ok2, obj2, _err2 = validate_credential_blob(live2)
                    final_blob = live2 if (ok2 and live2 is not None) else live
                    if self._cancel.is_set():
                        if not lock.heartbeat():
                            lost_lock = True
                            self.finishedLogin.emit(self.slot_id, False, "Потеряна блокировка переключения")
                            return
                        self._rollback(backup_bytes, backup_status, prev_active, lock=lock)
                        self.finishedLogin.emit(self.slot_id, False, "Вход отменён")
                        return
                    if not lock.heartbeat():
                        lost_lock = True
                        log_event(f"Потеряна блокировка перед сохранением слота {self.slot_id} — откат запрещён")
                        self.finishedLogin.emit(self.slot_id, False, "Потеряна блокировка переключения")
                        return
                    self.store.commit_login_slot(self.slot_id, final_blob)
                    fp = fingerprint_from_cred(obj2 if ok2 else obj)
                    log_event(f"Выполнен вход в слот {self.slot_id} (fp={fp[:8]})")
                    self.finishedLogin.emit(self.slot_id, True, "")
                    return
                time.sleep(1.0)

            if not lock.heartbeat():
                lost_lock = True
                self.finishedLogin.emit(self.slot_id, False, "Потеряна блокировка переключения")
                return
            log_event(f"Таймаут входа в слот {self.slot_id} — откат")
            self._rollback(backup_bytes, backup_status, prev_active, lock=lock)
            self.finishedLogin.emit(self.slot_id, False, "Время ожидания входа истекло")
        except Exception as exc:
            if (deleted or entered_login) and not lost_lock and lock.heartbeat():
                self._rollback(backup_bytes, backup_status, prev_active, lock=lock)
            msg = sanitize_text(str(exc), 120) or "Ошибка входа в аккаунт"
            self.finishedLogin.emit(self.slot_id, False, msg)
        finally:
            lock.release()


# ---------------------------------------------------------------------------
# UI Windows
# ---------------------------------------------------------------------------

BADGE_HEIGHT = 16
BADGE_MIN_WIDTH = 28


class BadgeWindow(QWidget):
    clicked = Signal()
    dragMoved = Signal(int, int)
    dragFinished = Signal()
    refreshRequested = Signal()
    resetPosRequested = Signal()
    quitRequested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setCursor(Qt.PointingHandCursor)

        self._hover = False
        self._menu_open = False
        self._press_pos: QPoint | None = None
        self._dragging = False
        self._did_drag = False
        self._hwnd = 0
        self._lang = DEFAULT_LANGUAGE
        self._summary_text = "AG —/5"
        self._display_text = "--"

        self._font = QFont("Segoe UI")
        self._font.setPointSizeF(9.6)
        self._font.setWeight(QFont.DemiBold)

        self._sync_size()
        self.setToolTip(tr(self._lang, "badge_tooltip"))

    @property
    def is_menu_open(self) -> bool:
        return self._menu_open

    @property
    def summary_text(self) -> str:
        return self._summary_text

    @property
    def display_text(self) -> str:
        return self._display_text

    def _sync_size(self) -> None:
        fm = QFontMetrics(self._font)
        w = max(BADGE_MIN_WIDTH, fm.horizontalAdvance(self._display_text) + 10)
        if self.width() != w or self.height() != BADGE_HEIGHT:
            self.setFixedSize(w, BADGE_HEIGHT)

    def ensure_native_style(self) -> int:
        if not self._hwnd:
            self._hwnd = int(self.winId())
            apply_overlay_exstyle(self._hwnd)
        return self._hwnd

    def update_summary(self, summary: dict[str, Any], loading: bool = False, lang: str = DEFAULT_LANGUAGE) -> None:
        self._lang = normalize_language(lang)
        signed = summary["signed_count"]
        free = summary["free_count"]
        pct = summary["active_pct"]
        if loading and signed == 0:
            txt = "AG …"
            disp = "…"
        elif pct is not None:
            txt = f"AG {free}/{signed} · {pct}%"
            disp = f"{pct}%"
        elif signed > 0:
            txt = f"AG {free}/{signed}"
            disp = "--"
        else:
            txt = tr(self._lang, "badge_empty")
            disp = "--"
        self._summary_text = txt
        self._display_text = disp
        self._sync_size()
        self.setToolTip(f"{txt} — {tr(self._lang, 'badge_tooltip')}")
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        rect = QRectF(0.0, 0.0, float(self.width()), float(self.height()))
        path = QPainterPath()
        path.addRoundedRect(rect, 3.5, 3.5)
        bg = QColor(38, 38, 44, 250) if self._hover else QColor(22, 22, 26, 242)
        p.fillPath(path, bg)
        p.setFont(self._font)
        p.setPen(QColor(COLOR_YELLOW))
        p.drawText(self.rect(), Qt.AlignCenter, self._display_text)

    def enterEvent(self, _event) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, _event) -> None:
        self._hover = False
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._press_pos = event.globalPosition().toPoint()
            self._did_drag = False
            self._dragging = bool(event.modifiers() & Qt.ShiftModifier)
            event.accept()
        elif event.button() == Qt.RightButton:
            event.accept()

    def _open_context_menu(self, global_pos: QPoint) -> None:
        if self._menu_open:
            return
        self._menu_open = True
        menu = QMenu(None)
        try:
            menu.setWindowFlags(Qt.Popup | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
            menu.setStyleSheet(
                "QMenu { background: #26262b; color: #f5f5f7; border: 1px solid rgba(255,255,255,0.14); "
                "border-radius: 8px; padding: 4px; font-size: 12px; }"
                "QMenu::item { padding: 5px 14px; border-radius: 5px; }"
                "QMenu::item:selected { background: rgba(255,255,255,0.14); }"
            )
            a_open = menu.addAction(tr(self._lang, "menu_toggle_panel"))
            a_ref = menu.addAction(tr(self._lang, "menu_refresh"))
            a_rst = menu.addAction(tr(self._lang, "menu_reset_pos"))
            menu.addSeparator()
            a_quit = menu.addAction(tr(self._lang, "menu_quit"))
            anchor = QPoint(global_pos.x(), self.frameGeometry().bottom() + 24)

            def _focus_menu() -> None:
                if menu.isVisible():
                    set_foreground_window(int(menu.winId()))
                    menu.activateWindow()
                    menu.raise_()

            QTimer.singleShot(0, _focus_menu)
            chosen = menu.exec(anchor)
            if chosen == a_open:
                self.clicked.emit()
            elif chosen == a_ref:
                self.refreshRequested.emit()
            elif chosen == a_rst:
                self.resetPosRequested.emit()
            elif chosen == a_quit:
                self.quitRequested.emit()
        finally:
            menu.deleteLater()
            self._menu_open = False

    def mouseMoveEvent(self, event) -> None:
        if self._press_pos is not None and self._dragging:
            cur = event.globalPosition().toPoint()
            delta = cur - self._press_pos
            if delta.manhattanLength() >= 2:
                self._did_drag = True
                self._press_pos = cur
                self.dragMoved.emit(delta.x(), delta.y())
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            if self._did_drag:
                self.dragFinished.emit()
            else:
                self.clicked.emit()
            self._press_pos = None
            self._dragging = False
            self._did_drag = False
            event.accept()
        elif event.button() == Qt.RightButton:
            event.accept()
            pos = event.globalPosition().toPoint()
            QTimer.singleShot(0, lambda p=pos: self._open_context_menu(p))


class LimitsPanel(QWidget):
    refreshRequested = Signal()
    closeRequested = Signal()
    deactivated = Signal()
    displayModeSelected = Signal(str)
    languageSelected = Signal(str)
    switchRequested = Signal(int)
    loginRequested = Signal(int)
    cancelLoginRequested = Signal(int)
    renameRequested = Signal(int)
    clearRequested = Signal(int)
    retryRequested = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedWidth(426)
        self._hwnd = 0
        self._lang = DEFAULT_LANGUAGE
        self._display_mode = "remaining"

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(7)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 2, 2)
        hdr.setSpacing(7)

        self.title_lbl = QLabel(tr(self._lang, "panel_title"))
        self.title_lbl.setStyleSheet(f"color: {COLOR_TEXT}; font-size: 13.5px; font-weight: 700; background: transparent;")

        self.updated_lbl = QLabel(tr(self._lang, "loading"))
        self.updated_lbl.setStyleSheet(f"color: {COLOR_MUTED}; font-size: 10.5px; background: transparent;")

        self.refresh_btn = QPushButton("↻")
        self.refresh_btn.setFixedSize(24, 24)
        self.refresh_btn.setCursor(Qt.PointingHandCursor)
        self.refresh_btn.setToolTip(tr(self._lang, "refresh_tip"))
        self.refresh_btn.setStyleSheet(
            "QPushButton { color: #d4d4d8; background: transparent; border: none; border-radius: 6px; font-size: 14px; }"
            "QPushButton:hover { color: #ffffff; background: rgba(255,255,255,0.12); }"
        )
        self.refresh_btn.clicked.connect(self.refreshRequested.emit)

        self.settings_btn = QPushButton("⋯")
        self.settings_btn.setFixedSize(24, 24)
        self.settings_btn.setCursor(Qt.PointingHandCursor)
        self.settings_btn.setToolTip(tr(self._lang, "settings_tip"))
        self.settings_btn.setStyleSheet(
            "QPushButton { color: #d4d4d8; background: transparent; border: none; border-radius: 6px; font-size: 14px; }"
            "QPushButton:hover { color: #ffffff; background: rgba(255,255,255,0.12); }"
        )
        self.settings_btn.clicked.connect(self._open_settings_menu)

        self.close_btn = QPushButton("×")
        self.close_btn.setFixedSize(24, 24)
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.setToolTip(tr(self._lang, "close_tip"))
        self.close_btn.setStyleSheet(
            "QPushButton { color: #d4d4d8; background: transparent; border: none; border-radius: 6px; font-size: 16px; }"
            "QPushButton:hover { color: #ffffff; background: rgba(255,255,255,0.12); }"
        )
        self.close_btn.clicked.connect(self.closeRequested.emit)

        hdr.addWidget(self.title_lbl)
        hdr.addStretch(1)
        hdr.addWidget(self.updated_lbl)
        hdr.addWidget(self.refresh_btn)
        hdr.addWidget(self.settings_btn)
        hdr.addWidget(self.close_btn)
        outer.addLayout(hdr)

        self.cards: dict[int, SlotCardWidget] = {}
        for sid in range(1, MAX_SLOTS + 1):
            card = SlotCardWidget(sid)
            card.switchRequested.connect(self.switchRequested.emit)
            card.loginRequested.connect(self.loginRequested.emit)
            card.cancelLoginRequested.connect(self.cancelLoginRequested.emit)
            card.renameRequested.connect(self.renameRequested.emit)
            card.clearRequested.connect(self.clearRequested.emit)
            card.retryRequested.connect(self.retryRequested.emit)
            self.cards[sid] = card
            outer.addWidget(card)

        self.footer_lbl = QLabel(self._default_footer())
        self.footer_lbl.setStyleSheet("color: #84848e; font-size: 10px; background: transparent; padding-left: 2px;")
        outer.addWidget(self.footer_lbl)

    def _default_footer(self) -> str:
        return tr(self._lang, "footer_direct" if DIRECT_LAUNCH_MODE else "footer_relay")

    def _build_settings_menu(self) -> tuple[QMenu, dict[Any, tuple[str, str]]]:
        menu = QMenu(self)
        menu.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        menu.setStyleSheet(
            "QMenu { background: #26262b; color: #f5f5f7; border: 1px solid rgba(255,255,255,0.14); "
            "border-radius: 8px; padding: 4px; font-size: 12px; }"
            "QMenu::item { padding: 5px 14px; border-radius: 5px; }"
            "QMenu::item:selected { background: rgba(255,255,255,0.14); }"
        )
        mapping: dict[Any, tuple[str, str]] = {}
        a_rem = menu.addAction(f"{_menu_check_prefix(self._display_mode == 'remaining')}{tr(self._lang, 'mode_remaining')}")
        a_used = menu.addAction(f"{_menu_check_prefix(self._display_mode == 'used')}{tr(self._lang, 'mode_used')}")
        mapping[a_rem] = ("mode", "remaining")
        mapping[a_used] = ("mode", "used")
        menu.addSeparator()
        a_ru = menu.addAction(f"{_menu_check_prefix(self._lang == 'ru')}{tr(self._lang, 'lang_ru')}")
        a_en = menu.addAction(f"{_menu_check_prefix(self._lang == 'en')}{tr(self._lang, 'lang_en')}")
        mapping[a_ru] = ("lang", "ru")
        mapping[a_en] = ("lang", "en")
        return menu, mapping

    def _open_settings_menu(self) -> None:
        menu, mapping = self._build_settings_menu()
        menu.adjustSize()
        menu_w = max(menu.sizeHint().width(), menu.width())
        anchor = self.settings_btn.mapToGlobal(QPoint(self.settings_btn.width() - menu_w, self.settings_btn.height() + 2))
        chosen = menu.exec(anchor)
        item = mapping.get(chosen)
        if not item:
            return
        kind, value = item
        if kind == "mode":
            self.displayModeSelected.emit(value)
        elif kind == "lang":
            self.languageSelected.emit(value)

    def ensure_native_style(self) -> int:
        if not self._hwnd:
            self._hwnd = int(self.winId())
        return self._hwnd

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect, 16, 16)
        p.fillPath(path, QColor(24, 24, 28, 242))
        p.setPen(QPen(QColor(255, 255, 255, 38), 1))
        p.drawPath(path)

    def update_view(
        self,
        statuses: list[SlotStatus],
        summary: dict[str, Any],
        last_updated: float | None,
        refreshing: bool,
        switching: bool,
        display_mode: str = "remaining",
        lang: str = DEFAULT_LANGUAGE,
        footer_note: str = "",
    ) -> None:
        self._lang = normalize_language(lang)
        self._display_mode = "used" if display_mode == "used" else "remaining"
        self.title_lbl.setText(tr(self._lang, "panel_title"))
        self.refresh_btn.setToolTip(tr(self._lang, "refresh_tip"))
        self.settings_btn.setToolTip(tr(self._lang, "settings_tip"))
        self.close_btn.setToolTip(tr(self._lang, "close_tip"))
        if refreshing:
            self.updated_lbl.setText(tr(self._lang, "refreshing"))
            self.refresh_btn.setEnabled(False)
        elif last_updated:
            self.updated_lbl.setText(tr(self._lang, "updated_at", ts=format_updated_time(last_updated)))
            self.refresh_btn.setEnabled(True)
        else:
            self.updated_lbl.setText(tr(self._lang, "never_updated"))
            self.refresh_btn.setEnabled(True)

        now = time.time()
        for st in statuses:
            card = self.cards.get(st.slot_id)
            if card:
                card.update_status(st, busy_switching=switching, display_mode=self._display_mode, lang=self._lang, now=now)
        self.footer_lbl.setText(footer_note or self._default_footer())
        self.adjustSize()

    def refresh_etas(self, lang: str | None = None) -> None:
        eff_lang = normalize_language(lang if lang is not None else self._lang)
        now = time.time()
        for card in self.cards.values():
            card.refresh_etas(lang=eff_lang, now=now)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and not self.isActiveWindow():
            self.deactivated.emit()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.closeRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------

class OverlayController:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.store = SlotStore()
        self.store.import_live_auth_if_needed()
        self.tracker = AntigravityWindowTracker()
        self.ui_cfg = self.store.get_ui_config()

        self.statuses: dict[int, SlotStatus] = {}
        active_id = self.store.get_active_slot()
        for meta in self.store.get_slots():
            sid = meta["id"]
            cached = self.store.load_cached_windows(sid)
            self.statuses[sid] = SlotStatus(
                slot_id=sid,
                label=meta["label"],
                signed_in=self.store.has_slot_auth(sid),
                is_active=(sid == active_id),
                plan_type=meta.get("plan_type") or "",
                account_fingerprint=meta.get("fingerprint") or "",
                updated_at=meta.get("updated_at"),
                gemini_5h=cached.get("gemini_5h"),
                gemini_weekly=cached.get("gemini_weekly"),
                claude_5h=cached.get("claude_5h"),
                claude_weekly=cached.get("claude_weekly"),
                loading=self.store.has_slot_auth(sid),
            )

        self.last_updated: float | None = None
        self.footer_note = ""
        self._refresh_generation = 0
        self._refresh_busy = False
        self._switch_busy = False
        self._shutting_down = False
        self._last_inactive_refresh_ts: float | None = None
        self._panel_open = False
        self._panel_opened_at = 0.0
        self._threads: set[QThread] = set()
        self._login_workers: dict[int, LoginWorker] = {}
        self._last_badge_rect_phys: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._drag_start_offset: tuple[int, int] | None = None
        self._drag_accum: tuple[int, int] = (0, 0)

        self.badge = BadgeWindow()
        self.panel = LimitsPanel()

        self.badge.clicked.connect(self.toggle_panel)
        self.badge.dragMoved.connect(self._on_badge_drag)
        self.badge.dragFinished.connect(self._on_badge_drag_end)
        self.badge.refreshRequested.connect(self.start_refresh)
        self.badge.resetPosRequested.connect(self._reset_badge_pos)
        self.badge.quitRequested.connect(self.request_quit)

        self.panel.refreshRequested.connect(self.start_refresh)
        self.panel.closeRequested.connect(self.hide_panel)
        self.panel.deactivated.connect(self._on_panel_deactivated)
        self.panel.displayModeSelected.connect(self._set_display_mode)
        self.panel.languageSelected.connect(self._set_language)
        self.panel.switchRequested.connect(self._start_switch)
        self.panel.loginRequested.connect(self._start_login)
        self.panel.cancelLoginRequested.connect(self._cancel_login)
        self.panel.renameRequested.connect(self._rename_slot)
        self.panel.clearRequested.connect(self._clear_slot)
        self.panel.retryRequested.connect(lambda sid: self.start_refresh([sid]))

        self.track_timer = QTimer()
        self.track_timer.setInterval(180)
        self.track_timer.timeout.connect(self._on_track_tick)

        self.refresh_timer = QTimer()
        self.refresh_timer.setInterval(DEFAULT_REFRESH_INTERVAL_SEC * 1000)
        self.refresh_timer.timeout.connect(lambda: self.start_refresh(auto=True))

        self.eta_timer = QTimer()
        self.eta_timer.setInterval(30_000)
        self.eta_timer.timeout.connect(self.panel.refresh_etas)

        self._render()
        if args.standalone:
            self._show_standalone()
        try:
            if os.path.isfile(self.store.shutdown_flag_path):
                os.remove(self.store.shutdown_flag_path)
        except OSError:
            pass
        self.track_timer.start()
        self.refresh_timer.start()
        self.eta_timer.start()
        QTimer.singleShot(400, self.start_refresh)

    def _track_thread(self, thr: QThread) -> None:
        self._threads.add(thr)

        def _on_finished() -> None:
            self._threads.discard(thr)
            if isinstance(thr, RefreshWorker) and not any(
                isinstance(t, RefreshWorker) and t.isRunning() for t in self._threads
            ):
                self._refresh_busy = False

        thr.finished.connect(_on_finished)

    def request_quit(self) -> None:
        """Deferred cooperative quit: cancel active workers and wait cleanly before exiting."""
        self.shutdown()
        if not any(t.isRunning() for t in self._threads):
            QApplication.quit()
        else:
            QTimer.singleShot(250, self.request_quit)

    def _ordered_statuses(self) -> list[SlotStatus]:
        items = [self.statuses[i] for i in range(1, MAX_SLOTS + 1)]
        apply_duplicate_markers(items)
        return items

    def _render(self) -> None:
        items = self._ordered_statuses()
        mode = self.ui_cfg.get("display_mode", "remaining")
        lang = normalize_language(self.ui_cfg.get("language", DEFAULT_LANGUAGE))
        summary = compute_summary(items, display_mode=mode)
        self.badge.update_summary(summary, loading=self._refresh_busy, lang=lang)
        self.panel.update_view(
            items,
            summary,
            self.last_updated,
            refreshing=self._refresh_busy,
            switching=self._switch_busy or bool(self._login_workers),
            display_mode=mode,
            lang=lang,
            footer_note=self.footer_note,
        )

    def _show_standalone(self) -> None:
        scr = QGuiApplication.primaryScreen()
        geo = scr.availableGeometry() if scr else QRect(0, 0, 1280, 720)
        self.badge.move(geo.right() - self.badge.width() - 40, geo.top() + 24)
        self.badge.show()
        self.badge.ensure_native_style()

    def _position_panel_near_badge(self) -> None:
        self.panel.adjustSize()
        b_geo = self.badge.frameGeometry()
        scr = QGuiApplication.screenAt(b_geo.center()) or QGuiApplication.primaryScreen()
        avail = scr.availableGeometry() if scr else QRect(0, 0, 1280, 720)
        x = b_geo.right() - self.panel.width()
        y = b_geo.bottom() + 24
        x = max(avail.left() + 8, min(x, avail.right() - self.panel.width() - 8))
        if y + self.panel.height() > avail.bottom() - 8:
            y = max(avail.top() + 8, b_geo.top() - self.panel.height() - 24)
        self.panel.move(x, y)

    def toggle_panel(self) -> None:
        if self._panel_open:
            self.hide_panel()
        else:
            self._panel_open = True
            self._panel_opened_at = time.monotonic()
            self._render()
            self._position_panel_near_badge()
            self.panel.show()
            self.panel.ensure_native_style()
            self.panel.activateWindow()
            self.panel.raise_()

    def hide_panel(self) -> None:
        self._panel_open = False
        self.panel.hide()

    def _on_panel_deactivated(self) -> None:
        QTimer.singleShot(40, self._maybe_close_on_outside_click)

    def _maybe_close_on_outside_click(self) -> None:
        if not self._panel_open or self.panel.isActiveWindow():
            return
        if (time.monotonic() - self._panel_opened_at) < 0.25:
            return
        if QApplication.activePopupWidget() is not None or QApplication.activeModalWidget() is not None:
            return
        if QApplication.activeWindow() in (self.panel, self.badge):
            return
        if self.badge.isVisible() and self.badge.frameGeometry().contains(QCursor.pos()):
            return
        self.hide_panel()

    def _lang(self) -> str:
        return normalize_language(self.ui_cfg.get("language", DEFAULT_LANGUAGE))

    def _set_display_mode(self, mode: str) -> None:
        nxt = "used" if mode == "used" else "remaining"
        if self.ui_cfg.get("display_mode") == nxt:
            return
        self.ui_cfg["display_mode"] = nxt
        self.store.update_ui_config(display_mode=nxt)
        self._render()

    def _set_language(self, lang: str) -> None:
        nxt = normalize_language(lang)
        if self.ui_cfg.get("language") == nxt:
            return
        self.ui_cfg["language"] = nxt
        self.store.update_ui_config(language=nxt)
        self._render()

    def _on_badge_drag(self, dx: int, dy: int) -> None:
        if self._drag_start_offset is None:
            self._drag_start_offset = (
                int(self.ui_cfg.get("x_offset_from_right", DEFAULT_X_OFFSET_FROM_RIGHT)),
                int(self.ui_cfg.get("y_offset_from_top", DEFAULT_Y_OFFSET_FROM_TOP)),
            )
            self._drag_accum = (0, 0)
        self._drag_accum = (self._drag_accum[0] + dx, self._drag_accum[1] + dy)
        self.ui_cfg["x_offset_from_right"] = max(40, min(2000, self._drag_start_offset[0] - self._drag_accum[0]))
        self.ui_cfg["y_offset_from_top"] = max(0, min(600, self._drag_start_offset[1] + self._drag_accum[1]))
        if self.args.standalone:
            nx = self.badge.x() + dx
            ny = self.badge.y() + dy
            screen = QGuiApplication.screenAt(QPoint(nx, ny)) or QGuiApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                max_x = max(avail.left(), avail.right() - self.badge.width() + 1)
                max_y = max(avail.top(), avail.bottom() - self.badge.height() + 1)
                nx = max(avail.left(), min(max_x, nx))
                ny = max(avail.top(), min(max_y, ny))
            self.badge.move(nx, ny)

    def _on_badge_drag_end(self) -> None:
        self._drag_start_offset = None
        self.store.update_ui_config(
            x_offset_from_right=self.ui_cfg["x_offset_from_right"],
            y_offset_from_top=self.ui_cfg["y_offset_from_top"],
        )

    def _reset_badge_pos(self) -> None:
        self.ui_cfg["x_offset_from_right"] = DEFAULT_X_OFFSET_FROM_RIGHT
        self.ui_cfg["y_offset_from_top"] = DEFAULT_Y_OFFSET_FROM_TOP
        self.store.update_ui_config(
            x_offset_from_right=DEFAULT_X_OFFSET_FROM_RIGHT,
            y_offset_from_top=DEFAULT_Y_OFFSET_FROM_TOP,
        )

    def _on_track_tick(self) -> None:
        if os.path.isfile(self.store.shutdown_flag_path):
            try:
                os.remove(self.store.shutdown_flag_path)
            except OSError:
                pass
            self.request_quit()
            return
        if self.args.standalone:
            return
        hwnd, rect, is_min, _is_fg, pids = self.tracker.find_window()
        if not hwnd or is_min or (rect[2] - rect[0]) < 320:
            self.badge.hide()
            if self._panel_open and not self._login_workers and not self._switch_busy:
                self.hide_panel()
            return

        dpi = get_window_dpi_scale(hwnd)
        bw_phys = max(1, round(self.badge.width() * dpi))
        bh_phys = max(1, round(self.badge.height() * dpi))
        b_rect = compute_badge_geometry(
            rect,
            dpi,
            bw_phys,
            bh_phys,
            int(self.ui_cfg.get("x_offset_from_right", DEFAULT_X_OFFSET_FROM_RIGHT)),
            int(self.ui_cfg.get("y_offset_from_top", DEFAULT_Y_OFFSET_FROM_TOP)),
        )
        own = {self.badge.ensure_native_style()}
        if self._panel_open:
            own.add(self.panel.ensure_native_style())
        popup_open = self.badge.is_menu_open or QApplication.activePopupWidget() is not None
        ignore_pids = set(pids) | {os.getpid()}
        if not self._panel_open and not popup_open and is_region_occluded(hwnd, b_rect, own, target_pids=ignore_pids):
            self.badge.hide()
            return

        scr = QGuiApplication.screenAt(QPoint(b_rect[0], b_rect[1])) or QGuiApplication.primaryScreen()
        dpr = scr.devicePixelRatio() if scr is not None else self.badge.devicePixelRatioF()
        lx, ly = physical_to_logical(b_rect[0], b_rect[1], dpr)
        if self.badge.x() != lx or self.badge.y() != ly:
            self.badge.move(lx, ly)
        if not self.badge.isVisible():
            self.badge.show()
        if b_rect != self._last_badge_rect_phys:
            self._last_badge_rect_phys = b_rect
            raise_topmost_keep_geom(self.badge.ensure_native_style())

    def shutdown(self) -> bool:
        self._shutting_down = True
        self.track_timer.stop()
        self.refresh_timer.stop()
        self.eta_timer.stop()
        for thr in list(self._threads):
            if hasattr(thr, "cancel"):
                try:
                    thr.cancel()
                except Exception:
                    pass
        all_done = True
        for thr in list(self._threads):
            try:
                if thr.isRunning():
                    finished = thr.wait(4000)
                    if not finished or thr.isRunning():
                        all_done = False
            except Exception:
                all_done = False
        return all_done

    def _invalidate_refresh(self) -> None:
        self._refresh_generation += 1
        for thr in list(self._threads):
            if isinstance(thr, RefreshWorker):
                try:
                    thr.cancel()
                except Exception:
                    pass
        # Keep _refresh_busy True if a RefreshWorker is still finishing I/O so no second overlaps it
        if not any(isinstance(t, RefreshWorker) and t.isRunning() for t in self._threads):
            self._refresh_busy = False

    def start_refresh(self, slot_ids: list[int] | None = None, auto: bool = False) -> None:
        if getattr(self, "_shutting_down", False) or self._refresh_busy or self._switch_busy or self._login_workers:
            return
        effective_ids = slot_ids
        now_mono = time.monotonic()
        if slot_ids is None:
            if (
                auto
                and self._last_inactive_refresh_ts is not None
                and (now_mono - self._last_inactive_refresh_ts) < DEFAULT_INACTIVE_REFRESH_INTERVAL_SEC
            ):
                active_id = self.store.get_active_slot()
                if active_id <= 0:
                    return
                effective_ids = [active_id]
            else:
                self._last_inactive_refresh_ts = now_mono
        self._refresh_generation += 1
        gen = self._refresh_generation
        self._refresh_busy = True
        self._render()
        worker = RefreshWorker(self.store, gen, slot_ids=effective_ids)
        worker.slotUpdated.connect(self._on_slot_updated)
        worker.allDone.connect(lambda ts: self._on_refresh_done(gen, ts))
        self._track_thread(worker)
        worker.start()

    def _on_slot_updated(self, gen: int, status: SlotStatus) -> None:
        if getattr(self, "_shutting_down", False) or gen != self._refresh_generation or self._switch_busy or self._login_workers:
            return
        self.statuses[status.slot_id] = status
        self._render()

    def _on_refresh_done(self, gen: int, ts: float) -> None:
        if not any(isinstance(t, RefreshWorker) and t.isRunning() for t in self._threads):
            self._refresh_busy = False
        if getattr(self, "_shutting_down", False) or gen != self._refresh_generation:
            return
        self._refresh_busy = False
        self.last_updated = ts
        self._render()

    def _has_running_refresh(self) -> bool:
        return any(isinstance(t, RefreshWorker) and t.isRunning() for t in self._threads)

    def _start_switch(self, slot_id: int) -> None:
        if getattr(self, "_shutting_down", False) or self._switch_busy or self._login_workers:
            return
        self._invalidate_refresh()
        if self._has_running_refresh():
            self.footer_note = tr(self._lang(), "note_waiting_refresh")
            self._render()
            QTimer.singleShot(150, lambda sid=slot_id: self._start_switch(sid))
            return
        self._switch_busy = True
        self.footer_note = tr(self._lang(), "note_switching", sid=slot_id)
        self._render()
        w = SwitchWorker(self.store, slot_id)
        w.finishedSwitch.connect(self._on_switch_done)
        self._track_thread(w)
        w.start()

    def _on_switch_done(self, slot_id: int, ok: bool, err: str) -> None:
        self._switch_busy = False
        self.footer_note = ""
        if getattr(self, "_shutting_down", False):
            return
        lang = self._lang()
        if ok:
            act = self.store.get_active_slot()
            for sid, st in self.statuses.items():
                st.is_active = (sid == act)
            QTimer.singleShot(3500, self.start_refresh)
        else:
            msg = translate_backend_message(err, lang) if err else tr(lang, "dlg_switch_failed")
            QMessageBox.warning(self.panel, tr(lang, "dlg_switch_title"), msg)
        self._render()

    def _start_login(self, slot_id: int) -> None:
        if getattr(self, "_shutting_down", False) or self._switch_busy or self._login_workers:
            return
        self._invalidate_refresh()
        if self._has_running_refresh():
            self.footer_note = tr(self._lang(), "note_waiting_refresh")
            self._render()
            QTimer.singleShot(150, lambda sid=slot_id: self._start_login(sid))
            return
        self.statuses[slot_id].logging_in = True
        self.footer_note = tr(self._lang(), "note_waiting_login", sid=slot_id)
        self._render()
        w = LoginWorker(self.store, slot_id)
        self._login_workers[slot_id] = w
        w.finishedLogin.connect(self._on_login_done)
        self._track_thread(w)
        w.start()

    def _cancel_login(self, slot_id: int) -> None:
        w = self._login_workers.get(slot_id)
        if w:
            w.cancel()

    def _on_login_done(self, slot_id: int, ok: bool, err: str) -> None:
        self._login_workers.pop(slot_id, None)
        self.footer_note = ""
        act = self.store.get_active_slot()
        for sid, st in self.statuses.items():
            st.logging_in = False
            st.is_active = (sid == act)
            st.signed_in = self.store.has_slot_auth(sid)
        lang = self._lang()
        if ok:
            QTimer.singleShot(3500, self.start_refresh)
        elif err and err != "Вход отменён":
            QMessageBox.warning(self.panel, tr(lang, "dlg_login_title"), translate_backend_message(err, lang))
        self._render()

    def _rename_slot(self, slot_id: int) -> None:
        lang = self._lang()
        cur = display_slot_label(self.statuses[slot_id].label, lang)
        text, ok = QInputDialog.getText(self.panel, tr(lang, "dlg_rename_title"), tr(lang, "dlg_rename_label"), text=cur)
        if ok:
            clean = self.store.rename_slot(slot_id, text)
            self.statuses[slot_id].label = clean
            self._render()

    def _clear_slot(self, slot_id: int) -> None:
        lang = self._lang()
        if self._switch_busy or self._login_workers:
            QMessageBox.information(self.panel, tr(lang, "dlg_wait_title"), tr(lang, "dlg_wait_clear"))
            return
        shown_label = display_slot_label(self.statuses[slot_id].label, lang)
        reply = QMessageBox.question(
            self.panel,
            tr(lang, "dlg_clear_title"),
            tr(lang, "dlg_clear_text", label=shown_label),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        try:
            self._invalidate_refresh()
            self.store.clear_slot(slot_id)
            st = self.statuses[slot_id]
            st.signed_in = False
            st.plan_type = ""
            st.account_fingerprint = ""
            st.gemini_5h = None
            st.gemini_weekly = None
            st.claude_5h = None
            st.claude_weekly = None
            st.error = ""
            st.note = ""
            self._render()
        except Exception as exc:
            QMessageBox.warning(self.panel, tr(lang, "dlg_err_title"), sanitize_text(str(exc), 120))


def run_smoke_test() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    badge = BadgeWindow()
    panel = LimitsPanel()
    now = time.time()
    sample = [
        SlotStatus(
            slot_id=1,
            label="Antigravity (основной)",
            signed_in=True,
            is_active=True,
            plan_type="Google AI Pro",
            gemini_5h=LimitWindow(used_percent=80, window_kind="5h", resets_at=int(now + 1200)),
            gemini_weekly=LimitWindow(used_percent=35, window_kind="weekly", resets_at=int(now + 360000)),
            claude_5h=LimitWindow(used_percent=0, window_kind="5h"),
            claude_weekly=LimitWindow(used_percent=0, window_kind="weekly"),
            account_fingerprint="abcdef0123456789",
        ),
        SlotStatus(
            slot_id=2,
            label="Antigravity (2)",
            signed_in=True,
            plan_type="Google AI Pro",
            gemini_5h=LimitWindow(used_percent=12, window_kind="5h", resets_at=int(now + 9000)),
            gemini_weekly=LimitWindow(used_percent=20, window_kind="weekly", resets_at=int(now + 500000), cached=True),
            note="неделя Gemini из кэша",
            account_fingerprint="1111222233334444",
        ),
    ] + [SlotStatus(slot_id=i, label=f"Antigravity ({i})") for i in range(3, MAX_SLOTS + 1)]
    apply_duplicate_markers(sample)
    summary = compute_summary(sample, display_mode="remaining")
    badge.update_summary(summary)
    panel.update_view(sample, summary, now, refreshing=False, switching=False, display_mode="remaining")
    badge.show()
    panel.show()
    app.processEvents()
    badge.hide()
    panel.hide()
    print("SMOKE_OK")
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Floating Antigravity Limits & Account Switcher overlay")
    p.add_argument("--standalone", action="store_true", help="Show badge standalone without waiting for Antigravity window")
    p.add_argument("--smoke-test", action="store_true", help="Run headless offscreen UI smoke test and exit")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    if args.smoke_test:
        return run_smoke_test()

    mutex = acquire_single_instance_mutex(MUTEX_NAME)
    if mutex is None:
        return 0
    try:
        app = QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)
        controller = OverlayController(args)
        app.aboutToQuit.connect(controller.shutdown)
        return app.exec()
    finally:
        release_mutex(mutex)


if __name__ == "__main__":
    raise SystemExit(main())
