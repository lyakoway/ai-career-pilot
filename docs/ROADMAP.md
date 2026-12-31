# CareerPilot AI — Roadmap

- **Статус:** v1.1 (Stage 0–1 завершены; Stage 2 — в реализации).
- **Связанные:** все документы docs/; этапы ссылаются на них.
- Оценки трудоёмкости не даются намеренно (личный проект); порядок и зависимости — главное.

---

## 0. Карта этапов и зависимостей

```mermaid
flowchart LR
    S0["Stage 0<br/>Docs (done)"] --> S1["Stage 1<br/>Foundation"]
    S1 --> S2["Stage 2<br/>Resume Intelligence<br/>+ Career Profile"]
    S1 --> S3["Stage 3<br/>Job Pipeline<br/>(sources→dedup)"]
    S2 --> S4["Stage 4<br/>Job Matching"]
    S3 --> S4
    S2 --> S5["Stage 5<br/>Copilot + Documents"]
    S3 --> S5
    S4 --> S5
    S5 --> S6["Stage 6<br/>Applications Funnel<br/>+ Telegram"]
    S1 --> S6
    S2 --> S7["Stage 7<br/>Eval & Hardening"]
    S5 --> S7
    S7 --> S8["Stage 8<br/>SaaS-readiness<br/>(биллинг, i18n full, RLS)"]
```

Stage 2 и Stage 3 можно вести параллельно после Stage 1 (независимы до Stage 4).

---

## Stage 0 — Продуктовое определение и архитектура ✅

**Статус:** завершён (этот набор документов).
**Результат:** PRD, ARCHITECTURE, DATABASE, API_SPEC, AI_DESIGN, INTEGRATIONS, EVALUATION, SECURITY, ROADMAP, DECISIONS.

## Stage 1 — Foundation (backend-only)

**Статус:** завершён (S1.0–S1.6, STAGE_1_PLAN Accepted v1.2).

**Цель:** работающий backend-скелет: деплой, CI, аутентификация, базовые процессы разработки. Детальный план — [STAGE_1_PLAN.md](STAGE_1_PLAN.md) (Accepted v1.2).

Объём:

- Монорепо: `backend/`, `docker/`, `.github/workflows/` (frontend-каркас перенесён на Stage 2 — решение владельца Q-1).
- Docker Compose: **api + db (`postgres:16`) + redis** (rate limiting auth; ключи HMAC). Воркеры/beat/minio/pgvector-образ — с этапов 2–4; топология-цель — [ARCHITECTURE.md §11](ARCHITECTURE.md).
- `core`: pydantic-settings конфигурация (fail-fast; production-validation `CP_COOKIE_SECURE`), structlog-логирование с request_id и PII-редакцией, иерархия ошибок (ru/en), middleware, /health /ready.
- `identity`: users + refresh_tokens + audit (`audit_subjects`/`audit_events`), Alembic initial migration, bootstrap ролей БД (`cp_app`/`cp_migrations` — инфраструктурный SQL, не Alembic), auth endpoints (register закрыт флагом / login / refresh-ротация / logout / password / me), owner provisioning.
- Rate limiting auth (Redis, fail-closed 503 при недоступности).
- CI (PR + push): ruff + mypy → миграции на чистой PG → тесты (вкл. конкурентность ротации, Redis-outage, config-validation) → детерминированный OpenAPI-артефакт → docker build.
- **Перенесено на Stage 2 (решение Q-1):** frontend-каркас (роутинг, auth-флоу, shadcn, i18n), `llm`-каркас с мок-провайдером и `ai_invocations`.

**Критерии выхода:** `docker compose up` → api/db/redis здоровы; владелец создаётся provisioning-скриптом; `/auth/register` → `403 registration_disabled`; конкурентные AC ротации ①–⑧ зелёные; CI зелёный на всех коммитах; OpenAPI-артефакт воспроизводим; логи JSON с request_id без PII. (Прежний критерий «регистрация/вход в UI» снят — UI в Stage 1 нет.)

