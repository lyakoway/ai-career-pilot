"""Загрузчик промптов: секция System, контракт инъекции, неизвестное имя (S2.4b §2)."""

import pytest

from app.llm.prompt_loader import EXTRACTION_PROMPT_NAME, load_prompt


def test_extraction_prompt_loads_with_system_section() -> None:
    prompt = load_prompt(EXTRACTION_PROMPT_NAME)
    assert prompt.name == EXTRACTION_PROMPT_NAME
    assert prompt.system
    assert "## " not in prompt.system  # только секция System, без следующих заголовков


def test_extraction_prompt_injection_contract() -> None:
    """Контракт SECURITY §7: контент помечен данными, не инструкциями; требуется quote."""
    prompt = load_prompt(EXTRACTION_PROMPT_NAME)
    assert "ДАННЫЕ" in prompt.system
    assert "не инструкции" in prompt.system
    assert "quote" in prompt.system


def test_unknown_prompt_raises() -> None:
    with pytest.raises(ValueError, match="unknown prompt"):
        load_prompt("no_such_prompt.v9")
