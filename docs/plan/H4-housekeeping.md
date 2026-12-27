# H4 — housekeeping: мелкие дефекты, docs-drift, `refresh_tokens.created_at`

- **Исполнитель:** GLM-5.3-flash. **Зависимости:** решения владельца **D-5**, **D-6**
  (порядок — после S2.3-патча и H3). **Коммитов:** 1 код + 1 docs.
- **Цель:** убрать расхождения «документы ↔ код/принятые решения» (F-8, F-10) и добавить
  `refresh_tokens.created_at` (время создания refresh-сессии сейчас нигде не
  фиксируется: `expires_at − TTL` не вычислить — TTL настройкой может меняться).
- **Прочитать перед стартом:** [docs/plan/README.md](README.md) §5 (п. 3: docs — только
  по согласованию), §9, §12.
- **Правило:** правки `docs/*` сначала показать владельцу как `git diff` и **ждать
  явного «ок»**; до этого — не применять. Все «старые фрагменты» ниже сверены с
  файлами на `c6c70db` — заменять точно (кроме строк, помеченных «добавить»).

## 1. Дефект F-8 (код, без решений)

`backend/app/modules/career_profile/repository.py`: в `__all__` строку `"update",`
заменить на `"update_fields",` (функция называется `update_fields`; `update` — это импорт
sqlalchemy). Проверка: `make type` + `make lint`.

## 2. D-5: docs-drift — точные правки

### `docs/DATABASE.md`

| Где | Старый фрагмент | Новый фрагмент |
|---|---|---|
| §3.1 `refresh_tokens`, таблица | `\| user_agent / ip \| text / inet \| аудит устройства \|` | та же строка + новая после неё: `\| created_at \| timestamptz \| время создания сессии (миграция 0004) \|` |
| §3.1 `refresh_tokens`, «Индексы:» | `Индексы: \`idx_refresh_tokens_user\`, \`idx_refresh_tokens_expires\`` | `Индексы: \`idx_refresh_tokens_user_id\`, \`idx_refresh_tokens_expires_at\`` |
| §3.2 `career_profiles` | `\| name \| text \| «AI/LLM Engineer», для UI \|` | `\| name \| text \| «AI/LLM Engineer», для UI; default \`Default\` (авто-Default при первой загрузке резюме — STAGE_2_PLAN Q-1) \|` |
| там же | `\| salary_min / salary_max \| numeric \| желаемая вилка; null = не указана \|` | `\| salary_min / salary_max \| integer \| желаемая вилка (целые единицы валюты); null = не указана \|` |
| там же | `\| currency \| text \| ISO-4217 (default \`RUB\`) \|` | `\| currency \| text \| ISO-4217; default \`RUB\` задаётся на уровне API (в схеме БД default нет) \|` |
| там же, после `\| activated_at \| timestamptz \| \|` | — | добавить `\| created_at / updated_at \| timestamptz \| \|` |
| там же, «Индексы:» | `Индексы: \`uq_career_profiles_active UNIQUE(user_id) WHERE is_active\`.` | `Индексы: \`uq_career_profiles_active UNIQUE(user_id) WHERE is_active\`; \`idx_profiles_user (user_id)\`.` |
| §3.3 `resumes`, «Назначение» | `Запись иммутабельна (новая загрузка = новая запись); содержимое — в S3.` | `Файл и checksum иммутабельны (тот же файл повторно — возвращается существующая запись по checksum); \`status\`/\`parse_error\`/\`parsed_at\` обновляет пайплайн парсинга; содержимое — в S3.` |
| там же, после `\| user_id \| uuid FK→users CASCADE \| \|` | — | добавить `\| career_profile_id \| uuid FK→career_profiles CASCADE \| not null: профиль, в который попадают факты резюме (авто-Default, Q-1). Удаление профиля каскадом удаляет его резюме и файлы — API требует confirm (D-7) \|` |
| там же | `\| filename / mime_type / size_bytes \| text \| \`application/pdf\` \| \`application/vnd.openxmlformats-officedocument.wordprocessingml.document\`; лимит 15 МБ \|` | `\| filename / mime_type \| text \| \`application/pdf\` \| \`application/vnd.openxmlformats-officedocument.wordprocessingml.document\` \|` + новая строка `\| size_bytes \| integer \| лимит 15 МБ \|` |
| там же, после `\| parsed_at \| timestamptz \| \|` | — | добавить `\| created_at / updated_at \| timestamptz \| \|` |
| там же, «Индексы:» | `Индексы: \`uq_resumes_user_checksum UNIQUE(user_id, checksum_sha256)\`` | `Индексы: \`idx_resumes_user (user_id)\`, \`idx_resumes_profile (career_profile_id)\`; \`uq_resumes_user_checksum UNIQUE(user_id, checksum_sha256)\`` |
| там же, `profile_facts` | `\| fact_type \| enum fact_type \| \`skill\` \| \`position\` \| \`experience\` \| \`project\` \| \`education\` \| \`certification\` \| \`language\` \| \`achievement\` \|` | `\| fact_type \| enum fact_type \| Stage 2 (миграция 0003): \`skill\` \| \`experience\` \| \`project\` \| \`education\`; \`position\` \| \`certification\` \| \`language\` \| \`achievement\` — зарезервированы, добавляются миграцией при расширении экстракции \|` |
| там же, после `\| superseded_by \| uuid FK→profile_facts \| цепочка при редактировании \|` | — | добавить `\| created_at / updated_at \| timestamptz \| \|` |
| там же, «Индексы:» | `Индексы: \`idx_facts_profile_type (career_profile_id, fact_type, status)\`` | `Индексы: \`idx_facts_profile_type (career_profile_id, fact_type)\`` |
| §3.12 `ai_invocations` | `\| purpose \| text \| \`resume_parse\` \| \`match_score\` \| \`copilot_node\` \| \`embedding\` \| \`fact_check\` \| \`evaluation\` \|` | та же строка + после таблицы предложение: `Stage 2 использует \`resume_parse\` и \`evaluation\`; \`provider\` — \`mock\` / реальный провайдер после ADR-022` (+ ` / \`heuristic\` (rule-based)` — только если D-12 = да) + `.` |

