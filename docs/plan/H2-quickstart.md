# H2 — быстрый старт: `.env.example`, compose, правдивый README

- **Исполнитель:** GLM-5.3-flash. **Зависимости:** нет (после H1 — проще с README). **Коммитов:** 1–2.
- **Цель:** `git clone → cp .env.example .env → make up` перестаёт быть сломанным,
  README говорит правду о состоянии проекта.
- **Прочитать перед стартом:** [AGENTS.md](../../AGENTS.md), [README.md](../../README.md),
  `backend/.env.example`, `docker/docker-compose.yml`, `backend/app/core/config.py`.
- **Docker на этой машине нет** — compose правится минимально и механически;
  синтаксис проверяет CI (H3). Блок `minio:` в compose **не трогать** (D-3).

## Найденные дефекты (закрыть)

| # | Что | Доказательство |
|---|---|---|
| F-1 | `backend/.env.example` содержит `CP_DB_APP_ROLE=cp_app` — такого поля в `Settings` нет → fail-fast отклоняет старт | `Settings(_env_file=".env.example")` → `ValidationError: cp_db_app_role Extra inputs are not permitted` |
| F-2 | api в compose получает `localhost`-хосты из `.env`, внутри контейнера нужны `db`/`redis`/`minio` | в compose только `env_file`, без `environment` |
| F-4 | README: «Stage 0 завершён. Реализация кода ещё не начата»; бинарники «в /tmp/pg16» | [README.md](../../README.md) строки 5 и 98 |
| F-7 | Порт 8000 на машине занят чужим процессом; compose жёстко мапит `8000:8000` | `lsof -iTCP:8000 -sTCP:LISTEN` |

## 1. `backend/.env.example` — заменить содержимое целиком

```
# CareerPilot AI backend — пример конфигурации. Скопировать в backend/.env (не коммитится).
# Префикс CP_ обязателен; неизвестные CP_* и невалидные значения — отказ старта (ARCHITECTURE §9).
# Валидность файла закреплена тестом tests/unit/test_env_example.py.
# Хосты здесь — для запуска api на хосте (uvicorn); в docker compose их переопределяет
# блок environment сервиса api (db/redis/minio).

CP_APP_ENV=local                    # local | production (production запрещает CP_COOKIE_SECURE=false)
CP_LOG_LEVEL=INFO
CP_LOG_FORMAT=console               # console | json

# --- PostgreSQL (runtime — под ограниченной ролью cp_app) ---
CP_DATABASE_URL=postgresql+asyncpg://cp_app:cp_app@localhost:5432/careerpilot
CP_MIGRATIONS_DATABASE_URL=postgresql+asyncpg://cp_migrations:cp_migrations@localhost:5432/careerpilot

# --- Redis (rate limiting auth; fail-closed) ---
CP_REDIS_URL=redis://localhost:6379/0
CP_RATELIMIT_HMAC_KEY=change-me-random-min-32-bytes-secret-value

# --- Auth ---
CP_JWT_SECRET=change-me-min-32-bytes-random-secret-value
CP_ACCESS_TTL_SECONDS=900
CP_REFRESH_TTL_DAYS=30
CP_ALLOW_REGISTRATION=false
CP_ALLOWED_ORIGIN=http://localhost:5173
CP_COOKIE_SECURE=false              # только для local

# --- Rate limits (гипотезы; STAGE_1_PLAN §9.3) ---
CP_RATE_LIMIT_AUTH_PER_MINUTE_IP=30
CP_RATE_LIMIT_LOGIN_PER_MINUTE_IP=10
CP_RATE_LIMIT_LOGIN_FAILURES_PER_ACCOUNT=10
CP_RATE_LIMIT_LOGIN_FAILURES_WINDOW_SECONDS=900

# --- S3/MinIO (Stage 2; SECURITY §4: приватный bucket, SSE, presign TTL <= 900) ---
CP_STORAGE_ENDPOINT=http://localhost:9000
CP_STORAGE_ACCESS_KEY=minioadmin          # смените в production (fail-fast: minioadmin запрещён)
CP_STORAGE_SECRET_KEY=minioadmin          # смените в production; https обязателен в prod
CP_STORAGE_BUCKET=careerpilot-private
CP_STORAGE_REGION=us-east-1
CP_STORAGE_PRESIGN_TTL=900                # секунды; > 900 → отказ старта (SECURITY §4)

# --- LLM (Stage 2; Q-4=A: единственный провайдер — детерминированный mock) ---
CP_LLM_ROLES__EXTRACTION=mock:mock-extractor-v1     # provider:model[,provider:model] — fallback-цепочка
CP_LLM_DEBUG_CONTENT=false                          # контент в трейсы Langfuse (S2.6); в prod — только отладка
```

## 2. Тест, закрепляющий пример конфигурации (K-9)

Создать `backend/tests/unit/test_env_example.py`:

```python
"""Быстрый старт: backend/.env.example обязан проходить fail-fast валидацию Settings.

Регрессия: лишняя переменная в примере ломала `cp .env.example .env && make up`.
"""

from pathlib import Path

from app.core.config import Settings

_ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"


def test_env_example_is_valid_settings() -> None:
    assert _ENV_EXAMPLE.is_file()
    settings = Settings(_env_file=_ENV_EXAMPLE)
    assert settings.database_url.startswith("postgresql+asyncpg://")
    assert settings.llm_roles__extraction == "mock:mock-extractor-v1"
    assert settings.storage_presign_ttl <= 900


def test_env_example_has_only_known_keys() -> None:
    """Каждый CP_* ключ примера — известное поле Settings (иначе fail-fast откажет)."""
    known = set(Settings.model_fields)
    for raw_line in _ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key = line.split("=", 1)[0].removeprefix("CP_").lower()
        assert key in known, f"unknown key in .env.example: {line}"
```

