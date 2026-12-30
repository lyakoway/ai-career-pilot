"""Метрики extraction-eval (S2.7a): чистые функции над ключами фактов и payload.

Сопоставление фактов — по (fact_type, canonical_key); предсказанный факт = словарь
{"type", "key", "payload", "quote", "quote_findable"}; эталон = {"type", "key",
"payload", "quote", "skill_id"?}.
"""

from collections.abc import Iterable
from typing import Any

from app.modules.resume_intelligence.analyzer.periods import parse_year_month

__all__ = [
    "date_accuracy",
    "prf",
    "skill_normalization_accuracy",
    "unsupported_rate",
]

_MONTHS_IN_YEAR = 12


def prf(predicted_keys: set[tuple[str, str]], gold_keys: set[tuple[str, str]]) -> dict[str, float]:
    """Precision/recall/F1 по множествам (type, canonical_key); пустой эталон — аккуратно."""
    true_positive = len(predicted_keys & gold_keys)
    precision = true_positive / len(predicted_keys) if predicted_keys else 1.0
    recall = true_positive / len(gold_keys) if gold_keys else 1.0
    f1 = 2.0 * precision * recall / (precision + recall) if precision + recall > 0 else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


def _month_index(value: object) -> int | None:
    parsed = parse_year_month(value)
    if parsed is None:
        return None
    return parsed.year * _MONTHS_IN_YEAR + parsed.month - 1


def _month_close(predicted: object, gold: object) -> bool:
    """Даты совпадают (None=None) или расходятся не более чем на 1 месяц."""
    predicted_index = _month_index(predicted)
    gold_index = _month_index(gold)
    if predicted_index is None or gold_index is None:
        return predicted_index is None and gold_index is None
    return abs(predicted_index - gold_index) <= 1


def date_accuracy(matched_pairs: Iterable[tuple[dict[str, Any], dict[str, Any]]]) -> float:
    """Доля сопоставленных experience-пар с точными start/end (±1 месяц)."""
    pairs = list(matched_pairs)
    if not pairs:
        return 1.0
    exact = sum(
        1
        for predicted_payload, gold_payload in pairs
        if _month_close(predicted_payload.get("start"), gold_payload.get("start"))
        and _month_close(predicted_payload.get("end"), gold_payload.get("end"))
    )
    return exact / len(pairs)


def skill_normalization_accuracy(
    matched_pairs: Iterable[tuple[dict[str, Any], dict[str, Any] | str | None]],
) -> float:
    """Доля сопоставленных skill-пар, где предсказанный skill_id == эталонному."""
    pairs = list(matched_pairs)
    if not pairs:
        return 1.0
    correct = sum(
        1
        for predicted_payload, gold_skill_id in pairs
        if predicted_payload.get("skill_id") == gold_skill_id
    )
    return correct / len(pairs)


def unsupported_rate(quote_findable_flags: Iterable[bool]) -> float:
    """Доля предсказанных фактов с цитатой, которой нет в тексте; обязан быть 0.0."""
    flags = list(quote_findable_flags)
    if not flags:
        return 0.0
    return sum(1 for flag in flags if not flag) / len(flags)
