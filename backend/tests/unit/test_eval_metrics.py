"""Тесты метрик eval (S2.7a): prf, date_accuracy, skill accuracy, unsupported rate."""

import pytest

from eval.metrics import (
    date_accuracy,
    prf,
    skill_normalization_accuracy,
    unsupported_rate,
)


def _key(fact_type: str, key: str) -> tuple[str, str]:
    return (fact_type, key)


def test_prf_perfect_and_partial() -> None:
    predicted = {_key("skill", "a"), _key("skill", "b")}
    gold = {_key("skill", "b"), _key("skill", "c")}
    scores = prf(predicted, gold)
    assert scores == {"precision": 0.5, "recall": 0.5, "f1": 0.5}


def test_prf_empty_sides() -> None:
    empty: set[tuple[str, str]] = set()
    # пусто с обеих сторон: ошибок нет -> precision=recall=1.0 -> F1=1.0 (гармоника)
    assert prf(empty, empty) == {"precision": 1.0, "recall": 1.0, "f1": 1.0}
    assert prf({_key("skill", "x")}, empty)["precision"] == 0.0
    assert prf(empty, {_key("skill", "x")})["recall"] == 0.0


def test_date_accuracy_exact_and_within_month() -> None:
    exact = [({"start": "2021-03", "end": "2024-06"}, {"start": "2021-03", "end": "2024-06"})]
    assert date_accuracy(exact) == 1.0
    within = [({"start": "2021-04", "end": None}, {"start": "2021-03", "end": None})]
    assert date_accuracy(within) == 1.0  # ±1 месяц
    off = [({"start": "2021-06", "end": None}, {"start": "2021-03", "end": None})]
    assert date_accuracy(off) == 0.0
    mixed = exact + off
    assert date_accuracy(mixed) == 0.5


def test_date_accuracy_none_matches_none() -> None:
    pairs = [({"start": "2019-01", "end": None}, {"start": "2019-01", "end": "2020-05"})]
    assert date_accuracy(pairs) == 0.0  # None против даты — промах
    both_open = [({"start": "2019-01", "end": None}, {"start": "2019-01", "end": None})]
    assert date_accuracy(both_open) == 1.0


def test_date_accuracy_empty_is_one() -> None:
    assert date_accuracy([]) == 1.0


def test_skill_normalization_accuracy() -> None:
    pairs = [
        ({"skill_id": "python"}, "python"),
        ({"skill_id": None}, None),
        ({"skill_id": "x"}, "y"),
    ]
    assert skill_normalization_accuracy(pairs) == pytest.approx(2 / 3)


def test_skill_normalization_accuracy_empty_is_one() -> None:
    assert skill_normalization_accuracy([]) == 1.0


def test_unsupported_rate() -> None:
    assert unsupported_rate([]) == 0.0
    assert unsupported_rate([True, True, True]) == 0.0
    assert unsupported_rate([True, False]) == pytest.approx(0.5)
