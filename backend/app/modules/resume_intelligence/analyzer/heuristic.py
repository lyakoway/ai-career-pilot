"""Rule-based экстрактор (S2.4c): тот же контракт Provider, ноль сетевых вызовов.

Извлекает skill (по справочнику, любая секция) и experience (по датам-диапазонам,
только секция experience). Это НЕ LLM: детерминированный baseline для eval (реальная
модель обязана его побить, EVALUATION §3.1) и локальное демо UJ-1 без ключей.
Постобработка та же, что у LLM-пути: цитаты проверяет evidence binding (S2.4a) —
факт без подтверждённой цитаты в БД не попадёт и здесь.
"""

import re
from typing import Any

from pydantic import BaseModel

from app.llm.providers.base import ProviderError, ProviderResponse, Usage
from app.llm.schemas import ExtractedFact, FactsExtraction
from app.modules.resume_intelligence.analyzer.skills import SkillCatalog, SkillRef

__all__ = [
    "HeuristicProvider",
    "extract_experience",
    "extract_skills",
    "parse_user_prompt",
    "split_title_company",
]

HEURISTIC_MODEL = "heuristic-v1"
SKILL_CONFIDENCE = 0.8
EXPERIENCE_CONFIDENCE = 0.7
MAX_SKILL_FACTS = 40
MAX_EXPERIENCE_FACTS = 20
MAX_QUOTE_LINE_CHARS = 500  # длиннее — не берём как цитату
EXPERIENCE_SECTION = "experience"  # имя секции из parser/sections.py

# Обратная операция к pipeline.build_user_prompt (формат промпта — часть контракта).
_USER_PROMPT_RE = re.compile(r'\A<resume section="([^"]*)">\n(.*)\n</resume>\Z', re.DOTALL)

# Словесные алиасы, совпадающие с обычными словами: ищем С УЧЁТОМ регистра
# («Go» найдётся в «Go, Rust», но не в «go to market»); остальные — без.
STRICT_CASE_ALIASES = frozenset({"c", "r", "go", "it", "d"})

_SEPARATORS = (" at ", " @ ", " — ", " – ", " - ", ", ", " в ", " | ")

# Проверен прогоном (24 кейса EN/RU, docs/plan/S2.4c §1.4): русские месяцы в двух
# падежах, полные раньше сокращённых, «‑» = U+2011, именованные группы только start/end.
_MONTHS = (
    "января|январь|февраля|февраль|марта|март|апреля|апрель|мая|май|июня|июнь|июля|июль"
    "|августа|август|сентября|сентябрь|октября|октябрь|ноября|ноябрь|декабря|декабрь"
    "|янв|фев|мар|апр|июн|июл|авг|сен|окт|ноя|дек"
    "|january|february|march|april|may|june|july|august|september|october|november|december"
    "|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
)
_YEAR = r"(?:19|20)\d{2}"
_MO = r"(?:0?[1-9]|1[0-2])"
_DAY = r"(?:0?[1-9]|[12]\d|3[01])"
_DATE = (
    rf"(?:(?:{_DAY})\s+)?(?:{_MONTHS})\.?\s+{_YEAR}"
    rf"|{_YEAR}[-/.]{_MO}(?:[-/.]{_DAY})?|{_MO}[-/.]{_YEAR}|{_YEAR}"
)
_OPEN = r"(?:present|current|now|today|настоящее\s+время|н\.?\s?в\.?|сейчас)"
_RANGE_RE = re.compile(
    rf"(?P<start>{_DATE})\s*(?:–|—|‑|-|\bto\b|\buntil\b|\bпо\b|\bдо\b)\s*(?P<end>{_DATE}|{_OPEN})",
    re.IGNORECASE,
)
_DAY_PREFIX_RE = re.compile(r"^\d{1,2}\s+")
_HEADLINE_STRIP = " .()•-–—"


def parse_user_prompt(user: str) -> tuple[str, str]:
    """'<resume section="S">\\nT\\n</resume>' -> (S, T); другой формат -> ProviderError."""
    match = _USER_PROMPT_RE.match(user)
    if match is None:
        raise ProviderError("heuristic: unexpected prompt format")
    return match.group(1), match.group(2)


