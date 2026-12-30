# CareerPilot AI — шорткаты разработки. Python-команды выполняются через uv в backend/.

DB_ADMIN_URL ?= postgresql://postgres:postgres@localhost:5432/careerpilot
CP_MIGRATIONS_DATABASE_URL ?= postgresql+asyncpg://cp_migrations:cp_migrations@localhost:5432/careerpilot

# Тестовое окружение (AGENTS.md: PG 5434; MinIO 9010/9011). Внешнее значение env приоритетнее.
export CP_TEST_DATABASE_URL ?= postgresql://postgres@127.0.0.1:5434/careerpilot_test

.PHONY: help install lock lint fmt type test check up down ps logs bootstrap migrate migrate-down provision-owner openapi storage-bootstrap testenv-init testenv-up testenv-down testenv-status eval

help: ## Показать список целей
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-16s %s\n", $$1, $$2}'

install: ## Установить зависимости (uv sync, включая dev)
	cd backend && uv sync

lock: ## Пересоздать uv.lock
	cd backend && uv lock

lint: ## ruff check + format --check
	cd backend && uv run ruff check . && uv run ruff format --check .

fmt: ## ruff format + autofix
	cd backend && uv run ruff format . && uv run ruff check --fix .

type: ## mypy (app, strict)
	cd backend && uv run mypy

test: ## pytest
	cd backend && uv run pytest

check: ## lint + type + test одним прогоном (нужны PG/MinIO для test)
	cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest

up: ## docker compose up -d (api/db/redis, с build)
	docker compose -f docker/docker-compose.yml up -d --build

down: ## docker compose down
	docker compose -f docker/docker-compose.yml down

ps: ## Статус сервисов compose
	docker compose -f docker/docker-compose.yml ps

logs: ## Логи сервисов compose (follow)
	docker compose -f docker/docker-compose.yml logs -f

openapi: ## Сгенерировать backend/openapi.json (детерминированно)
	cd backend && uv run python scripts/export_openapi.py openapi.json

storage-bootstrap: ## Создать bucket + SSE-S3 (идемпотентно; требует запущенного MinIO)
	cd backend && uv run python scripts/storage_bootstrap.py

testenv-init: ## Один раз: создать кластер PG 5434 + БД careerpilot_test, поднять сервисы
	bash backend/scripts/dev_services.sh init

testenv-up: ## Поднять СВОИ тестовые PG 5434 + MinIO 9010/9011 (чужие процессы не трогает)
	bash backend/scripts/dev_services.sh up

testenv-down: ## Остановить СВОИ тестовые PG + MinIO
	bash backend/scripts/dev_services.sh down

testenv-status: ## Статус тестовых сервисов
	bash backend/scripts/dev_services.sh status

eval: ## Extraction-eval: генерация фикстур + прогон всех режимов + baseline gate (детерминировано)
	cd backend && uv run python -m eval.generate_fixtures && uv run python -m eval.run_extract_eval --check-baseline

bootstrap: ## Накатить bootstrap.sql (роли cp_app/cp_migrations) на запущенный db
	psql "$(DB_ADMIN_URL)" -f backend/docker/db/bootstrap.sql

migrate: ## alembic upgrade head (под ролью cp_migrations)
	cd backend && CP_MIGRATIONS_DATABASE_URL=$(CP_MIGRATIONS_DATABASE_URL) uv run alembic upgrade head

migrate-down: ## alembic downgrade base (под ролью cp_migrations)
	cd backend && CP_MIGRATIONS_DATABASE_URL=$(CP_MIGRATIONS_DATABASE_URL) uv run alembic downgrade base

provision-owner: ## Создать владельца: make provision-owner EMAIL=... [PASSWORD=...]
	cd backend && uv run python scripts/provision_owner.py --email $(EMAIL) $(if $(PASSWORD),--password '$(PASSWORD)',)
