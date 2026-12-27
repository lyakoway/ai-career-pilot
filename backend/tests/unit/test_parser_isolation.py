"""Изоляция парсера — машинная проверка (SECURITY §6.1, STAGE_2_PLAN §12 «Parser security»).

1. Пакет parser/ импортирует только stdlib, pypdf, defusedxml и сам себя — значит в
   изолированный процесс не попадает ничего из app.core/app.llm (секреты, БД, LLM).
2. В parse-пути нет сетевого кода (закрепляется тестом, а не «обещанием»).
3. worker (дочерний процесс) не умеет порождать процессы и ставить rlimits.
"""

import ast
import sys
from pathlib import Path

PACKAGE_DIR = (
    Path(__file__).resolve().parents[2] / "app" / "modules" / "resume_intelligence" / "parser"
)
_ALLOWED_THIRD_PARTY = {"pypdf", "defusedxml"}
_PACKAGE_PREFIX = "app.modules.resume_intelligence.parser"
_NETWORK_MODULES = {
    "socket",
    "ssl",
    "http",
    "urllib",
    "requests",
    "httpx",
    "httpcore",
    "aiohttp",
    "aioboto3",
    "boto3",
    "botocore",
    "redis",
    "ftplib",
    "smtplib",
    "xmlrpc",
    "telnetlib",
}
_PROCESS_MODULES = {"subprocess", "multiprocessing", "resource"}


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.append(node.module)
    return names


def _parser_sources() -> list[Path]:
    return sorted(path for path in PACKAGE_DIR.glob("*.py") if path.name != "__init__.py")


def test_parser_imports_only_stdlib_pypdf_defusedxml_and_itself() -> None:
    sources = _parser_sources()
    assert sources, "parser package is empty"
    for path in sources:
        for name in _imports(path):
            root = name.partition(".")[0]
            allowed = (
                root in sys.stdlib_module_names
                or root in _ALLOWED_THIRD_PARTY
                or name.startswith(_PACKAGE_PREFIX)
            )
            assert allowed, f"{path.name} imports forbidden module {name!r}"


def test_parser_has_no_network_code() -> None:
    for path in _parser_sources():
        for name in _imports(path):
            assert name.partition(".")[0] not in _NETWORK_MODULES, f"{path.name}: {name}"


def test_worker_cannot_spawn_processes_or_set_limits() -> None:
    for module_name in ("worker.py", "sections.py", "contracts.py", "errors.py"):
        for name in _imports(PACKAGE_DIR / module_name):
            assert name.partition(".")[0] not in _PROCESS_MODULES, f"{module_name}: {name}"