def alias_in_line(alias: str, line: str) -> bool:
    """Навык встречается в строке как целое слово; для слов-омонимов — с учётом регистра."""
    needle = alias.strip()
    if not needle:
        return False
    pattern = rf"(?<!\w){re.escape(needle)}(?!\w)"
    flags = 0 if needle.casefold() in STRICT_CASE_ALIASES else re.IGNORECASE
    return re.search(pattern, line, flags) is not None


def extract_skills(text: str, catalog: SkillCatalog | None) -> list[dict[str, Any]]:
    """Навыки из справочника: один факт на skill_id, цитата — первая строка-вхождение."""
    if catalog is None:
        return []
    found: dict[str, tuple[SkillRef, str]] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or len(stripped) > MAX_QUOTE_LINE_CHARS:
            continue
        for skill in catalog.all():
            if skill.skill_id in found:
                continue
            if any(alias_in_line(alias, stripped) for alias in skill.aliases):
                found[skill.skill_id] = (skill, stripped)
    return [
        {
            "type": "skill",
            "payload": {"skill": skill.name},
            "quote": quote,
            "confidence": SKILL_CONFIDENCE,
        }
        for skill, quote in found.values()
    ][:MAX_SKILL_FACTS]


def split_title_company(text: str) -> tuple[str, str]:
    """Самый ранний из разделителей: слева title, справа company; нет — текст в оба."""
    lowered = text.casefold()
    best_index = -1
    best_separator = ""
    for separator in _SEPARATORS:
        found = lowered.find(separator)
        if found != -1 and (best_index == -1 or found < best_index):
            best_index, best_separator = found, separator
    if best_index == -1:
        stripped = text.strip()
        return stripped, stripped
    return (
        text[:best_index].strip(" ,;"),
        text[best_index + len(best_separator) :].strip(" ,;"),
    )


def find_date_range(line: str) -> re.Match[str] | None:
    return _RANGE_RE.search(line)


def extract_experience(text: str) -> list[dict[str, Any]]:
    """Строки с датой-диапазоном -> факты experience; сырые даты приводит build_payload."""
    facts: list[dict[str, Any]] = []
    previous: str | None = None
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            previous = None
            continue
        match = _RANGE_RE.search(stripped)
        if match is None:
            previous = stripped
            continue
        headline = stripped[: match.start()].strip(_HEADLINE_STRIP)
        quote = stripped
        if not headline:
            # даты на отдельной строке: заголовок — предыдущая строка без диапазона
            if previous is None or _RANGE_RE.search(previous) is not None:
                previous = stripped
                continue
            headline = previous.strip(_HEADLINE_STRIP)
            quote = f"{previous} {stripped}"
        title, company = split_title_company(headline)
        if not title and not company:
            previous = stripped
            continue
        if not title:
            title = company
        if not company:
            company = title
        facts.append(
            {
                "type": "experience",
                "payload": {
                    "company": company,
                    "title": title,
                    "start": _DAY_PREFIX_RE.sub("", match["start"], count=1),
                    "end": _DAY_PREFIX_RE.sub("", match["end"], count=1),
                },
                "quote": quote,
                "confidence": EXPERIENCE_CONFIDENCE,
            }
        )
        previous = None
        if len(facts) >= MAX_EXPERIENCE_FACTS:
            break
    return facts


class HeuristicProvider:
    """name='heuristic'; детерминированный: тот же вход -> тот же JSON, usage 0/0."""

    name = "heuristic"

    def __init__(self, *, catalog: SkillCatalog | None) -> None:
        self._catalog = catalog

    async def complete(
        self, *, system: str, user: str, response_schema: type[BaseModel] | None, model: str
    ) -> ProviderResponse:
        if response_schema is not FactsExtraction:
            raise ProviderError("heuristic: unsupported schema")
        section, text = parse_user_prompt(user)
        facts = extract_skills(text, self._catalog)[:MAX_SKILL_FACTS]
        if section == EXPERIENCE_SECTION:
            facts = facts + extract_experience(text)[:MAX_EXPERIENCE_FACTS]
        content = FactsExtraction(
            facts=[ExtractedFact.model_validate(fact) for fact in facts]
        ).model_dump_json()
        return ProviderResponse(
            content=content,
            usage=Usage(tokens_in=0, tokens_out=0),
            raw={"provider": self.name, "model": model},
        )
