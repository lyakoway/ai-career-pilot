"""Валидация загрузки: magic bytes, имя файла, лимиты zip-заголовков (SECURITY §6.1).

Выполняется синхронно в API-процессе → 422 до записи в S3. Распаковки нет: читается
только central directory архива (stdlib zipfile); сам разбор файла — в изолированном
subprocess (parser/, S2.3a).
"""

import hashlib
import re
import zipfile
from dataclasses import dataclass
from io import BytesIO

from fastapi import UploadFile

from app.core.errors import ValidationError
from app.modules.resume_intelligence.parser.contracts import (
    DOCX_MIME,
    GENERIC_MIMES,
    MAX_COMPRESSION_RATIO,
    MAX_DOCX_DECLARED_BYTES,
    MAX_DOCX_ENTRIES,
    PDF_MIME,
    RATIO_MIN_FILE_BYTES,
    FileType,
    detect_file_type,
    is_unsafe_zip_name,
)

__all__ = [
    "MAX_UPLOAD_BYTES",
    "MULTIPART_OVERHEAD_BYTES",
    "ValidatedUpload",
    "read_upload_with_cap",
    "sanitize_filename",
    "validate_upload",
]

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
# Запас на multipart-обёртку при предварительной проверке Content-Length
MULTIPART_OVERHEAD_BYTES = 1024 * 1024
_CHUNK_BYTES = 1024 * 1024
_UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_ANY_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,10}$")
_EXTENSION: dict[str, str] = {"pdf": ".pdf", "docx": ".docx"}


@dataclass(frozen=True)
class ValidatedUpload:
    file_type: FileType
    mime_type: str
    filename: str  # санитизированное имя — часть S3-ключа (ключ генерирует сервер)
    checksum: str  # sha256 hex


def sanitize_filename(raw: str | None, file_type: FileType) -> str:
    """SECURITY §6: только [A-Za-z0-9._-], basename, ≤ 100 символов, расширение по типу."""
    extension = _EXTENSION[file_type]
    base = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = _UNSAFE_CHARS.sub("_", base)
    stem = _ANY_EXTENSION.sub("", base).strip("._")  # исходное расширение отбрасывается
    stem = re.sub(r"_{2,}", "_", stem).strip("._")[: 100 - len(extension)].strip("._")
    return (stem or "resume") + extension


def _check_docx_headers(data: bytes) -> None:
    """Лимиты архива по central directory — без распаковки (zip-bomb → 422)."""
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            infos = archive.infolist()
    except (zipfile.BadZipFile, ValueError, NotImplementedError) as exc:
        raise ValidationError(code="upload_type_mismatch") from exc
    if any(is_unsafe_zip_name(info.filename) for info in infos):
        raise ValidationError(code="upload_zip_unsafe")
    if len(infos) > MAX_DOCX_ENTRIES:
        raise ValidationError(code="upload_decompression_limit")
    if sum(info.file_size for info in infos) > MAX_DOCX_DECLARED_BYTES:
        raise ValidationError(code="upload_decompression_limit")
    for info in infos:
        if (
            info.file_size > RATIO_MIN_FILE_BYTES
            and info.compress_size > 0
            and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO
        ):
            raise ValidationError(code="upload_decompression_limit")


def validate_upload(
    data: bytes, *, declared_mime: str | None, filename: str | None
) -> ValidatedUpload:
    """Magic bytes против заявленного MIME; докс-архив — лимиты заголовков; sha256."""
    file_type = detect_file_type(data)
    if file_type is None:
        raise ValidationError(code="upload_type_mismatch")
    mime_type = PDF_MIME if file_type == "pdf" else DOCX_MIME
    declared = (declared_mime or "").strip().lower()
    if declared not in GENERIC_MIMES and declared != mime_type:
        raise ValidationError(code="upload_type_mismatch")
    if file_type == "docx":
        _check_docx_headers(data)
    return ValidatedUpload(
        file_type=file_type,
        mime_type=mime_type,
        filename=sanitize_filename(filename, file_type),
        checksum=hashlib.sha256(data).hexdigest(),
    )


async def read_upload_with_cap(upload: UploadFile, max_bytes: int = MAX_UPLOAD_BYTES) -> bytes:
    """Читать UploadFile порциями; превышение лимита → 422 upload_too_large."""
    chunks: list[bytes] = []
    total = 0
    while chunk := await upload.read(_CHUNK_BYTES):
        total += len(chunk)
        if total > max_bytes:
            raise ValidationError(code="upload_too_large")
        chunks.append(chunk)
    return b"".join(chunks)
