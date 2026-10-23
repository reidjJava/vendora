# Self-hosted GitHub Actions runners — Vendora

Фактический результат последней настройки и невыполненные критерии:
[RUNNER_SETUP_STATUS.md](RUNNER_SETUP_STATUS.md).

Для двух локальных VM на Windows с VirtualBox доступны проверяемые инструменты
в [deploy/runners](../deploy/runners/README.md). Две VM на одном доверенном
рабочем компьютере имеют отдельные ОС, диски и сети; CI и deploy не размещаются
в одной гостевой ОС или на production VPS. ПК должен быть включён для выполнения
заданий. Наличие готовых VM само по себе не означает, что runners зарегистрированы
или что CI/CD уже работает.

GitHub Actions в приватном репозитории раньше использовал GitHub-hosted
`ubuntu-latest`. После достижения лимита GitHub-hosted minutes эти job'ы
не стартуют. Workflow теперь использует **две разные машины**:

| Job | Метка runner | Доступы | Ресурсы (ориентир) |
| --- | --- | --- | --- |
| Проверки PR, main и расписания Mini App | `vendora-ci` | Docker для одноразовой PostgreSQL, Python, Node/Chromium. **Без** секретов деплоя | Linux x64, 4 vCPU, 8 GB RAM, 50–60 GB SSD |
| Развёртывание при push в main | `vendora-deploy` | Только SSH/rsync до продакшен-сервера; отдельный ключ внутри deploy VM | Отдельная Linux x64 VM, 1–2 vCPU, 2 GB RAM, 10 GB SSD |

**Это две изолированные VM, не два runner в одной гостевой ОС.**
Ни один из них не должен работать на продакшен VPS Vendora, особенно
на существующем сервере с небольшим диском. CI исполняет код PR,
включая тесты, и получает права администратора хоста через Docker.
Не устанавливайте CI runner на сервер с реальными магазинами,
базой, токенами или резервными копиями. Отдельный deploy runner
не должен принимать PR-задания.

**Важно про биллинг:** GitHub не списывает минуты GitHub-hosted VM
за self-hosted runner (проверяйте действующие тарифные правила).
Однако сообщение о неуспешном платеже может означать
**блокировку GitHub Actions на уровне аккаунта**, включая собственные runners.
Переключение workflow само по себе **не гарантирует** снятие такого
ограничения: если задания всё ещё отклоняются до выдачи runner,
проверьте Billing & licensing и обратитесь в GitHub Support.
Ожидающие задания не выполнятся, пока подходящие runners не будут онлайн.

## 1. Подготовка изолированных машин

Для каждого runner нужна **отдельная VM**, Ubuntu 24.04 LTS x64
или совместимая актуальная версия Debian. Создайте пользователя
`actions` без административных привилегий:

```bash
sudo useradd --create-home --shell /bin/bash actions
sudo apt-get update
sudo apt-get install -y git curl ca-certificates
```

**CI-машина `vendora-ci`:** установите Docker Engine и
Docker Compose plugin по официальной инструкции Docker, Node.js LTS
(с командами `node`, `npm`, `npx`) и убедитесь, что доступны
`timeout`, `python3`, `bash`.

После установки Docker дайте Docker-доступ пользователю runner
**только на отдельной CI-машине**:

```bash
sudo usermod -aG docker actions
sudo -iu actions
docker info
docker compose version
node --version
npm --version
```

Выход из нового логина и повторный вход могут потребоваться для
применения членства в группе docker.
Один раз установите системные зависимости Playwright **администратором**:

```bash
sudo npx --yes playwright@1.56.1 install-deps chromium
```

Сам Chromium затем устанавливается в job `npx playwright install chromium`
**без sudo**. `actions/setup-python@v5` скачивает Python 3.12
в runner toolcache; выделите место для toolcache, npm и Docker images.
В `deploy/observability` нет требований для CI runner;
Compose-конфигурация Grafana валидируется без запуска её контейнеров.

**Deploy-машина `vendora-deploy`:** нужны Git, SSH, rsync и Python 3
для выбора способа обновления и публичной проверки Mini App. Docker и Node
на этой VM не требуются:

```bash
sudo apt-get update
sudo apt-get install -y git ca-certificates openssh-client rsync python3
```

Проверьте исходящее HTTPS-подключение к GitHub на обеих машинах
и SSH на порт продакшен-сервера **только с deploy-машины**.
Не копируйте `.env`, `INVENTORY_KEY`, Telegram token и
резервные копии Vendora на runners.

## 2. Зарегистрировать runners в GitHub

