"""Загрузчик промптов (AI_DESIGN §9.4): имя промпта = prompt_version для ai_invocations.

Промпты лежат в app/llm/prompts/{name}.md; секция «## System» до следующего «## » —
system-часть. Отсутствующее имя или пустая секция — ValueError (fail-fast).
"""

from dataclasses import dataclass
from pathlib import Path

__all__ = ["EXTRACTION_PROMPT_NAME", "Prompt", "load_prompt"]

EXTRACTION_PROMPT_NAME = "resume_extraction.v1"
_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


@dataclass(frozen=True)
class Prompt:
    """name — это и есть prompt_version (AI_DESIGN §9.4); system — текст систем-промпта."""

    name: str
    system: str


def load_prompt(name: str) -> Prompt:
    """Прочитать промпт и вырезать секцию «## System» (до следующего «## »)."""
    path = _PROMPTS_DIR / f"{name}.md"
    if not path.is_file():
        raise ValueError(f"unknown prompt: {name}")
    system = _system_section(path.read_text(encoding="utf-8"))
    if not system:
        raise ValueError(f"prompt {name} has no '## System' section")
    return Prompt(name=name, system=system)


def _system_section(markdown: str) -> str:
    lines: list[str] = []
    active = False
    for line in markdown.splitlines():
        if line.startswith("## "):
            if active:
                break
            active = line[3:].strip().casefold() == "system"
            continue
        if active:
            lines.append(line)
    return "\n".join(lines).strip()
