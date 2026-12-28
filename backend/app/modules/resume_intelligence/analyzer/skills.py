"""Справочник навыков (seed, K-3/K-11): skills.csv рядом с модулем, fail-fast валидация.

Расширение справочника — PR владельца (K-11); нарушенный CSV — ValueError при загрузке.
"""

import csv
import re
from dataclasses import dataclass
from pathlib import Path

from app.modules.resume_intelligence.analyzer.text import normalize_for_match

__all__ = ["CATEGORIES", "SkillCatalog", "SkillRef"]

CATEGORIES: frozenset[str] = frozenset(
    {
        "language",
        "backend",
        "frontend",
        "ml_ai",
        "data",
        "infra",
        "cloud",
        "database",
        "tooling",
        "testing",
        "office",
    }
)

_SKILL_ID_RE = re.compile(r"^[a-z0-9_]{2,64}$")
_HEADER = ("skill_id", "name", "category", "synonyms")


@dataclass(frozen=True)
class SkillRef:
    """Запись справочника; aliases = name + synonyms — для matching и entity_in_quote."""

    skill_id: str
    name: str
    category: str
    aliases: tuple[str, ...]


class SkillCatalog:
    """Иммутабельный справочник; lookup — точное совпадение после normalize_for_match."""

    def __init__(self, skills: list[SkillRef]) -> None:
        by_id: dict[str, SkillRef] = {}
        lookup: dict[str, SkillRef] = {}
        for skill in skills:
            if skill.skill_id in by_id:
                raise ValueError(f"duplicate skill_id: {skill.skill_id}")
            by_id[skill.skill_id] = skill
            for alias in skill.aliases:
                normalized = normalize_for_match(alias)
                if not normalized:
                    continue
                owner = lookup.get(normalized)
                if owner is not None and owner.skill_id != skill.skill_id:
                    raise ValueError(
                        f"alias {alias!r} duplicates between {owner.skill_id} and {skill.skill_id}"
                    )
                if normalized not in lookup:
                    lookup[normalized] = skill
        self._by_id = by_id
        self._lookup = lookup
        self._order = tuple(skills)

    @classmethod
    def load(cls, path: Path) -> "SkillCatalog":
        """CSV: skill_id,name,category,synonyms (синонимы через «|»); нарушение -> ValueError."""
        skills: list[SkillRef] = []
        seen_normalized_alias: dict[str, str] = {}
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle)
            header = next(reader, None)
            if header is None or tuple(header) != _HEADER:
                raise ValueError(f"unexpected CSV header: {header!r}")
            for row in reader:
                if not row or all(not cell.strip() for cell in row):
                    continue
                if len(row) != 4:
                    raise ValueError(f"expected 4 columns, got {row!r}")
                skill_id, name, category, synonyms_raw = (cell.strip() for cell in row)
                if not _SKILL_ID_RE.fullmatch(skill_id):
                    raise ValueError(f"bad skill_id: {skill_id!r}")
                if category not in CATEGORIES:
                    raise ValueError(f"{skill_id}: unknown category {category!r}")
                if not name:
                    raise ValueError(f"{skill_id}: empty name")
                synonyms = tuple(s.strip() for s in synonyms_raw.split("|") if s.strip())
                skill = SkillRef(
                    skill_id=skill_id, name=name, category=category, aliases=(name, *synonyms)
                )
                for alias in skill.aliases:
                    normalized = normalize_for_match(alias)
                    if not normalized:
                        raise ValueError(f"{skill_id}: empty alias")
                    owner = seen_normalized_alias.get(normalized)
                    if owner is not None and owner != skill_id:
                        raise ValueError(
                            f"alias {alias!r} duplicates between {owner} and {skill_id}"
                        )
                    seen_normalized_alias[normalized] = skill_id
                skills.append(skill)
        return cls(skills)

    @classmethod
    def default(cls) -> "SkillCatalog":
        """Справочник из skills.csv рядом с модулем (K-3: внутри пакета — попадает в образ)."""
        return cls.load(Path(__file__).resolve().parent / "skills.csv")

    def lookup(self, text: str) -> SkillRef | None:
        return self._lookup.get(normalize_for_match(text))

    def aliases(self, skill_id: str) -> tuple[str, ...]:
        skill = self._by_id.get(skill_id)
        return skill.aliases if skill is not None else ()

    def all(self) -> tuple[SkillRef, ...]:
        """Все навыки в порядке CSV — для перебора (heuristic-экстрактор S2.4c)."""
        return self._order

    def __len__(self) -> int:
        return len(self._by_id)
