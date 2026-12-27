"""S2.3a unit: парсер резюме — форматы, лимиты архива, XXE/traversal, subprocess-изоляция.

Фикстуры генерируются кодом (tests/helpers/files.py): бинарников в git нет.
Subprocess-тесты используют точки инъекции runner.run_worker (command/preexec_fn).
"""

import io
import resource
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest

from app.modules.resume_intelligence.parser import runner
from app.modules.resume_intelligence.parser.errors import ParseFailure
from app.modules.resume_intelligence.parser.sections import (
    detect_language,
    normalize_document_text,
    split_sections,
)
from app.modules.resume_intelligence.parser.worker import parse_document
from tests.helpers.files import make_docx, make_encrypted_pdf, make_pdf, make_zip

PDF_LINES = [
    "Alex Engineer",
    "Experience",
    "Senior Python Developer at Acme Corp (2021 - 2024)",
    "Built FastAPI services with PostgreSQL and Redis",
    "Skills",
    "Python, FastAPI, Docker",
]
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_MINIMAL_DOCX_XML = (
    f'<w:document xmlns:w="{_W_NS}"><w:body>'
    "<w:p><w:r><w:t>skills python fastapi docker postgres</w:t></w:r></w:p>"
    "</w:body></w:document>"
)


def test_pdf_text_and_sections() -> None:
    report = parse_document(make_pdf(PDF_LINES))
    assert report["ok"] is True and report["language"] == "en" and report["pages"] == 1
    assert [s["name"] for s in report["sections"]] == ["header", "experience", "skills"]
    assert "Senior Python Developer at Acme Corp (2021 - 2024)" in report["text"]


def test_docx_russian() -> None:
    data = make_docx(
        [
            ("Иван Иванов", "Title"),
            ("Опыт работы", "Heading1"),
            ("Senior Frontend Developer @ Ромашка, март 2022 — настоящее время", None),
            ("Навыки", "Heading1"),
            ("TypeScript, React", None),
        ]
    )
    report = parse_document(data)
    assert report["language"] == "ru"
    assert [s["name"] for s in report["sections"]] == ["header", "experience", "skills"]


def test_encrypted_pdf() -> None:
    with pytest.raises(ParseFailure) as exc:
        parse_document(make_encrypted_pdf(PDF_LINES))
    assert exc.value.code == "parse_encrypted"


def test_pdf_without_text() -> None:
    """Скан/картинка без текстового слоя — вежливая ошибка (OCR вне Stage 2)."""
    with pytest.raises(ParseFailure) as exc:
        parse_document(make_pdf([]))
    assert exc.value.code == "parse_notext"


def test_unsupported_type() -> None:
    with pytest.raises(ParseFailure) as exc:
        parse_document(b"just text, not a document")
    assert exc.value.code == "parse_unsupported_type"


def test_xxe_docx_is_forbidden() -> None:
    """XXE: DTD/external entity в document.xml не резолвится — ошибка parse_xml_forbidden."""
    with zipfile.ZipFile(io.BytesIO(make_docx([("hello", None)]))) as archive:
        document_xml = archive.read("word/document.xml")
    evil = document_xml.replace(
        b"<w:document",
        b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><w:document',
        1,
    )
    data = make_zip({"[Content_Types].xml": b"<Types/>", "word/document.xml": evil})
    with pytest.raises(ParseFailure) as exc:
        parse_document(data)
    assert exc.value.code == "parse_xml_forbidden"


def test_zip_traversal_entry_is_rejected() -> None:
    data = make_zip({"[Content_Types].xml": b"<Types/>", "../word/document.xml": b"<w:document/>"})
    with pytest.raises(ParseFailure) as exc:
        parse_document(data)
    assert exc.value.code == "parse_zip_unsafe"


def test_zip_bomb_high_compression_ratio_is_rejected() -> None:
    data = make_zip(
        {
            "[Content_Types].xml": b"<Types/>",
            "word/document.xml": _MINIMAL_DOCX_XML.encode(),
            "word/media/bomb.bin": b"\0" * (4 * 1024 * 1024),
        }
    )
    with pytest.raises(ParseFailure) as exc:
        parse_document(data)
    assert exc.value.code == "decompression_limit"


