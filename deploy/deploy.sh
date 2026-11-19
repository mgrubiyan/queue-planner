#!/usr/bin/env bash
# Обновление приложения на сервере: свежий код из main и пересборка образа.
# Запуск на сервере: /opt/queue/deploy/deploy.sh
set -euo pipefail

cd "$(dirname "$0")/.."
git pull --ff-only
docker compose -f deploy/compose.yml up -d --build
docker image prune -f >/dev/null
docker compose -f deploy/compose.yml ps
