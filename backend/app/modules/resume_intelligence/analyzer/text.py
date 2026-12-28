"""Нормализация текста для сопоставления (evidence binding, справочник, ключи дедупа).

Детерминированная чистая функция; идемпотентность закреплена hypothesis-тестом.
"""

import unicodedata

__all__ = ["normalize_for_match"]

# Типографика -> ASCII-эквиваленты: тире U+2010..U+2015, U+2212; кавычки; многоточие.
_TO_ASCII = str.maketrans(
    {
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2015": "-",
        "\u2212": "-",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u00ab": '"',
        "\u00bb": '"',
        "\u2018": "'",
        "\u2019": "'",
        "\u2026": "...",
    }
)


def normalize_for_match(text: str) -> str:
    """NFKC -> casefold -> ASCII-эквиваленты тире/кавычек/многоточия -> whitespace -> strip.

    Регистр, тип пробелов и вид тире/кавычек на сопоставление не влияют;
    кириллица сохраняется (сопоставляем не только латиницу).
    """
    normalized = unicodedata.normalize("NFKC", text).casefold().translate(_TO_ASCII)
    return " ".join(normalized.split())
