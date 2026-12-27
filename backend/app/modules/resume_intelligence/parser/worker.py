"""Standalone-скрипт парсинга: выполняется В ИЗОЛИРОВАННОМ SUBPROCESS (runner.py).

Ограничения пакета (проверяет tests/unit/test_parser_isolation.py):
- импортирует только stdlib, pypdf, defusedxml и соседние модули `parser/`;
  никаких импортов `app.core` / `app.llm` / других модулей (в окружении нет секретов,
  и парсер не должен уметь их читать);
- никакого сетевого кода (SECURITY §6.1: «отсутствие сетевого кода закрепляется тестом»).

Протокол: argv = [input_path, output_path]. Отчёт всегда пишется в output_path (JSON),
exit code 0 — даже для обработанных ошибок (в отчёте `ok: false`). Ненулевой exit —
только авария процесса (runner маппит в parser_crashed).
"""

import json
import os
import sys
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any

from app.modules.resume_intelligence.parser.contracts import (
    MAX_COMPRESSION_RATIO,
    MAX_DOCX_DECLARED_BYTES,
    MAX_DOCX_ENTRIES,
    MAX_DOCX_ENTRY_BYTES,
    MAX_PDF_PAGES,
    MIN_TEXT_CHARS,
    RATIO_MIN_FILE_BYTES,
    detect_file_type,
    is_unsafe_zip_name,
)
from app.modules.resume_intelligence.parser.errors import ParseFailure
from app.modules.resume_intelligence.parser.sections import (
    detect_language,
    normalize_document_text,
    split_sections,
)

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_DOCUMENT_XML = "word/document.xml"
_CHUNK = 1024 * 1024


def _read_capped(archive: zipfile.ZipFile, name: str, cap: int) -> bytes:
    """Прочитать запись с жёстким лимитом ФАКТИЧЕСКИ распакованных байт (zip-bomb)."""
    chunks: list[bytes] = []
    total = 0
    with archive.open(name) as handle:
        while True:
            chunk = handle.read(_CHUNK)
            if not chunk:
                return b"".join(chunks)
            total += len(chunk)
            if total > cap:
                raise ParseFailure("decompression_limit", f"{name} exceeds {cap} bytes")
            chunks.append(chunk)


def _check_archive(archive: zipfile.ZipFile) -> None:
    infos = archive.infolist()
    if any(is_unsafe_zip_name(info.filename) for info in infos):
        raise ParseFailure("parse_zip_unsafe")
    if len(infos) > MAX_DOCX_ENTRIES:
        raise ParseFailure("decompression_limit", f"{len(infos)} entries")
    if sum(info.file_size for info in infos) > MAX_DOCX_DECLARED_BYTES:
        raise ParseFailure("decompression_limit", "declared size")
    for info in infos:
        if (
            info.file_size > RATIO_MIN_FILE_BYTES
            and info.compress_size > 0
            and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO
        ):
            raise ParseFailure("decompression_limit", f"compression ratio {info.filename!r}")


def extract_pdf(data: bytes) -> tuple[str, int]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise ParseFailure("parse_encrypted")
        pages = list(reader.pages)
    except ParseFailure:
        raise
    except Exception as exc:  # pypdf.PdfReadError и др.
        raise ParseFailure("parse_corrupted", type(exc).__name__) from exc
    if len(pages) > MAX_PDF_PAGES:
        raise ParseFailure("parse_too_many_pages", f"{len(pages)} pages")
    parts: list[str] = []
    for page in pages:
        try:
            parts.append(page.extract_text() or "")
        except Exception as exc:
            raise ParseFailure("parse_corrupted", type(exc).__name__) from exc
    return "\n".join(parts), len(pages)


def extract_docx(data: bytes) -> str:
    from defusedxml import ElementTree as SafeET  # type: ignore[import-untyped]

    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            _check_archive(archive)
            if _DOCUMENT_XML not in archive.namelist():
                raise ParseFailure("parse_corrupted", "no document.xml")
            raw = _read_capped(archive, _DOCUMENT_XML, MAX_DOCX_ENTRY_BYTES)
    except zipfile.BadZipFile as exc:
        raise ParseFailure("parse_corrupted", "BadZipFile") from exc
    upper = raw.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise ParseFailure("parse_xml_forbidden")  # XXE-off (SECURITY §6.1)
    try:
        root = SafeET.fromstring(raw)
    except Exception as exc:  # DefusedXmlException / ParseError
        raise ParseFailure(
            "parse_xml_forbidden" if "Forbidden" in type(exc).__name__ else "parse_corrupted"
        ) from exc
    lines = []
    for paragraph in root.iter(f"{_W_NS}p"):
        line = "".join(node.text or "" for node in paragraph.iter(f"{_W_NS}t")).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def parse_document(data: bytes) -> dict[str, Any]:
    """Байты файла → отчёт об успехе (без служебных полей)."""
    file_type = detect_file_type(data)
    if file_type is None:
        raise ParseFailure("parse_unsupported_type")
    if file_type == "pdf":
        raw_text, pages = extract_pdf(data)
    else:
        raw_text, pages = extract_docx(data), 0
    text = normalize_document_text(raw_text)
    if len(text.strip()) < MIN_TEXT_CHARS:
        raise ParseFailure("parse_notext", f"{len(text.strip())} chars")
    return {
        "ok": True,
        "text": text,
        "sections": split_sections(text),
        "language": detect_language(text),
        "pages": pages,
        "warnings": [],
    }


def _failure_report(failure: ParseFailure, environment_keys: list[str]) -> dict[str, Any]:
    return {"ok": False, "error": failure.to_dict(), "environment_keys": environment_keys}


def main(argv: list[str]) -> int:
    in_path, out_path = argv[0], argv[1]
    environment_keys = sorted(os.environ)
    report: dict[str, Any]
    try:
        report = {
            **parse_document(Path(in_path).read_bytes()),
            "environment_keys": environment_keys,
        }
    except ParseFailure as failure:
        report = _failure_report(failure, environment_keys)
    except Exception:  # авария библиотеки не должна ронять процесс без отчёта
        report = _failure_report(ParseFailure("parse_corrupted"), environment_keys)
    Path(out_path).write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
