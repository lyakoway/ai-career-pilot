"""Даты и периоды резюме: «YYYY-MM», «Mar 2022», «март 2022», «present».

Чистые функции: на любом входе (None, числа, мусор) не бросают исключений —
возвращают None/False (свойство закреплено hypothesis-тестом).
"""

import re
from datetime import date

__all__ = ["is_open_ended", "parse_year", "parse_year_month"]

_MIN_YEAR = 1900
_MAX_YEAR = 2100

# Полный словарь месяцев: RU именительный + родительный + сокращения (включая «сент»),
# EN полные + сокращения (включая sept). Коллизий строк с разными месяцами нет:
# «мар»/«mar» — один и тот же месяц 3, «май»/«may» — разные строки, один месяц 5.
_RU_NOMINATIVE = (
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
)
_RU_GENITIVE = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)
_EN_FULL = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)

_MONTHS: dict[str, int] = {}
for _index, _name in enumerate(_RU_NOMINATIVE, start=1):
    _MONTHS[_name] = _index
for _index, _name in enumerate(_RU_GENITIVE, start=1):
    _MONTHS[_name] = _index
for _index, _name in enumerate(_EN_FULL, start=1):
    _MONTHS[_name] = _index
# Сокращения — явными парами: «сент»/«sept» — алиасы 9-го месяца, не сдвиг нумерации.
for _name, _number in (
    ("янв", 1),
    ("фев", 2),
    ("мар", 3),
    ("апр", 4),
    ("май", 5),
    ("июн", 6),
    ("июл", 7),
    ("авг", 8),
    ("сен", 9),
    ("сент", 9),
    ("окт", 10),
    ("ноя", 11),
    ("дек", 12),
    ("jan", 1),
    ("feb", 2),
    ("mar", 3),
    ("apr", 4),
    ("may", 5),
    ("jun", 6),
    ("jul", 7),
    ("aug", 8),
    ("sep", 9),
    ("sept", 9),
    ("oct", 10),
    ("nov", 11),
    ("dec", 12),
):
    _MONTHS[_name] = _number

_MONTH_RE = "[a-z\u0430-\u044f\u0451]+"
_OPEN_ENDED = frozenset(
    {
        "",
        "present",
        "current",
        "now",
        "until now",
        "today",
        "настоящее время",
        "по настоящее время",
        "н.в",
        "н.в.",
        "сейчас",
    }
)


def _year_month(year: int, month: int) -> date | None:
    """1-е число месяца; год/месяц вне диапазона -> None (не исключение)."""
    if not _MIN_YEAR <= year <= _MAX_YEAR or not 1 <= month <= 12:
        return None
    return date(year, month, 1)


def is_open_ended(value: object) -> bool:
    """«Текущий момент»: None/пустая строка/present/current/now/today/н.в./сейчас и т.п."""
    if value is None:
        return True
    if not isinstance(value, str):
        return False
    return value.strip().casefold().rstrip(".") in _OPEN_ENDED


def parse_year_month(value: object) -> date | None:
    """Дата-период -> 1-е число месяца; невалидное -> None.

    Понимает: YYYY-MM, YYYY-MM-DD, YYYY/MM, MM/YYYY, «Mon/Month YYYY» (EN, полные
    и сокращения), «мес YYYY» (RU: именительный, родительный, сокращения),
    необязательный день в начале («1 июня 2021»), точку после месяца, YYYY (-> 1 января).
    """
    if not isinstance(value, str):
        return None
    text = value.strip().casefold()
    if not text:
        return None

    numeric_ym = re.fullmatch(r"(\d{4})[-/.](\d{1,2})(?:[-/.]\d{1,2})?", text)
    if numeric_ym is not None:
        return _year_month(int(numeric_ym[1]), int(numeric_ym[2]))

    numeric_reversed = re.fullmatch(r"(\d{1,2})/(\d{4})", text)
    if numeric_reversed is not None:
        return _year_month(int(numeric_reversed[2]), int(numeric_reversed[1]))

    year_only = re.fullmatch(r"(\d{4})", text)
    if year_only is not None:
        return _year_month(int(year_only[1]), 1)

    month_name = re.fullmatch(rf"(?:(\d{{1,2}})\s+)?({_MONTH_RE})\.?\s+(\d{{4}})", text)
    if month_name is not None:
        month = _MONTHS.get(month_name[2])
        if month is not None:
            return _year_month(int(month_name[3]), month)
    return None


def parse_year(value: object) -> int | None:
    """Год: YYYY (1900..2100) или «Mon/Month YYYY» / «мес YYYY» (допустим день в начале)."""
    if not isinstance(value, str):
        return None
    text = value.strip().casefold()

    year_only = re.fullmatch(r"(\d{4})", text)
    if year_only is not None:
        year = int(year_only[1])
        return year if _MIN_YEAR <= year <= _MAX_YEAR else None

    month_name = re.fullmatch(rf"(?:\d{{1,2}}\s+)?({_MONTH_RE})\.?\s+(\d{{4}})", text)
    if month_name is not None and month_name[1] in _MONTHS:
        year = int(month_name[2])
        return year if _MIN_YEAR <= year <= _MAX_YEAR else None
    return None
