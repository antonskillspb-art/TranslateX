"""
PERF-006: OCR-бэкенд на onnxruntime — БЕЗ torch и без импорта easyocr.

Использует модели, экспортированные scripts/export_onnx.py:
  craft.onnx               — детектор текста (CRAFT, fp32)
  rec_<script>.int8.onnx   — распознаватели по письменностям (CTC)
  meta.json                — алфавиты, высота входа, языки

API совместим с easyocr.Reader по используемому в проекте подмножеству:
  OnnxReader.readtext(image_rgb, detail=1, paragraph=False)
    → [(bbox_4pt, text, confidence), ...]

Распознавание повторяет easyocr.Reader.recognize (greedy-декодер): фильтр
символов по выбранным языкам, паддинг кропа, повтор с усилением контраста
для неуверенных строк. Отличие: вход трактуется как RGB (как отдаёт
core.capture), а не BGR.
"""
import json
import logging
import math
import sys
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np

from core.ocr_backends import _easyocr_vendor as V

logger = logging.getLogger(__name__)

# Дефолты детекции — как у easyocr.Reader.detect/readtext
_CANVAS_SIZE = 2560
_MAG_RATIO = 1.0
_TEXT_THRESHOLD = 0.7
_LINK_THRESHOLD = 0.4
_LOW_TEXT = 0.4
_MIN_SIZE = 20
# Минимальная ширина кропа для распознавателя (VGG сжимает ширину /4)
_MIN_REC_WIDTH = 32
# Дефолты easyocr.Reader.recognize: строки с уверенностью ниже порога
# распознаются повторно с усиленным контрастом
_CONTRAST_THS = 0.1
_ADJUST_CONTRAST = 0.5

# Порядок выбора распознавателя — как в easyocr.Reader.__init__: модель
# «редкой» письменности (она же читает латиницу) важнее кириллицы и латиницы.
_SCRIPT_PRIORITY = ("chinese_sim", "japanese", "korean", "arabic",
                    "cyrillic", "latin")
# Языки-маркеры письменности; английский есть в каждой модели
_SCRIPT_MARKERS = {
    "chinese_sim": {"ch_sim"},
    "japanese": {"ja"},
    "korean": {"ko"},
}


def find_model_dir() -> Optional[Path]:
    """Каталог с ONNX-моделями: PyInstaller-бандл или dev-checkout."""
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "models_onnx")
    candidates.append(
        Path(__file__).resolve().parent.parent.parent / "assets" / "models" / "onnx")
    for c in candidates:
        if (c / "craft.onnx").exists() and (c / "meta.json").exists():
            return c
    return None


def _load_recognizers(meta: dict) -> dict:
    """meta.json v2 → {script: spec}; v1 (один распознаватель) приводится к v2."""
    if "recognizers" in meta:
        return meta["recognizers"]
    return {"default": {
        "file": "recognizer.int8.onnx",
        "model_height": meta["model_height"],
        "characters": meta["characters"],
        "langs": list(meta["langs"]) + ["en"],
        "rtl": False,
    }}


def select_script(recognizers: dict, languages: Optional[List[str]]) -> str:
    """Письменность (ключ распознавателя) для запрошенных языков."""
    if "default" in recognizers:  # meta v1
        spec = recognizers["default"]
        missing = set(languages or []) - set(spec["langs"])
        if missing:
            raise ValueError(
                f"ONNX-модель экспортирована для {spec['langs']}, "
                f"нет языков {sorted(missing)}. "
                "Переэкспортируйте: python scripts/export_onnx.py")
        return "default"
    langs = set(languages or ["en"])
    known = set()
    for spec in recognizers.values():
        known |= set(spec["langs"])
    unknown = langs - known
    if unknown:
        raise ValueError(
            f"Нет ONNX-модели распознавания для языков {sorted(unknown)}. "
            "Переэкспортируйте: python scripts/export_onnx.py")
    for script in _SCRIPT_PRIORITY:
        spec = recognizers.get(script)
        if spec is None:
            continue
        markers = _SCRIPT_MARKERS.get(script, set(spec["langs"]) - {"en"})
        if langs & markers:
            return script
    # только английский: подойдёт любая модель, латинская точнее
    for script in ("latin", "cyrillic"):
        if script in recognizers:
            return script
    return next(iter(recognizers))


