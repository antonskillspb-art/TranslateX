"""Экран первого запуска: три шага до первого перевода."""
from __future__ import annotations

from typing import Tuple

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QPushButton,
    QStackedWidget, QVBoxLayout, QWidget,
)

from ui.settings_dialog import LANGUAGES


def _shortcut(text: str) -> str:
    return "+".join(part.capitalize() for part in text.split("+")) if text else ""


class OnboardingDialog(QDialog):
    def __init__(self, source_lang: str = "auto", target_lang: str = "ru",
                 select_hotkey: str = "", toggle_hotkey: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("TranslateX — первый запуск")
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        self.setMinimumWidth(460)

        select = _shortcut(select_hotkey)
        toggle = _shortcut(toggle_hotkey)
        self._pages = QStackedWidget(self)
        self._pages.addWidget(self._text_page(
            "Шаг 1 из 3. Выберите область",
            "На экране уже есть рамка — перетащите её за верхнюю панель на текст, "
            "который нужно перевести, и потяните за край, чтобы изменить размер."
            + (f"<br><br>Или нажмите <b>{select}</b> и выделите область мышью."
               if select else "")))
        self._pages.addWidget(self._languages_page(source_lang, target_lang))
        self._pages.addWidget(self._text_page(
            "Шаг 3 из 3. Нажмите «Старт»",
            "Кнопка «Старт» находится на панели рамки"
            + (f", то же делает <b>{toggle}</b>" if toggle else "")
            + ". Перевод появится поверх оригинала и будет обновляться сам."
            "<br><br>При первом запуске распознавание загружается около минуты. "
            "Остальное — в значке TranslateX в области уведомлений."))

        self._back = QPushButton("Назад", self)
        self._next = QPushButton(self)
        self._next.setDefault(True)
        skip = QPushButton("Пропустить", self)
        self._back.clicked.connect(lambda: self._go(-1))
        self._next.clicked.connect(lambda: self._go(1))
        skip.clicked.connect(self.reject)

        buttons = QHBoxLayout()
        buttons.addWidget(skip)
        buttons.addStretch(1)
        buttons.addWidget(self._back)
        buttons.addWidget(self._next)

        root = QVBoxLayout(self)
        root.addWidget(self._pages, 1)
        root.addLayout(buttons)
        self._go(0)

    @staticmethod
    def _text_page(title: str, body: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel(f"<h3>{title}</h3>"))
        text = QLabel(body)
        text.setWordWrap(True)
        layout.addWidget(text)
        layout.addStretch(1)
        return page

    def _languages_page(self, source_lang: str, target_lang: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("<h3>Шаг 2 из 3. Выберите языки</h3>"))
        self._source = QComboBox()
        self._target = QComboBox()
        for code, name in LANGUAGES:
            self._source.addItem(name, code)
            if code != "auto":
                self._target.addItem(name, code)
        self._source.setCurrentIndex(max(0, self._source.findData(source_lang)))
        self._target.setCurrentIndex(max(0, self._target.findData(target_lang)))
        form = QFormLayout()
        form.addRow("Язык текста на экране:", self._source)
        form.addRow("Переводить на:", self._target)
        layout.addLayout(form)
        note = QLabel(
            "<small>«Авто» распознаёт только латиницу и язык перевода. Для японского, "
            "китайского, корейского, арабского и других языков выберите язык явно.</small>")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        return page

    def _go(self, step: int) -> None:
        index = self._pages.currentIndex() + step
        if index >= self._pages.count():
            self.accept()
            return
        self._pages.setCurrentIndex(index)
        self._back.setEnabled(index > 0)
        self._next.setText("Готово" if index == self._pages.count() - 1 else "Далее")

    def languages(self) -> Tuple[str, str]:
        return self._source.currentData(), self._target.currentData()
