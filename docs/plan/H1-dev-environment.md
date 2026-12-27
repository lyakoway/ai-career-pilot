# H1 — dev-окружение: управляемые тестовые сервисы

- **Исполнитель:** GLM-5.3-flash. **Зависимости:** нет. **Коммитов:** 1.
- **Цель:** одна команда для старта/остановки **своих** тестовых сервисов
  (PostgreSQL 5434, MinIO 9010/9011) с защитой от случайной остановки чужих процессов.
- **Прочитать перед стартом:** [AGENTS.md](../../AGENTS.md),
  [README.md](../../README.md) (раздел «Интеграционные тесты без Docker»), `Makefile`.

## Почему

Сейчас старт тестового окружения — «знание в голове»: бинарники PG лежат в
`~/opt/pgsql/bin`, кластер в `backend/.testpg`, MinIO — brew-бинарий с данными в
`backend/.miniodata`. Каждый новый исполнитель заново изобретает команды и рискует
задеть чужие порты (5432, 5433, 8000 заняты другими проектами). Скрипт делает
конвенцию AGENTS.md исполняемой.

Все команды ниже **проверены на этой машине** (PG 16.9 EDB, MinIO RELEASE.2025-10-15).

## 1. Создать `backend/scripts/dev_services.sh`

Содержимое целиком (не «улучшать»):