Откройте [Settings → Actions → Runners](https://github.com/reidjJava/vendora/settings/actions/runners)
→ **New self-hosted runner** → Linux → x64.

На **CI-машине**:

1. От пользователя `actions` создайте каталог
   `~/actions-runner` и перейдите в него.
2. Выполните *точные команды* скачивания/проверки архива runner,
   показанные GitHub в разделе Download.
3. В команде конфигурации, которую покажет GitHub, дополнительно
   укажите `--name vendora-ci-01 --labels vendora-ci --unattended`.
   Указывается одноразовый **registration token** из интерфейса GitHub.
4. **Никогда не отправляйте registration token в чат, issue или лог.**
5. Выйдите из сессии `actions`, установите службу и запустите её
   от имени `actions`:

   ```bash
   cd /home/actions/actions-runner
   sudo ./svc.sh install actions
   sudo ./svc.sh start
   sudo ./svc.sh status
   ```

На **отдельной deploy-машине** повторите процесс с меткой
`vendora-deploy` и именем `vendora-deploy-01`, но не
добавляйте пользователя в группу Docker.

Проверьте, что в GitHub оба runner показаны как **Online**,
и каждый имеет набор меток `self-hosted`, `linux`, `x64` и
соответствующую `vendora-ci` / `vendora-deploy`.

Не назначайте одному runner обе кастомные метки.
Для остановки/отладки используйте `sudo ./svc.sh status|stop|start`
на соответствующем хосте.

## 3. Контроль доступа и секреты

- Репозиторий **приватный**. Не разрешайте выполнять workflow
  из PR незнакомых участников. Job тестов дополнительно
  **пропускает PR из форков**.
- Защитите `main` (review перед merge; нельзя разрешать
  недоверенным PR переписывать workflow). Ограничьте права записи.
- Environment `production` должен требовать подтверждения
  релиза, когда это доступно. Production SSH identity хранится **только**
  на deploy VM в `~actions/.ssh/vendora-deploy` (владелец `actions`, режим 600),
  pinned host key — в `~actions/.ssh/vendora-known-hosts` (600), каталог — 700.
  Ключ не попадает в GitHub secrets, CI VM или checkout.
  Добавление публичного ключа в production требует разрешения владельца.
- После проверки нового ключа удалите устаревшие repository secrets
  `VENDORA_DEPLOY_PASSWORD` и `VENDORA_DEPLOY_KNOWN_HOSTS` с разрешения владельца.
  Пока production password доступен CI через repository secrets, CI не включать.
- Repository-level secrets доступны workflow репозитория; название job или
  `environment: production` само по себе не изолирует такие секреты от CI.
  Перед регистрацией постоянного CI runner нужно проверить разделение доступа.
  На GitHub Free защита приватной ветки и private environment secrets не
  гарантируются. Если владелец не разрешил менять доступы/секреты, оставьте
  runners неподключёнными и выполняйте только изолированную локальную проверку.
- Рабочий GitHub Actions workflow по-прежнему использует
  **проверенный SSH host key**, rsync и
  `deploy/remote-deploy.sh`. Не отключайте StrictHostKeyChecking.
  `BatchMode` и `IdentitiesOnly` исключают интерактивный пароль и другие SSH keys.
  Для публичного ключа используется `restrict` (нет forwarding и PTY);
  это не ограничивает список команд и не уменьшает права удалённого пользователя.
- Не запускайте self-hosted runner от root. Docker group
  фактически равнозначна root — потому нужна отдельная CI VM.
- Периодически обновляйте OS, runner, Docker, Node, пакеты
  безопасности. Постоянные runners **не являются одноразовыми**;
  при компрометации пересоздайте машину, а не только сервис.
- Следите за диском runner. Каждый запуск получает Compose project вида
  `vendora-ci-RUN_ID-RUN_ATTEMPT`; cleanup удаляет только его контейнеры и тома.
  Временный Python venv удаляется после job, pip/npm/Chromium caches сохраняются
  на выделенном CI runner для следующих запусков.
  На *выделенной* CI VM можно отдельно очищать устаревший build
  cache по регламенту, но нельзя запускать `docker system prune -a`
  на продакшен VPS.

## 4. Проверка после регистрации

Перейдите в GitHub → Actions → **Vendora CI/CD** →
**Run workflow** на ветке main (либо создайте обычный PR с тестом).
GitHub должен отправить `Lint and tests` на `vendora-ci-01`.

Автоматическое развёртывание запускается **только** из main,
после успешного CI, при переменной
`VENDORA_DEPLOY_ENABLED=true` и после разрешения environment
`production`. Job `Deploy to production` должен быть
назначен **только** `vendora-deploy-01`.
Отдельный `Vendora Mini App availability` работает
раз в 6 часов на `vendora-ci`.

Если job в состоянии `Queued`, проверьте точные метки runner,
его Online-состояние и ограничения GitHub Billing.
Если job падает на `Verify self-hosted CI prerequisites`,
не хватает Docker, Compose или Node. Если установка Chromium
падает на shared libraries — повторите `install-deps`
на CI VM. Если deploy не стартует — проверьте доступ environment,
готовность отдельного deploy-runner и переменную
`VENDORA_DEPLOY_ENABLED`.

**Не запускайте продакшен-деплой, пока GitHub вновь не сможет
распределять job'ы и оба runner не будут Online.**
