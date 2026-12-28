"""Тесты rule-based экстрактора (S2.4c §4): правила регистра, даты, секции, детерминизм."""

import asyncio
import json

import pytest

from app.llm.providers.base import ProviderError, Usage
from app.llm.schemas import FactsExtraction
from app.modules.resume_intelligence.analyzer import heuristic as heuristic_module
from app.modules.resume_intelligence.analyzer.chunks import Chunk
from app.modules.resume_intelligence.analyzer.evidence import find_quote
from app.modules.resume_intelligence.analyzer.heuristic import (
    STRICT_CASE_ALIASES,
    HeuristicProvider,
    alias_in_line,
    extract_experience,
    extract_skills,
    find_date_range,
    parse_user_prompt,
    split_title_company,
)
from app.modules.resume_intelligence.analyzer.pipeline import build_user_prompt, get_skills
from app.modules.resume_intelligence.analyzer.skills import SkillCatalog, SkillRef

CATALOG = SkillCatalog(
    [
        SkillRef("python", "Python", "language", ("Python", "py")),
        SkillRef("postgresql", "PostgreSQL", "database", ("PostgreSQL", "Postgres")),
        SkillRef("go", "Go", "language", ("Go", "Golang")),
        SkillRef("cpp", "C++", "language", ("C++",)),
        SkillRef("lang_c", "C", "language", ("C",)),
    ]
)

_MODEL = "heuristic-v1"


def _complete_json(provider: HeuristicProvider, section: str, text: str) -> str:
    response = asyncio.run(
        provider.complete(
            system="unused",
            user=build_user_prompt(Chunk(section=section, text=text)),
            response_schema=FactsExtraction,
            model=_MODEL,
        )
    )
    return response.content


def test_parse_user_prompt_inverts_build_user_prompt() -> None:
    for chunk in (Chunk("skills", "A\nB"), Chunk("experience", "line"), Chunk("header", "x")):
        assert parse_user_prompt(build_user_prompt(chunk)) == (chunk.section, chunk.text)


def test_parse_user_prompt_rejects_foreign_format() -> None:
    with pytest.raises(ProviderError, match="unexpected prompt format"):
        parse_user_prompt("just text, not a prompt")


def test_alias_case_rules() -> None:
    assert alias_in_line("Python", "built with python.") is True
    assert alias_in_line("Go", "Go, Rust") is True
    assert alias_in_line("Go", "go to market") is False
    assert alias_in_line("C", "C, Rust") is True
    assert alias_in_line("C", "a), b), c)") is False
    assert alias_in_line("C++", "c++ dev") is True
    assert alias_in_line("Python", "Pythonic") is False
    assert alias_in_line("py", "CPython") is False


def test_skills_found_in_lines() -> None:
    facts = extract_skills("Built REST APIs with Python and PostgreSQL.", CATALOG)
    assert [fact["payload"]["skill"] for fact in facts] == ["Python", "PostgreSQL"]
    assert facts[0]["quote"] == "Built REST APIs with Python and PostgreSQL."
    assert facts[0]["confidence"] == 0.8
    assert facts[0]["type"] == "skill"


def test_skill_deduped_within_chunk() -> None:
    facts = extract_skills("Python here\nPython there\nPython again", CATALOG)
    assert len(facts) == 1
    assert facts[0]["quote"] == "Python here"


def test_skills_without_catalog() -> None:
    assert extract_skills("Python everywhere", None) == []


def test_long_lines_skipped() -> None:
    long_line = "padding " * 80 + "Python"
    assert extract_skills(long_line, CATALOG) == []


def test_skills_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(heuristic_module, "MAX_SKILL_FACTS", 2)
    facts = extract_skills("Python, PostgreSQL, Go, C++, C on one line", CATALOG)
    assert len(facts) == 2


def test_date_ranges() -> None:
    ranges = {
        "Mar 2022 - Present": ("Mar 2022", "Present"),
        "Март 2019 — настоящее время": ("Март 2019", "настоящее время"),
        "03/2021 – 2024": ("03/2021", "2024"),
        "2019.03 – 2021.06": ("2019.03", "2021.06"),
        "2021-03 – 2024-06": ("2021-03", "2024-06"),
        "Jan 2019 – Feb 2021 (2 yrs)": ("Jan 2019", "Feb 2021"),
        "2019-2021": ("2019", "2021"),
        "Sep 2018 to Jun 2020": ("Sep 2018", "Jun 2020"),
        "сентябрь 2018 по май 2020": ("сентябрь 2018", "май 2020"),
        "1 марта 2019 – 1 июня 2021": ("марта 2019", "июня 2021"),
        "Разработчик, ООО «Ромашка» (2019 – н.в.)": ("2019", "н.в."),
    }
    for line, expected in ranges.items():
        match = find_date_range(line)
        assert match is not None, line
        # как в extract_experience: номер дня в начале даты срезается
        start = heuristic_module._DAY_PREFIX_RE.sub("", match["start"], count=1)
        end = heuristic_module._DAY_PREFIX_RE.sub("", match["end"], count=1)
        assert (start, end) == expected, line