```bash
#!/usr/bin/env bash
# Локальные тестовые сервисы проекта (AGENTS.md: PostgreSQL 5434, MinIO 9010/9011).
#
# Управляет ТОЛЬКО объектами этого проекта: кластер backend/.testpg, данные
# backend/.miniodata, pid-файл MinIO. Чужие процессы не трогает никогда:
# занятый порт = остановка с диагностикой (exit 1).
#
# Использование: bash scripts/dev_services.sh {init|up|down|status}
set -euo pipefail

BACKEND_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PG_BIN="${CP_PG_BIN:-$HOME/opt/pgsql/bin}"
PG_DATA="$BACKEND_DIR/.testpg"
PG_LOG="$BACKEND_DIR/.testpg.log"
PG_PORT="${CP_TEST_PG_PORT:-5434}"
TEST_DB="careerpilot_test"
MINIO_BIN="${CP_MINIO_BIN:-$(command -v minio 2>/dev/null || true)}"
MINIO_DATA="$BACKEND_DIR/.miniodata"
MINIO_PID_FILE="$MINIO_DATA/minio.pid"
MINIO_PORT="${CP_MINIO_PORT:-9010}"
MINIO_CONSOLE_PORT="${CP_MINIO_CONSOLE_PORT:-9011}"

port_owner() { lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null | head -n 1 || true; }

# refuse_if_foreign <порт> <наш pid|пусто>: чужой слушатель -> отказ
refuse_if_foreign() {
  local owner
  owner="$(port_owner "$1")"
  if [[ -n "$owner" && "$owner" != "$2" ]]; then
    echo "ПОРТ $1 ЗАНЯТ ЧУЖИМ ПРОЦЕССОМ (pid $owner):" \
      "$(ps -o command= -p "$owner" | cut -c1-90)" >&2
    echo "Не трогаю его (AGENTS.md). Задайте другой порт: CP_TEST_PG_PORT / CP_MINIO_PORT." >&2
    exit 1
  fi
}

pg_running() { [[ -x "$PG_BIN/pg_ctl" ]] && "$PG_BIN/pg_ctl" -D "$PG_DATA" status >/dev/null 2>&1; }

# фактический порт кластера: 4-я строка postmaster.pid (PG пишет его при старте)
pg_port_actual() { sed -n '4p' "$PG_DATA/postmaster.pid" 2>/dev/null || true; }

pg_up() {
  if ! [[ -x "$PG_BIN/pg_ctl" ]]; then
    echo "pg_ctl не найден: $PG_BIN (задайте CP_PG_BIN)" >&2
    exit 1
  fi
  if pg_running; then echo "postgres: уже запущен :$(pg_port_actual)"; return; fi
  refuse_if_foreign "$PG_PORT" ""
  "$PG_BIN/pg_ctl" -D "$PG_DATA" -l "$PG_LOG" \
    -o "-p $PG_PORT -c listen_addresses=127.0.0.1" -w start >/dev/null
  echo "postgres: запущен :$PG_PORT"
}

pg_down() {
  if pg_running; then
    "$PG_BIN/pg_ctl" -D "$PG_DATA" stop -m fast >/dev/null
    echo "postgres: остановлен"
  else
    echo "postgres: не запущен"
  fi
}

minio_up() {
  if [[ -z "$MINIO_BIN" ]]; then
    echo "minio не найден (brew install minio) или задайте CP_MINIO_BIN" >&2
    exit 1
  fi
  mkdir -p "$MINIO_DATA"
  if [[ -f "$MINIO_PID_FILE" ]] && kill -0 "$(cat "$MINIO_PID_FILE")" 2>/dev/null; then
    echo "minio: уже запущен :$MINIO_PORT"
    return
  fi
  refuse_if_foreign "$MINIO_PORT" ""
  refuse_if_foreign "$MINIO_CONSOLE_PORT" ""
  MINIO_ROOT_USER="${CP_MINIO_ROOT_USER:-minioadmin}" \
  MINIO_ROOT_PASSWORD="${CP_MINIO_ROOT_PASSWORD:-minioadmin}" \
    nohup "$MINIO_BIN" server "$MINIO_DATA" \
      --address "127.0.0.1:$MINIO_PORT" --console-address "127.0.0.1:$MINIO_CONSOLE_PORT" \
      >> "$MINIO_DATA/minio.log" 2>&1 &
  echo $! > "$MINIO_PID_FILE"
  for _ in $(seq 1 30); do
    curl -sf "http://127.0.0.1:$MINIO_PORT/minio/health/live" >/dev/null 2>&1 && break
    sleep 1
  done
  echo "minio: запущен :$MINIO_PORT (console :$MINIO_CONSOLE_PORT)"
}

minio_down() {
  if [[ -f "$MINIO_PID_FILE" ]]; then
    local pid
    pid="$(cat "$MINIO_PID_FILE")"
    # страховка: убиваем только если процесс — наш MinIO с нашими данными
    if kill -0 "$pid" 2>/dev/null && ps -o command= -p "$pid" | grep -q "$MINIO_DATA"; then
      kill "$pid"
      echo "minio: остановлен"
    fi
    rm -f "$MINIO_PID_FILE"
  else
    echo "minio: не запущен"
  fi
}

status() {
  if pg_running; then echo "postgres: RUNNING :$(pg_port_actual) (data: $PG_DATA)"; else echo "postgres: stopped"; fi
  if curl -sf "http://127.0.0.1:$MINIO_PORT/minio/health/live" >/dev/null 2>&1; then
    echo "minio:    RUNNING :$MINIO_PORT"
  else
    echo "minio:    stopped"
  fi
}

case "${1:-}" in
  init)
    if [[ ! -s "$PG_DATA/PG_VERSION" ]]; then
      "$PG_BIN/initdb" -D "$PG_DATA" -U postgres --auth=trust --encoding=UTF8 --locale=C >/dev/null
      echo "postgres: кластер создан ($PG_DATA)"
    fi
    pg_up
    if ! "$PG_BIN/psql" -h 127.0.0.1 -p "$PG_PORT" -U postgres -d postgres -tAc \
        "SELECT 1 FROM pg_database WHERE datname='$TEST_DB'" | grep -q 1; then
      "$PG_BIN/createdb" -h 127.0.0.1 -p "$PG_PORT" -U postgres "$TEST_DB"
      echo "postgres: создана БД $TEST_DB"
    fi
    minio_up
    ;;
  up) pg_up; minio_up ;;
  down) pg_down; minio_down ;;
  status) status ;;
  *) echo "usage: $0 {init|up|down|status}" >&2; exit 2 ;;
esac
```

`chmod +x backend/scripts/dev_services.sh`.