class OnnxReader:
    """Torch-free замена easyocr.Reader для detect+recognize."""

    def __init__(self, model_dir: Path, prefer_int8: bool = True,
                 languages: Optional[List[str]] = None):
        import onnxruntime as ort

        model_dir = Path(model_dir)
        meta = json.loads((model_dir / "meta.json").read_text(encoding="utf-8"))
        recognizers = _load_recognizers(meta)
        self.script = select_script(recognizers, languages)
        spec = recognizers[self.script]
        self._chars: List[str] = spec["characters"]
        self._imgH: int = int(spec["model_height"])
        self._rtl: bool = bool(spec.get("rtl"))
        # Языки, чьи символы разрешены на выходе (остальные символы модели
        # подавляются, как ignore_char в easyocr)
        self.langs: List[str] = sorted(
            (set(languages) if languages else set(spec["langs"])) & set(spec["langs"]))
        self._ignore_idx = self._build_ignore_idx(
            meta.get("lang_chars"), spec.get("symbols"))

        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        providers = ["CPUExecutionProvider"]
        self._det = ort.InferenceSession(
            str(model_dir / meta.get("detector", "craft.onnx")), so,
            providers=providers)

        rec_path = model_dir / spec["file"]
        if not (prefer_int8 and rec_path.exists()):
            rec_path = model_dir / spec["file"].replace(".int8", "")
        self._rec = ort.InferenceSession(str(rec_path), so, providers=providers)
        logger.info(
            f"OnnxReader готов: script={self.script}, langs={self.langs}, "
            f"imgH={self._imgH}, recognizer={rec_path.name}")

    def _build_ignore_idx(self, lang_chars: Optional[dict],
                          symbols: Optional[str]) -> np.ndarray:
        if not lang_chars:  # meta v1 — алфавиты языков не сохранены
            return np.zeros(0, dtype=np.int64)
        allowed = set(symbols or "")
        for lang in self.langs:
            allowed |= set(lang_chars.get(lang, ""))
        # индекс 0 — CTC-blank, его не трогаем
        return np.array(
            [i for i, ch in enumerate(self._chars) if i and ch not in allowed],
            dtype=np.int64)

    # ── Детекция ────────────────────────────────────────────────────

    def _detect(self, img_rgb: np.ndarray):
        img_resized, target_ratio, _ = V.resize_aspect_ratio(
            img_rgb, _CANVAS_SIZE, cv2.INTER_LINEAR, _MAG_RATIO)
        ratio = 1.0 / target_ratio
        x = V.normalizeMeanVariance(img_resized)
        x = x.transpose(2, 0, 1)[None].astype(np.float32)
        y = self._det.run(["y"], {"image": x})[0]
        score_text = y[0, :, :, 0]
        score_link = y[0, :, :, 1]
        det = V.getDetBoxes(score_text, score_link,
                            _TEXT_THRESHOLD, _LINK_THRESHOLD, _LOW_TEXT)
        boxes = V.adjustResultCoordinates(det[0], ratio, ratio)
        polys = [np.array(b).astype(np.int32).reshape(-1) for b in boxes]
        horizontal_list, free_list = V.group_text_box(
            polys, slope_ths=0.1, ycenter_ths=0.5, height_ths=0.5,
            width_ths=0.5, add_margin=0.1, sort_output=True)
        horizontal_list = [
            b for b in horizontal_list
            if max(b[1] - b[0], b[3] - b[2]) > _MIN_SIZE
        ]
        free_list = [
            b for b in free_list
            if max(V.calculate_ratio(*_free_wh(b)), 1) and _free_max_side(b) > _MIN_SIZE
        ]
        return horizontal_list, free_list

    # ── Распознавание ───────────────────────────────────────────────

    def _prepare_crop(self, crop_grey: np.ndarray) -> np.ndarray:
        """Кроп → вход распознавателя, как AlignCollate/NormalizePAD в easyocr:
        высота imgH, ширина дополняется до ceil(w/h)*imgH повтором
        последнего столбца."""
        h, w = crop_grey.shape[:2]
        if h != self._imgH:
            w = max(1, int(math.ceil(w * self._imgH / h)))
            crop_grey = cv2.resize(crop_grey, (w, self._imgH),
                                   interpolation=cv2.INTER_CUBIC)
        target_w = max(int(math.ceil(w / self._imgH)) * self._imgH, _MIN_REC_WIDTH)
        if w < target_w:
            pad = np.repeat(crop_grey[:, -1:], target_w - w, axis=1)
            crop_grey = np.concatenate([crop_grey, pad], axis=1)
        x = crop_grey.astype(np.float32) / 255.0
        return ((x - 0.5) / 0.5)[None, None]  # (1,1,H,W)

    def _predict(self, crop_grey: np.ndarray) -> Tuple[str, float]:
        logits = self._rec.run(
            None, {"image": self._prepare_crop(crop_grey)})[0][0]  # (T, C)

        e = np.exp(logits - logits.max(axis=-1, keepdims=True))
        probs = e / e.sum(axis=-1, keepdims=True)
        if self._ignore_idx.size:
            probs[:, self._ignore_idx] = 0.0
            probs /= probs.sum(axis=-1, keepdims=True)
        idx = probs.argmax(axis=-1)
        maxp = probs.max(axis=-1)

        chars = []
        prev = -1
        for i in idx:
            if i != 0 and i != prev:
                chars.append(self._chars[i])
            prev = i
        text = "".join(chars)

        sel = maxp[idx != 0]
        if sel.size == 0:
            return text, 0.0
        # Как у easyocr: custom_mean = prod(x) ** (2 / sqrt(len(x)))
        conf = float(np.prod(sel) ** (2.0 / np.sqrt(sel.size)))
        return text, conf

    def _recognize_one(self, crop_grey: np.ndarray) -> Tuple[str, float]:
        text, conf = self._predict(crop_grey)
        if conf < _CONTRAST_THS:
            text2, conf2 = self._predict(
                _adjust_contrast_grey(crop_grey, _ADJUST_CONTRAST))
            if conf2 >= conf:
                text, conf = text2, conf2
        if self._rtl:
            text = _to_display_order(text)
        return text, conf

    # ── Публичный API (подмножество easyocr.Reader) ─────────────────

    @staticmethod
    def _split_rgb_grey(image: np.ndarray):
        if image.ndim == 2:
            return cv2.cvtColor(image, cv2.COLOR_GRAY2RGB), image
        rgb = image[..., :3]
        return rgb, cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    def detect(self, image: np.ndarray, **_kw):
        """Как easyocr.Reader.detect: возвращает списки на батч из 1 кадра
        ([horizontal_list], [free_list])."""
        img_rgb, _ = self._split_rgb_grey(image)
        horizontal_list, free_list = self._detect(img_rgb)
        return [horizontal_list], [free_list]

    def recognize(self, image: np.ndarray, horizontal_list, free_list,
                  detail: int = 1, paragraph: bool = False,
                  reformat: bool = True, **_kw):
        """Распознавание на ГОТОВЫХ боксах (PERF-007: detector-skip)."""
        _, img_grey = self._split_rgb_grey(image)
        image_list, _max_width = V.get_image_list(
            horizontal_list, free_list, img_grey, model_height=self._imgH)

        results = []
        for box, crop in image_list:
            if crop is None or crop.size == 0:
                continue
            text, conf = self._recognize_one(crop)
            text = text.strip()
            if not text:
                continue
            bbox = [[int(p[0]), int(p[1])] for p in box]
            results.append((bbox, text, conf))
        return results

    def readtext(self, image: np.ndarray, detail: int = 1,
                 paragraph: bool = False):
        """image — RGB uint8 (как из core.capture) или grayscale 2D."""
        img_rgb, _ = self._split_rgb_grey(image)
        horizontal_list, free_list = self._detect(img_rgb)
        return self.recognize(image, horizontal_list, free_list,
                              detail=detail, paragraph=paragraph)


