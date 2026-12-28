"""Тесты справочника навыков: lookup, минимумы категорий, fail-fast валидация (S2.4a §5)."""

from collections import Counter
from pathlib import Path

import pytest

from app.modules.resume_intelligence.analyzer.skills import SkillCatalog

# Минимумы карточки §5 (тест проверяет).
_MINIMUMS = {
    "ml_ai": 30,
    "backend": 25,
    "frontend": 20,
    "infra": 20,
    "data": 20,
    "language": 15,
    "tooling": 15,
    "cloud": 12,
    "database": 12,
    "testing": 12,
    "office": 8,
}
# Словесные алиасы, совпадающие с обычными словами, обязаны начинаться с заглавной
# (контракт rule-based экстрактора S2.4c: поиск по ним — с учётом регистра).
_STRICT_CASE_WORDS = frozenset({"c", "r", "go", "d", "it"})


def _write(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    return path


def test_default_catalog_size_and_minimums() -> None:
    catalog = SkillCatalog.default()
    assert len(catalog) >= 200
    counts = Counter(skill.category for skill in catalog.all())
    for category, minimum in _MINIMUMS.items():
        assert counts[category] >= minimum, f"{category}: {counts[category]} < {minimum}"


def test_lookup_matches_case_and_aliases() -> None:
    catalog = SkillCatalog.default()
    assert catalog.lookup("Pytorch") is not None
    assert catalog.lookup("Pytorch").skill_id == "pytorch"
    assert catalog.lookup("Postgres").skill_id == "postgresql"
    assert catalog.lookup("K8s").skill_id == "kubernetes"
    assert catalog.lookup("JS").skill_id == "javascript"
    assert catalog.lookup("React.js").skill_id == "react"
    assert catalog.lookup("C").skill_id == "c_lang"
    assert catalog.lookup("Go").skill_id == "go"


def test_lookup_unknown_skills_return_none() -> None:
    catalog = SkillCatalog.default()
    assert catalog.lookup("Rust") is None
    assert catalog.lookup("совершенно неизвестный навык") is None


def test_aliases_and_all() -> None:
    catalog = SkillCatalog.default()
    assert "torch" in catalog.aliases("pytorch")
    assert catalog.aliases("нет такого") == ()
    ordered = catalog.all()
    assert ordered[0].skill_id == "python"  # порядок CSV сохраняется


def test_word_like_short_aliases_are_uppercase() -> None:
    for skill in SkillCatalog.default().all():
        for alias in skill.aliases:
            if alias.casefold() in _STRICT_CASE_WORDS:
                assert alias[0].isupper(), f"{skill.skill_id}: alias {alias!r} must be uppercase"


def test_load_rejects_duplicate_skill_id(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "dup_id.csv",
        "skill_id,name,category,synonyms\npython,Python,language,py\npython,Python2,language,\n",
    )
    with pytest.raises(ValueError, match="duplicate skill_id"):
        SkillCatalog.load(path)


def test_load_rejects_unknown_category(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "bad_cat.csv",
        "skill_id,name,category,synonyms\npython,Python,reptile,\n",
    )
    with pytest.raises(ValueError, match="unknown category"):
        SkillCatalog.load(path)


def test_load_rejects_cross_id_alias_duplicate(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "alias_dup.csv",
        "skill_id,name,category,synonyms\n"
        "python,Python,language,py\n"
        "pytorch,PyTorch,ml_ai,python\n",
    )
    with pytest.raises(ValueError, match="duplicates between"):
        SkillCatalog.load(path)


def test_load_rejects_bad_header(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "bad_header.csv", "id,name,category,synonyms\npython,Python,language,\n"
    )
    with pytest.raises(ValueError, match="header"):
        SkillCatalog.load(path)
