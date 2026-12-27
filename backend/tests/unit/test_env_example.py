"""Быстрый старт: backend/.env.example обязан проходить fail-fast валидацию Settings.

Регрессия: лишняя переменная в примере ломала `cp .env.example .env && make up`.
"""

from pathlib import Path

from app.core.config import Settings

_ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"


def test_env_example_is_valid_settings() -> None:
    assert _ENV_EXAMPLE.is_file()
    settings = Settings(_env_file=_ENV_EXAMPLE)
    assert settings.database_url.startswith("postgresql+asyncpg://")
    assert settings.llm_roles__extraction == "mock:mock-extractor-v1"
    assert settings.storage_presign_ttl <= 900


def test_env_example_has_only_known_keys() -> None:
    """Каждый CP_* ключ примера — известное поле Settings (иначе fail-fast откажет)."""
    known = set(Settings.model_fields)
    for raw_line in _ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key = line.split("=", 1)[0].removeprefix("CP_").lower()
        assert key in known, f"unknown key in .env.example: {line}"