Замечания по скрипту (чтобы не «чинить» намеренное):
- `set -e` + `nohup ... &` корректны: фоновой процесс отсоединяется, вывод идёт в лог.
- `pg_ctl stop` действует только на кластер в `-D .testpg` — чужие PG не затрагивает.
- MinIO останавливается только по pid-файлу и только после сверки командной строки.

## 2. `Makefile` (корень репозитория)

а) Сразу после строк `CP_MIGRATIONS_DATABASE_URL ?= ...` добавить:

```make
# Тестовое окружение (AGENTS.md: PG 5434; MinIO 9010/9011). Внешнее значение env приоритетнее.
export CP_TEST_DATABASE_URL ?= postgresql://postgres@127.0.0.1:5434/careerpilot_test
```

б) В строку `.PHONY:` дописать `testenv-init testenv-up testenv-down testenv-status`.

в) После цели `storage-bootstrap` добавить цели:

```make
testenv-init: ## Один раз: создать кластер PG 5434 + БД careerpilot_test, поднять сервисы
	bash backend/scripts/dev_services.sh init

testenv-up: ## Поднять СВОИ тестовые PG 5434 + MinIO 9010/9011 (чужие процессы не трогает)
	bash backend/scripts/dev_services.sh up

testenv-down: ## Остановить СВОИ тестовые PG + MinIO
	bash backend/scripts/dev_services.sh down

testenv-status: ## Статус тестовых сервисов
	bash backend/scripts/dev_services.sh status
```

(В рецептах — табуляция, не пробелы.)

## 3. `README.md` (корень): заменить раздел про тесты

В разделе «Интеграционные тесты без Docker» заменить всё **от заголовка до конца раздела**
(до `## License`) на (внешний забор — четыре бэктика):

````markdown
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
````

В таблице «Команды разработки» после строки `make test` добавить строку:

```markdown
| `make testenv-up` / `down` / `status` | поднять / остановить / проверить СВОИ тестовые PG+MinIO (порты 5434, 9010) |
```

## 4. Проверка (выполнить по порядку)

```bash
bash -n backend/scripts/dev_services.sh          # синтаксис
make testenv-status                               # оба stopped (если запущены — сначала make testenv-down)
make testenv-up && make testenv-status            # postgres RUNNING :5434, minio RUNNING :9010
make testenv-up                                   # повтор идемпотентен: «уже запущен» ×2
make test                                         # ожидание: 168 passed, 1 skipped (после S2.3 — 226 passed, 2 skipped)
make testenv-down && make testenv-status          # оба stopped
lsof -nP -iTCP -sTCP:LISTEN | grep -E ':(5432|5433|8000) '   # чужие сервисы на месте (postgres ×2, python)
```

Отрицательный сценарий (защита чужих портов) — только при **остановленных** сервисах.
Скрипт обязан отказать и ничего не запустить:

```bash
make testenv-down
CP_TEST_PG_PORT=5433 bash backend/scripts/dev_services.sh up; echo "exit=$?"
# ожидание: «ПОРТ 5433 ЗАНЯТ ЧУЖИМ ПРОЦЕССОМ (pid …)», exit=1; testenv-status → оба stopped
make testenv-status
```

## 5. Тесты

Новых pytest-тестов нет (bash-скрипт проверяется командами §4). Существующий набор
не меняется: `168 passed, 1 skipped` (если патч S2.3 уже применён — `226 passed, 2 skipped`).

## Критерий готовности

- [ ] `make testenv-up/down/status` работают, идемпотентны, чужие порты не трогают.
- [ ] `make test` без ручного `export CP_TEST_DATABASE_URL` даёт `168 passed, 1 skipped`
      (если патч S2.3 уже применён — `226 passed, 2 skipped`).
- [ ] README и `make help` показывают новые цели.
- [ ] lint/mypy зелёные (код Python не менялся).
- [ ] Отчёт по шаблону (README §8) и **стоп** — коммит только по команде владельца.

Предложение коммита: `chore(backend): managed local test services (PG 5434, MinIO 9010) — dev_services.sh, make testenv-*`
