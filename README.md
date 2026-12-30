# CareerPilot AI

AI-powered Career Assistant: агрегация вакансий из разрешённых источников, объяснимый матчинг с профилем, подготовка материалов отклика (адаптированное резюме, cover letter, ответы) с проверкой фактической достоверности. Принцип продукта — **Prepare, not Send**: система готовит, человек проверяет и отправляет сам.

**Статус:** Stage 0 (проектирование) и Stage 1 (foundation: аутентификация, CI, инфраструктура) завершены. **Stage 2 backend (Resume Intelligence + Career Profile) завершён**: загрузка PDF/DOCX с парсером в изолированном subprocess, extraction фактов (rule-based `heuristic` / Mock-кассеты; реальная модель — отдельный шаг), Facts API (confirm/edit/reject), Career Profiles API (hard filters, activate), eval-харнесс с baseline gate, архитектурные тесты. Этапы — [docs/ROADMAP.md](docs/ROADMAP.md), порядок исполнения — [docs/plan/](docs/plan/README.md).

## Документация

| Документ | Содержание |
|---|---|
| [docs/PRD.md](docs/PRD.md) | Продуктовые требования, сценарии, риски |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Модульный монолит, стек, границы модулей |
| [docs/DATABASE.md](docs/DATABASE.md) | Схема БД (27 таблиц), multi-tenancy, retention |
| [docs/API_SPEC.md](docs/API_SPEC.md) | REST API `/api/v1`, примеры |
| [docs/AI_DESIGN.md](docs/AI_DESIGN.md) | AI-компоненты, LangGraph workflow, защита от инъекций |
| [docs/INTEGRATIONS.md](docs/INTEGRATIONS.md) | Источники вакансий, Source Adapter contract |
| [docs/EVALUATION.md](docs/EVALUATION.md) | Стратегия evaluation, метрики, датасеты |
| [docs/SECURITY.md](docs/SECURITY.md) | Безопасность, privacy, изоляция данных |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Этапы разработки Stage 1–8 |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Архитектурные решения (ADR-001…021) |
| [docs/STAGE_0_1_AUDIT.md](docs/STAGE_0_1_AUDIT.md) | Аудит согласованности Stage 0.1: противоречия, исправления, открытые вопросы |
| [docs/STAGE_1_PLAN.md](docs/STAGE_1_PLAN.md) | План Stage 1 (foundation), Accepted v1.2 |
| [docs/STAGE_2_PLAN.md](docs/STAGE_2_PLAN.md) | План Stage 2 (Resume Intelligence + Career Profile), Accepted v1.1 |
| [docs/plan/](docs/plan/README.md) | План усиления проекта: карточки-ТЗ, порядок, решения владельца |

## Стек

Реализовано: Python 3.12 · FastAPI · Pydantic v2 · SQLAlchemy 2 (async) · Alembic · PostgreSQL 16 · Redis · S3/MinIO · GitHub Actions CI. По плану (дальнейшие этапы): pgvector · Celery · LangGraph · Langfuse · React + TypeScript + Vite.

## Backend: запуск и проверка (Stage 1)

### Требования

