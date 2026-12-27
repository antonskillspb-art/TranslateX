"""
PERF-006: экспорт моделей EasyOCR в ONNX для torch-free инференса.

Экспортирует (dev-only, требует torch+easyocr — см. requirements-export.txt):
  assets/models/onnx/craft.onnx              — детектор CRAFT (fp32; conv-сеть,
                                               dynamic-квантизация ей ничего не даёт)
  assets/models/onnx/rec_<script>.int8.onnx  — распознаватель на каждую
                                               письменность (dynamic INT8)
  assets/models/onnx/meta.json               — алфавиты, высота входа, языки

Письменности (--scripts): latin, cyrillic, chinese_sim, japanese, korean,
arabic — покрывают все языки из настроек приложения.

Запуск: python scripts/export_onnx.py [--scripts latin,cyrillic]
Артефакты НЕ коммитятся (см. .gitignore) — генерируются на машине сборки.
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

OUT_DIR = Path(__file__).resolve().parent.parent / "assets" / "models" / "onnx"

# письменность → языки, которыми инициализируется easyocr.Reader
# (Reader сам выбирает по ним модель распознавателя)
SCRIPT_SEED_LANGS = {
    "latin": ["en", "de"],
    "cyrillic": ["ru", "en"],
    "chinese_sim": ["ch_sim", "en"],
    "japanese": ["ja", "en"],
    "korean": ["ko", "en"],
    "arabic": ["ar", "en"],
}
_DEFAULT_SYMBOLS = '0123456789!"#$%&\'()*+,-./:;<=>?@[\\]^_`{|}~ '
_PARITY_MIN = 0.999


def _script_langs(script: str):
    """Все языки easyocr, которые обслуживает модель этой письменности."""
    from easyocr import config as c
    return {
        "latin": list(c.latin_lang_list),
        "cyrillic": list(c.cyrillic_lang_list) + ["en"],
        "chinese_sim": ["ch_sim", "en"],
        "japanese": ["ja", "en"],
        "korean": ["ko", "en"],
        "arabic": list(c.arabic_lang_list) + ["en"],
    }[script]


def _lang_chars(lang: str) -> str:
    import easyocr
    char_file = Path(easyocr.__file__).parent / "character" / f"{lang}_char.txt"
    return "".join(char_file.read_text(encoding="utf-8-sig").splitlines())


def _model_symbols(model_file: str) -> str:
    from easyocr import config as c
    for gen in ("gen2", "gen1"):
        for model in c.recognition_models[gen].values():
            if model["filename"] == model_file:
                return model.get("symbols") or _DEFAULT_SYMBOLS
    return _DEFAULT_SYMBOLS


def _export_detector(torch, reader, craft_path: Path) -> None:
    det = reader.detector
    if isinstance(det, torch.nn.DataParallel):
        det = det.module
    det.eval()
    dummy = torch.zeros(1, 3, 480, 640, dtype=torch.float32)
    # dynamo=False: legacy TorchScript-экспортёр. Новый dynamo-путь падает
    # на BiLSTM распознавателя (PendingUnbackedSymbolNotFound), legacy
    # стабильно экспортирует обе модели.
    torch.onnx.export(
        det, dummy, str(craft_path),
        input_names=["image"], output_names=["y", "feature"],
        dynamic_axes={
            "image": {0: "batch", 2: "height", 3: "width"},
            "y": {0: "batch", 1: "h2", 2: "w2"},
        },
        opset_version=17,
        dynamo=False,
    )
    print(f"  craft.onnx: {craft_path.stat().st_size / 1e6:.1f} МБ")


def _export_recognizer(torch, script: str, reader) -> dict:
    import numpy as np
    import onnxruntime as ort
    from onnxruntime.quantization import QuantType, quantize_dynamic

    rec = reader.recognizer
    if isinstance(rec, torch.nn.DataParallel):
        rec = rec.module
    rec.eval()
    # высота входа у всех моделей easyocr — глобальная константа imgH
    import easyocr.easyocr as easyocr_module
    model_height = int(getattr(easyocr_module, "imgH", 64))

    # AdaptiveAvgPool2d((None, 1)) не экспортируется в ONNX с динамическими
    # осями. При фиксированной высоте входа (imgH) высота фичемапы constant,
    # и пулинг (None,1) по последней оси ≡ mean(dim=3). Подменяем модуль —
    # математически эквивалентно (проверяется паритетом ниже).
    class MeanPoolLast(torch.nn.Module):
        def forward(self, x):
            return x.mean(dim=3, keepdim=True)

    if hasattr(rec, "AdaptiveAvgPool"):
        rec.AdaptiveAvgPool = MeanPoolLast()

    class RecWrap(torch.nn.Module):
        """Model.forward(input, text): text не используется в CTC-ветке."""
        def __init__(self, m):
            super().__init__()
            self.m = m

        def forward(self, x):
            return self.m(x, None)

    wrap = RecWrap(rec).eval()
    dummy_rec = torch.zeros(1, 1, model_height, 320, dtype=torch.float32)
    fp32_path = OUT_DIR / f"rec_{script}.onnx"
    torch.onnx.export(
        wrap, dummy_rec, str(fp32_path),
        input_names=["image"], output_names=["logits"],
        dynamic_axes={
            "image": {0: "batch", 3: "width"},
            "logits": {0: "batch", 1: "time"},
        },
        opset_version=17,
        dynamo=False,
    )
    int8_path = OUT_DIR / f"rec_{script}.int8.onnx"
    quantize_dynamic(str(fp32_path), str(int8_path), weight_type=QuantType.QUInt8)

    # ── Паритет: torch (с подменённым пулингом) vs ONNX fp32 ────────
    so = ort.SessionOptions()
    rng = np.random.default_rng(7)
    sample = rng.standard_normal((1, 1, model_height, 200)).astype(np.float32)
    with torch.no_grad():
        ref = wrap(torch.from_numpy(sample)).numpy()
    rf = ort.InferenceSession(str(fp32_path), so, providers=["CPUExecutionProvider"])
    got = rf.run(None, {"image": sample})[0]
    argmax_match = float((ref.argmax(-1) == got.argmax(-1)).mean())
    assert argmax_match > _PARITY_MIN, f"{script}: ONNX-выход расходится с torch"
    # ── Смоук INT8 ──────────────────────────────────────────────────
    r8 = ort.InferenceSession(str(int8_path), so, providers=["CPUExecutionProvider"])
    lg = r8.run(None, {"image": np.zeros((1, 1, model_height, 128), np.float32)})[0]
    del rf
    # fp32-копия нужна только для квантизации и паритета
    fp32_path.unlink()
    for extra in OUT_DIR.glob(f"rec_{script}.onnx.data"):
        extra.unlink()

    characters = list(reader.converter.character)
    print(f"  {int8_path.name}: {int8_path.stat().st_size / 1e6:.1f} МБ, "
          f"{len(characters)} символов, logits{lg.shape}, "
          f"parity fp32 argmax={argmax_match:.1%}")
    model_file = None
    from easyocr import config as c
    for gen in ("gen2", "gen1"):
        for model in c.recognition_models[gen].values():
            if model["characters"] == reader.character:
                model_file = model["filename"]
    return {
        "file": int8_path.name,
        "model_height": model_height,
        "blank_index": 0,
        "characters": characters,
        "symbols": _model_symbols(model_file) if model_file else _DEFAULT_SYMBOLS,
        "langs": _script_langs(script),
        "rtl": script == "arabic",
        "source_model": model_file,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scripts", default=",".join(SCRIPT_SEED_LANGS),
                    help="письменности через запятую: " + ", ".join(SCRIPT_SEED_LANGS))
    args = ap.parse_args()
    scripts = [s.strip() for s in args.scripts.split(",") if s.strip()]
    unknown = set(scripts) - set(SCRIPT_SEED_LANGS)
    if unknown:
        ap.error(f"неизвестные письменности: {sorted(unknown)}")

    import torch
    import easyocr

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    recognizers = {}
    lang_chars = {}
    detector_done = False
    for script in scripts:
        langs = SCRIPT_SEED_LANGS[script]
        print(f"[{script}] загрузка EasyOCR Reader {langs} (quantize=False для экспорта)…")
        reader = easyocr.Reader(langs, gpu=False, verbose=False, quantize=False)
        if not detector_done:
            _export_detector(torch, reader, OUT_DIR / "craft.onnx")
            detector_done = True
        recognizers[script] = _export_recognizer(torch, script, reader)
        for lang in recognizers[script]["langs"]:
            if lang not in lang_chars:
                lang_chars[lang] = _lang_chars(lang)

    meta = {
        "version": 2,
        "detector": "craft.onnx",
        "recognizers": recognizers,
        "lang_chars": lang_chars,
        "easyocr_version": getattr(easyocr, "__version__", "?"),
        "opset": 17,
    }
    (OUT_DIR / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    # ── Смоук детектора ─────────────────────────────────────────────
    import numpy as np
    import onnxruntime as ort
    d = ort.InferenceSession(str(OUT_DIR / "craft.onnx"), ort.SessionOptions(),
                             providers=["CPUExecutionProvider"])
    y = d.run(None, {"image": np.zeros((1, 3, 224, 320), np.float32)})[0]
    print(f"  smoke craft: y{y.shape}")
    print(f"EXPORT OK: {', '.join(recognizers)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
