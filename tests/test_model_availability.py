"""Кнопка «Скачать» не обещает модель, которой нет на сервере."""
import configparser
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import models


@pytest.fixture(autouse=True)
def clean_availability_cache():
    models._availability.clear()
    yield
    models._availability.clear()


class _Resp:
    def __init__(self, status):
        self.status_code = status
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        return iter(())


def _head(monkeypatch, status):
    import requests
    calls = []

    def head(url, allow_redirects, timeout):
        calls.append(url)
        if isinstance(status, Exception):
            raise status
        return _Resp(status)

    monkeypatch.setattr(requests, "head", head)
    return calls


def test_opus_model_knows_how_to_be_built(tmp_path):
    comp = models.opus_model("en", "ru", tmp_path)
    assert comp.build_command == r"python scripts\convert_opus_mt.py en ru --install"
    assert comp.help_url.endswith("scripts/convert_opus_mt.py")
    assert models.llm_model(tmp_path).build_command is None
    assert (Path(__file__).parent.parent / "scripts" / "convert_opus_mt.py").is_file()


def test_404_means_not_published_and_is_cached(monkeypatch, tmp_path):
    comp = models.opus_model("en", "ru", tmp_path)
    assert models.cached_availability(comp) is None
    calls = _head(monkeypatch, 404)
    assert models.availability(comp) is False
    assert models.availability(comp) is False
    assert len(calls) == 1
    assert models.cached_availability(comp) is False


def test_published_and_unknown(monkeypatch, tmp_path):
    import requests
    comp = models.opus_model("en", "ru", tmp_path)
    _head(monkeypatch, requests.ConnectionError("нет сети"))
    assert models.availability(comp) is None       # сбой сети — не «не опубликовано»
    _head(monkeypatch, 503)
    assert models.availability(comp) is None
    _head(monkeypatch, 200)
    assert models.availability(comp) is True


def test_download_404_raises_not_published(monkeypatch, tmp_path):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp(404))
    comp = models.opus_model("de", "ru", tmp_path)
    with pytest.raises(models.NotPublishedError):
        models.install(comp)
    assert models.cached_availability(comp) is False


def test_message_gives_the_command(tmp_path):
    text = models.not_published_message([models.opus_model("en", "ru", tmp_path)])
    assert "Быстрая модель en→ru" in text
    assert r"python scripts\convert_opus_mt.py en ru --install" in text
    assert "Скачать" not in text


# ── Интерфейс ────────────────────────────────────────────────────────────

@pytest.fixture
def dialog(tmp_path, monkeypatch):
    from PyQt5.QtWidgets import QApplication
    from ui import settings_dialog as settings

    app = QApplication.instance() or QApplication([])  # noqa: F841
    config = configparser.ConfigParser()
    config.read_dict({s: {} for s in (
        "general", "languages", "translation", "ocr", "overlay", "local", "ui")})
    config["languages"].update(source_lang="en", target_lang="ru")
    config["local"]["models_dir"] = str(tmp_path / "models")
    monkeypatch.setattr(settings.hardware, "detect_gpu", lambda: None)
    monkeypatch.setattr(settings, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(settings, "config_path", lambda: tmp_path / "config.ini")
    monkeypatch.setattr(models, "availability", lambda *_a, **_k: None)
    d = settings.SettingsDialog(config)
    yield d
    d.close()


def _mark_unpublished(tmp_path):
    comp = models.opus_model("en", "ru", tmp_path / "models")
    models._availability[comp.files[0].url] = False
    return comp


def test_settings_show_download_until_known_unpublished(dialog, tmp_path):
    dialog._radio_local_fast.setChecked(True)
    assert dialog._download_btn.text().startswith("Скачать")
    _mark_unpublished(tmp_path)
    dialog._on_availability_checked()
    assert dialog._download_btn.text() == "Как подготовить модель…"
    status = dialog._local_status.text()
    assert "не опубликован" in status
    assert "convert_opus_mt.py en ru --install" in status


def test_button_and_save_show_instructions_instead_of_downloading(dialog, tmp_path, monkeypatch):
    from ui import download_dialog

    _mark_unpublished(tmp_path)
    dialog._radio_local_fast.setChecked(True)
    shown = []
    monkeypatch.setattr(download_dialog, "show_not_published",
                        lambda parent, comps: shown.append([c.key for c in comps]))
    monkeypatch.setattr(models, "install", lambda *a, **k: pytest.fail("загрузка не должна стартовать"))
    saved = []
    dialog.settings_saved.connect(saved.append)

    dialog._download_btn.click()
    assert shown == [["opus-mt-en-ru"]]
    dialog._save()
    assert len(shown) == 2 and not saved and dialog.result() == 0


def test_unexpected_404_during_download_shows_instructions(tmp_path, monkeypatch):
    from PyQt5.QtWidgets import QApplication, QMessageBox
    from ui import download_dialog

    app = QApplication.instance() or QApplication([])  # noqa: F841
    comp = models.opus_model("fr", "ru", tmp_path)

    def install(component, progress=None, cancel=None):
        raise models.NotPublishedError("файл ещё не опубликован на сервере")

    monkeypatch.setattr(models, "install", install)
    shown = []
    monkeypatch.setattr(download_dialog, "show_not_published",
                        lambda parent, comps: shown.append([c.key for c in comps]))
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda *a: pytest.fail("общая ошибка сети вместо инструкции"))
    assert download_dialog.download_components(None, [comp]) is False
    assert shown == [["opus-mt-fr-ru"]]
