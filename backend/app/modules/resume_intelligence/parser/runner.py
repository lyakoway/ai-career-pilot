"""Subprocess-изоляция парсера (SECURITY §6.1, STAGE_2_PLAN §4.2).

Контракты:
- окружение — allowlist (PATH, locale, TMPDIR): секреты родителя НЕ наследуются,
  а worker перечисляет увиденные ключи в отчёте (runner сверяет — parser_env_leak);
- rlimits через preexec_fn: CPU 10 c, FSIZE 64 MiB, core=0; RLIMIT_AS 512 MiB — только
  Linux (на macOS не enforced: там предел даёт wall-time);
- wall-time таймаут 60 c → kill группы процессов (start_new_session);
- файлы только в выделенном temp-каталоге задачи (0700), очистка в finally;
- stdout/stderr — в файлы того же каталога (parent не читает неограниченные пайпы).
"""

import asyncio
import contextlib
import json
import os
import resource
import shutil
import signal
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.modules.resume_intelligence.parser.contracts import detect_file_type
from app.modules.resume_intelligence.parser.errors import ParseFailure

WORKER_MODULE = "app.modules.resume_intelligence.parser.worker"
_BACKEND_ROOT = Path(__file__).resolve().parents[4]
ENV_ALLOWLIST_KEYS = frozenset(
    {"PATH", "LC_ALL", "LANG", "TMPDIR", "PYTHONDONTWRITEBYTECODE", "PYTHONHASHSEED"}
)
# Ключи, которые добавляет ОС или лаунчер интерпретатора ПОСЛЕ exec (не наследуются
# от родителя — мы передаём явный env): __CF_USER_TEXT_ENCODING — macOS/CoreFoundation,
# __PYVENV_LAUNCHER__ — venv-лаунчер macOS. Секретами не являются.
ENV_OS_MANAGED_PREFIXES = ("__CF_", "__PYVENV_")
CPU_LIMIT_SECONDS = (10, 12)
MEMORY_LIMIT_BYTES = 512 * 1024 * 1024
FILE_LIMIT_BYTES = 64 * 1024 * 1024
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
MAX_STDERR_BYTES = 8192
DEFAULT_TIMEOUT_SECONDS = 60.0


@dataclass(frozen=True)
class Section:
    name: str
    text: str


@dataclass(frozen=True)
class ParseResult:
    text: str
    sections: tuple[Section, ...]
    language: str
    pages: int
    warnings: tuple[str, ...]


def _apply_rlimits() -> None:
    """Только syscalls — безопасно в многопоточном родителе (без аллокаций и блокировок)."""
    resource.setrlimit(resource.RLIMIT_CPU, CPU_LIMIT_SECONDS)
    resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_LIMIT_BYTES, FILE_LIMIT_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if sys.platform != "darwin":  # macOS не обеспечивает RLIMIT_AS
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))


def _build_env(tmp_root: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
        "TMPDIR": str(tmp_root),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONHASHSEED": "0",
    }


def _default_command(in_path: Path, out_path: Path) -> list[str]:
    # -I: изолированный режим (без PYTHON*-переменных, user-site, cwd в sys.path);
    # корень backend добавляется явно — worker'у нужен только пакет app.
    bootstrap = (
        f"import sys; sys.path.insert(0, {str(_BACKEND_ROOT)!r}); "
        f"from {WORKER_MODULE} import main; sys.exit(main(sys.argv[1:]))"
    )
    return [sys.executable, "-I", "-c", bootstrap, str(in_path), str(out_path)]


async def run_worker(
    data: bytes,
    *,
    command: Sequence[str] | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    preexec_fn: Callable[[], None] | None = _apply_rlimits,
) -> dict[str, Any]:
    """Выполнить worker над байтами и вернуть сырой отчёт JSON.

    `command`/`preexec_fn` — точки инъекции для тестов изоляции (таймаут, rlimits);
    в продакшене не передаются.
    """
    tmp_root = Path(tempfile.mkdtemp(prefix="cp-parse-"))
    in_path = tmp_root / "input.bin"
    out_path = tmp_root / "report.json"
    try:
        in_path.write_bytes(data)
        out_path.write_bytes(b"")
        with (tmp_root / "stderr.log").open("wb") as stderr_file:
            process = await asyncio.create_subprocess_exec(
                *(command or _default_command(in_path, out_path)),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=stderr_file,
                env=_build_env(tmp_root),
                cwd=tmp_root,
                start_new_session=True,
                preexec_fn=preexec_fn,
            )
            try:
                returncode = await asyncio.wait_for(process.wait(), timeout=timeout_seconds)
            except TimeoutError:
                _kill_group(process.pid)
                await process.wait()
                raise ParseFailure("parser_timeout", f"{timeout_seconds}s") from None
        detail = f"exit={returncode}"
        if returncode != 0:
            stderr_tail = (tmp_root / "stderr.log").read_bytes()[:MAX_STDERR_BYTES]
            raise ParseFailure("parser_crashed", f"{detail}; stderr={stderr_tail!r}")
        if out_path.stat().st_size > MAX_OUTPUT_BYTES:
            raise ParseFailure("parser_output_invalid", "too large")
        try:
            report: dict[str, Any] = json.loads(out_path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ParseFailure("parser_output_invalid", "not JSON") from exc
        return report
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def _kill_group(pid: int) -> None:
    """killpg над уже умершей группой не должен маскировать исходную ошибку."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)


def unexpected_env_keys(report: dict[str, Any]) -> list[str]:
    """Ключи окружения worker'а вне allowlist (не считая добавленных ОС/лаунчером)."""
    keys = set(report.get("environment_keys", [])) - ENV_ALLOWLIST_KEYS
    return sorted(key for key in keys if not key.startswith(ENV_OS_MANAGED_PREFIXES))


def _to_result(report: dict[str, Any]) -> ParseResult:
    leaked = unexpected_env_keys(report)
    if leaked:
        raise ParseFailure("parser_env_leak", ", ".join(leaked))
    if not report.get("ok"):
        error = report.get("error") or {}
        raise ParseFailure(str(error.get("code", "parse_corrupted")))
    sections = tuple(
        Section(name=str(item["name"]), text=str(item["text"]))
        for item in report.get("sections", [])
    )
    return ParseResult(
        text=str(report["text"]),
        sections=sections,
        language=str(report.get("language", "en")),
        pages=int(report.get("pages", 0)),
        warnings=tuple(str(w) for w in report.get("warnings", [])),
    )


async def parse_resume_bytes(
    data: bytes,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    command: Sequence[str] | None = None,
    preexec_fn: Callable[[], None] | None = _apply_rlimits,
) -> ParseResult:
    """Байты резюме → текст/секции/язык. Ошибка — ParseFailure со стабильным кодом."""
    if detect_file_type(data) is None:
        raise ParseFailure("parse_unsupported_type")
    report = await run_worker(
        data, command=command, timeout_seconds=timeout_seconds, preexec_fn=preexec_fn
    )
    return _to_result(report)
