#!/usr/bin/env bash
# Обновление приложения на сервере: свежий код из main и пересборка образа.
# Запуск на сервере: /opt/queue/deploy/deploy.sh
# Его же запускает GitHub Actions после тестов (см. deploy/README.md).
set -euo pipefail

cd "$(dirname "$0")/.."
# Два деплоя одновременно (вручную и из CI) ждут друг друга.
exec 9>/tmp/queue-deploy.lock
flock 9
git pull --ff-only
docker compose -f deploy/compose.yml up -d --build
docker image prune -f >/dev/null
docker compose -f deploy/compose.yml ps
