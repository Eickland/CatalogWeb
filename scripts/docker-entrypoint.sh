#!/bin/sh
# Запуск CatalogWeb за reverse-proxy.
# ROOT_PATH=/catalog — сервис опубликован по пути на общем домене,
# ROOT_PATH пустой — отдельный домен/поддомен.
set -eu

set -- --host 0.0.0.0 --port 8090 --proxy-headers --forwarded-allow-ips '*'
if [ -n "${ROOT_PATH:-}" ]; then
    set -- "$@" --root-path "$ROOT_PATH"
fi

exec uvicorn app.main:app "$@"
