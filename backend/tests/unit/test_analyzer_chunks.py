"""Тесты чанкинга секций для LLM-вызовов (S2.4a §12)."""

from app.modules.resume_intelligence.analyzer.chunks import MAX_CHUNK_CHARS, plan_chunks


def test_plan_chunks_skips_empty_sections() -> None:
    chunks = plan_chunks([("a", ""), ("b", "   \n  "), ("c", "hello")])
    assert len(chunks) == 1
    assert chunks[0].section == "c"
    assert chunks[0].text == "hello"


def test_plan_chunks_splits_by_line_boundaries() -> None:
    lines = ["x" * 1000 for _ in range(30)]
    chunks = plan_chunks([("skills", "\n".join(lines))])
    assert len(chunks) == 3
    assert all(len(chunk.text) <= MAX_CHUNK_CHARS for chunk in chunks)


def test_plan_chunks_hard_cut_overlong_line() -> None:
    chunks = plan_chunks([("header", "y" * (MAX_CHUNK_CHARS * 2 - 4000))])
    assert [len(chunk.text) for chunk in chunks] == [MAX_CHUNK_CHARS, MAX_CHUNK_CHARS - 4000]