def test_date_range_rejects_non_ranges() -> None:
    for line in (
        "built in 2021",
        "Mar 2022",
        "Senior Engineer 2021-03",
        "Optimized latency by 20 - 30 percent",
        "март 2019",
        "Led a team of 5 from 2020",
    ):
        assert find_date_range(line) is None, line


def test_only_named_groups_are_start_and_end() -> None:
    assert list(heuristic_module._RANGE_RE.groupindex) == ["start", "end"]


def test_experience_single_line_en() -> None:
    facts = extract_experience("Senior Python Developer at Acme Corp (2021 - 2024)")
    assert len(facts) == 1
    payload = facts[0]["payload"]
    assert payload["title"] == "Senior Python Developer"
    assert payload["company"] == "Acme Corp"
    assert payload["start"] == "2021" and payload["end"] == "2024"
    assert facts[0]["confidence"] == 0.7
    assert facts[0]["quote"] == "Senior Python Developer at Acme Corp (2021 - 2024)"


def test_experience_open_ended_ru() -> None:
    facts = extract_experience("Ведущий разработчик в ООО «Ромашка», март 2019 — настоящее время")
    assert len(facts) == 1
    payload = facts[0]["payload"]
    assert payload["title"] == "Ведущий разработчик"
    assert payload["company"] == "ООО «Ромашка»"
    assert payload["start"] == "март 2019" and payload["end"] == "настоящее время"


def test_experience_dates_on_own_line() -> None:
    facts = extract_experience("Acme Corp — Senior Developer\nMar 2019 – Present")
    assert len(facts) == 1
    assert facts[0]["quote"] == "Acme Corp — Senior Developer Mar 2019 – Present"


def test_experience_headline_missing() -> None:
    assert extract_experience("2021 - 2024") == []


def test_provider_skills_in_any_section_experience_only_in_its_own() -> None:
    provider = HeuristicProvider(catalog=CATALOG)
    line = "Senior Python Developer at Acme Corp (2021 - 2024)"
    for section in ("summary", "header"):
        facts = json.loads(_complete_json(provider, section, f"{line}\nPython"))["facts"]
        assert all(fact["type"] == "skill" for fact in facts), section
    facts = json.loads(_complete_json(provider, "experience", f"{line}\nPython"))["facts"]
    assert {fact["type"] for fact in facts} == {"skill", "experience"}


def test_provider_returns_valid_schema_and_zero_usage() -> None:
    provider = HeuristicProvider(catalog=CATALOG)
    content = _complete_json(provider, "skills", "Python and PostgreSQL here")
    parsed = FactsExtraction.model_validate_json(content)
    assert {fact.payload["skill"] for fact in parsed.facts} == {"Python", "PostgreSQL"}


def test_provider_usage_and_raw_are_contractual() -> None:
    provider = HeuristicProvider(catalog=CATALOG)
    response = asyncio.run(
        provider.complete(
            system="unused",
            user=build_user_prompt(Chunk("skills", "Python")),
            response_schema=FactsExtraction,
            model=_MODEL,
        )
    )
    assert response.usage == Usage(tokens_in=0, tokens_out=0)
    assert response.raw["provider"] == "heuristic"
    assert response.raw["model"] == _MODEL


def test_provider_is_deterministic() -> None:
    provider = HeuristicProvider(catalog=CATALOG)
    text = "Developer at Acme (2019 - 2021)\nPython"
    assert _complete_json(provider, "experience", text) == _complete_json(
        provider, "experience", text
    )


def test_provider_rejects_other_schema() -> None:
    provider = HeuristicProvider(catalog=CATALOG)
    with pytest.raises(ProviderError, match="unsupported schema"):

        async def _call() -> None:
            await provider.complete(system="s", user="u", response_schema=None, model=_MODEL)

        asyncio.run(_call())


def test_strict_case_aliases_and_default_catalog_agree() -> None:
    assert frozenset({"c", "r", "go", "it", "d"}) == STRICT_CASE_ALIASES
    catalog = get_skills()
    assert catalog is not None
    for skill in catalog.all():
        for alias in skill.aliases:
            if alias.casefold() in STRICT_CASE_ALIASES:
                assert alias[0].isupper(), f"{skill.skill_id}: {alias!r}"


def test_quote_join_is_findable() -> None:
    text = "Acme Corp — Senior Developer\nMar 2019 – Present"
    previous, line = text.splitlines()
    assert find_quote(f"{previous} {line}", text) is True


def test_split_title_company_known_shapes() -> None:
    assert split_title_company("Senior Developer at Acme Corp") == (
        "Senior Developer",
        "Acme Corp",
    )
    assert split_title_company("Ведущий разработчик в ООО «Ромашка»") == (
        "Ведущий разработчик",
        "ООО «Ромашка»",
    )
    assert split_title_company("Senior Developer, Acme Corp") == ("Senior Developer", "Acme Corp")
    assert split_title_company("Just A Name") == ("Just A Name", "Just A Name")
