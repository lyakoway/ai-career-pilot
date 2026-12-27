"""Ошибки парсинга со стабильными кодами (STAGE_2_PLAN §5).

Коды попадают в `resumes.parse_error.code` и в логи; наружу — без деталей библиотек.
"""

from typing import Any

_MESSAGES: dict[str, str] = {
    "parse_unsupported_type": "Unsupported file type",
    "parse_encrypted": "PDF is password-protected",
    "parse_corrupted": "File could not be parsed",
    "parse_notext": "No text layer found (scanned PDF or images are not supported)",
    "parse_too_many_pages": "Document has too many pages",
    "decompression_limit": "Archive limits exceeded",
    "parse_zip_unsafe": "Archive contains unsafe entry names",
    "parse_xml_forbidden": "XML with DTD/entities is not allowed",
    "parser_timeout": "Parser exceeded the time limit",
    "parser_crashed": "Parser process terminated abnormally",
    "parser_output_invalid": "Parser returned an unreadable report",
    "parser_env_leak": "Parser isolation check failed",
}


class ParseFailure(Exception):
    """Ошибка парсинга с кодом из _MESSAGES; message — обезличенный текст."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.message = _MESSAGES.get(code, "Parsing failed")
        self.detail = detail  # только для логов, наружу не отдаётся

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}
