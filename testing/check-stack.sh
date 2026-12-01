#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/.."
suite=${1:-}
if [[ ! "$suite" =~ ^[a-z]+$ || ! -f "testing/$suite/compose.yml" ]]; then
  echo "Укажите имя каталога с набором тестов из testing/." >&2
  exit 2
fi
project="flower-check-$suite-$(date +%s)-$$"
export REPORT_DIR="$PWD/reports/$project"
export SOURCE_REVISION="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
export CHECK_UID="$(id -u)" CHECK_GID="$(id -g)"
mkdir -p "$REPORT_DIR"
compose=(docker compose -p "$project" -f testing/stack.yml -f "testing/$suite/compose.yml")
cleanup() {
  result=$?
  if [[ $result != 0 ]]; then
    "${compose[@]}" logs --no-color > "$REPORT_DIR/stack.log" || true
  fi
  "${compose[@]}" down -v --rmi local --remove-orphans || true
  echo "Отчёт: $REPORT_DIR"
}
{
  echo "Source: $SOURCE_REVISION"
  uname -sm
  docker compose version
  docker info --format 'Docker {{.ServerVersion}}, {{.NCPU}} CPU, {{.MemTotal}} bytes RAM'
} > "$REPORT_DIR/environment.txt"
trap cleanup EXIT
"${compose[@]}" run --rm --build check
