"""Границы модулей — машинная проверка (ARCHITECTURE §4.2, §4.3; карточка X1).

R1 core ↛ modules/llm; R2 llm ↛ modules; R3/R6 кросс-модульные импорты — только
публичный API (api… / ровно service); R5 ядро analyzer без app.core и SQLAlchemy
(файлы обязаны существовать); R7 роутеры монтируются только в main.py.
R4 (парсер) не дублируется — он в tests/unit/test_parser_isolation.py.
"""

import ast
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[2] / "app"
MODULES_DIR = APP_DIR / "modules"
LAYERS = ("core", "llm")
# Публичные подпакеты, через которые разрешён кросс-модульный импорт (ARCHITECTURE §4.2)
PUBLIC_SUBPACKAGES = ("api", "service")

# R5: чистое ядро analyzer — файлы обязаны существовать и не тянуть app.core/SQLAlchemy
ANALYZER_PURE_FILES = (
    "text",
    "periods",
    "normalize",
    "skills",
    "evidence",
    "dedup",
    "chunks",
    "sanitize",
    "heuristic",
)
ANALYZER_FORBIDDEN_PREFIXES = ("app.core.config", "app.core.db", "sqlalchemy")


def _imports(path: Path) -> list[str]:
    """Полные имена импортов (абсолютных и относительных): 'app.modules.X.service'."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package_parts = path.relative_to(APP_DIR).parts[:-1]
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                names.extend(f"{node.module}.{alias.name}" for alias in node.names)
            elif node.level > 0:
                base = package_parts[: len(package_parts) - (node.level - 1)]
                prefix = ".".join(base)
                if node.module:
                    names.append(f"{prefix}.{node.module}")
                    names.extend(f"{prefix}.{node.module}.{alias.name}" for alias in node.names)
                else:
                    names.extend(f"{prefix}.{alias.name}" for alias in node.names)
    return names


def _module_name(path: Path) -> str | None:
    """'identity' | 'career_profile' | 'resume_intelligence' | None (вне modules/)."""
    relative = path.relative_to(APP_DIR)
    if len(relative.parts) >= 3 and relative.parts[0] == "modules":
        return relative.parts[1]
    return None


def _python_files(directory: Path) -> list[Path]:
    return sorted(directory.rglob("*.py"))


def test_core_and_llm_do_not_import_modules() -> None:
    """R1/R2: слои core и llm не знают про app.modules и друг о друге снизу вверх."""
    for layer in LAYERS:
        for path in _python_files(APP_DIR / layer):
            for name in _imports(path):
                assert not name.startswith("app.modules."), f"{path}: {name} (rule R1/R2)"


def test_cross_module_imports_use_public_api_only() -> None:
    """R3/R6: модуль X -> модуль Y (Y≠X) только через Y.api… или ровно Y.service.

    Частный случай R6 с понятным сообщением: identity.models/.repository не
    импортируются никем вне identity (аудит — только через identity.api.audit).
    """
    for path in _python_files(MODULES_DIR):
        own = _module_name(path)
        if own is None:
            continue  # __init__.py верхнего уровня modules/ и прочее вне конкретного модуля
        for name in _imports(path):
            parts = name.split(".")
            if parts[:2] != ["app", "modules"] or len(parts) < 3:
                continue
            other = parts[2]
            if other == own:
                continue
            if parts[3] in ("models", "repository") if len(parts) > 3 else False:
                raise AssertionError(
                    f"{path}: {name} (rule R6: identity internals are private; "
                    "use identity.api.audit for audit)"
                )
            allowed = len(parts) > 3 and (
                parts[3] == "api" or name == f"app.modules.{other}.service"
            )
            assert allowed, f"{path}: {name} (rule R3: cross-module import must use api…/service)"


def test_analyzer_core_stays_pure() -> None:
    """R5: перечисленные файлы analyzer существуют и не импортируют app.core/SQLAlchemy."""
    analyzer_dir = MODULES_DIR / "resume_intelligence" / "analyzer"
    for file_name in ANALYZER_PURE_FILES:
        path = analyzer_dir / f"{file_name}.py"
        assert path.is_file(), f"rule R5: {path} must exist (the rule must not become empty)"
        for name in _imports(path):
            forbidden = next(
                (prefix for prefix in ANALYZER_FORBIDDEN_PREFIXES if name.startswith(prefix)),
                None,
            )
            assert forbidden is None, f"{path}: {name} (rule R5: forbidden import {forbidden})"


def test_routers_are_mounted_only_in_main() -> None:
    """R7: *.api.router / *.api.*_router импортируются только из app/main.py."""
    main_file = APP_DIR / "main.py"
    for path in _python_files(APP_DIR):
        if path == main_file:
            continue
        for name in _imports(path):
            parts = name.split(".")
            is_router_import = (
                len(parts) >= 5
                and parts[:2] == ["app", "modules"]
                and parts[3] == "api"
                and (parts[4] == "router" or parts[4].endswith("_router"))
            )
            assert not is_router_import, (
                f"{path}: {name} (rule R7: routers are mounted only in app/main.py)"
            )
