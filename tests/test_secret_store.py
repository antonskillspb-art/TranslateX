"""Ключ DeepL хранится в config.ini зашифрованным (DPAPI), старые ключи мигрируют."""
import configparser
import sys

import pytest

from core import secret_store


@pytest.fixture
def fake_dpapi(monkeypatch):
    """DPAPI есть только на Windows — подменяем обратимым преобразованием."""
    monkeypatch.setattr(secret_store, "available", lambda: True)
    monkeypatch.setattr(secret_store, "_dpapi_protect", lambda b: b"ENC" + b[::-1])

    def unprotect(blob):
        if not blob.startswith(b"ENC"):
            raise OSError("чужой блоб")
        return blob[3:][::-1]

    monkeypatch.setattr(secret_store, "_dpapi_unprotect", unprotect)
    secret_store._decrypt_cached.cache_clear()
    yield
    secret_store._decrypt_cached.cache_clear()


def _config(key=""):
    c = configparser.ConfigParser()
    c.read_dict({"translation": {"provider": "deepl", "deepl_api_key": key}})
    return c


def test_stored_key_is_not_plain_text_and_round_trips(fake_dpapi):
    c = _config()
    secret_store.store_deepl_key(c, "  abc-123:fx  ")
    stored = c.get("translation", "deepl_api_key", raw=True)
    assert stored.startswith(secret_store.PREFIX)
    assert "abc-123" not in stored
    assert secret_store.read_deepl_key(c) == "abc-123:fx"


def test_empty_key_stays_empty(fake_dpapi):
    c = _config()
    secret_store.store_deepl_key(c, "   ")
    assert c.get("translation", "deepl_api_key", raw=True) == ""
    assert secret_store.read_deepl_key(c) == ""
    assert secret_store.migrate_config(c) is False


def test_key_with_percent_survives(fake_dpapi):
    c = _config()
    secret_store.store_deepl_key(c, "100%key")
    assert secret_store.read_deepl_key(c) == "100%key"


def test_plain_key_is_migrated_on_disk(fake_dpapi, tmp_path):
    path = tmp_path / "config.ini"
    path.write_text("[translation]\nprovider = deepl\ndeepl_api_key = plain-key\n",
                    encoding="utf-8")
    c = configparser.ConfigParser()
    c.read(path, encoding="utf-8")
    assert secret_store.migrate_config_file(c, path) is True
    text = path.read_text(encoding="utf-8")
    assert "plain-key" not in text and secret_store.PREFIX in text
    assert not (tmp_path / "config.ini.tmp").exists()
    again = configparser.ConfigParser()
    again.read(path, encoding="utf-8")
    assert secret_store.read_deepl_key(again) == "plain-key"
    # Повторный запуск ничего не меняет.
    assert secret_store.migrate_config_file(again, path) is False


def test_undecryptable_key_is_cleared_in_memory_only(fake_dpapi, tmp_path):
    path = tmp_path / "config.ini"
    foreign = "dpapi:Zm9yZWlnbg=="   # блоб с «другого компьютера»
    path.write_text(f"[translation]\ndeepl_api_key = {foreign}\n", encoding="utf-8")
    c = configparser.ConfigParser()
    c.read(path, encoding="utf-8")
    assert secret_store.migrate_config_file(c, path) is False
    assert secret_store.read_deepl_key(c) == ""
    assert foreign in path.read_text(encoding="utf-8")


def test_encryption_failure_keeps_the_key(fake_dpapi, monkeypatch):
    def boom(_):
        raise OSError("DPAPI недоступен")
    monkeypatch.setattr(secret_store, "_dpapi_protect", boom)
    c = _config()
    secret_store.store_deepl_key(c, "key")
    assert secret_store.read_deepl_key(c) == "key"


@pytest.mark.skipif(sys.platform == "win32", reason="вне Windows DPAPI нет")
def test_without_dpapi_value_is_left_as_is():
    c = _config("plain-key")
    assert secret_store.migrate_config(c) is False
    assert secret_store.read_deepl_key(c) == "plain-key"


@pytest.mark.skipif(sys.platform != "win32", reason="настоящий DPAPI — только Windows")
def test_real_dpapi_round_trip():
    secret_store._decrypt_cached.cache_clear()
    stored = secret_store.encrypt("real-key-äö")
    assert stored.startswith(secret_store.PREFIX) and "real-key" not in stored
    assert secret_store.decrypt(stored) == "real-key-äö"
