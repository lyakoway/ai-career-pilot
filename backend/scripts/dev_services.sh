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
