# H3 — CI как quality gate (audit, coverage, таймауты)

- **Исполнитель:** GLM-5.3-flash. **Зависимости:** S2.3 (патч) — выполнять **после**
  неё: обе карточки меняют `pyproject.toml`/`uv.lock`; для прогона тестов — H1
  (`make testenv-up/down`). **Коммитов:** 1.
- **Цель:** CI ловит уязвимости зависимостей, не даёт покрытию тихо падать, не висит
  и не тратит минуты на устаревшие прогоны; compose-файл проверяется на синтаксис.
- **Прочитать перед стартом:** [AGENTS.md](../../AGENTS.md),
  [.github/workflows/ci.yml](../../.github/workflows/ci.yml), `backend/pyproject.toml`.
- **Не делать:** MinIO в CI (D-4 — отдельная сессия с 5.4); ничего кроме перечисленного.

## Найденный дефект

`pip-audit` на текущем `uv.lock` находит **CVE-2025-71176 (PYSEC-2026-1845) в pytest 8.4.2**
— уязвимая обработка `/tmp/pytest-of-{user}` (DoS/повышение привилегий локальным
пользователем), исправлено в **9.0.3**. В `pyproject.toml` стоит `pytest>=8.3,<9.0`,
поэтому фикс не подтягивается. SECURITY §5 требует `pip-audit` в CI — его нет.

## 1. Обновить pytest (backend/pyproject.toml)

В группе `dev` заменить `"pytest>=8.3,<9.0"` на `"pytest>=9.0.3,<10.0"`.

```bash
cd backend
uv lock --upgrade-package pytest
uv sync --frozen
uv run pytest -o addopts="" -q          # все тесты; ожидание = итог последней выполненной карточки
                                         # (после S2.3: 226 passed, 2 skipped; H2 добавляет ещё свои)
```

Если pytest 9.0.3 отказывается стартовать с ошибкой про права на каталог
`pytest-of-<user>` во временной директории (защита от этого же CVE) — удалить
**свой** старый каталог и повторить:

```bash
rm -rf "$(python3 -c 'import tempfile; print(tempfile.gettempdir())')/pytest-of-$(whoami)"
```

Если после этого какой-либо тест падает по причине совместимости с pytest 9 —
собрать вывод, **не** откатывать версию, эскалация (README §6).

## 2. Порог покрытия (backend/pyproject.toml)

В `[tool.pytest.ini_options]` оставить `addopts = "-q"` как есть. Порог задаётся
в CI-команде (п. 3), чтобы локальный `make test` не падал из-за непрогнанного MinIO:
покрытие на базовой линии (`c6c70db`) — 88%, порог — **85%** (запас на новые модули).

## 3. `.github/workflows/ci.yml` — правки

**а)** Сразу после `branches: [main]` добавить:

```yaml
# Устаревшие прогоны того же PR/ветки отменяются; зависший job не живёт дольше таймаута
concurrency:
  group: ci-${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
```

**б)** Каждому job (`quality`, `tests`, `openapi`, `build`, и новому `audit`) добавить
ключ `timeout-minutes` сразу после `runs-on`:

```yaml
    timeout-minutes: 15
```

**в)** В job `tests` строку

```yaml
      - run: uv run pytest --cov=app --cov-report=term-missing
```

заменить на:

```yaml
      # Порог 85%: покрытие не должно тихо падать (базовая линия Stage 2 — 88%)
      - run: uv run pytest --cov=app --cov-report=term-missing --cov-fail-under=85
```

**г)** В job `build` перед `- run: docker build backend` добавить шаг:

```yaml
      - name: Compose file is valid (syntax + interpolation)
        run: docker compose -f docker/docker-compose.yml config -q
```

**д)** Новый job (поставить после `quality`):

```yaml
  audit:
    # SECURITY §5: уязвимости зависимостей блокируют CI (D-9). Аудитируется ровно
    # то, что зафиксировано в uv.lock (--no-deps: без повторного резолва).
    runs-on: ubuntu-latest
    timeout-minutes: 15
    defaults:
      run:
        working-directory: backend
    steps:
      - uses: actions/checkout@v5
      - uses: astral-sh/setup-uv@v5
        with:
          enable-cache: true
          cache-dependency-glob: backend/uv.lock
      - name: pip-audit on locked dependencies
        run: |
          uv export --frozen --no-emit-project --no-hashes --no-annotate -o requirements.lock.txt
          uvx pip-audit --no-deps --progress-spinner off -r requirements.lock.txt
```

**е)** В job `build` строку `needs: [quality, tests]` заменить на `needs: [quality, tests, audit]`.

Проверка локально перед коммитом (команда audit выполняется ~2–3 минуты — это сеть):

```bash
cd backend
uv export --frozen --no-emit-project --no-hashes --no-annotate -o /tmp/req.txt
uvx pip-audit --no-deps --progress-spinner off -r /tmp/req.txt
# ожидание после шага 1: «No known vulnerabilities found»; файл requirements.lock.txt в репозитории НЕ создаётся
```

## 4. Проверка

```bash
cd backend && make lint && make type
make testenv-up && make test && make testenv-down          # всё зелёное на pytest 9
cd .. && git status --short                                 # изменены: pyproject.toml, uv.lock, ci.yml
git diff --stat                                             # uv.lock: обновился только pytest и его зависимости
```

После коммита (по команде владельца) проверить вкладку Actions: все job зелёные,
`audit` показывает «No known vulnerabilities found».

## Критерий готовности

- [ ] pytest ≥ 9.0.3 в lock-файле; `pip-audit` локально чист.
- [ ] В CI: `timeout-minutes` у всех job, `concurrency`, `--cov-fail-under=85`,
  шаг `docker compose config -q`, job `audit` (блокирующий через `needs` в `build`).
- [ ] Полный чек-лист README §7 зелёный; отчёт и **стоп**.

Предложение коммита: `ci: dependency audit (pip-audit, blocking), coverage gate 85%, job timeouts, concurrency; bump pytest to 9.0.3 (CVE-2025-71176)`
