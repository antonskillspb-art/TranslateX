# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for TranslateX
# Run: pyinstaller build.spec
#
# After build, output is in dist/TranslateX/
# Use Inno Setup with installer/setup.iss to create the final .exe installer.

import sys
import os
from pathlib import Path

block_cipher = None
ROOT = Path(SPECPATH)
if os.name == "nt":
    # This path is inherited by isolated analysis processes, not the frozen app.
    probe_env = str(ROOT / "scripts" / "pyinstaller_env")
    python_path = os.environ.get("PYTHONPATH")
    os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, (probe_env, python_path)))
    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

# ─── Data files to bundle ───────────────────────────────────────────────────
added_files = [
    (str(ROOT / "config.ini"),    "."),
    (str(ROOT / "third_party"),   "third_party"),
]
# assets — без assets/models: ONNX-модели кладутся один раз в models_onnx
# (иначе ~160 МБ моделей попадали бы в сборку дважды).
for asset in sorted((ROOT / "assets").iterdir()):
    if asset.name == "models":
        continue
    added_files.append((str(asset), "assets" if asset.is_file() else f"assets/{asset.name}"))

# PERF-006: ONNX-модели OCR (scripts/export_onnx.py; build.bat экспортирует
# их сам, если каталога нет). Это единственный OCR-движок в сборке, поэтому
# без моделей сборку останавливаем. Рантайм-набор: детектор, INT8-
# распознаватели и метаданные.
# Каталог "models_onnx" — его ищет core.ocr_backends.onnx_backend.find_model_dir.
import json
onnx_model_dir = ROOT / "assets" / "models" / "onnx"
_meta_path = onnx_model_dir / "meta.json"
if not _meta_path.exists():
    raise SystemExit(
        "[build.spec] Нет OCR-моделей в assets/models/onnx. Выполните:\n"
        "    pip install -r requirements-export.txt\n"
        "    python scripts/export_onnx.py")
_meta = json.loads(_meta_path.read_text(encoding="utf-8"))
if "recognizers" not in _meta:
    raise SystemExit(
        "[build.spec] assets/models/onnx/meta.json устаревшего формата — "
        "переэкспортируйте: python scripts/export_onnx.py")
_onnx_files = ["meta.json", _meta.get("detector", "craft.onnx")]
_onnx_files += [spec["file"] for spec in _meta["recognizers"].values()]
for name in _onnx_files:
    f = onnx_model_dir / name
    if not f.exists():
        raise SystemExit(f"[build.spec] Нет файла модели {f} — переэкспортируйте модели")
    added_files.append((str(f), "models_onnx"))

# ─── Hidden imports ────────────────────────────
hidden_imports = [
    # Qt
    "PyQt5",
    "PyQt5.QtCore",
    "PyQt5.QtGui",
    "PyQt5.QtWidgets",
    "PyQt5.sip",
    # PIL
    "PIL",
    "PIL.Image",
    # deep-translator (модуль google_trans переименован в google в новых версиях)
    "deep_translator",
    "deep_translator.google",
    # deepl
    "deepl",
    # mss
    "mss",
    "mss.windows",
    # ONNX-бэкенд OCR (PERF-006); scipy.ndimage нужен vendored-постпроцессингу,
    # bidi — порядок чтения арабского текста
    "onnxruntime",
    "cv2",
    "bidi",
    "bidi.algorithm",
    # локальный перевод OPUS-MT
    "ctranslate2",
    "sentencepiece",
    "scipy.ndimage",
    # pystray / keyboard
    "pystray",
    # stdlib
    "configparser",
    "logging",
    "collections",
    "json",
    "threading",
]

# ─── Analysis ────────────────────────────────────────────────────────────────
a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=added_files,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # GUI / научные библиотеки, не нужные для inference
        "tkinter",
        "matplotlib",
        "pandas",
        "IPython",
        "notebook",
        "jupyter",
        "pytest",
        # ВНИМАНИЕ: scipy НЕ исключать — нужен OCR-постпроцессингу (scipy.ndimage).
        # ── torch и EasyOCR в сборку НЕ входят (экономия ~350 МБ на диске) ──
        # Они нужны только dev-скрипту export_onnx.py и могут стоять в
        # окружении сборки; рантайм использует чистый onnxruntime.
        "torch",
        "torchvision",
        "torchaudio",
        "easyocr",
        "skimage",
        "sympy",
        "networkx",
        "onnxscript",
        "onnx",
        "onnx_ir",
        "onnxruntime.transformers",
        # ── Тяжёлые пакеты dev-окружения, не относящиеся к приложению ──
        "transformers",
        "tokenizers",
        "huggingface_hub",
        "safetensors",
        "tiktoken",
        "openai",
        "fastapi",
        "starlette",
        "typer",
        "sklearn",
        "faiss",
        "numba",
        "llvmlite",
        "redis",
        "gunicorn",
        "aiohttp",
        "debugpy",
        "ipykernel",
        "ipywidgets",
        "jupyter_client",
        "jupyter_core",
        "tornado",
        "zmq",
        "git",
        "gitdb",
        "coverage",
        "greenlet",
        "dill",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# ─── Фильтр бинарников: убираем дублирующиеся MSVC CRT из PyQt5/Qt5/bin ──────
# PyQt5 приносит свою старую версию MSVCP140.dll/VCRUNTIME140.dll (v14.26),
# которая конфликтует с новой версией, нужной onnxruntime/ctranslate2.
# Если Qt-версия загружается первой, их DllMain падает с WinError 1114.
# Копии из PyQt5 убираем, только если в корне сборки есть другая (новая)
# копия той же DLL — иначе приложение осталось бы без CRT.
_DUP_CRT_NAMES = {
    "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll",
    "msvcp140_1.dll", "msvcp140_2.dll",
}
def _strip_dup_crt(entries, label):
    out = []
    removed = []
    root_crt = {
        e[0].lower() for e in list(a.binaries) + list(a.datas)
        if e[0].lower() in _DUP_CRT_NAMES
    }
    for entry in entries:
        dst = entry[0]
        name = os.path.basename(dst).lower()
        path_lower = dst.replace("\\", "/").lower()
        if (name in _DUP_CRT_NAMES and "pyqt5/qt5/bin" in path_lower
                and name in root_crt):
            removed.append(dst)
            continue
        out.append(entry)
    if removed:
        print(f"[build.spec] {label}: stripped {len(removed)} duplicate CRT DLL(s):")
        for r in removed:
            print(f"    — {r}")
    return out

a.binaries = _strip_dup_crt(a.binaries, "binaries")
a.datas    = _strip_dup_crt(a.datas,    "datas")

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TranslateX",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    console=False,          # No console window — GUI app
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "icon.ico"),
    version="version_info.txt" if (ROOT / "version_info.txt").exists() else None,
)
# UPX отключён: на больших сборках он вешал PyInstaller (deadlock) и ломает Qt/onnxruntime DLL.

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TranslateX",
)