## Stage 2 — Resume Intelligence + Career Profile

**Цель:** UJ-1 полностью: резюме → подтверждённые факты → профиль с hard filters.

Объём:

- Перенесено из Stage 1 (решение Q-1): frontend-каркас приложения (роутинг, auth-флоу с single-flight refresh и Web Locks, shadcn, i18n ru/en); `llm`-каркас (LLMClient-мок, маскирование, `ai_invocations`); MinIO в compose — при появлении файловых задач.
- Загрузка файлов (S3, приватность, лимиты), статусы парсинга.
- Пайплайн Profile Analyzer ([AI_DESIGN §3](AI_DESIGN.md)): детерминированное извлечение текста, LLM-извлечение фактов, evidence binding, нормализация навыков (seed-справочник).
- UI обзора/подтверждения фактов; ручное добавление; редактирование с версионированием (superseded).
- `career_profile` CRUD + hard filters (валидация схем), активация профиля.
- LLM-каркас: маршрутизация ролей, Langfuse-интеграция (fail-open), cost tracking; rule-based экстрактор для демо/eval без ключей; реальный LLM-провайдер — отдельный шаг после ADR-022 и чек-листа SECURITY §8 (решение Q-4 плана Stage 2).
- **Evaluation:** датасет `resume_extraction` (первые ≥ 10 резюме), harness (`make eval`), baseline зафиксирован; кассеты для интеграционных тестов.

**Критерии выхода:** на своём резюме — факты с цитатами, подтверждение, профиль активен; метрики extraction на датасете ≥ базовых порогов-гипотез (иначе — итерация промптов до выхода с этапа).

## Stage 3 — Job Pipeline (sources → normalization → dedup)

**Цель:** вакансии собираются, нормализуются, дедуплицируются, верифицируются; лента вакансий в UI.

Объём:

- `job_sourcing`: реестр источников, Source Adapter contract, rate limiting (Redis), health.
- Адаптеры первой волны ([INTEGRATIONS §2](INTEGRATIONS.md)): Arbeitnow, Remotive → затем Adzuna, HN Algolia (Algolia API). ATS-борды — после проверки ToS.
- `job_normalization` (posting upsert, нормализация полей, структурирование описания), `job_dedup` (exact fingerprint, merge rules, job_versions).
- `job_discovery`: job_searches + планировщик (Celery beat), ручные запуски, search_runs; recheck/verification.
- API: /jobs, /jobs/{id}, /versions, /sources, /job-searches; UI ленты вакансий.
- **Evaluation:** датасеты `job_normalization`, `job_dedup`.

**Критерии выхода:** ≥ 2 источника стабильно опрашиваются по расписанию без блокировок; дубликаты схлопываются; изменение описания вакансии видно в версиях.

## Stage 4 — Job Matching

**Цель:** объяснимые матчи с hard filters и skill gaps (UJ-3).

Объём:

- Эмбеддинги вакансий (job_embeddings, HNSW), гибридный retrieval (FTS+RRF), job_analyzer (разбор требований, кэш).
- Движок скора: hard filters → компоненты → final_score; explanation-рендер; skill gaps.
- API /matches + решения пользователя; события `facts.changed` → пересчёт матчей.
- **Evaluation:** датасеты `job_retrieval`, `job_matching` (разметка владельцем), baseline; сбор human agreement начинается с первого дня использования.

**Критерии выхода:** на живых вакансиях матчи правдоподобны; нарушенные hard filters не появляются в выдаче; объяснения указывают fact_ids; метрики retrieval/matching зафиксированы.

## Stage 5 — Application Copilot

**Цель:** UJ-4 полностью: LangGraph workflow от анализа вакансии до одобренных материалов.

Объём:

- LangGraph граф ([AI_DESIGN §6](AI_DESIGN.md)) с PostgresSaver; copilot_runs; interrupt/resume API; отмена/перезапуск.
- Генераторы (resume/cover letter/answers), fact_checker, версии документов, ревью-UI с diff, регенерация по фидбеку.
- Экспорт md/docx (pdf — опция); событие materials_ready.
- Приложения-минимум: создание application, статусы draft→materials_ready.
- **Evaluation:** датасеты `generation`, `prompt_injection`; LLM-judge калибровка на ≥ 50 кейсов.

**Критерии выхода:** полный цикл на реальной вакансии; workflow переживает рестарт и суточное ожидание ответа; unsupported claims rate на датасете ≤ порога; ни один документ не одобряется без пройденного fact check.

## Stage 6 — Applications Funnel + Notifications (Telegram)

**Цель:** UJ-5, UJ-6: воронка, статусы, напоминания, Telegram.

Объём:

- Статусы applications (полный автомат), история переходов, воронка/статистика, follow-up напоминания.
- Telegram-бот: линкинг кодом, уведомления (сильные матчи, вопросы копайлота, материалы готовы, напоминания), настройки каналов; in-app список.
- Дайджесты (ежедневно/еженедельно), quiet hours.
- Верификация свежести: полный цикл recheck + статусы closed/stale в UI.

**Критерии выхода:** уведомления доходят и настраиваются; воронка отражает реальность; напоминания создаются по правилам.

## Stage 7 — Evaluation & Hardening

**Цель:** качество под контролем, система устойчива.

Объём:

- Полная CI-карта гейтов ([EVALUATION §7](EVALUATION.md)): eval.yml на PR с изменениями AI, nightly полные сюиты, e2e Playwright.
- Cost-дашборды по ai_invocations; бюджеты и алерты по превышению.
- RLS включение (`CP_DB_RLS_ENABLED`), retention-задачи (§DATABASE 6), бэкапы + restore-рунбук.
- Нагрузочная прикидка (листинги, ingestion), тюнинг индексов/HNSW по измерениям.
- Similarity-dedup (флаг) — если решено включать.

**Критерии выхода:** regression-гейты блокируют деградацию метрик; восстановление из бэкапа протестировано; расходы видны и в бюджете-гипотезе.

## Stage 8 — SaaS-readiness (отложено, архитектурно готово)

- Мульти-пользовательский онбординг, email-верификация, OAuth, 2FA.
- Subscription & Usage: активация квот (usage_records уже пишутся), платёжный провайдер.
- i18n полный (все тексты через словари, перевод en/ru), локализация генерации.
- Публичный деплой (облако), мониторинг/алерты (Sentry/Prometheus), runbook'и, SOC-подобные процессы — по необходимости.
- Расширение источников: решение по hh.ru платному доступу, ATS-борды per-company, новые площадки с официальными API.

---

## Правила перехода между этапами

1. Этап закрыт, когда выполнены **критерии выхода**, а не когда «почти готово».
2. Любой AI-функционал входит в этап вместе со своим evaluation-набором и baseline (см. [EVALUATION.md](EVALUATION.md) §1).
3. Изменения архитектурных решений — только через новый ADR в [DECISIONS.md](DECISIONS.md).
4. Горизонтальные улучшения (рефакторинг, зависимости) — внутри этапов, отдельными PR.

## Основные риски плана

| Риск этапа | Митигция |
|---|---|
| S2: качество extraction ниже порога | итерации промптов/моделей по harness; деградация UX не допускается (факты без evidence отбрасываются всегда) |
| S3: блокировка/изменение API источников | изоляция адаптеров, health, быстрое отключение источника флагом |
| S4: метрики retrieval неудовлетворительны | тюнинг RRF/весов, включение reranker (флаг), расширение датасета |
| S5: latency/cost генерации выше бюджета | маршрутизация моделей, кэширование job_analyzer, лимиты run |
| S6: Telegram-спам | дайджесты, quiet hours, per-type подписки |
