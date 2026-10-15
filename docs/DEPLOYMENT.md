# CI/CD Vendora (GitHub Actions → SSH → Docker Compose)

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
apt-get install -y rsync ca-certificates python3
# Установите Docker Engine и Docker Compose plugin по документации Docker.
docker --version
docker compose version
id vendora || useradd -m -s /bin/bash vendora
usermod -aG docker vendora
install -d -m 700 -o vendora -g vendora /home/vendora/.ssh
install -d -m 750 -o vendora -g vendora /opt/vendora
```

На своём компьютере создайте **отдельную** пару SSH-ключей:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/vendora_github -C vendora-github
```

Добавьте одну строку из `vendora_github.pub` в
`/home/vendora/.ssh/authorized_keys` на сервере и выставьте:

```bash
chown -R vendora:vendora /home/vendora/.ssh
chmod 700 /home/vendora/.ssh
chmod 600 /home/vendora/.ssh/authorized_keys
```

Проверьте вход по ключу: `ssh -i ~/.ssh/vendora_github vendora@SERVER_IP`.

**Замечание:** группа `docker` фактически даёт привилегии root. Используйте
для деплоя отдельного пользователя и отдельный SSH-ключ, настройте защиту
environment `production`.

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
chown vendora:vendora /opt/vendora/.env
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
| `VENDORA_DEPLOY_PRIVATE_KEY` | Содержимое **приватного** ключа `vendora_github`, не файла `.pub` |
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
| `VENDORA_DEPLOY_USER` | `vendora` |
| `VENDORA_DEPLOY_PORT` | `22` или фактический SSH-порт |
| `VENDORA_DEPLOY_ENABLED` | `true`, только после проверки SSH, Docker и `.env` |

В **Settings → Environments** создайте environment `production`;
при необходимости включите Required reviewers для подтверждения релиза.

## 3. Деплой и восстановление

1. PR проходит CI (Ruff, pytest). После merge в `main` запускается повторная проверка.
2. SSH подключается с выделенным ключом и проверенным host key.
3. Rsync обновляет исходники, **не удаляя** `.env`, `data/` и `backups/`.
4. Скрипт сохраняет `data/backups/<timestamp>/database.dump` и `config.env`
   до изменения Docker-контейнеров (если PostgreSQL уже работает).
5. Docker собирает новые образы и последовательно перезапускает сервисы.
6. Проверяется состояние трёх контейнеров; это ещё не проверка реальной выдачи.

Посмотреть состояние на сервере:

```bash
cd /opt/vendora
docker compose -p vendora ps
docker compose -p vendora logs --tail 100 telegram playerok
```

`config.env` содержит секреты. Храните бэкапы с ограниченным доступом,
включая отдельную защищённую копию вне сервера. **Скрипт не удаляет старые
бэкапы:** контролируйте свободное место.

После релиза проверьте статус магазина в Telegram и контрольную покупку.
При ошибках миграций откат одного кода может быть недостаточен — используйте
инструкцию `docs/OPERATIONS.md` и сверяйте фактически выданные заказы перед
восстановлением базы.

**Никогда не коммитьте** пароль сервера, `.env`, Telegram token или
`INVENTORY_KEY`. SSH-пароль root GitHub Actions не использует.
