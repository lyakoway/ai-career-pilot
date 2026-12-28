"""Тесты evidence binding: 2 шага привязки на сценариях §12a + hypothesis."""

from hypothesis import given
from hypothesis import strategies as st

from app.llm.schemas import ExtractedFact
from app.modules.resume_intelligence.analyzer.evidence import (
    bind_evidence,
    entity_in_quote,
    find_quote,
    token_f1,
)
from app.modules.resume_intelligence.analyzer.skills import SkillCatalog

_TEXT = (
    "Senior Python Developer at Acme Corp (2021 - 2024)\n"
    "Built APIs with Python and PostgreSQL.\n"
    "Deployed k8s on prod.\n"
    "Go, Rust and Golang.\n"
    "Rewrote the service in Rust."
)


def _fact(
    fact_type: str, payload: dict[str, object], quote: str, confidence: float = 0.9
) -> ExtractedFact:
    return ExtractedFact(type=fact_type, payload=payload, quote=quote, confidence=confidence)  # type: ignore[arg-type]


def test_find_quote_tolerates_case_spaces_dashes_newlines() -> None:
    assert find_quote("Senior Python Developer at Acme Corp (2021 - 2024)", _TEXT)
    assert find_quote("SENIOR   python\ndeveloper at acme corp (2021 - 2024)", _TEXT)


def test_find_quote_hallucination_and_too_short() -> None:
    assert find_quote("Senior Architect at Globex", _TEXT) is False
    assert find_quote("ab", _TEXT) is False


def test_entity_in_quote_boundaries() -> None:
    assert entity_in_quote("skill", {"skill": "Go"}, "Go, Rust and Golang", None) is True
    assert entity_in_quote("skill", {"skill": "Go"}, "Golang developers", None) is False
    assert entity_in_quote("skill", {"skill": "Rust"}, "Rewrote the service in Rust", None) is True
    assert entity_in_quote("skill", {"skill": "PyTorch"}, "Built APIs with Python", None) is False


def test_entity_in_quote_synonym_via_catalog() -> None:
    catalog = SkillCatalog.default()
    assert (
        entity_in_quote("skill", {"skill": "Kubernetes"}, "Deployed k8s on prod.", catalog) is True
    )
    # навык не в справочнике, но назван в цитате — accepted
    assert (
        entity_in_quote("skill", {"skill": "TorchServe"}, "serving with TorchServe", catalog)
        is True
    )


def test_entity_in_quote_experience_and_f1() -> None:
    assert entity_in_quote(
        "experience", {"company": "Acme Corp", "title": "Senior Python Developer"}, _TEXT, None
    )
    # ни компании, ни должности в цитате нет -> F1 ниже порога
    assert (
        entity_in_quote(
            "experience", {"company": "Globex", "title": "Architect"}, "Joined Acme Corp", None
        )
        is False
    )
    assert (
        entity_in_quote(
            "experience", {"company": "Acme Corp", "title": "Architect"}, "Joined Acme Corp", None
        )
        is True
    )


def test_token_f1() -> None:
    assert token_f1("Senior Developer Acme", "Acme Corp Senior Developer role") > 0.5
    assert token_f1("", "words") == 0.0
    assert token_f1("alpha beta", "gamma delta") == 0.0


def test_bind_evidence_accepts_and_rejects() -> None:
    facts = [
        _fact("skill", {"skill": "Python"}, "Built APIs with Python and PostgreSQL."),
        _fact("skill", {"skill": "Kubernetes"}, "Deployed k8s on prod."),
        _fact("skill", {"skill": "Terraform"}, "Terraform made-up quote that is absent"),
        _fact(
            "experience",
            {"company": "Globex", "title": "Architect"},
            "Senior Python Developer at Acme Corp (2021 - 2024)",
        ),
    ]
    result = bind_evidence(facts, full_text=_TEXT, section="skills", catalog=SkillCatalog.default())
    assert [fact.fact_type for fact in result.accepted] == ["skill", "skill"]
    assert all(bound.section == "skills" for bound in result.accepted)
    reasons = {rejection.reason for rejection in result.rejected}
    assert reasons == {"no_quote", "evidence_mismatch"}


def test_bind_evidence_rejects_no_quote_never_persists_semantics() -> None:
    result = bind_evidence(
        [_fact("skill", {"skill": "Python"}, "made up")],
        full_text=_TEXT,
        section="skills",
    )
    assert result.accepted == []
    assert result.rejected[0].reason == "no_quote"


@given(
    st.lists(
        st.text(
            alphabet=st.characters(min_codepoint=97, max_codepoint=122), min_size=2, max_size=6
        ),
        min_size=2,
        max_size=8,
    )
)
def test_find_quote_survives_whitespace_perturbation(words: list[str]) -> None:
    quote = " ".join(words)
    text = "\t".join(words[:1]) + " \n " + "  ".join(words[1:])
    assert find_quote(quote, text) is True


def test_bind_evidence_survives_pydantic_short_quote_but_rejects() -> None:
    # Pydantic пропускает цитату из одного символа (min_length=1);
    # порог MIN_QUOTE_CHARS держит find_quote, а не схема.
    result = bind_evidence(
        [_fact("skill", {"skill": "Go"}, "G")],
        full_text=_TEXT,
        section="skills",
    )
    assert result.accepted == []
    assert result.rejected[0].reason == "no_quote"
