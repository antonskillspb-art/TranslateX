"""Подсказки пользователю, которые выводятся из хода распознавания."""

AUTO_LANGUAGE_HINT = (
    "Текст в рамке не распознан. В режиме «Авто» распознаются только "
    "английский и язык перевода — выберите исходный язык в Настройках → Языки."
)


class AutoLanguageHint:
    """Решает, когда подсказать выбрать исходный язык: режим «Авто» и
    несколько распознаваний подряд без единого блока текста. Подсказка
    выдаётся один раз, пока reset() не вызван (смена настроек)."""

    def __init__(self, empty_runs: int = 3):
        self._threshold = empty_runs
        self.reset()

    def reset(self) -> None:
        self._empty = 0
        self._shown = False

    def observe(self, blocks: int, source_lang: str) -> bool:
        if blocks > 0 or source_lang != "auto":
            self._empty = 0
            return False
        self._empty += 1
        if self._shown or self._empty < self._threshold:
            return False
        self._shown = True
        return True
