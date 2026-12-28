"""Чанкинг секций для LLM-вызовов: пустые секции пропускаются, длинные режутся."""

from collections.abc import Sequence
from dataclasses import dataclass

__all__ = ["MAX_CHUNK_CHARS", "Chunk", "plan_chunks"]

MAX_CHUNK_CHARS = 12_000


@dataclass(frozen=True)
class Chunk:
    section: str
    text: str


def plan_chunks(sections: Sequence[tuple[str, str]]) -> list[Chunk]:
    """(name, text) -> чанки ≤ MAX_CHUNK_CHARS.

    Пустые секции пропускаются; длинный текст режется по границам строк (жадно);
    строка длиннее лимита — жёсткой обрезкой.
    """
    chunks: list[Chunk] = []
    for section, text in sections:
        if not text.strip():
            continue
        current: list[str] = []
        current_length = 0
        for line in text.splitlines():
            if len(line) > MAX_CHUNK_CHARS:
                if current:
                    chunks.append(Chunk(section=section, text="\n".join(current)))
                    current, current_length = [], 0
                for offset in range(0, len(line), MAX_CHUNK_CHARS):
                    piece = line[offset : offset + MAX_CHUNK_CHARS]
                    chunks.append(Chunk(section=section, text=piece))
                continue
            addition = len(line) + (1 if current else 0)
            if current_length + addition > MAX_CHUNK_CHARS:
                chunks.append(Chunk(section=section, text="\n".join(current)))
                current, current_length = [line], len(line)
                continue
            current.append(line)
            current_length += addition
        if current:
            chunks.append(Chunk(section=section, text="\n".join(current)))
    return chunks
