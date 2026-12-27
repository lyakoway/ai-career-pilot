# X1 — архитектурные тесты: границы модулей как машинная проверка

- **Исполнитель:** GLM-5.3-flash. **Зависимости:** S2.3 (патч), S2.4a (файлы правила
  R5), S2.4c (если D-12 = да). **Коммитов:** 1.
- **Цель:** правила зависимостей ARCHITECTURE §4.2 («модуль → только публичный API
  другого модуля; не `models`, не `repositories`») и чистота слоёв проверяются тестом
  на каждом прогоне, а не «на глаз» в ревью.
- **Прочитать перед стартом:** [ARCHITECTURE.md](../ARCHITECTURE.md) §4.2–§4.3,
  `tests/unit/test_parser_isolation.py` (образец AST-теста),
  [docs/plan/README.md](README.md) K-6.
- **Статус:** спецификация. Новых зависимостей нет (AST + pytest; `import-linter` не нужен).

## Правила (что проверяем)

Обходчик: `ast` по всем `app/**/*.py`; собираются абсолютные импорты
(`import x.y`, `from x.y import z` с `level == 0`) и относительные с уровнем
(считаются по текущему пакету).

| # | Правило | Нарушение |
|---|---|---|
| R1 | `app/core/**` не импортирует `app.modules.*`, `app.llm.*` | слой ниже всех |
| R2 | `app/llm/**` не импортирует `app.modules.*` | инфраструктура не знает доменов |
| R3 | Модуль `app/modules/X/**` импортирует другой модуль `app/modules/Y/**` (Y ≠ X) **только** через `app.modules.Y.api…` или `app.modules.Y.service` | запрет `.models`, `.repository`, любых приватных путей |
| R4 | `app/modules/resume_intelligence/parser/**` — только stdlib, `pypdf`, `defusedxml` и сам пакет (уже есть в `test_parser_isolation.py` — не дублировать) | — |
| R5 | `app/modules/resume_intelligence/analyzer/{text,periods,normalize,skills,evidence,dedup,chunks,sanitize}.py` (+ `heuristic.py`, если S2.4c сделана) не импортируют `app.core.config`, `app.core.db`, SQLAlchemy; каждый перечисленный файл **обязан существовать** | ядро analyzer остаётся чистым; отсутствие файла — тоже падение (правило не должно стать «пустым») |
| R6 | Ни один модуль, кроме `identity`, не импортирует `app.modules.identity.models` / `.repository` (аудит — только через `identity.api.audit`) | частный случай R3 с понятным сообщением |
| R7 | `app/main.py` — единственное место, импортирующие `*.api.router` модулей | роутеры монтируются в одной точке |

Сейчас (после S2.3) все правила выполняются: кросс-модульные импорты — только
`identity.api.audit`, `identity.api.deps`, `career_profile.service`. Если тест падает
на существующем коде — **не править тест**: это находка → эскалация (README §6).

## Реализация — `backend/tests/unit/test_architecture.py`

```python
"""Границы модулей — машинная проверка (ARCHITECTURE §4.2, §4.3)."""

import ast
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[2] / "app"
MODULES_DIR = APP_DIR / "modules"
LAYERS = ("core", "llm")
# Публичные подпакеты, через которые разрешён кросс-модульный импорт
PUBLIC_SUBPACKAGES = ("api", "service")


def _imports(path: Path) -> list[str]:
    """Полные имена импортов: 'app.modules.identity.repository', 'app.modules.X.service'."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            # from app.modules.X import service → 'app.modules.X.service' (полное имя)
            names.extend(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _module_name(path: Path) -> str | None:        # 'identity' | 'career_profile' | ...
    relative = path.relative_to(APP_DIR)
    if len(relative.parts) >= 3 and relative.parts[0] == "modules":
        return relative.parts[1]
    return None


def _python_files(directory: Path) -> list[Path]:
    return sorted(directory.rglob("*.py"))
```

Тесты:

| Тест | Проверка |
|---|---|
| `test_core_and_llm_do_not_import_modules` | R1, R2: для каждого файла в `app/core`, `app/llm` ни один импорт не начинается с `app.modules` |
| `test_cross_module_imports_use_public_api_only` | R3/R6: для файла модуля X каждый импорт `app.modules.Y…` (Y≠X) удовлетворяет: следующий компонент после `Y` ∈ `PUBLIC_SUBPACKAGES` **и** это либо `…Y.api…`, либо ровно `app.modules.Y.service` |
| `test_analyzer_core_stays_pure` | R5: все перечисленные файлы существуют и не импортируют `app.core.config`, `app.core.db`, `sqlalchemy` |
| `test_routers_are_mounted_only_in_main` | R7: `…api.router`/`…api.facts_router` импортируются только из `app/main.py` |

Сообщения об ошибке — с путём файла и импортом (`assert …, f"{path}: {name}"`),
чтобы падение читалось без отладки.

## Проверка

```bash
cd backend && uv run pytest -o addopts="" tests/unit/test_architecture.py -v     # 4 passed
make lint && make type
```

## Критерий готовности

- [ ] 4 теста зелёные на текущем коде; линтер/типы чистые.
- [ ] Намеренно сломай одно правило во временном файле (например, добавь
      `from app.modules.identity import repository` в `resume_intelligence/service.py`),
      убедись, что тест падает с понятным сообщением, и **верни как было** (`git diff` пуст).
- [ ] Отчёт по шаблону (README §8) и **стоп**.

Предложение коммита: `test(backend): architecture fitness tests — module boundaries enforced (core/llm isolation, public-API-only cross imports)`
