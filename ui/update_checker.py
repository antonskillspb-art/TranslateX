"""
Фоновая проверка обновлений: раз в сутки (core.updates), результат — сигнал
update_available для трея. Сеть — в отдельном потоке, интерфейс не ждёт.
"""
from __future__ import annotations

import logging
import threading

from PyQt5.QtCore import QObject, QTimer, pyqtSignal

from core import updates

logger = logging.getLogger(__name__)

_FIRST_CHECK_DELAY_MS = 20_000          # не мешаем запуску приложения
_RECHECK_INTERVAL_MS = 60 * 60 * 1000   # раз в час смотрим, не прошли ли сутки


class UpdateChecker(QObject):
    update_available = pyqtSignal(str, str)   # версия, адрес страницы релиза

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = None
        self._timer = QTimer(self)
        self._timer.setInterval(_RECHECK_INTERVAL_MS)
        self._timer.timeout.connect(self.check_now)

    def start(self) -> None:
        QTimer.singleShot(_FIRST_CHECK_DELAY_MS, self.check_now)
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def check_now(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run, name="update-check", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            release = updates.check()
            if release is not None:
                self.update_available.emit(release.version, release.url)
        except Exception as e:  # проверка обновлений не должна ронять приложение
            logger.info(f"Проверка обновлений не выполнена: {e}")
