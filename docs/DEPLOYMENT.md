# CI/CD Vendora (GitHub Actions → SSH → Docker Compose)

**Self-hosted runners:** Workflow теперь запускает CI на `vendora-ci`,
а деплой на отдельном `vendora-deploy`. Установка, регистрация и требования
к выделенным машинам — в [SELF_HOSTED_RUNNERS.md](SELF_HOSTED_RUNNERS.md).
**Не устанавливайте CI runner на боевой VPS** с PostgreSQL и реальными
продажами: сборки и код PR требуют привилегий Docker.
До регистрации runners задания могут оставаться в очереди. Если GitHub
блокирует все Actions из-за проблем с оплатой, self-hosted runner
не гарантирует снятие ограничения — проверьте Billing & licensing.

При push в `main` GitHub Actions запускает Ruff и pytest c отдельной PostgreSQL 18.
Если тесты успешны и включён флаг деплоя, Actions передаёт файлы в `/opt/vendora`
и выполняет `deploy/remote-deploy.sh` на сервере.

**Деплой выключен по умолчанию.** Для включения нужна переменная
`VENDORA_DEPLOY_ENABLED=true`. Обновление сохраняет существующий `.env`,
`data/`, Compose volume и резервные копии.

## 1. Подготовьте сервер (один раз)

Убедитесь, что SSH доступен снаружи и порт открыт в firewall. На сервере от root:

```bash
apt-get update
apt-get install -y rsync ca-certificates python3 openssh-server
systemctl enable --now ssh
# Установите Docker Engine и Docker Compose plugin по документации Docker.
docker --version
docker compose version
```

Для выбранного режима **root + пароль** используется существующая учётная
запись `root`. Отдельного пользователя создавать не требуется. Пароль SSH
хранится исключительно в GitHub Actions Secret `VENDORA_DEPLOY_PASSWORD`
и не добавляется в код или историю команд.

Проверьте возможность входа с вашего компьютера:
`ssh root@176.12.68.37`. Убедитесь, что на сервере установлены Docker
Engine и Compose plugin (команды `docker --version` и
`docker compose version`). Создайте каталог:

```bash
install -d -m 700 -o root -g root /opt/vendora
```

Вход root по паролю даёт полные права на сервер. По возможности ограничьте
доступ к SSH через firewall, настройте защиту от перебора и включите
обязательное подтверждение для GitHub environment `production`.
Старый пароль root был передан в чат; рекомендуется сменить его до
развёртывания. Workflow намеренно проверяет подлинность SSH-сервера через
`VENDORA_DEPLOY_KNOWN_HOSTS`.

### Первый `.env`

Только для **нового** магазина, которому не требуется перенос прежних данных:

```bash
python3 - <<'PYBOOT'
import base64
import secrets
from pathlib import Path

path = Path('/opt/vendora/.env')
if path.exists():
    raise SystemExit('Refusing to overwrite an existing .env')
lines = [
    'POSTGRES_PASSWORD=' + secrets.token_hex(24),
    'POSTGRES_APP_PASSWORD=' + secrets.token_hex(24),
    'INVENTORY_KEY=' + base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
    'TELEGRAM_BOT_TOKEN=',
    'TELEGRAM_ADMIN_IDS=',
    'REGISTRATION_OPEN=false',
]
path.write_text('\n'.join(lines) + '\n')
path.chmod(0o600)
PYBOOT
nano /opt/vendora/.env
chown root:root /opt/vendora/.env
chmod 600 /opt/vendora/.env
```

Укажите в файле токен Telegram и свой числовой Telegram ID.
**Никогда не генерируйте новый `INVENTORY_KEY` поверх существующей базы**:
для работающей установки перенесите оригинальный `.env` и том PostgreSQL.
Если на сервере уже работает другой экземпляр бота (Docker или Python),
перед запуском нового остановите старый. Скрипт ожидает Compose project
`vendora`, путь `/opt/vendora`, volume `vendora_postgres-data`.
При другой существующей конфигурации сначала вручную мигрируйте данные и
проверьте резервную копию.

## 2. GitHub Secrets и Variables

Откройте **Repository → Settings → Secrets and variables → Actions**.

Вкладка **Secrets**:

| Name | Значение |
|---|---|
| `VENDORA_DEPLOY_PASSWORD` | Действующий пароль SSH пользователя `root` (рекомендуется заменить раскрытый пароль) |
| `VENDORA_DEPLOY_KNOWN_HOSTS` | Проверенная строка SSH host key сервера (формат OpenSSH known_hosts) |

Получите реальный отпечаток на сервере:

```bash
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

Локально запросите публичный host key через
`ssh-keyscan -t ed25519 -p 22 SERVER_IP`, проверьте совпадение отпечатка
с сервером и **только после этого** сохраните строку в secret.
Для нестандартного порта OpenSSH использует в known_hosts запись
`[SERVER_IP]:PORT ssh-ed25519 ...`. Не отключайте проверку host key.

Вкладка **Variables**:

| Name | Значение |
|---|---|
| `VENDORA_DEPLOY_HOST` | IP-адрес сервера |
| `VENDORA_DEPLOY_USER` | `root` |
| `VENDORA_DEPLOY_PORT` | `22` или фактический SSH-порт |
| `VENDORA_DEPLOY_ENABLED` | `true`, только после проверки SSH, Docker и `.env` |

В **Settings → Environments** создайте environment `production`;
включите Required reviewers, если доступно, для подтверждения релиза.

### Если Telegram API недоступен с сервера

Если `curl -4 --connect-timeout 10 https://api.telegram.org` возвращает timeout,
можно использовать отдельный прокси **только** для Telegram-модуля.
В уже существующий `/opt/vendora/.env` добавьте:

```dotenv
TELEGRAM_PROXY=socks5://user:password@proxy-host:1080
```

Поддерживаются `socks5://` и `http://`. Для прокси без логина/пароля:
`TELEGRAM_PROXY=socks5://proxy-host:1080`.
Специальные символы в логине/пароле нужно URL-кодировать. Используйте
прокси, которому доверяете: через него проходит трафик к Telegram API.
Не отправляйте адрес прокси с паролем в чат или GitHub.
`TELEGRAM_PROXY` не влияет на Playerok/PostgreSQL.

После включения прокси и успешного обновления кода перезапустите только
Telegram-модуль:

```bash
cd /opt/vendora
docker compose -p vendora up -d --no-deps --force-recreate telegram
docker compose -p vendora logs --tail 70 telegram
```

Сначала выполните `docker compose version` и убедитесь, что образ Telegram
пересобран с поддержкой прокси (GitHub Actions делает это автоматически).
Если прокси недоступен, Telegram останется недоступен; наличие настройки
само по себе не гарантирует соединение.

## 3. Деплой и восстановление

1. PR проходит CI (Ruff, pytest). После merge в `main` запускается повторная проверка.
2. Отдельный deploy runner подключается как `root` по ключу, который хранится только в deploy VM, и проверяет закреплённый host key. Workflow явно разрешает запуск серверного скрипта от `root`. Production password в GitHub secrets не используется.
3. Rsync обновляет исходники, **не удаляя** `.env`, `data/` и `backups/`.
4. Скрипт сохраняет `data/backups/<timestamp>/database.dump` и `config.env`
   до изменения Docker-контейнеров (если PostgreSQL уже работает).
5. Docker собирает три образа последовательно, чтобы ограничить нагрузку на VPS с 1 ГБ RAM. Работающие сервисы останавливаются только после сборки и проверки диска.
6. Проверяются четыре контейнера, Mini App `/healthz` и отсутствие второго Playerok worker; реальные выдачи для проверки CI/CD не выполняются.

Изменения только документации, тестов, workflows и выключенного observability
обновляют файлы без пересборки и перезапуска приложения. Публичная проверка
Mini App выполняется после любой доставки. Изменения приложения, зависимостей,
основного Compose/Dockerfile и неизвестных путей требуют полного обновления.
Ручной `workflow_dispatch` и недоступная история Git также всегда выбирают
полный деплой с бэкапом.

Посмотреть состояние на сервере:

```bash
cd /opt/vendora
docker compose -p vendora ps
docker compose -p vendora logs --tail 100 telegram playerok
```

`config.env` содержит секреты. Храните бэкапы с ограниченным доступом,
включая отдельную защищённую копию вне сервера. **Скрипт не удаляет старые
бэкапы:** контролируйте свободное место.

После релиза проверьте статус магазина в Telegram, healthcheck и очередь заказов.
При ошибках миграций откат одного кода может быть недостаточен — используйте
инструкцию `docs/OPERATIONS.md` и сверяйте фактически выданные заказы перед
восстановлением базы.

**Никогда не коммитьте** пароль сервера, `.env`, Telegram token или
`INVENTORY_KEY`. Отдельный ключ deploy хранится вне checkout в приватном каталоге
`/home/actions/.ssh/` deploy VM; CI VM и GitHub repository secrets к нему доступа
не получают. См. [инструкцию runner](SELF_HOSTED_RUNNERS.md).