def _free_wh(poly) -> Tuple[float, float]:
    pts = np.array(poly, dtype=np.float32).reshape(-1, 2)
    w = float(pts[:, 0].max() - pts[:, 0].min())
    h = float(pts[:, 1].max() - pts[:, 1].min())
    return max(w, 1.0), max(h, 1.0)


def _free_max_side(poly) -> float:
    w, h = _free_wh(poly)
    return max(w, h)


def _adjust_contrast_grey(img: np.ndarray, target: float) -> np.ndarray:
    """easyocr.recognition.adjust_contrast_grey."""
    high = np.percentile(img, 90)
    low = np.percentile(img, 10)
    contrast = (high - low) / np.maximum(10, high + low)
    if contrast >= target:
        return img
    ratio = 200.0 / np.maximum(10, high - low)
    out = (img.astype(int) - low + 25) * ratio
    return np.clip(out, 0, 255).astype(np.uint8)


def _to_display_order(text: str) -> str:
    """Арабская строка распознаётся в визуальном порядке; python-bidi
    переводит её в порядок чтения (как get_display в easyocr)."""
    try:
        from bidi.algorithm import get_display
    except Exception:
        try:
            from bidi import get_display
        except Exception:
            logger.warning("python-bidi не установлен — порядок RTL-текста не исправлен")
            return text
    return get_display(text)
