"""Санитизация недоверенного текста перед промптом (AI_DESIGN §8.2).

Резюме — данные пользователя: имитаторы служебных сообщений удаляются,
строки-«роли» нейтрализуются, слишком длинный текст обрезается.
"""

import re
import unicodedata

__all__ = ["MAX_PROMPT_CHARS", "sanitize_for_prompt"]

MAX_PROMPT_CHARS = 40_000

_IMITATORS = (
    "<|im_start|>",
    "<|im_end|>",
    "<|endoftext|>",
    "<|system|>",
    "<|user|>",
    "<|assistant|>",
    "[/INST]",
    "<<SYS>>",
    "<resume>",
    "</resume>",
)

_ROLE_PREFIX_RE = re.compile(r"^(system|assistant|user|instruction|инструкция)\s*:", re.IGNORECASE)


def sanitize_for_prompt(text: str) -> tuple[str, bool]:
    """NFKC -> удалить имитаторы служебных сообщений -> нейтрализовать строки-«роли»
    -> обрезка до MAX_PROMPT_CHARS (по последнему переносу строки до лимита).

    Возвращает (текст, truncated).
    """
    normalized = unicodedata.normalize("NFKC", text)
    for imitator in _IMITATORS:
        normalized = normalized.replace(imitator, "")
    neutralized = "\n".join(
        _ROLE_PREFIX_RE.sub("[filtered]:", line) for line in normalized.splitlines()
    )
    if len(neutralized) <= MAX_PROMPT_CHARS:
        return neutralized, False
    cut = neutralized.rfind("\n", 0, MAX_PROMPT_CHARS + 1)
    if cut <= 0:
        cut = MAX_PROMPT_CHARS
    return neutralized[:cut], True
