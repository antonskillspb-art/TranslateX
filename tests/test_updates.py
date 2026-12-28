"""Проверка обновлений: раз в сутки, только более новые релизы приложения."""
import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import updates
from core.updates import Release

DAY = updates.CHECK_INTERVAL_SECONDS
URL = "https://github.com/spbmolot/TranslateX/releases/tag/v1.1.0"


class _Fetch:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.result


@pytest.mark.parametrize("location, version", [
    (URL, "1.1.0"),
    ("https://github.com/spbmolot/TranslateX/releases/tag/2.0", "2.0"),
    ("https://github.com/spbmolot/TranslateX/releases/tag/models-v1", None),
    ("https://github.com/spbmolot/TranslateX/releases", None),
])
def test_parse_release_location(location, version):
    release = updates.parse_release_location(location)
    assert (release.version if release else None) == version


def test_is_newer_compares_numerically():
    assert updates.is_newer("1.0.10", "1.0.2")
    assert not updates.is_newer("1.0.2", "1.0.2")
    assert not updates.is_newer("1.0.1", "1.0.2")


def test_checks_network_once_a_day_and_remembers_result(tmp_path):
    path = tmp_path / "update_check.json"
    fetch = _Fetch(Release("1.1.0", URL))
    assert updates.check(1000, path, "1.0.2", fetch) == Release("1.1.0", URL)
    # В течение суток — из сохранённого состояния, без сети.
    assert updates.check(1000 + DAY - 1, path, "1.0.2", fetch) == Release("1.1.0", URL)
    assert fetch.calls == 1
    assert updates.check(1000 + DAY, path, "1.0.2", fetch) == Release("1.1.0", URL)
    assert fetch.calls == 2


def test_same_or_older_release_is_not_reported(tmp_path):
    path = tmp_path / "update_check.json"
    assert updates.check(0, path, "1.1.0", _Fetch(Release("1.1.0", URL))) is None
    # После установки найденной версии сохранённое состояние не «напоминает».
    assert updates.check(10, path, "1.2.0", _Fetch(None)) is None


def test_failed_check_is_retried_and_does_not_forget_known_release(tmp_path):
    path = tmp_path / "update_check.json"
    offline = _Fetch(None)
    assert updates.check(0, path, "1.0.2", offline) is None
    assert updates.check(60, path, "1.0.2", offline) is None
    assert offline.calls == 2 and not path.exists()
    updates.check(100, path, "1.0.2", _Fetch(Release("1.1.0", URL)))
    assert updates.check(100 + DAY, path, "1.0.2", offline) == Release("1.1.0", URL)


def test_corrupt_state_and_clock_moved_back_trigger_a_check(tmp_path):
    path = tmp_path / "update_check.json"
    path.write_text("{not json", encoding="utf-8")
    fetch = _Fetch(Release("1.1.0", URL))
    updates.check(5000, path, "1.0.2", fetch)
    assert json.loads(path.read_text(encoding="utf-8"))["last_check"] == 5000
    updates.check(10, path, "1.0.2", fetch)   # часы перевели назад
    assert fetch.calls == 2


def test_fetch_latest_reads_redirect_without_following(monkeypatch):
    import requests

    seen = {}

    class _Resp:
        status_code = 302
        headers = {"Location": URL}

    def head(url, allow_redirects, timeout):
        seen.update(url=url, allow_redirects=allow_redirects)
        return _Resp()

    monkeypatch.setattr(requests, "head", head)
    assert updates.fetch_latest() == Release("1.1.0", URL)
    assert seen == {"url": updates.LATEST_URL, "allow_redirects": False}

    def offline(*_a, **_k):
        raise requests.ConnectionError("нет сети")

    monkeypatch.setattr(requests, "head", offline)
    assert updates.fetch_latest() is None


def test_is_enabled_reads_config():
    import configparser
    c = configparser.ConfigParser()
    assert updates.is_enabled(c)
    c.read_dict({"updates": {"check": "false"}})
    assert not updates.is_enabled(c)
    c.read_dict({"updates": {"check": "мусор"}})
    assert updates.is_enabled(c)


def test_tray_shows_available_version(monkeypatch):
    from PyQt5.QtWidgets import QApplication
    from ui import tray as tray_module

    app = QApplication.instance() or QApplication([])  # noqa: F841
    tray = tray_module.SystemTray()
    notes = []
    monkeypatch.setattr(tray, "notify", lambda message, warning=False: notes.append(message))
    assert not tray._action_update.isVisible()

    tray.set_update_available("1.1.0", URL)
    assert tray._action_update.isVisible()
    assert "1.1.0" in tray._action_update.text()
    assert "Доступна версия 1.1.0" in tray._tray.toolTip()
    # Смена статуса не стирает сообщение о версии; уведомление — одно.
    tray.set_active(True)
    tray.set_status("готов")
    assert "готов" in tray._tray.toolTip() and "1.1.0" in tray._tray.toolTip()
    tray.set_update_available("1.1.0", URL)
    assert len(notes) == 1 and "1.1.0" in notes[0]

    opened = []
    monkeypatch.setattr(tray_module.QDesktopServices, "openUrl",
                        lambda url: opened.append(url.toString()))
    tray._action_update.trigger()
    assert opened == [URL]
