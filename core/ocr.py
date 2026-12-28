"""
OCR worker.
Runs in a dedicated QThread to avoid blocking the Qt event loop.
The reader is initialized once (slow, seconds) before first use.

Движок по умолчанию — torch-free ONNX (core.ocr_backends.onnx_backend).
EasyOCR (torch) остаётся необязательным: в дистрибутив он не входит и
используется, только если пакет easyocr установлен в окружении.
"""
import importlib.util
import logging
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np
from PyQt5.QtCore import QThread, pyqtSignal

logger = logging.getLogger(__name__)

DEFAULT_BACKEND = "onnx"


def easyocr_available() -> bool:
    """Установлен ли необязательный пакет easyocr (без его импорта)."""
    try:
        return importlib.util.find_spec("easyocr") is not None
    except (ImportError, ValueError):
        return False


def resolve_backend(backend: Optional[str]) -> str:
    """Движок, который реально будет использован для значения из конфига.

    «easyocr» из конфига старых версий в сборке без torch → onnx.
    """
    backend = (backend or DEFAULT_BACKEND).strip().lower()
    if backend == "easyocr" and easyocr_available():
        return "easyocr"
    return "onnx"


def preprocess_for_ocr(image: np.ndarray, mode: str = "auto"):
    """
    PERF-002: даунсэмпл кадра перед OCR. CRAFT-детектор масштабируется
    ~квадратично по площади: сжатие 1440p → 720p даёт ×2-4 на CPU.

    mode:
      "off"   — без изменений;
      "auto"  — если высота > 720px, сжать до 720px, но не сильнее чем ×0.5
                (консервативно: мелкий шрифт при более агрессивном сжатии
                перестаёт распознаваться);
      "<0..1>" — явный фиксированный коэффициент (например "0.5").

    Возвращает (processed_image, scale). bbox'ы результата OCR нужно
    умножить на 1/scale, чтобы вернуть их в координаты исходного кадра.
    """
    mode = (mode or "auto").strip().lower()
    if mode == "off":
        return image, 1.0
    h, w = image.shape[:2]
    if mode == "auto":
        target = 720
        if h <= target:
            return image, 1.0
        scale = max(target / h, 0.5)
    else:
        try:
            scale = float(mode)
        except (TypeError, ValueError):
            return image, 1.0
        if not (0.1 <= scale < 1.0):
            return image, 1.0
    import cv2
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    resized = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_AREA)
    return resized, scale


@dataclass
class TextBlock:
    text: str
    bbox: List[List[int]]  # 4 corner points [[x1,y1],[x2,y1],[x2,y2],[x1,y2]]
    confidence: float
    # Медианный цвет фона вокруг bbox (r, g, b) — для inpaint-подложки
    # overlay. Проставляется core.inpaint.apply_bg_colors после OCR.
    bg_rgb: Optional[Tuple[int, int, int]] = None


class OcrWorker(QThread):
    """
    Processes screen captures with the OCR reader and emits detected text blocks.
    One instance lives for the lifetime of the app; jobs are submitted via process().
    """
    ocr_complete = pyqtSignal(object)   # list[TextBlock]
    ready = pyqtSignal()              # emitted when Reader is initialized
    error = pyqtSignal(str)

    def __init__(self, languages: List[str], min_confidence: float = 0.4,
                 use_gpu: bool = False, backend: str = DEFAULT_BACKEND, parent=None):
        super().__init__(parent)
        self._languages = languages
        self._min_confidence = min_confidence
        self._use_gpu = use_gpu
        self._backend = backend
        self._reader = None

    def _init_onnx(self) -> None:
        """PERF-006: torch-free бэкенд на onnxruntime."""
        from core.ocr_backends.onnx_backend import OnnxReader, find_model_dir
        model_dir = find_model_dir()
        if model_dir is None:
            raise FileNotFoundError(
                "не найдены модели распознавания (models_onnx). "
                "Переустановите приложение; при запуске из исходников — "
                "python scripts/export_onnx.py")
        self._reader = OnnxReader(model_dir, languages=self._languages)
        logger.info("ONNX OCR backend ready")

    def _init_easyocr(self) -> None:
        import easyocr
        logger.info(f"Initializing EasyOCR for languages: {self._languages}")
        logger.info(f"GPU acceleration: {'enabled' if self._use_gpu else 'disabled'}")
        self._reader = easyocr.Reader(
            self._languages,
            gpu=self._use_gpu,
            verbose=False,
        )
        logger.info("EasyOCR ready")

    def run(self) -> None:
        """Initialize the reader. Inference runs on separate OcrJobThreads."""
        backend = resolve_backend(self._backend)
        if backend != (self._backend or "").strip().lower():
            logger.info(f"OCR backend '{self._backend}' недоступен — используется {backend}")
        try:
            if backend == "easyocr":
                self._init_easyocr()
            else:
                try:
                    self._init_onnx()
                except Exception as e:
                    if not easyocr_available():
                        raise
                    logger.warning(f"ONNX backend init failed ({e}) — фоллбэк на EasyOCR")
                    self._init_easyocr()
            self.ready.emit()
        except Exception as e:
            logger.error(f"OCR init failed ({backend}): {e}")
            self.error.emit(str(e))

    def stop(self) -> None:
        # A model load in native code can take seconds. Retire the reader
        # once loading finishes instead of blocking the Settings dialog.
        self.finished.connect(self.deleteLater)
        if not self.isRunning():
            self.deleteLater()


