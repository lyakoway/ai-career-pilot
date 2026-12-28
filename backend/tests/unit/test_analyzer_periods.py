"""Тесты периодов: разбор дат, открытые периоды, never-raises (S2.4a §12)."""

from datetime import date

from hypothesis import given
from hypothesis import strategies as st

from app.modules.resume_intelligence.analyzer.periods import (
    is_open_ended,
    parse_year,
    parse_year_month,
)


def test_numeric_formats() -> None:
    assert parse_year_month("2024-03-17") == date(2024, 3, 1)
    assert parse_year_month("03/2022") == date(2022, 3, 1)
    assert parse_year_month("2020/12") == date(2020, 12, 1)
    assert parse_year_month("12/2020") == date(2020, 12, 1)
    assert parse_year_month("2021") == date(2021, 1, 1)


def test_month_names_en_and_ru() -> None:
    assert parse_year_month("Mar 2022") == date(2022, 3, 1)
    assert parse_year_month("March 2020") == date(2020, 3, 1)
    assert parse_year_month(" март 2022 ") == date(2022, 3, 1)
    assert parse_year_month("Март 2019") == date(2019, 3, 1)
    assert parse_year_month("сентября 2018") == date(2018, 9, 1)
    assert parse_year_month("сент 2019") == date(2019, 9, 1)
    assert parse_year_month("sept 2019") == date(2019, 9, 1)
    assert parse_year_month("декабрь 2024") == date(2024, 12, 1)
    assert parse_year_month("1 июня 2021") == date(2021, 6, 1)


def test_invalid_inputs_return_none() -> None:
    assert parse_year_month("2021-13") is None
    assert parse_year_month(None) is None
    assert parse_year_month(42) is None
    assert parse_year_month("soon") is None
    assert parse_year_month("март") is None  # месяц без года — не период
    assert parse_year_month("13/2022") is None  # месяц вне 1..12
    assert parse_year_month("1800-01") is None


def test_is_open_ended() -> None:
    assert is_open_ended("present") is True
    assert is_open_ended(None) is True
    assert is_open_ended("") is True
    assert is_open_ended("н.в.") is True
    assert is_open_ended("по настоящее время") is True
    assert is_open_ended("Until Now") is True
    assert is_open_ended("декабрь") is False
    assert is_open_ended(5) is False


def test_parse_year() -> None:
    assert parse_year("2021") == 2021
    assert parse_year("Mar 2022") == 2022
    assert parse_year("1 июня 2021") == 2021
    assert parse_year("soon") is None
    assert parse_year("1800") is None
    assert parse_year("2200") is None


@given(st.one_of(st.text(), st.integers(), st.floats(allow_nan=True), st.none()))
def test_period_functions_never_raise(value: object) -> None:
    parse_year_month(value)
    parse_year(value)
    is_open_ended(value)
