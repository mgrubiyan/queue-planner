# Развёртывание на сервере

Инструкция для сервера с Linux, Docker (с плагином compose) и обратным
прокси Caddy, который выпускает HTTPS-сертификаты. Caddy работает
в отдельном compose-проекте и подключён к общей Docker-сети `web`.

Схема:

```
браузер --HTTPS--> Caddy (80/443) --HTTP, сеть web--> queue-planner:8000
                                                      (gunicorn, 4 потока)
                                                           |
                                                     том data: queue.db
```

Портов наружу у приложения нет: к нему можно попасть только через Caddy.

## Первый запуск

1. Клонировать репозиторий в `/opt/queue`. Репозиторий приватный, поэтому
   на сервере создаётся отдельный SSH-ключ, который добавляется в GitHub
   как deploy key только для чтения (Settings → Deploy keys):

   ```bash
   ssh-keygen -t ed25519 -N "" -f ~/.ssh/queue_deploy -C queue-deploy
   # содержимое ~/.ssh/queue_deploy.pub -> GitHub, Deploy keys (read-only)
   GIT_SSH_COMMAND="ssh -i ~/.ssh/queue_deploy -o IdentitiesOnly=yes" \
     git clone git@github.com:<владелец>/<репозиторий>.git /opt/queue
   cd /opt/queue
   git config core.sshCommand "ssh -i ~/.ssh/queue_deploy -o IdentitiesOnly=yes"
   ```

2. Создать файл с секретным ключом Flask (подписывает сессии и CSRF-токены).
   Он хранится только на сервере и не попадает в git:

   ```bash
   umask 077
   echo "SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')" \
     > deploy/.env
   ```

3. Собрать образ и запустить:

   ```bash
   docker compose -f deploy/compose.yml up -d --build
   docker compose -f deploy/compose.yml ps     # статус healthy
   ```

   База данных SQLite создаётся автоматически в томе `queue_data`.

4. Добавить сайт в `Caddyfile` и перезагрузить Caddy:

   ```
   <домен> {
   	import common
   	reverse_proxy queue-planner:8000
   }
   ```

   ```bash
   docker exec caddy caddy validate --config /etc/caddy/Caddyfile
   docker exec caddy caddy reload --config /etc/caddy/Caddyfile
   ```

   DNS-запись домена должна указывать на сервер заранее, иначе Caddy
   не получит сертификат Let's Encrypt.

## Обновление

```bash
/opt/queue/deploy/deploy.sh
```

Скрипт забирает свежий код из `main`, пересобирает образ и перезапускает
контейнер. Данные в томе сохраняются.

Обычно запускать его вручную не нужно: после каждого push в `main`
GitHub Actions прогоняет тесты и, если они прошли, запускает этот скрипт
по SSH (задача `deploy` в `.github/workflows/tests.yml`), а затем
проверяет, что сайт отвечает. Повторить деплой можно кнопкой
«Run workflow» на вкладке Actions.

Для этого в GitHub заведены секреты репозитория:

- `DEPLOY_SSH_KEY` — отдельный закрытый ключ только для деплоя;
- `DEPLOY_KNOWN_HOSTS` — ключи сервера (`ssh-keyscan`, сверенные
  с уже известными), чтобы соединение нельзя было подменить.

Открытая часть ключа записана в `~deploy/.ssh/authorized_keys`
с ограничением — по нему можно только запустить этот скрипт:

```
command="/opt/queue/deploy/deploy.sh",no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty ssh-ed25519 AAAA… queue-planner-ci-deploy
```

## Ограничения нагрузки

Сайт открыт всем, поэтому:

- изменяющие запросы ограничены по IP: 30 в минуту, подбор расписания —
  5 в минуту (Flask-Limiter), сверх лимита — ответ 429;
- у каждого браузера свои сценарии (номер владельца в подписанной cookie
  сессии, поэтому `SECRET_KEY` должен быть постоянным): чужие открываются
  только по ссылке и только для просмотра и копирования;
- на сервере хранится не больше 1000 сценариев, у одного браузера — не
  больше 50 (`MAX_SCENARIOS` и `MAX_OWN_SCENARIOS` в `.env`);
- подбор расписания для больших сценариев выполняется по меньшему числу
  прогонов, чтобы не занимать процессор надолго;
- контейнер ограничен одним ядром и 600 МБ памяти.

## Резервная копия базы

```bash
docker compose -f deploy/compose.yml exec app \
  python -c "import sqlite3; s=sqlite3.connect('instance/queue.db'); d=sqlite3.connect('/tmp/backup.db'); s.backup(d)"
docker compose -f deploy/compose.yml cp app:/tmp/backup.db ./queue-backup.db
```
