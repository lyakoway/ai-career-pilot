# AGENTS.md — правила работы с репозиторием CareerPilot AI

Инструкции для AI-агентов (и людей) при работе в этом репозитории.
Полная проектная документация — в [docs/](docs/), архитектурные решения —
[docs/DECISIONS.md](docs/DECISIONS.md).

## Проект

CareerPilot AI — AI Career Assistant (Stage 2: Resume Intelligence + Career
Profile). Модульный монолит: FastAPI + SQLAlchemy 2 + PostgreSQL 16, async-воркеры
не используются (asyncio background tasks), S3/MinIO, LangGraph/Langfuse — по плану
(см. [docs/ROADMAP.md](docs/ROADMAP.md) и [docs/STAGE_2_PLAN.md](docs/STAGE_2_PLAN.md)).

## Окружение и процессы (важно)

- **Никогда не останавливать процессы других проектов** (PostgreSQL, Redis,
  Docker-контейнеры) без явного разрешения владельца. Если порт занят —
  остановись и спроси.
- Конвенции портов тестового окружения этого проекта (занят порт — берите
  следующий свободный и зафиксируйте):
  - PostgreSQL 16: **5434** (кластер `backend/.testpg`, gitignored);
    5433 занят соседним проектом — не использовать.
  - MinIO: **9010** (API) / 9011 (console) (данные `backend/.miniodata`,
    gitignored); 9000/9001 могут быть заняты другими.
  - Redis для тестов: 6380+.
- Тестовые серверы после прогона останавливать; чужие — не трогать вообще.
- Данные из сети (скачанные архивы/бинари) распаковывать в отдельные каталоги,
  интерпретаторы запускать с `-I` и путями-аргументами.

## Верификация перед любым коммитом

Полный чек-лист (или `make check`, если сервисы подняты):

1. `make lint` — ruff check + format --check;
2. `make type` — mypy --strict (app/);
3. `make test` — pytest на реальных PG/MinIO (SQLite не используется);
4. OpenAPI-детерминизм: двойная генерация `openapi.json` → `cmp` байт-в-байт;
5. миграции: `upgrade head → downgrade base → upgrade head` на чистой базе.

## Коммиты и push

- Коммиты и push — **только по явному подтверждению владельца**.
- Сообщение коммита: `feat|fix|chore|docs(scope): суть` + буллеты с деталями.
- Один подэтап = 1–3 малых коммита; CI зелёный после каждого.

## Дисциплина этапов

- Реализация — по плану этапа (`docs/STAGE_*_PLAN.md`, статус Accepted);
  изменение архитектуры — только через ADR в [docs/DECISIONS.md](docs/DECISIONS.md).
- AI-функционал входит в этап вместе с evaluation-набором и baseline
  ([docs/EVALUATION.md](docs/EVALUATION.md)).
- Не реализовывать функции будущих этапов; не ослаблять security-контракты
  ([docs/SECURITY.md](docs/SECURITY.md)).
- Правки docs/* (кроме README/плана этапа) — через показ diff и согласование.

## Ключевые security-инварианты (не ослаблять)

- Tenant-изоляция: `get_by_id(user_id, id)`, чужой id → 404.
- `audit_events` и `ai_invocations` — append-only (cp_app без UPDATE/DELETE).
- Refresh: opaque, ротация, reuse → массовый отзыв, без grace period.
- Файлы: magic bytes, subprocess-изоляция парсера (env-allowlist без секретов,
  rlimits, XXE-off), presign TTL ≤ 900.
- PII: не в логах; в Langfuse — метаданные без user_id (MaskingPolicy STRICT).
