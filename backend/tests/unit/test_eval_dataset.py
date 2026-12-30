"""Согласованность датасета eval (S2.7a): specs ↔ cases.jsonl ↔ fixtures ↔ gold-цитаты."""

import asyncio
import json
from pathlib import Path

from app.modules.resume_intelligence.analyzer.evidence import find_quote
from app.modules.resume_intelligence.parser.runner import parse_resume_bytes

DATASET_DIR = Path(__file__).resolve().parents[2] / "eval" / "datasets" / "resume_extraction"
CASES_PATH = DATASET_DIR / "cases.jsonl"


def _cases() -> list[dict[str, object]]:
    return [
        json.loads(line)
        for line in CASES_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_cases_match_specs() -> None:
    spec_ids = sorted(path.stem for path in (DATASET_DIR / "specs").glob("*.json"))
    cases = _cases()
    assert len(cases) >= 12  # минимум карточки S2.7a
    assert sorted(str(case["id"]) for case in cases) == spec_ids


def test_fixtures_exist_for_every_case() -> None:
    for case in _cases():
        fixture = DATASET_DIR / str(case["fixture"])
        assert fixture.is_file(), f"missing fixture: {fixture}"
        assert fixture.stat().st_size > 0


def test_every_gold_quote_is_found_in_fixture_text() -> None:
    """Каждая gold-цитата находится в тексте фикстуры (parse_resume_bytes + find_quote)."""
    for case in _cases():
        fixture = DATASET_DIR / str(case["fixture"])
        parsed = asyncio.run(parse_resume_bytes(fixture.read_bytes()))
        golds = case["gold"]
        assert isinstance(golds, list) and golds, f"{case['id']}: gold пуст"
        for gold in golds:
            assert find_quote(str(gold["quote"]), parsed.text), (
                f"{case['id']}: gold quote not found: {gold['quote']!r}"
            )


def test_model_answers_cover_gold_sections() -> None:
    """Секции с gold-фактами покрыты кассетами (model_answer_by_section)."""
    for case in _cases():
        answers = case.get("model_answer_by_section", {})
        assert answers, f"{case['id']}: нет model_answer_by_section"
        for gold in case["gold"]:
            section = _section_of_quote(case, str(gold["quote"]))
            assert section in answers, (
                f"{case['id']}: секция {section!r} с gold-фактом не покрыта кассетой"
            )


def _section_of_quote(case: dict[str, object], quote: str) -> str:
    """Имя секции фикстуры, в которой встречается цитата."""
    fixture = DATASET_DIR / str(case["fixture"])
    parsed = asyncio.run(parse_resume_bytes(fixture.read_bytes()))
    for section in parsed.sections:
        if find_quote(quote, section.text):
            return section.name
    raise AssertionError(f"{case['id']}: цитата не найдена ни в одной секции: {quote!r}")
