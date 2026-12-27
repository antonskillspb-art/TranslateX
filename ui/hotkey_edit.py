"""Поле «нажмите сочетание»: записывает горячую клавишу с клавиатуры."""
from __future__ import annotations

import sys

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QLineEdit

from core.shortcuts import MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, format_hotkey

_QT_KEYS = {
    Qt.Key_Space: 0x20, Qt.Key_Return: 0x0D, Qt.Key_Enter: 0x0D, Qt.Key_Tab: 0x09,
    Qt.Key_Backtab: 0x09, Qt.Key_Escape: 0x1B, Qt.Key_Backspace: 0x08,
    Qt.Key_Insert: 0x2D, Qt.Key_Delete: 0x2E, Qt.Key_Home: 0x24, Qt.Key_End: 0x23,
    Qt.Key_PageUp: 0x21, Qt.Key_PageDown: 0x22,
    Qt.Key_Left: 0x25, Qt.Key_Up: 0x26, Qt.Key_Right: 0x27, Qt.Key_Down: 0x28,
    Qt.Key_Pause: 0x13, Qt.Key_Print: 0x2C, Qt.Key_Plus: 0xBB, Qt.Key_Equal: 0xBB,
    Qt.Key_Minus: 0xBD, Qt.Key_Underscore: 0xBD,
}
_MODIFIER_KEYS = (
    Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_AltGr, Qt.Key_Meta,
    Qt.Key_Super_L, Qt.Key_Super_R,
)


def _modifiers(qt_modifiers) -> int:
    mods = 0
    for flag, mod in ((Qt.ControlModifier, MOD_CONTROL), (Qt.AltModifier, MOD_ALT),
                      (Qt.ShiftModifier, MOD_SHIFT), (Qt.MetaModifier, MOD_WIN)):
        if qt_modifiers & flag:
            mods |= mod
    return mods


def _virtual_key(key: int, native_vk: int) -> int:
    # Windows сообщает код физической клавиши: буквы совпадают в любой
    # раскладке (в русской Qt.Key — кириллица), цифры — и при зажатом Shift.
    if native_vk:
        return native_vk
    if Qt.Key_0 <= key <= Qt.Key_9 or Qt.Key_A <= key <= Qt.Key_Z:
        return key
    if Qt.Key_F1 <= key <= Qt.Key_F24:
        return 0x70 + key - Qt.Key_F1
    return _QT_KEYS.get(key, 0)


def hotkey_from_key(key: int, qt_modifiers, native_vk: int = 0) -> str:
    """Нажатие → строка формата config.ini ('ctrl+alt+f8') или '' для
    клавиши, которую нельзя назначить (нет модификатора, неизвестная)."""
    if key in _MODIFIER_KEYS:
        return ""
    mods, vk = _modifiers(qt_modifiers), _virtual_key(key, native_vk)
    if mods == MOD_SHIFT and not 0x70 <= vk <= 0x87:
        return ""  # Shift+буква — обычный набор текста, не горячая клавиша
    return format_hotkey(mods, vk)


class HotkeyEdit(QLineEdit):
    """Сочетание записывается нажатием; Backspace или Delete отключают его."""

    _IDLE = "Отключено"
    _LISTENING = "Нажмите сочетание клавиш"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setPlaceholderText(self._IDLE)
        self.setToolTip(
            "Щёлкните поле и нажмите сочетание, например Ctrl+Alt+F9.\n"
            "Backspace или Delete — отключить.")

    def focusInEvent(self, event) -> None:
        self.setPlaceholderText(self._LISTENING)
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        self.setPlaceholderText(self._IDLE)
        super().focusOutEvent(event)

    def keyPressEvent(self, event) -> None:
        key, mods = event.key(), event.modifiers()
        plain = not (mods & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier))
        if plain and not (mods & Qt.ShiftModifier):
            if key in (Qt.Key_Backspace, Qt.Key_Delete):
                self.clear()
                return
            if key in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter):
                event.ignore()  # диалог: Отмена / Сохранить
                return
        if plain and key in (Qt.Key_Tab, Qt.Key_Backtab):
            super().keyPressEvent(event)  # переход между полями
            return
        native = event.nativeVirtualKey() if sys.platform == "win32" else 0
        text = hotkey_from_key(key, mods, native)
        if text:
            self.setText(text)
        event.accept()
