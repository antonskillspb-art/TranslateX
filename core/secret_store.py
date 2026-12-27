"""
Хранение секретов (ключ DeepL API) в config.ini в зашифрованном виде.

На Windows значение шифруется DPAPI (CryptProtectData) под учётной записью
текущего пользователя и записывается как ``dpapi:<base64>``. Расшифровать его
может только тот же пользователь на том же компьютере — config.ini, попавший
в бэкап, облако или чужие руки, ключ не раскрывает.

Ключи, сохранённые прежними версиями открытым текстом, шифруются при первом
запуске (migrate_config_file). Вне Windows DPAPI нет — значение остаётся как есть.
"""
from __future__ import annotations

import base64
import configparser
import ctypes
import functools
import io
import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

PREFIX = "dpapi:"
# Дополнительная энтропия: другой программе того же пользователя недостаточно
# вызвать CryptUnprotectData «в лоб» над значением из config.ini.
_ENTROPY = b"TranslateX/deepl_api_key/v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1

_SECTION, _OPTION = "translation", "deepl_api_key"


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def available() -> bool:
    return sys.platform == "win32"


def _blob(data: bytes) -> tuple:
    buf = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _crypt(data: bytes, protect: bool) -> bytes:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    src, _keep_src = _blob(data)
    entropy, _keep_entropy = _blob(_ENTROPY)
    out = _DataBlob()
    if protect:
        ok = crypt32.CryptProtectData(
            ctypes.byref(src), None, ctypes.byref(entropy), None, None,
            _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
    else:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(src), None, ctypes.byref(entropy), None, None,
            _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise OSError(ctypes.get_last_error(), "DPAPI: операция не выполнена")  # type: ignore[attr-defined]
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def _dpapi_protect(data: bytes) -> bytes:
    return _crypt(data, protect=True)


def _dpapi_unprotect(data: bytes) -> bytes:
    return _crypt(data, protect=False)


def is_encrypted(stored: str) -> bool:
    return stored.startswith(PREFIX)


def encrypt(value: str) -> str:
    """Секрет → строка для config.ini. Пустое остаётся пустым. Если DPAPI
    недоступен или отказал — возвращает исходное значение (ключ не теряем)."""
    value = value.strip()
    if not value or not available():
        return value
    try:
        blob = _dpapi_protect(value.encode("utf-8"))
    except Exception as e:
        logger.warning(f"Не удалось зашифровать ключ, сохраняю открытым текстом: {e}")
        return value
    return PREFIX + base64.b64encode(blob).decode("ascii")


@functools.lru_cache(maxsize=8)
def _decrypt_cached(stored: str) -> str:
    return _dpapi_unprotect(base64.b64decode(stored[len(PREFIX):])).decode("utf-8")


def decrypt(stored: str) -> str:
    """Строка из config.ini → секрет. Открытый текст возвращается как есть;
    нерасшифровываемое значение (другой пользователь/компьютер) → ""."""
    stored = stored.strip()
    if not is_encrypted(stored):
        return stored
    try:
        return _decrypt_cached(stored)
    except Exception as e:
        logger.warning(f"Не удалось расшифровать сохранённый ключ: {e}")
        return ""


# ── Ключ DeepL в конфиге ─────────────────────────────────────────────────

def _stored(config: configparser.ConfigParser) -> str:
    return (config.get(_SECTION, _OPTION, fallback="", raw=True) or "").strip()


def read_deepl_key(config: configparser.ConfigParser) -> str:
    """Ключ DeepL открытым текстом (в памяти) — из зашифрованного или
    ещё не мигрированного значения."""
    stored = _stored(config)
    if is_encrypted(stored):
        return decrypt(stored)
    try:
        return (config.get(_SECTION, _OPTION, fallback="") or "").strip()
    except configparser.Error:   # одиночный «%» в ключе, вписанном вручную
        return stored


def store_deepl_key(config: configparser.ConfigParser, key: str) -> None:
    """Кладёт ключ в конфиг зашифрованным (на Windows)."""
    if not config.has_section(_SECTION):
        config.add_section(_SECTION)
    config.set(_SECTION, _OPTION, encrypt(key).replace("%", "%%"))


def migrate_config(config: configparser.ConfigParser) -> bool:
    """Шифрует ключ, сохранённый открытым текстом. True — конфиг изменён и
    его нужно записать на диск.

    Ключ, который не расшифровывается (config.ini перенесён с другого
    компьютера или от другого пользователя), сбрасывается только в памяти:
    приложение честно попросит ввести его заново, файл остаётся как был.
    """
    stored = _stored(config)
    if not stored:
        return False
    if is_encrypted(stored):
        if not decrypt(stored):
            logger.warning("Сохранённый ключ DeepL не расшифровывается на этом "
                           "компьютере — введите его заново в настройках")
            config.set(_SECTION, _OPTION, "")
        return False
    if not available():
        return False
    store_deepl_key(config, read_deepl_key(config))
    return is_encrypted(_stored(config))


def migrate_config_file(config: configparser.ConfigParser, path: Path) -> bool:
    """migrate_config + атомарная запись config.ini. Ошибка записи не мешает
    запуску: ключ в памяти уже зашифрован, файл обновится при сохранении
    настроек."""
    if not migrate_config(config):
        return False
    tmp = path.with_name(path.name + ".tmp")
    try:
        contents = io.StringIO()
        config.write(contents)
        tmp.write_text(contents.getvalue(), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        logger.warning(f"Не удалось сохранить config.ini с зашифрованным ключом: {e}")
        return False
    logger.info("Ключ DeepL в config.ini зашифрован (DPAPI)")
    return True
