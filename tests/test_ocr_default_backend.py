"""
ONNX — движок OCR по умолчанию; torch/easyocr не нужны приложению.

Тесты не требуют экспортированных моделей.
"""
import ast
import configparser
import os
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import ocr
from core.config_validator import validate_and_fix
from core.ocr_backends import onnx_backend

ROOT = Path(__file__).resolve().parent.parent
_HEAVY = {"torch", "torchvision", "easyocr"}


def _top_level_imports(path: Path) -> set:
    """Модули, импортируемые на уровне модуля (не внутри функций)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = set()
    stack = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
        elif isinstance(node, (ast.If, ast.Try, ast.With)):
            for field in ("body", "orelse", "finalbody", "handlers"):
                stack.extend(getattr(node, field, []))
        elif isinstance(node, ast.ExceptHandler):
            stack.extend(node.body)
    return found


def _app_sources():
    yield ROOT / "main.py"
    for pkg in ("core", "ui", "utils"):
        yield from (ROOT / pkg).rglob("*.py")


def test_app_modules_do_not_import_torch_at_import_time():
    offenders = {
        str(p.relative_to(ROOT)): sorted(_top_level_imports(p) & _HEAVY)
        for p in _app_sources() if _top_level_imports(p) & _HEAVY
    }
    assert not offenders, f"torch/easyocr импортируются при старте: {offenders}"


def test_only_optional_easyocr_path_mentions_easyocr_import():
    """easyocr импортируется лениво и только в core/ocr.py."""
    users = []
    for p in _app_sources():
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module.split(".")[0]]
            if set(names) & _HEAVY:
                users.append(str(p.relative_to(ROOT)).replace(os.sep, "/"))
    assert set(users) <= {"core/ocr.py"}


def test_default_backend_is_onnx_everywhere():
    assert ocr.DEFAULT_BACKEND == "onnx"
    assert ocr.OcrWorker(["en"])._backend == "onnx"
    cfg = configparser.ConfigParser()
    cfg.read_dict({s: {} for s in (
        "general", "languages", "translation", "overlay", "local", "ui", "hotkeys")})
    cfg.read_dict({"ocr": {"backend": "что-то-не-то"}})
    validate_and_fix(cfg)
    assert cfg["ocr"]["backend"] == "onnx"
    assert '"backend": "onnx"' in (ROOT / "main.py").read_text(encoding="utf-8")


def test_legacy_easyocr_config_falls_back_to_onnx_without_package(monkeypatch):
    monkeypatch.setattr(ocr, "easyocr_available", lambda: False)
    assert ocr.resolve_backend("easyocr") == "onnx"
    assert ocr.resolve_backend("onnx") == "onnx"
    assert ocr.resolve_backend(None) == "onnx"
    monkeypatch.setattr(ocr, "easyocr_available", lambda: True)
    assert ocr.resolve_backend("easyocr") == "easyocr"


def test_worker_reports_error_when_models_missing(monkeypatch):
    """Без моделей и без easyocr — понятная ошибка, а не попытка import easyocr."""
    monkeypatch.setattr(ocr, "easyocr_available", lambda: False)
    monkeypatch.setattr(onnx_backend, "find_model_dir", lambda: None)
    worker = ocr.OcrWorker(["en"], backend="easyocr")
    errors, ready = [], []
    worker.error.connect(errors.append)
    worker.ready.connect(lambda: ready.append(True))
    worker.run()
    assert not ready and len(errors) == 1
    assert "models_onnx" in errors[0]


def test_worker_uses_onnx_reader(monkeypatch, tmp_path):
    created = {}

    class FakeReader:
        def __init__(self, model_dir, languages=None):
            created["args"] = (model_dir, languages)

    monkeypatch.setattr(ocr, "easyocr_available", lambda: False)
    monkeypatch.setattr(onnx_backend, "find_model_dir", lambda: tmp_path)
    monkeypatch.setattr(onnx_backend, "OnnxReader", FakeReader)
    worker = ocr.OcrWorker(["ru", "en"])
    ready = []
    worker.ready.connect(lambda: ready.append(True))
    worker.run()
    assert ready and created["args"] == (tmp_path, ["ru", "en"])


# ── выбор модели по языкам (без файлов моделей) ─────────────────────────

_RECS = {
    "latin": {"langs": ["en", "de", "fr", "es", "it", "pt", "nl", "pl", "tr"]},
    "cyrillic": {"langs": ["ru", "uk", "en"]},
    "chinese_sim": {"langs": ["ch_sim", "en"]},
    "japanese": {"langs": ["ja", "en"]},
    "korean": {"langs": ["ko", "en"]},
    "arabic": {"langs": ["ar", "en"]},
}


@pytest.mark.parametrize("languages, script", [
    (["en"], "latin"),
    (["en", "de"], "latin"),
    (["ru", "en"], "cyrillic"),
    (["de", "ru", "en"], "cyrillic"),   # как easyocr: кириллица важнее латиницы
    (["ch_sim", "ru", "en"], "chinese_sim"),
    (["ja", "ru", "en"], "japanese"),
    (["ko", "en"], "korean"),
    (["ar", "ru", "en"], "arabic"),
    (None, "latin"),
])
def test_select_script(languages, script):
    assert onnx_backend.select_script(_RECS, languages) == script


def test_select_script_rejects_unknown_language():
    with pytest.raises(ValueError):
        onnx_backend.select_script(_RECS, ["xx", "en"])


def test_meta_v1_is_still_readable():
    recs = onnx_backend._load_recognizers(
        {"model_height": 64, "characters": ["[blank]", "a"], "langs": ["ru", "en"]})
    assert onnx_backend.select_script(recs, ["ru", "en"]) == "default"
    with pytest.raises(ValueError):
        onnx_backend.select_script(recs, ["ja", "en"])


def test_contrast_adjust_stretches_low_contrast_crop():
    img = np.full((64, 200), 100, dtype=np.uint8)
    img[:, 100:] = 140
    out = onnx_backend._adjust_contrast_grey(img, 0.5)
    assert int(out.max()) - int(out.min()) > 100
    sharp = np.zeros((64, 200), dtype=np.uint8)
    sharp[:, 100:] = 255
    assert onnx_backend._adjust_contrast_grey(sharp, 0.5) is sharp


# ── сборка ──────────────────────────────────────────────────────────────

def _spec_list(name: str) -> list:
    tree = ast.parse((ROOT / "build.spec").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name:
            return [e.value for e in node.value.elts if isinstance(e, ast.Constant)]
        if isinstance(node, ast.keyword) and node.arg == name:
            return [e.value for e in node.value.elts if isinstance(e, ast.Constant)]
    raise AssertionError(name)


def test_build_spec_excludes_torch_and_bundles_onnxruntime():
    hidden = _spec_list("hidden_imports")
    excludes = _spec_list("excludes")
    assert not [m for m in hidden if m.split(".")[0] in _HEAVY]
    assert _HEAVY <= set(excludes)
    assert "onnxruntime" in hidden and "onnxruntime" not in excludes
    assert "scipy" not in excludes and "cv2" not in excludes


def test_requirements_have_no_torch_stack():
    reqs = [
        line.split("#")[0].strip().lower()
        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    ]
    names = {r.split(">=")[0].split("==")[0] for r in reqs if r}
    assert not names & _HEAVY
    assert "onnxruntime" in names