- Docker с Compose v2.24+ (compose-файл использует `env_file.required: false`);
- [uv](https://docs.astral.sh/uv/) (менеджер зависимостей; Python 3.12 ставится автоматически);
- `psql` (клиент PostgreSQL) — для `make bootstrap`.

### Быстрый старт

```bash
cp backend/.env.example backend/.env      # секреты для локальной разработки
make install                              # uv sync (зависимости + dev)
make up                                   # api + db (postgres:16) + redis, с healthchecks
make ps                                   # все сервисы должны быть healthy
make bootstrap                            # роли cp_app / cp_migrations (bootstrap.sql)
make migrate                              # alembic upgrade head под cp_migrations
make provision-owner EMAIL=owner@example.com PASSWORD='Str0ng-Passw0rd!'
```

Если порты 8000/9000/9001 заняты другими проектами — не останавливайте чужие процессы (AGENTS.md): задайте свой хост-порт `CP_API_HOST_PORT=8010 make up`; порты MinIO в compose меняются на 9010/9011 вместе с `CP_STORAGE_ENDPOINT`.

Пароль для `provision-owner` можно передать и через `CP_OWNER_PASSWORD` (аргумент приоритетнее). Скрипт идемпотентен по email: повторный запуск откажет с диагностикой (exit 1); слабый пароль — exit 2.

### Проверки curl

```bash
# liveness / readiness (без auth)
curl -s http://localhost:8000/health          # {"status":"ok"}
curl -s http://localhost:8000/ready           # {"status":"ok","checks":{"database":true,"redis":true}}

# login (access в теле, refresh в httpOnly Set-Cookie cp_refresh)
curl -i -X POST http://localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"owner@example.com","password":"Str0ng-Passw0rd!"}'
# → 200 {"id":"...","accessToken":"eyJ...","tokenType":"bearer","expiresIn":900}
#   + Set-Cookie: cp_refresh=rt_...; HttpOnly; Secure; SameSite=lax; Path=/api/v1/auth

# refresh (cookie-режим; Origin обязателен — CSRF-guard)
curl -i -X POST http://localhost:8000/api/v1/auth/refresh \
  -H 'Origin: http://localhost:5173' \
  -b 'cp_refresh=rt_...'
# → 200 {"accessToken":"..."} + новая cp_refresh-cookie
#   повтор старым токеном → 401 token_reuse_detected (все сессии отозваны)

# свой профиль (Bearer access из login/refresh)
curl -s http://localhost:8000/api/v1/users/me -H 'Authorization: Bearer eyJ...'
# → {"id":"...","email":"...","displayName":null,"locale":"ru","timezone":"...","createdAt":"...","updatedAt":"..."}
```

### Команды разработки

| Команда | Что делает |
|---|---|
| `make lint` | `ruff check` + `ruff format --check` |
| `make fmt` | `ruff format` + autofix |
| `make type` | `mypy --strict` (app/) |
| `make test` | pytest: unit + integration (нужна PG, см. ниже) |
| `make testenv-up` / `down` / `status` | поднять / остановить / проверить СВОИ тестовые PG+MinIO (порты 5434, 9010) |
| `make check` | lint + type + test одним прогоном |
| `make storage-bootstrap` | создать приватный bucket + SSE-S3 в MinIO (идемпотентно) |
| `make openapi` | детерминированная генерация `backend/openapi.json` |
| `make logs` / `make ps` / `make down` | логи / статус / остановка compose |
| `make migrate-down` | откат миграций до base (осторожно: схема удаляется) |

### Тестовое окружение без Docker

Проект держит **собственные** тестовые сервисы на фиксированных портах (AGENTS.md):
PostgreSQL 16 — **5434** (кластер `backend/.testpg`), MinIO — **9010/9011** (данные
`backend/.miniodata`). Чужие процессы на других портах (5432, 5433, 8000) скрипт
не трогает: занятый порт → остановка с диагностикой.

```bash
make testenv-init     # один раз: initdb кластера + БД careerpilot_test (нужны бинарники PG)
make testenv-up       # старт PG 5434 + MinIO 9010/9011
make testenv-status   # что слушает порты
make test             # pytest (CP_TEST_DATABASE_URL подставляется автоматически)
make testenv-down     # остановить СВОИ сервисы после прогона
```

Требования: бинарники PostgreSQL 16 (`CP_PG_BIN`, по умолчанию `~/opt/pgsql/bin`)
и `minio` в PATH (`brew install minio`, последний OSS-релиз 2025-10-15).
Тесты сами применяют `bootstrap.sql`, приводят базу к head и чистят таблицы.
В CI используются service-контейнеры (postgres/redis через ECR Public).

## Backend: Stage 2 — резюме → факты → профиль (UJ-1)

Полный поток работает без LLM-ключей на rule-based экстракторе (`heuristic:heuristic-v1`,
D-12): загрузка резюме → парсинг в изолированном subprocess → извлечение фактов
(навыки + опыт, каждая цитата проверяется evidence binding'ом) → ревью человеком
(confirm/edit/reject) → профиль охоты с hard filters и активацией.

```bash
cd backend
make testenv-up                                        # СВОИ тестовые PG 5434 + MinIO 9010/9011
export CP_APP_ENV=local \
  CP_DATABASE_URL=postgresql+asyncpg://cp_app:cp_app@127.0.0.1:5434/careerpilot_test \
  CP_MIGRATIONS_DATABASE_URL=postgresql+asyncpg://cp_migrations:cp_migrations@127.0.0.1:5434/careerpilot_test \
  CP_REDIS_URL=redis://127.0.0.1:6380/0 \
  CP_JWT_SECRET=dev-only-jwt-secret-0123456789abcdef0123456789 \
  CP_RATELIMIT_HMAC_KEY=dev-only-hmac-key-0123456789abcdef0123456789 \
  CP_STORAGE_ENDPOINT=http://127.0.0.1:9010 \
  CP_COOKIE_SECURE=false \
  CP_LLM_ROLES__EXTRACTION=heuristic:heuristic-v1
uv run alembic upgrade head                            # схема (bootstrap.sql применяют тесты)
uv run python scripts/storage_bootstrap.py             # приватный bucket (SSE-S3)
uv run python scripts/provision_owner.py --email owner@example.com --password 'Str0ng-Passw0rd!'
uv run uvicorn app.main:app --port 8011                # API + Swagger на /api/docs
```

Затем: `POST /api/v1/resumes` (PDF/DOCX ≤ 15 МБ) → 202 → `parsed`; факты с цитатами —
`GET /api/v1/career-profiles/{id}/facts`; подтверждение — `PATCH /api/v1/facts/{id}`
(`{"action":"confirm","expectedUpdatedAt":…}`); профиль — `POST/…career-profiles` +
`POST …/activate`. Нужен Redis для login (rate limiting fail-closed); без Redis токен
можно выпустить `encode_access(...)` в процессе. Карточки-ТЗ — [docs/plan/](docs/plan/README.md).

**Ограничения Stage 2 (честно):** экстракция по умолчанию — `mock` (детерминированные
кассеты, для тестов/eval); демо без ключей — `heuristic` (правила: только навыки и опыт,
НЕ LLM); реальная модель — отдельный шаг (ADR-022 + чек-лист SECURITY §8); парсинг —
только текстовый слой (без OCR); лимит памяти парсера работает на Linux (RLIMIT_AS на
macOS не enforced); Langfuse-адаптер — каркас готов, подключение — часть B.

## License

Не определена (см. ADR-процесс в docs/DECISIONS.md).
