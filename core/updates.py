"""
Проверка новой версии TranslateX: раз в сутки смотрим последний релиз на GitHub.

Без GitHub API (у него лимит запросов на IP): страница /releases/latest
отвечает редиректом на /releases/tag/vX.Y.Z — версии достаточно из заголовка
Location. Ничего не скачивается и не устанавливается: пользователь лишь видит
«доступна версия X» в трее и сам открывает страницу релиза.

Время последней проверки и найденная версия хранятся в
%APPDATA%\\TranslateX\\update_check.json. Отключить: [updates] check = false.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from core.__version__ import __version__, parse_version
from core.paths import user_data_dir

logger = logging.getLogger(__name__)

LATEST_URL = "https://github.com/spbmolot/TranslateX/releases/latest"
CHECK_INTERVAL_SECONDS = 24 * 60 * 60

# Только релизы приложения vX.Y.Z; теги вроде models-v1 игнорируются.
_TAG_RE = re.compile(r"/releases/tag/v?(\d+(?:\.\d+){1,3})/?$")


@dataclass(frozen=True)
class Release:
    version: str
    url: str


def state_path() -> Path:
    return user_data_dir() / "update_check.json"


def is_enabled(config) -> bool:
    try:
        return config.getboolean("updates", "check", fallback=True)
    except (ValueError, AttributeError):
        return True


def is_newer(version: str, current: str = __version__) -> bool:
    return parse_version(version) > parse_version(current)


def parse_release_location(location: str) -> Optional[Release]:
    m = _TAG_RE.search(location.split("?", 1)[0])
    if not m:
        return None
    return Release(m.group(1), location)


def fetch_latest(timeout: float = 10.0) -> Optional[Release]:
    """Последний опубликованный релиз или None (нет релизов, нет сети, тег
    не похож на версию приложения)."""
    import requests

    try:
        r = requests.head(LATEST_URL, allow_redirects=False, timeout=timeout)
    except requests.RequestException as e:
        logger.info(f"Проверка обновлений не удалась: {e}")
        return None
    location = r.headers.get("Location", "")
    if r.status_code not in (301, 302, 303, 307, 308) or not location:
        logger.info(f"Проверка обновлений: неожиданный ответ {r.status_code}")
        return None
    if location.startswith("/"):
        location = "https://github.com" + location
    return parse_release_location(location)


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(path: Path, state: dict) -> None:
    try:
        path.write_text(json.dumps(state), encoding="utf-8")
    except OSError as e:
        logger.info(f"Не удалось сохранить состояние проверки обновлений: {e}")


def check(now: Optional[float] = None, path: Optional[Path] = None,
          current: str = __version__, fetch=fetch_latest) -> Optional[Release]:
    """Возвращает более новый релиз, если он есть.

    В сеть ходит не чаще раза в сутки: между проверками ответ берётся из
    сохранённого состояния, поэтому «доступна версия X» видна при каждом
    запуске. Неудачная проверка (нет сети) не засчитывается — повторим позже.
    """
    now = time.time() if now is None else now
    path = path or state_path()
    state = _load_state(path)
    last = state.get("last_check")
    due = (not isinstance(last, (int, float))
           or not 0 <= now - last < CHECK_INTERVAL_SECONDS)
    if due:
        release = fetch()
        if release is not None:
            state = {"last_check": now, "version": release.version, "url": release.url}
            _save_state(path, state)
    version, url = state.get("version"), state.get("url")
    if isinstance(version, str) and isinstance(url, str) and is_newer(version, current):
        return Release(version, url)
    return None
