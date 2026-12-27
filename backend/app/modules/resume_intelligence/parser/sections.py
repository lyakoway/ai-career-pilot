"""Чистая обработка текста: unicode-нормализация, разметка секций, язык документа.

Только stdlib. Детерминированные эвристики (AI_DESIGN §3.1 п.2, STAGE_2_PLAN S2.3).
"""

import unicodedata
from typing import Any

# Заголовки секций RU/EN. При сопоставлении ключи проверяются от длинных к коротким,
# чтобы "опыт работы" не съедал заголовок "опыт".
_HEADINGS: dict[str, tuple[str, ...]] = {
    "experience": (
        "work experience",
        "professional experience",
        "experience",
        "employment history",
        "employment",
        "опыт работы",
        "профессиональный опыт",
        "опыт",
    ),
    "education": ("education and training", "education", "образование", "обучение"),
    "skills": (
        "technical skills",
        "skills and competencies",
        "key skills",
        "skills",
        "технические навыки",
        "ключевые навыки",
        "навыки",
    ),
    "projects": ("personal projects", "projects", "проекты"),
    "certifications": ("certifications", "certificates", "сертификаты"),
    "languages": ("languages", "языки"),
    "summary": (
        "professional summary",
        "summary",
        "profile",
        "about me",
        "objective",
        "about",
        "обо мне",
        "резюме",
    ),
}
_HEADING_MAX_CHARS = 40
_HEADING_MAX_WORDS = 4


def normalize_document_text(text: str) -> str:
    """NFKC; убрать control-символы (кроме `\\n`, `\\t`); схлопнуть пробелы; без пустых строк."""
    text = unicodedata.normalize("NFKC", text)
    cleaned = "".join(
        ch for ch in text if ch in "\n\t" or not unicodedata.category(ch).startswith("C")
    )
    lines = [" ".join(line.split()) for line in cleaned.splitlines()]
    return "\n".join(line for line in lines if line)


def _heading_name(line: str) -> str | None:
    """Имя секции, если строка — заголовок; иначе None."""
    normalized = line.casefold().rstrip(":").strip()
    if not normalized or len(normalized) > _HEADING_MAX_CHARS:
        return None
    for name, keys in _HEADINGS.items():
        for key in keys:
            if normalized == key or (
                normalized.startswith(key + " ") and len(normalized.split()) <= _HEADING_MAX_WORDS
            ):
                return name
    return None


def split_sections(text: str) -> list[dict[str, str]]:
    """Разбить текст на секции по эвристике заголовков; до первого заголовка — `header`."""
    sections: list[dict[str, Any]] = [{"name": "header", "lines": []}]
    for line in text.splitlines():
        heading = _heading_name(line)
        if heading is not None:
            # соседние заголовки одной секции ("Experience", затем "Employment") не дублируют её
            if sections[-1]["name"] != heading:
                sections.append({"name": heading, "lines": []})
            continue
        sections[-1]["lines"].append(line)
    return [
        {"name": section["name"], "text": "\n".join(section["lines"])}
        for section in sections
        if section["lines"]
    ]


def detect_language(text: str) -> str:
    """`ru` | `en` по доле кириллицы среди буквенных символов.

    RU-резюме содержат английские термины (Python, FastAPI), но кириллица в них
    преобладает; EN-резюме с парой русских слов остаётся `en`. Порог 25%.
    """
    cyrillic = sum(1 for ch in text if "\u0400" <= ch <= "\u04ff")
    latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    if cyrillic > 0 and cyrillic * 4 >= cyrillic + latin:
        return "ru"
    return "en"
