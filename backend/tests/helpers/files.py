"""Генераторы файлов-фикстур: детерминированные, собираются кодом (бинарников в git нет)."""

import zipfile
from io import BytesIO

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _pdf_escape(value: str) -> str:
    return value.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def make_pdf(lines: list[str]) -> bytes:
    """Одностраничный PDF (Helvetica/WinAnsi): одна строка текста на строку вывода.

    Только latin-символы: кириллицу в PDF без встроенного CID-шрифта не получить,
    поэтому RU-фикстуры — DOCX (make_docx).
    """
    content = ["BT", "/F1 11 Tf", "72 740 Td"]
    for index, line in enumerate(lines):
        if index:
            content.append("0 -15 Td")
        content.append(f"({_pdf_escape(line)}) Tj")
    content.append("ET")
    stream = "\n".join(content).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def make_docx(paragraphs: list[tuple[str, str | None]]) -> bytes:
    """Минимальный DOCX: [(текст, стиль|None), ...]; стиль — например 'Heading1'."""
    body = "".join(
        ("<w:p><w:pPr><w:pStyle w:val='" + style + "'/></w:pPr>" if style else "<w:p>")
        + "<w:r><w:t xml:space='preserve'>"
        + text.replace("&", "&amp;").replace("<", "&lt;")
        + "</w:t></w:r></w:p>"
        for text, style in paragraphs
    )
    return make_zip(
        {
            "[Content_Types].xml": (
                b'<?xml version="1.0" encoding="UTF-8"?>'
                b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>'
            ),
            "word/document.xml": (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<w:document xmlns:w="{W_NS}"><w:body>{body}</w:body></w:document>'
            ).encode(),
        }
    )


def make_encrypted_pdf(lines: list[str], password: str = "secret") -> bytes:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    writer.append(PdfReader(BytesIO(make_pdf(lines))))
    writer.encrypt(user_password=password, owner_password=password)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def make_zip(entries: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    """Произвольный zip-архив (небезопасные имена записей, bomb-фикстуры)."""
    out = BytesIO()
    with zipfile.ZipFile(out, "w", compression) as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return out.getvalue()
