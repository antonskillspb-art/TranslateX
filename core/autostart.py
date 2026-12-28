"""Запуск TranslateX при входе в Windows (HKCU\\...\\Run, без прав администратора).

Имя значения совпадает с тем, что пишет установщик (задача «startupicon»),
поэтому галочка в Настройках показывает и выбор, сделанный при установке.
"""
from __future__ import annotations

import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "TranslateX"


def _winreg():
    import winreg
    return winreg


def is_supported() -> bool:
    return sys.platform == "win32"


def launch_command() -> str:
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return f'"{exe}"'
    # Из исходников: pythonw не открывает консольное окно при входе в систему.
    pythonw = exe.with_name("pythonw.exe")
    main = Path(__file__).resolve().parent.parent / "main.py"
    return f'"{pythonw if pythonw.exists() else exe}" "{main}"'


def is_enabled() -> bool:
    if not is_supported():
        return False
    reg = _winreg()
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = reg.QueryValueEx(key, VALUE_NAME)
    except OSError:
        return False
    return bool(str(value).strip())


def set_enabled(enabled: bool) -> None:
    """Бросает OSError, если реестр недоступен."""
    if not is_supported():
        raise OSError("автозапуск доступен только в Windows")
    reg = _winreg()
    with reg.CreateKey(reg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            # Переписываем путь: переносимую папку могли переместить.
            reg.SetValueEx(key, VALUE_NAME, 0, reg.REG_SZ, launch_command())
            return
        try:
            reg.DeleteValue(key, VALUE_NAME)
        except FileNotFoundError:
            pass
