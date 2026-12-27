"""Общие константы и определение типа файла (без тяжёлых импортов).

Импортируется И api-процессом (files.py — синхронная валидация → 422), И worker'ом
в subprocess (повторная проверка, defense in depth). Только stdlib.
"""

import re
from typing import Literal

FileType = Literal["pdf", "docx"]

PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ALLOWED_MIMES = frozenset({PDF_MIME, DOCX_MIME})
# MIME, по которому тип определить нельзя → смотрим только magic bytes
GENERIC_MIMES = frozenset({"", "application/octet-stream", "binary/octet-stream"})

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
# SECURITY §6.1: zip-bomb (DOCX = zip)
MAX_DOCX_ENTRIES = 10_000
MAX_DOCX_DECLARED_BYTES = 100 * 1024 * 1024
MAX_DOCX_ENTRY_BYTES = 32 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100
RATIO_MIN_FILE_BYTES = 1024 * 1024
# Парсер
MAX_PDF_PAGES = 100
MIN_TEXT_CHARS = 30

_PDF_MAGIC = b"%PDF-"
_ZIP_MAGIC = b"PK\x03\x04"
_UNSAFE_DRIVE = re.compile(r"^[A-Za-z]:")


def detect_file_type(data: bytes) -> FileType | None:
    """Тип по magic bytes (SECURITY §6.1): PDF — `%PDF-`, DOCX — zip-подпись `PK`."""
    if _PDF_MAGIC in data[:1024]:
        return "pdf"
    if data.startswith(_ZIP_MAGIC):
        return "docx"
    return None


def is_unsafe_zip_name(name: str) -> bool:
    """ZIP traversal: абсолютные пути, `..`, drive-буквы (SECURITY §6.1)."""
    parts = name.replace("\\", "/").split("/")
    return name.startswith(("/", "\\")) or ".." in parts or bool(_UNSAFE_DRIVE.match(name))
