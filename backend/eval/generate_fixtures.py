"""Генерация датасета: specs/*.json -> fixtures/*.{pdf,docx} + cases.jsonl (S2.7a).

Детерминировано: фикстуры собираются теми же builder-ами, что в тестах (K-8);
повторный запуск даёт байт-в-байт те же файлы. Спецификации — источник, коммитятся.
"""

import json
import sys
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
DATASET_DIR = EVAL_DIR / "datasets" / "resume_extraction"
SPECS_DIR = DATASET_DIR / "specs"
FIXTURES_DIR = DATASET_DIR / "fixtures"

# Фикстуры собираются теми же builder-ами, что используются в тестах (K-8):
# чистый stdlib — импорт namespace-пакета tests допустим для dev-скрипта.
sys.path.insert(0, str(EVAL_DIR.parent))
from tests.helpers.files import make_docx, make_pdf  # noqa: E402


def _fixture_bytes(spec: dict[str, Any]) -> bytes:
    paragraphs = [(entry[0], entry[1]) for entry in spec["paragraphs"]]
    if spec["format"] == "pdf":
        return make_pdf([text for text, _style in paragraphs])
    return make_docx(paragraphs)


def generate() -> list[dict[str, Any]]:
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    cases: list[dict[str, Any]] = []
    for spec_path in sorted(SPECS_DIR.glob("*.json")):
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        fixture_name = f"{spec['id']}.{spec['format']}"
        (FIXTURES_DIR / fixture_name).write_bytes(_fixture_bytes(spec))
        cases.append(
            {
                "id": spec["id"],
                "fixture": f"fixtures/{fixture_name}",
                "locale": spec["locale"],
                "gold": spec["gold"],
                "model_answer_by_section": spec.get("model_answer_by_section", {}),
            }
        )
    cases.sort(key=lambda case: case["id"])
    cases_path = DATASET_DIR / "cases.jsonl"
    cases_path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        encoding="utf-8",
    )
    return cases


def main() -> int:
    cases = generate()
    print(f"OK: {len(cases)} cases -> {DATASET_DIR / 'cases.jsonl'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