## 3. `docker/docker-compose.yml` — только сервис `api`

Заменить блок `api:` (до строки `  db:`) на:

```yaml
  api:
    build:
      context: ../backend
    ports:
      # Хост-порт настраивается: на машине разработки 8000 может быть занят другим
      # проектом (AGENTS.md: чужие процессы не трогаем) — тогда CP_API_HOST_PORT=8010 make up
      - "${CP_API_HOST_PORT:-8000}:8000"
    env_file:
      - path: ../backend/.env
        required: false
    # Хосты зависимостей внутри сети compose. `environment` приоритетнее `env_file`:
    # в backend/.env остаются localhost-значения для запуска api на хосте (uvicorn).
    environment:
      CP_DATABASE_URL: postgresql+asyncpg://cp_app:cp_app@db:5432/careerpilot
      CP_MIGRATIONS_DATABASE_URL: postgresql+asyncpg://cp_migrations:cp_migrations@db:5432/careerpilot
      CP_REDIS_URL: redis://redis:6379/0
      CP_STORAGE_ENDPOINT: http://minio:9000
    depends_on:
      db:
        condition: service_healthy
      redis:
        condition: service_healthy
      minio:
        condition: service_healthy
    restart: unless-stopped
```

Над блоком `minio:` (перед строкой `  # Stage 2 (STAGE_2_PLAN §11): приватное хранилище резюме.`)
добавить две строки комментария — больше в блоке `minio:` ничего не менять:

```yaml
  # ИЗВЕСТНАЯ ПРОБЛЕМА (D-3 в docs/plan/README.md): образ minio/minio удалён с Docker Hub,
  # а `mc ready local` больше не работает (mc нет в образе). Патч готовится отдельно (5.4).
```

Проверка синтаксиса без Docker (на macOS есть ruby):

```bash
ruby -ryaml -e 'YAML.load_file("docker/docker-compose.yml"); puts "yaml OK"'
```

## 4. `README.md` (корень) — точные правки

README — исключение из правила «docs/* только по согласованию» (AGENTS.md). Менять
**только** перечисленное.

**а)** Строку, начинающуюся с `**Статус:**`, заменить на:

```markdown
**Статус:** Stage 0 (проектирование) и Stage 1 (foundation: аутентификация, CI, инфраструктура) завершены. Stage 2 (Resume Intelligence + Career Profile) в работе: готовы LLM-инфраструктура, схема домена и S3/MinIO-хранилище; далее — загрузка резюме, Profile Analyzer, Facts/Profiles API. Этапы — [docs/ROADMAP.md](docs/ROADMAP.md), порядок исполнения — [docs/plan/](docs/plan/README.md).
```

**б)** Заголовок `## Планируемый стек` → `## Стек`; абзац под ним заменить на:

```markdown
Реализовано: Python 3.12 · FastAPI · Pydantic v2 · SQLAlchemy 2 (async) · Alembic · PostgreSQL 16 · Redis · S3/MinIO · GitHub Actions CI. По плану (дальнейшие этапы): pgvector · Celery · LangGraph · Langfuse · React + TypeScript + Vite.
```

**в)** В таблицу «Документация» после строки с `STAGE_0_1_AUDIT.md` добавить:

```markdown
| [docs/STAGE_1_PLAN.md](docs/STAGE_1_PLAN.md) | План Stage 1 (foundation), Accepted v1.2 |
| [docs/STAGE_2_PLAN.md](docs/STAGE_2_PLAN.md) | План Stage 2 (Resume Intelligence + Career Profile), Accepted v1.1 |
| [docs/plan/](docs/plan/README.md) | План усиления проекта: карточки-ТЗ, порядок, решения владельца |
```

**г)** В «Быстрый старт» после кодового блока добавить абзац:

```markdown
Если порты 8000/9000/9001 заняты другими проектами — не останавливайте чужие процессы (AGENTS.md): задайте свой хост-порт `CP_API_HOST_PORT=8010 make up`; порты MinIO в compose меняются на 9010/9011 вместе с `CP_STORAGE_ENDPOINT`.
```

**д)** В таблице «Команды разработки» после строки `make test` добавить:

```markdown
| `make check` | lint + type + test одним прогоном |
| `make storage-bootstrap` | создать приватный bucket + SSE-S3 в MinIO (идемпотентно) |
```

(Строку `testenv-*` добавляет H1 — если её ещё нет, добавить из карточки H1 §3.)

## 5. Проверка

```bash
cd backend
uv run pytest -o addopts="" tests/unit/test_env_example.py -v     # 2 passed
uv run python -c "from app.core.config import Settings; print(Settings(_env_file='.env.example').database_url)"
make lint && make type
make testenv-up && make test && make testenv-down                   # ожидание: +2 теста к текущему числу (170/1 или 228/2 после S2.3)
cd .. && ruby -ryaml -e 'YAML.load_file("docker/docker-compose.yml"); puts "yaml OK"'
```

## Критерий готовности

- [ ] `Settings(_env_file=".env.example")` загружается; 2 новых теста зелёвы.
- [ ] compose: у `api` есть `environment` с хостами `db`/`redis`/`minio` и настраиваемый хост-порт; блок `minio:` не изменён (только комментарий).
- [ ] README: статус/стек/таблицы соответствуют действительности; нет упоминаний `/tmp/pg16` и «реализация не начата» (`grep -n "tmp/pg16\|не начата" README.md` — пусто).
- [ ] Полный чек-лист README §7 зелёный; отчёт и **стоп**.

Предложение коммита: `fix(backend): quick start — valid .env.example (locked by test), compose service hosts, truthful README`
