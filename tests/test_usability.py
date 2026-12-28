"""Первый запуск, запись горячих клавиш, автозапуск, подсказка режима «Авто»,
история на диске и экспорт в CSV."""
import configparser
import csv
import json
import os
import sys
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QKeyEvent
from PyQt5.QtWidgets import QApplication, QLabel

from core import autostart
from core.hints import AutoLanguageHint
from core.shortcuts import HOTKEY_DEFAULTS, format_hotkey, migrate_hotkeys, parse_hotkey
from ui.history_panel import HistoryPanel
from ui.hotkey_edit import HotkeyEdit, hotkey_from_key
from ui.onboarding import OnboardingDialog


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication(sys.argv)


def _press(widget, key, modifiers=Qt.NoModifier):
    event = QKeyEvent(QEvent.KeyPress, key, modifiers)
    widget.keyPressEvent(event)
    return event


def _block(original, translated):
    return SimpleNamespace(original=original, translated=translated)


# ── Горячие клавиши ────────────────────────────────────────────────────

def test_start_stop_and_copy_have_distinct_default_shortcuts():
    combos = [parse_hotkey(v) for v in HOTKEY_DEFAULTS.values() if v]
    assert HOTKEY_DEFAULTS["hotkey_toggle"] and HOTKEY_DEFAULTS["hotkey_copy"]
    assert len(combos) == len(set(combos))


@pytest.mark.parametrize("text", [
    "ctrl+alt+f8", "ctrl+shift+t", "alt+1", "ctrl+alt+shift+win+space", "f9", "ctrl+pageup",
])
def test_format_hotkey_round_trips_through_the_config_format(text):
    assert format_hotkey(*parse_hotkey(text)) == text


def test_existing_config_without_shortcuts_gets_the_new_defaults():
    c = configparser.ConfigParser()
    c.read_dict({"general": {"hotkey_profile": "2", "hotkey_select": "ctrl+alt+f8",
                             "hotkey_toggle": "", "hotkey_copy": ""}})
    migrate_hotkeys(c)
    assert c["general"]["hotkey_toggle"] == HOTKEY_DEFAULTS["hotkey_toggle"]
    assert c["general"]["hotkey_copy"] == HOTKEY_DEFAULTS["hotkey_copy"]
    c["general"]["hotkey_copy"] = ""  # отключено пользователем в Настройках
    migrate_hotkeys(c)
    assert c["general"]["hotkey_copy"] == ""


def test_migration_keeps_user_shortcuts_and_avoids_duplicates():
    c = configparser.ConfigParser()
    c.read_dict({"general": {"hotkey_profile": "2", "hotkey_toggle": "ctrl+alt+f1",
                             "hotkey_pause": HOTKEY_DEFAULTS["hotkey_copy"]}})
    migrate_hotkeys(c)
    assert c["general"]["hotkey_toggle"] == "ctrl+alt+f1"
    assert c["general"].get("hotkey_copy", "") == ""


def test_key_press_becomes_config_string():
    assert hotkey_from_key(Qt.Key_F9, Qt.ControlModifier | Qt.AltModifier) == "ctrl+alt+f9"
    assert hotkey_from_key(Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier) == "ctrl+shift+t"
    assert hotkey_from_key(Qt.Key_F8, Qt.NoModifier) == "f8"
    # Русская раскладка: Qt отдаёт кириллицу, Windows — код физической клавиши.
    assert hotkey_from_key(0x0415, Qt.ControlModifier, native_vk=0x54) == "ctrl+t"
    assert hotkey_from_key(Qt.Key_Exclam, Qt.ControlModifier | Qt.ShiftModifier,
                           native_vk=0x31) == "ctrl+shift+1"


def test_unassignable_presses_are_ignored():
    assert hotkey_from_key(Qt.Key_Control, Qt.ControlModifier) == ""
    assert hotkey_from_key(Qt.Key_T, Qt.NoModifier) == ""
    assert hotkey_from_key(Qt.Key_T, Qt.ShiftModifier) == ""


def test_hotkey_field_records_clears_and_leaves_dialog_keys_alone(qapp):
    field = HotkeyEdit()
    assert field.isReadOnly()
    _press(field, Qt.Key_F9, Qt.ControlModifier | Qt.AltModifier)
    assert field.text() == "ctrl+alt+f9"
    _press(field, Qt.Key_Control, Qt.ControlModifier)
    _press(field, Qt.Key_T)
    assert field.text() == "ctrl+alt+f9"
    assert not _press(field, Qt.Key_Escape).isAccepted()
    assert not _press(field, Qt.Key_Return).isAccepted()
    assert field.text() == "ctrl+alt+f9"
    _press(field, Qt.Key_Backspace)
    assert field.text() == ""


# ── Подсказка режима «Авто» ────────────────────────────────────────────

def test_auto_hint_fires_once_after_consecutive_empty_runs():
    hint = AutoLanguageHint(empty_runs=3)
    assert [hint.observe(0, "auto") for _ in range(5)] == [False, False, True, False, False]
    hint.reset()
    assert [hint.observe(0, "auto") for _ in range(3)] == [False, False, True]


def test_auto_hint_needs_auto_mode_and_an_unbroken_empty_streak():
    hint = AutoLanguageHint(empty_runs=2)
    assert not any(hint.observe(0, "ja") for _ in range(5))
    assert not hint.observe(0, "auto")
    assert not hint.observe(4, "auto")
    assert not hint.observe(0, "auto")
    assert hint.observe(0, "auto")


# ── Автозапуск ─────────────────────────────────────────────────────────

