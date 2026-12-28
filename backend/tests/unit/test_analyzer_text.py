"""Тесты normalize_for_match (S2.4a §12)."""

from hypothesis import given
from hypothesis import strategies as st

from app.modules.resume_intelligence.analyzer.text import normalize_for_match


def test_normalizes_case_dash_quotes_spaces() -> None:
    assert normalize_for_match("«Foo—Bar Baz»") == '"foo-bar baz"'


def test_collapses_all_whitespace_variants() -> None:
    assert normalize_for_match("  a\t\tb \n c  ") == "a b c"


@given(st.text())
def test_idempotent(value: str) -> None:
    assert normalize_for_match(normalize_for_match(value)) == normalize_for_match(value)