def test_too_many_zip_entries_is_rejected() -> None:
    entries = {f"word/f{i}.xml": b"<x/>" for i in range(10_001)}
    entries["word/document.xml"] = b"<w:document/>"
    with pytest.raises(ParseFailure) as exc:
        parse_document(make_zip(entries, compression=zipfile.ZIP_STORED))
    assert exc.value.code == "decompression_limit"


def test_sections_and_language_heuristics() -> None:
    assert detect_language("Опыт работы 5 лет, разработчик Python") == "ru"
    assert detect_language("Built services with Python and Redis for 5 years") == "en"
    assert detect_language("Python FastAPI Docker") == "en"
    text = normalize_document_text("A\u00a0B\r\n\x00C\n\nD")
    assert text == "A B\nC\nD"
    sections = split_sections(
        "Experience with Python for more than ten years in production teams\n"
        "Experience\nx\nEMPLOYMENT\ny"
    )
    # длинная строка — не заголовок; Experience+EMPLOYMENT — одна секция
    assert [s["name"] for s in sections] == ["header", "experience"]


async def test_runner_parses_pdf_via_subprocess() -> None:
    result = await runner.parse_resume_bytes(make_pdf(PDF_LINES))
    assert result.language == "en"
    assert [section.name for section in result.sections] == ["header", "experience", "skills"]


async def test_worker_environment_is_allowlisted(monkeypatch: pytest.MonkeyPatch) -> None:
    """SECURITY §6.1: subprocess не наследует секреты — проверяет сам worker (отчёт)."""
    monkeypatch.setenv("CP_JWT_SECRET", "top-secret-value")
    report = await runner.run_worker(make_pdf(PDF_LINES))
    keys = set(report["environment_keys"])
    assert keys - set(runner.ENV_ALLOWLIST_KEYS) <= {
        "__CF_USER_TEXT_ENCODING",
        "__PYVENV_LAUNCHER__",
    }
    assert runner.unexpected_env_keys(report) == []
    assert "CP_JWT_SECRET" not in keys


async def test_timeout_kills_worker() -> None:
    with pytest.raises(ParseFailure) as exc:
        await runner.run_worker(
            b"",
            command=[sys.executable, "-c", "import time; time.sleep(30)"],
            timeout_seconds=1.0,
        )
    assert exc.value.code == "parser_timeout"


async def test_worker_crash_is_reported() -> None:
    with pytest.raises(ParseFailure) as exc:
        await runner.run_worker(b"", command=[sys.executable, "-c", "raise SystemExit(3)"])
    assert exc.value.code == "parser_crashed" and "exit=3" in exc.value.detail


async def test_unreadable_report_is_reported() -> None:
    with pytest.raises(ParseFailure) as exc:
        await runner.run_worker(b"", command=[sys.executable, "-c", "pass"])
    assert exc.value.code == "parser_output_invalid"


def _cpu_limit() -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (1, 2))


async def test_cpu_limit_terminates_busy_worker() -> None:
    """rlimit CPU: жрущий CPU worker убит (SIGXCPU = -24), родитель жив."""
    with pytest.raises(ParseFailure) as exc:
        await runner.run_worker(
            b"",
            command=[sys.executable, "-c", "while True: pass"],
            timeout_seconds=30.0,
            preexec_fn=_cpu_limit,
        )
    assert exc.value.code == "parser_crashed" and "exit=-24" in exc.value.detail


@pytest.mark.skipif(sys.platform == "darwin", reason="RLIMIT_AS не enforced на macOS")
async def test_memory_limit_terminates_hungry_worker() -> None:
    """rlimit AS (Linux/CI): жрущий память worker падает, родитель жив (STAGE_2_PLAN §14)."""

    def _memory_limit() -> None:
        limit = 256 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

    with pytest.raises(ParseFailure) as exc:
        await runner.run_worker(
            b"",
            command=[
                sys.executable,
                "-c",
                "blocks = [bytearray(1024 * 1024) for _ in range(600)]",
            ],
            timeout_seconds=30.0,
            preexec_fn=_memory_limit,
        )
    assert exc.value.code == "parser_crashed"


async def test_temp_dir_is_cleaned_up() -> None:
    before = set(Path(tempfile.gettempdir()).glob("cp-parse-*"))
    await runner.parse_resume_bytes(make_pdf(PDF_LINES))
    assert set(Path(tempfile.gettempdir()).glob("cp-parse-*")) == before