class OcrJobThread(QThread):
    """
    Lightweight one-shot thread for a single OCR job.
    Created fresh for each capture tick to avoid blocking OcrWorker's idle loop.

    PERF-007 (detector-skip): если переданы cached_boxes (детекция с прошлого
    кадра, в координатах исходного кадра) и reader умеет detect/recognize —
    детектор (самая дорогая стадия) пропускается, только распознавание.
    При полном прогоне свежие боксы кладутся в self.last_boxes для кэша.
    """
    ocr_complete = pyqtSignal(object)
    error = pyqtSignal(str)

    def __init__(self, reader, image: np.ndarray, min_confidence: float,
                 downscale: str = "auto", cached_boxes=None, parent=None):
        super().__init__(parent)
        self._reader = reader
        self._image = image
        self._min_confidence = min_confidence
        self._downscale = downscale
        self._cached_boxes = cached_boxes
        self.used_cached_boxes = cached_boxes is not None
        self.last_boxes = None  # (horizontal_list, free_list) в координатах кадра

    @staticmethod
    def _scale_boxes(boxes, factor: float):
        """Масштабирует (horizontal_list, free_list). horizontal_list —
        [x_min, x_max, y_min, y_max]; free_list — полигоны из точек."""
        h_list = [
            [int(round(float(v) * factor)) for v in box] for box in boxes[0]
        ]
        f_list = [
            [[float(p[0]) * factor, float(p[1]) * factor] for p in poly]
            for poly in boxes[1]
        ]
        return h_list, f_list

    def run(self) -> None:
        try:
            # PERF-002: сжимаем кадр перед детектором, bbox'ы возвращаем
            # в координатах ИСХОДНОГО кадра (умножаем на 1/scale).
            image, scale = preprocess_for_ocr(self._image, self._downscale)
            inv = 1.0 / scale

            can_split = hasattr(self._reader, "detect") and hasattr(self._reader, "recognize")
            if can_split:
                if self._cached_boxes is not None:
                    # PERF-007: recognize-only по кэшированным боксам
                    h_list, f_list = self._scale_boxes(self._cached_boxes, scale)
                else:
                    h_lists, f_lists = self._reader.detect(image)
                    h_list, f_list = h_lists[0], f_lists[0]
                    # Кэш — в координатах исходного кадра
                    self.last_boxes = self._scale_boxes((h_list, f_list), inv)
                results = self._reader.recognize(
                    image, h_list, f_list, detail=1, paragraph=False)
            else:
                # Реадер без detect/recognize (например, мок) — старый путь
                results = self._reader.readtext(image, detail=1, paragraph=False)

            blocks = []
            for bbox, text, conf in results:
                text = text.strip()
                if not text or conf < self._min_confidence:
                    continue
                # Convert EasyOCR bbox format to list of int lists
                int_bbox = [
                    [int(round(p[0] * inv)), int(round(p[1] * inv))]
                    for p in bbox
                ]
                blocks.append(TextBlock(text=text, bbox=int_bbox, confidence=float(conf)))
            self.ocr_complete.emit(blocks)
        except Exception as e:
            logger.error(f"OCR job error: {e}")
            self.ocr_complete.emit([])