class _FakeRegistry:
    HKEY_CURRENT_USER = "HKCU"
    REG_SZ = 1

    def __init__(self):
        self.values = {}

    class _Key:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def OpenKey(self, root, path):
        assert (root, path) == ("HKCU", autostart.RUN_KEY)
        return self._Key()

    CreateKey = OpenKey

    def QueryValueEx(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[name] = value

    def DeleteValue(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]


@pytest.fixture
def registry(monkeypatch):
    reg = _FakeRegistry()
    monkeypatch.setattr(autostart, "is_supported", lambda: True)
    monkeypatch.setattr(autostart, "_winreg", lambda: reg)
    return reg


def test_autostart_writes_and_removes_the_run_entry(registry, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"D:\Portable\TranslateX\TranslateX.exe")
    assert not autostart.is_enabled()
    autostart.set_enabled(True)
    # То же имя значения, что пишет установщик, путь в кавычках.
    assert registry.values == {"TranslateX": r'"D:\Portable\TranslateX\TranslateX.exe"'}
    assert autostart.is_enabled()
    autostart.set_enabled(False)
    autostart.set_enabled(False)  # повторное выключение — не ошибка
    assert registry.values == {} and not autostart.is_enabled()


def test_autostart_from_sources_runs_main_py(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    command = autostart.launch_command()
    assert command.endswith('main.py"') and command.count('"') == 4


def test_autostart_is_off_and_refuses_changes_outside_windows(monkeypatch):
    monkeypatch.setattr(autostart, "is_supported", lambda: False)
    assert not autostart.is_enabled()
    with pytest.raises(OSError):
        autostart.set_enabled(True)


# ── История ────────────────────────────────────────────────────────────

def test_history_survives_restart(qapp, tmp_path):
    path = tmp_path / "data" / "history.json"
    first = HistoryPanel(storage_path=path)
    first.add_entries([_block("Hello", "Привет"), _block("World", "Мир")], None)
    first.flush()

    second = HistoryPanel(storage_path=path)
    assert [(o, t) for _, o, t in second._entries] == [("Hello", "Привет"), ("World", "Мир")]
    assert second._list.count() == 2
    second.add_entries([_block("Hello", "Привет")], None)  # дубликат после перезапуска
    assert len(second._entries) == 2


def test_history_save_is_deferred_until_the_timer_or_flush(qapp, tmp_path):
    path = tmp_path / "history.json"
    panel = HistoryPanel(storage_path=path)
    panel.add_entries([_block("a", "б")], None)
    assert not path.exists() and panel._save_timer.isActive()
    panel.flush()
    assert json.loads(path.read_text(encoding="utf-8"))[0][1:] == ["a", "б"]
    assert not panel._save_timer.isActive()
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("content", ["{not json", '{"a": 1}', "[[1, 2]]", "[5]"])
def test_damaged_history_file_starts_empty(qapp, tmp_path, content):
    path = tmp_path / "history.json"
    path.write_text(content, encoding="utf-8")
    panel = HistoryPanel(storage_path=path)
    assert len(panel._entries) == 0
    panel.add_entries([_block("a", "б")], None)
    panel.flush()
    assert len(HistoryPanel(storage_path=path)._entries) == 1


def test_history_without_storage_path_touches_no_files(qapp, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    panel = HistoryPanel()
    panel.add_entries([_block("a", "б")], None)
    panel.flush()
    assert not list(tmp_path.iterdir())


def test_csv_export_keeps_separators_quotes_and_line_breaks(qapp, tmp_path):
    panel = HistoryPanel()
    panel.add_entries([_block('He said; "hi"\nbye', "Он сказал; «привет»\nпока")], None)
    out = tmp_path / "history.csv"
    panel.export_csv(out)
    assert out.read_bytes().startswith(b"\xef\xbb\xbf")  # Excel узнаёт UTF-8 по BOM
    with out.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f, delimiter=";"))
    assert rows[0] == ["Время", "Оригинал", "Перевод"]
    assert rows[1][1:] == ['He said; "hi"\nbye', "Он сказал; «привет»\nпока"]
    assert len(rows) == 2


def test_txt_export_still_lists_every_entry(qapp, tmp_path):
    panel = HistoryPanel()
    panel.add_entries([_block("Hello", "Привет")], None)
    out = tmp_path / "history.txt"
    panel.export_txt(out)
    text = out.read_text(encoding="utf-8")
    assert "# Записей: 1" in text and "Hello\n→\nПривет" in text


# ── Первый запуск ──────────────────────────────────────────────────────

def test_onboarding_walks_three_steps_and_returns_chosen_languages(qapp):
    d = OnboardingDialog("auto", "ru", "ctrl+alt+f8", "ctrl+alt+f9")
    assert d._pages.count() == 3 and not d._back.isEnabled()
    labels = " ".join(label.text() for label in d.findChildren(QLabel))
    assert "Ctrl+Alt+F8" in labels and "Ctrl+Alt+F9" in labels
    d._next.click()
    d._source.setCurrentIndex(d._source.findData("ja"))
    d._target.setCurrentIndex(d._target.findData("en"))
    d._next.click()
    assert d._next.text() == "Готово"
    d._back.click()
    assert d._pages.currentIndex() == 1 and d._next.text() == "Далее"
    d._next.click()
    d._next.click()
    assert d.result() == d.Accepted
    assert d.languages() == ("ja", "en")


def test_onboarding_can_be_skipped(qapp):
    d = OnboardingDialog()
    d._next.click()
    d.reject()
    assert d.result() == d.Rejected
    assert d.languages() == ("auto", "ru")
