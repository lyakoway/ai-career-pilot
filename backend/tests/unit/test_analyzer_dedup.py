"""Тесты дедупа: canonical_key, merge_facts на сценариях §12a + hypothesis."""

import uuid

from hypothesis import given
from hypothesis import strategies as st

from app.modules.resume_intelligence.analyzer.dedup import (
    ExistingFact,
    NewFact,
    canonical_key,
    evidence_key,
    merge_facts,
)


def _new(
    key: str,
    fact_type: str = "skill",
    payload: dict[str, str | None] | None = None,
    evidence: list[dict[str, str]] | None = None,
    confidence: float = 0.9,
) -> NewFact:
    return NewFact(
        canonical_key=key,
        fact_type=fact_type,
        payload=payload or {"skill": "Python"},
        confidence=confidence,
        evidence=evidence or [],
        valid_from=None,
        valid_to=None,
    )


def _existing(key: str, evidence: list[dict[str, str]] | None = None) -> ExistingFact:
    return ExistingFact(
        id=uuid.uuid4(),
        canonical_key=key,
        payload={"skill": "python"},
        evidence=evidence or [],
        status="confirmed",
    )


def test_canonical_key_ignores_company_form_and_case() -> None:
    romashka = canonical_key(
        "experience", {"company": "ООО Ромашка", "title": "Dev", "start": "2021-03", "end": None}
    )
    romashka_suffix_first = canonical_key(
        "experience", {"company": "Ромашка ООО", "title": "dev", "start": "2021-03", "end": None}
    )
    assert romashka == romashka_suffix_first
    assert canonical_key(
        "experience", {"company": "Acme Corp", "title": "Dev", "start": "2021-03", "end": None}
    ) == (
        canonical_key(
            "experience", {"company": "Acme", "title": "Dev", "start": "2021-03", "end": None}
        )
    )


def test_canonical_key_distinguishes_dates_and_title() -> None:
    base = {"company": "Acme", "title": "Dev", "start": "2021-03", "end": "2022-01"}
    changed_end = {**base, "end": None}
    assert canonical_key("experience", base) != canonical_key("experience", changed_end)
    assert canonical_key("experience", base) != canonical_key(
        "experience", {**base, "title": "Senior Dev"}
    )


def test_skill_key_uses_skill_id_when_present() -> None:
    assert canonical_key("skill", {"skill": "Python", "skill_id": "python"}) == "skill:python"
    assert canonical_key("skill", {"skill": "Python", "skill_id": None}) == "skill:python"
    assert canonical_key("skill", {"skill": "PyTorch", "skill_id": "pytorch"}) == "skill:pytorch"


def test_merge_adds_evidence_to_existing_confirmed() -> None:
    key = "skill:python"
    existing = _existing(key)
    new_fact = _new(key, evidence=[{"resume_id": "r1", "quote": "Python dev"}])
    outcome = merge_facts([new_fact], [existing])
    assert outcome.to_insert == []
    assert outcome.duplicates_dropped == 1
    assert outcome.evidence_updates[existing.id] == [{"resume_id": "r1", "quote": "Python dev"}]


def test_merge_does_not_duplicate_known_evidence() -> None:
    evidence = [{"resume_id": "r1", "quote": "Python dev"}]
    key = "skill:python"
    existing = _existing(key, evidence=list(evidence))
    new_fact = _new(
        key, evidence=[{"resume_id": "r1", "quote": "PYTHON   dev"}]
    )  # та же цитата после нормализации
    outcome = merge_facts([new_fact], [existing])
    assert outcome.evidence_updates == {}
    assert outcome.duplicates_dropped == 1


def test_merge_drops_in_batch_duplicate_first_wins() -> None:
    key = canonical_key("skill", {"skill": "Python", "skill_id": None})
    first = _new(key, evidence=[{"resume_id": "r1", "quote": "Python dev"}])
    second = _new(
        canonical_key("skill", {"skill": "python", "skill_id": None}),
        evidence=[{"resume_id": "r2", "quote": "python code"}],
    )
    outcome = merge_facts([first, second], [])
    assert len(outcome.to_insert) == 1
    assert outcome.duplicates_dropped == 1
    assert outcome.to_insert[0].evidence == [
        {"resume_id": "r1", "quote": "Python dev"},
        {"resume_id": "r2", "quote": "python code"},
    ]


def test_merge_keeps_distinct_keys() -> None:
    a = _new("skill:python")
    b = _new("skill:rust", payload={"skill": "Rust"})
    outcome = merge_facts([a, b], [])
    assert len(outcome.to_insert) == 2
    assert outcome.duplicates_dropped == 0


def test_evidence_key_normalizes_quote() -> None:
    assert evidence_key({"resume_id": "r1", "quote": "Foo — Bar"}) == evidence_key(
        {"resume_id": "r1", "quote": "foo - bar"}
    )


@given(
    st.lists(
        st.text(
            alphabet=st.characters(min_codepoint=97, max_codepoint=122), min_size=1, max_size=6
        ),
        min_size=1,
        max_size=5,
    )
)
def test_skill_key_invariant_to_case_and_whitespace(words: list[str]) -> None:
    joined = " ".join(words)
    variant = "  ".join(word.upper() for word in words)
    assert canonical_key("skill", {"skill": joined}) == canonical_key("skill", {"skill": variant})