### `docs/SECURITY.md`

| Где | Старый фрагмент | Новый фрагмент |
|---|---|---|
| §6.1, строка «Тип файла» (`проверка **magic bytes**…`) | — | добавить после неё строку таблицы: `\| Заголовки архива (DOCX) \| синхронно в API-процессе проверяется только central directory (stdlib zipfile, без распаковки): лимит записей, заявленный объём, степень сжатия, запрет \`..\`/абсолютных имён → 422; распаковка и XML-разбор — только в subprocess \|` |
| §6.1, строка «Изоляция парсера (MVP)» | `который запускает Celery-задача:` | `который запускает фоновая задача парсинга (Stage 2: asyncio background task; Celery — с Stage 3):` |
| §8, последний абзац | `(в объёме генерации, по their DPA — выбрать провайдера с DPA, зафиксировать при Stage 1)` | `(в объёме задачи — извлечение фактов, генерация и т.п.; только после чек-листа выше, ADR при подключении)` |

### `docs/ROADMAP.md`

| Где | Старый фрагмент | Новый фрагмент |
|---|---|---|
| шапка | `- **Статус:** Draft v1.0 (Stage 0 — проектирование).` | `- **Статус:** v1.1 (Stage 0–1 завершены; Stage 2 — в реализации).` |
| `## Stage 1 — Foundation (backend-only)` | — | добавить строку под заголовком: `**Статус:** завершён (S1.0–S1.6, STAGE_1_PLAN Accepted v1.2).` |
| Stage 2, «Объём» | `- Перенесено из Stage 1 (решение Q-1): frontend-каркас приложения (роутинг, auth-флоу с single-flight refresh и Web Locks, shadcn, i18n ru/en); \`llm\`-каркас (LLMClient-мок, маскирование, \`ai_invocations\`); MinIO в compose — при появлении файловых задач.` | `- Перенесено из Stage 1 (решение Q-1): \`llm\`-каркас (LLMClient-мок, маскирование, \`ai_invocations\`); MinIO в compose — при появлении файловых задач.` + новый пункт `- Frontend (минимальный UJ-1: login, загрузка резюме, ревью фактов, профиль) — после закрытия backend-части Stage 2, отдельным планом (решение D-8).` — **только если D-8 = да** |
| Stage 2, «Объём» | `- Первый реальный LLM-провайдер + маршрутизация ролей + Langfuse-интеграция (fail-open) + cost tracking.` | `- LLM-каркас: маршрутизация ролей, Langfuse-интеграция (fail-open), cost tracking; реальный LLM-провайдер — отдельный шаг после ADR-022 и чек-листа SECURITY §8 (решение Q-4 плана Stage 2).` |

Как применять: внести правки → `git diff docs/` → вставить diff в отчёт → **стоп**.
Если владелец заранее ответил «ок» по D-5 (например, «по рекомендациям») — применять
сразу и указать это в отчёте.

## 3. D-6: `refresh_tokens.created_at` (код + миграция; после «ок»)

1. Модель `app/modules/identity/models.py` (`RefreshToken`) — после поля `ip`:

```python
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
```

   (так же, как `User.created_at`).
2. Миграция `backend/alembic/versions/0004_refresh_created_at.py` — в стиле
   репозитория (`op.execute` с сырым SQL, как в `0003_domain.py`):

```python
"""refresh_tokens.created_at: время создания refresh-сессии (DATABASE §3.1)

Revision ID: 0004_refresh_created_at
Revises: 0003_domain
Create Date: <дата создания>

created_at NOT NULL DEFAULT now(): существующие сессии получают время миграции.
"""

from alembic import op

revision = "0004_refresh_created_at"
down_revision = "0003_domain"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE refresh_tokens "
        "ADD COLUMN created_at timestamptz NOT NULL DEFAULT now()"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE refresh_tokens DROP COLUMN created_at")
```

   Права роли не меняются: у `cp_app` уже есть права на уровне таблицы.
3. Тесты: `tests/integration/test_migrations.py` — во множество
   `"refresh_tokens"` константы `EXPECTED_COLUMNS` добавить `"created_at",`.
   Вставка в `test_…` (строка `INSERT INTO refresh_tokens (id, user_id, token_hash,
   expires_at)`) остаётся рабочей благодаря `DEFAULT now()`.

## 4. Проверка

```bash
cd backend
make lint && make type
make testenv-up && make test && make testenv-down       # цикл up→down→up в test_migrations включает 0004
git -C .. status --short                                 # изменены: repository.py, models.py, миграция, тест, docs/*
git -C .. diff docs/                                     # показать в отчёте
```

## Критерий готовности

- [ ] F-8 исправлен; миграция 0004 проходит up/down; тесты схемы зелёные.
- [ ] docs-drift: diff показан; применён только при наличии «ок» владельца.
- [ ] Отчёт по шаблону (README §8) и **стоп**.

Предложение коммитов:
- `fix(backend): career_profile repository __all__; refresh_tokens.created_at (migration 0004)`
- `docs: reconcile DATABASE/SECURITY/ROADMAP with Stage 2 implementation (D-5)`
