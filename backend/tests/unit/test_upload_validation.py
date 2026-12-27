"""S2.3b unit: синхронная валидация загрузки (files.py) — SECURITY §6, §6.1."""

import io
from typing import Any

import pytest

from app.core.errors import ValidationError
from app.modules.resume_intelligence.files import (
    sanitize_filename,
    validate_upload,
)
from app.modules.resume_intelligence.parser.contracts import DOCX_MIME, PDF_MIME
from tests.helpers.files import make_docx, make_pdf, make_zip

PDF = make_pdf(["Alex Engineer", "Skills", "Python, FastAPI, Docker"])
DOCX = make_docx([("Alex Engineer", None), ("Skills", "Heading1"), ("Python", None)])
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_MINIMAL_DOCUMENT_XML = (
    f'<w:document xmlns:w="{_W_NS}"><w:body>'
    "<w:p><w:r><w:t>skills python fastapi</w:t></w:r></w:p></w:body></w:document>"
)


def _docx_with(entries: dict[str, bytes]) -> bytes:
    payload = {
        "[Content_Types].xml": b"<Types/>",
        "word/document.xml": _MINIMAL_DOCUMENT_XML.encode(),
    }
    payload.update(entries)
    return make_zip(payload)


@pytest.mark.parametrize(
    ("raw", "file_type", "expected"),
    [
        ("cv_ai_engineer.pdf", "pdf", "cv_ai_engineer.pdf"),
        ("../../etc/passwd", "pdf", "passwd.pdf"),  # traversal → basename
        ("C:\\Users\\me\\My CV (final).PDF", "pdf", "My_CV_final.pdf"),
        ("", "pdf", "resume.pdf"),
        (None, "pdf", "resume.pdf"),
        ("résumé.docx", "docx", "r_sum.docx"),
        ("x" * 300 + ".pdf", "pdf", "x" * 96 + ".pdf"),  # обрезка до 100 символов
        ("notes.txt", "docx", "notes.docx"),  # расширение приводится к типу файла
    ],
)
def test_sanitize_filename(raw: str | None, file_type: str, expected: str) -> None:
    assert sanitize_filename(raw, file_type) == expected  # type: ignore[arg-type]


def test_validate_upload_pdf_with_declared_mime() -> None:
    upload = validate_upload(PDF, declared_mime=PDF_MIME, filename="cv.pdf")
    assert (upload.file_type, upload.mime_type, upload.filename) == ("pdf", PDF_MIME, "cv.pdf")
    assert len(upload.checksum) == 64  # sha256 hex


@pytest.mark.parametrize("declared", [None, "", "application/octet-stream", "binary/octet-stream"])
def test_validate_upload_generic_mime_falls_back_to_magic_bytes(declared: str | None) -> None:
    """Клиент не обязан знать MIME: generic → тип определяется magic bytes."""
    upload = validate_upload(PDF, declared_mime=declared, filename="a.pdf")
    assert upload.file_type == "pdf"


@pytest.mark.parametrize(
    ("data", "declared"),
    [
        (PDF, DOCX_MIME),  # magic ≠ заявленному типу
        (b"just text", PDF_MIME),  # неизвестный magic
        (b"", PDF_MIME),
        (PDF, "text/plain"),  # заявлен тип вне allowlist
        (b"PK\x03\x04broken", DOCX_MIME),  # zip, который не открывается
    ],
)
def test_validate_upload_rejects_mismatch(data: bytes, declared: str | None) -> None:
    with pytest.raises(ValidationError) as exc:
        validate_upload(data, declared_mime=declared, filename="x.pdf")
    assert exc.value.code == "upload_type_mismatch"


def test_validate_upload_docx_ok() -> None:
    upload = validate_upload(DOCX, declared_mime=DOCX_MIME, filename="cv.docx")
    assert (upload.file_type, upload.filename) == ("docx", "cv.docx")


def test_validate_upload_zip_bomb_rejected_before_storage() -> None:
    """SECURITY §6.1: высокая степень сжатия → 422 upload_decompression_limit (без распаковки)."""
    data = _docx_with({"word/media/bomb.bin": b"\0" * (4 * 1024 * 1024)})
    with pytest.raises(ValidationError) as exc:
        validate_upload(data, declared_mime=DOCX_MIME, filename="bomb.docx")
    assert exc.value.code == "upload_decompression_limit"


def test_validate_upload_traversal_rejected() -> None:
    data = _docx_with({"../word/evil.xml": b"<x/>"})
    with pytest.raises(ValidationError) as exc:
        validate_upload(data, declared_mime=DOCX_MIME, filename="evil.docx")
    assert exc.value.code == "upload_zip_unsafe"


class _FakeUpload:
    """Утиновая замена UploadFile: только async read(size)."""

    def __init__(self, data: bytes) -> None:
        self._stream = io.BytesIO(data)

    async def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)


async def test_read_upload_with_cap_rejects_oversize() -> None:
    from app.modules.resume_intelligence.files import read_upload_with_cap

    with pytest.raises(ValidationError) as exc:
        await read_upload_with_cap(_FakeUpload(b"x" * 1025), max_bytes=1024)  # type: ignore[arg-type]
    assert exc.value.code == "upload_too_large"


async def test_read_upload_with_cap_accepts_exact_limit() -> None:
    from app.modules.resume_intelligence.files import read_upload_with_cap

    data = b"x" * 4096
    result: Any = await read_upload_with_cap(_FakeUpload(data), max_bytes=4096)
    assert bytes(result) == data
