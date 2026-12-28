"""Нормализация значений фактов: company_norm, хранимые payload, valid_from/valid_to.

build_payload переводит плоский payload от LLM (ExtractedFact.payload) в хранимый
формат DATABASE §3.3.1; отсутствующее обязательное поле или неизвестный тип —
ValueError (fact отбраковывается пайплайном как invalid_payload).
"""

from collections.abc import Mapping
from datetime import date
from typing import Any

from app.modules.resume_intelligence.analyzer.periods import (
    is_open_ended,
    parse_year,
    parse_year_month,
)
from app.modules.resume_intelligence.analyzer.skills import SkillCatalog
from app.modules.resume_intelligence.analyzer.text import normalize_for_match

__all__ = ["build_payload", "company_norm", "fact_dates"]

# Юридические формы, срезаемые с концов названия (сравнение после normalize_for_match).
_LEGAL_SUFFIXES = frozenset(
    {
        "ооо",
        "оао",
        "зао",
        "ао",
        "пао",
        "ип",
        "llc",
        "ltd",
        "inc",
        "co",
        "corp",
        "corporation",
        "company",
        "gmbh",
        "ag",
        "sa",
        "srl",
        "plc",
        "group",
        "holding",
    }
)


def _month_string(value: object) -> str | None:
    """«YYYY-MM» из даты-периода; open-ended/невалидное -> None."""
    if is_open_ended(value):
        return None
    parsed = parse_year_month(value)
    if parsed is None:
        return None
    return f"{parsed.year:04d}-{parsed.month:02d}"


def company_norm(name: str) -> str:
    """Название компании для ключа дедупа: юридические формы срезаются с обоих концов.

    «ООО Ромашка» -> «ромашка», «Acme Corp.» -> «acme», «Ромашка ООО» -> «ромашка».
    Кавычки (в т.ч. переведённые из «») убираются по всей строке — они декоративные.
    """
    text = normalize_for_match(name).replace('"', "").replace("'", "")
    while text:
        text = text.strip(" .,")
        tokens = text.split(" ") if text else []
        if not tokens:
            return ""
        if tokens[0] not in _LEGAL_SUFFIXES and tokens[-1] not in _LEGAL_SUFFIXES:
            break
        if tokens[0] in _LEGAL_SUFFIXES:
            tokens = tokens[1:]
        if tokens and tokens[-1] in _LEGAL_SUFFIXES:
            tokens = tokens[:-1]
        text = " ".join(tokens)
    return text.strip(" .,")


def _string_list(value: object) -> list[str]:
    """highlights/stack принимают и строку, и список; прочее -> пустой список."""
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _required(raw: Mapping[str, Any], key: str) -> Any:
    value = raw.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValueError(f"missing required field: {key}")
    return value


def build_payload(
    fact_type: str, raw: Mapping[str, Any], catalog: SkillCatalog | None
) -> dict[str, Any]:
    """Хранимый payload по типу факта (DATABASE §3.3.1); неизвестный тип -> ValueError."""
    if fact_type == "skill":
        skill = str(_required(raw, "skill")).strip()
        ref = catalog.lookup(skill) if catalog is not None else None
        payload: dict[str, Any] = {
            "skill": skill,
            "skill_id": ref.skill_id if ref is not None else None,
            "category": ref.category if ref is not None else None,
        }
        for optional in ("level", "context"):
            if raw.get(optional) is not None:
                payload[optional] = raw[optional]
        return payload

    if fact_type == "experience":
        company = str(_required(raw, "company")).strip()
        title = str(_required(raw, "title")).strip()
        return {
            "company": company,
            "company_norm": company_norm(company),
            "title": title,
            "start": _month_string(raw.get("start")),
            "end": _month_string(raw.get("end")),
            "employment": raw.get("employment"),
        }

    if fact_type == "project":
        name = str(_required(raw, "name")).strip()
        return {
            "name": name,
            "role": raw.get("role"),
            "highlights": _string_list(raw.get("highlights")),
            "stack": _string_list(raw.get("stack")),
        }

    if fact_type == "education":
        institution = str(_required(raw, "institution")).strip()
        return {
            "institution": institution,
            "program": raw.get("program"),
            "start": _year_string(raw.get("start")),
            "end": _year_string(raw.get("end")),
        }

    raise ValueError(f"unknown fact_type: {fact_type}")


def _year_string(value: object) -> str | None:
    """«YYYY» из года; open-ended/невалидное -> None."""
    if is_open_ended(value):
        return None
    parsed = parse_year(value)
    return str(parsed) if parsed is not None else None


def fact_dates(fact_type: str, payload: Mapping[str, Any]) -> tuple[date | None, date | None]:
    """(valid_from, valid_to): experience — месяцы, education — годы, остальное — None."""
    if fact_type == "experience":
        return (
            parse_year_month(payload.get("start")),
            None if is_open_ended(payload.get("end")) else parse_year_month(payload.get("end")),
        )
    if fact_type == "education":
        start = parse_year(payload.get("start"))
        end = None if is_open_ended(payload.get("end")) else parse_year(payload.get("end"))
        return (
            date(start, 1, 1) if start is not None else None,
            date(end, 1, 1) if end is not None else None,
        )
    return (None, None)
