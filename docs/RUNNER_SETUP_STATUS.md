# Рабочий self-hosted CI/CD — 25 октября 2026

**CI/CD работает.** PR #76 подготовил VM и инструменты; PR #77 подключил
изолированный deploy по SSH-ключу. Релиз `b5d9ee4` прошёл CI на `vendora-ci-01`
и автоматически развёрнут через `vendora-deploy-01`.

[Успешный CI и production deployment](https://github.com/reidjJava/vendora/actions/runs/39958721640),
[PR #77](https://github.com/reidjJava/vendora/pull/77),
[успешная проверка мониторинга](https://github.com/reidjJava/vendora/actions/runs/39956953510).
`VENDORA_DEPLOY_ENABLED=true`; оба runners Online.

## Ресурсы и запуск

Хост — Windows ПК владельца, Ryzen 7 5800X, 32 ГБ RAM, VirtualBox 7.2.6.
Платные ресурсы не создавались, production VPS не используется для CI.
Существующая VM `windows12` не изменялась.

| VM | ОС | CPU / RAM / диск | SSH только с Windows-хоста |
| --- | --- | --- | --- |
| `vendora-ci-01` | Ubuntu 24.04 x64 | 1 / 8 ГБ / 60 ГБ | `127.0.0.1:22441` |
| `vendora-deploy-01` | Ubuntu 24.04 x64 | 1 / 2 ГБ / 16 ГБ | `127.0.0.1:22442` |

ОС, диски и NAT-сети независимы; общих папок, clipboard, drag-and-drop и USB нет.
На CI установлены Python 3.12, Docker/Compose, Node 24 LTS, npm и Chromium.
На deploy — Git, SSH и rsync. Actions Runner 2.338.1 проверен по SHA-256.

Службы `actions.runner.reidjJava-vendora.vendora-ci-01.service` и
`actions.runner.reidjJava-vendora.vendora-deploy-01.service` active/enabled,
`User=actions`, `Restart=always`, `KillMode=control-group`. Обновления runner
включены. Docker group есть только у CI; deploy не имеет sudo/Docker.

ПК и VM должны оставаться включёнными для работы Actions. Автосон Windows от
сети отключён в существующей схеме питания; настройка не менялась. Автозапуск VM
при входе в Windows не создавался: systemd запускает runner при загрузке гостя.
На CI VM с 4, затем с 2 vCPU наблюдались зависания загрузки до запуска runner.
Текущая конфигурация — 1 vCPU; 25 октября проверены три последовательных холодных
старта после штатного ACPI-выключения, каждый с новым boot ID, рабочими SSH,
runner и Docker. Выключение выполнялось только после проверки отсутствия
Runner.Worker и остановки свободной службы runner. Production/deploy VM не
перезапускалась. Windows Hyper-V, VBS и защитные настройки не менялись.
Связь сбоя с SMP/Hyper-V/NEM не доказана; 1 vCPU — проверенная рабочая конфигурация,
а не установленная первопричина. Не возвращайте больше vCPU без отдельного
проверочного прогона. Полные PR и main проверки #95 на 1 vCPU прошли:
1303 Python/PostgreSQL и 182 Chromium; Python-набор занял 238 и 230 секунд.
Если jobs ждут, сначала проверить состояние VM и runner Online.
Команды запуска/проверки: [deploy/runners](../deploy/runners/README.md).

## Изоляция доступа

Production identity хранится только в `/home/actions/.ssh/vendora-deploy`
на deploy VM. Права ключа и pinned host file — 600, каталога — 700, владелец
`actions`. Windows ACL диска deploy VM ограничен владельцем, SYSTEM и
Administrators. Bootstrap key ограничен владельцем и системными администраторами.

Ключ добавлен в root authorized_keys после отдельного разрешения владельца с
`restrict`: forwarding и PTY выключены; это не ограничивает список root-команд.
SSH проверяет host key, использует BatchMode/IdentitiesOnly и только public key.
Приватный ключ не копировался в CI, Git checkout или GitHub secrets.

Устаревшие repository secrets `VENDORA_DEPLOY_PASSWORD` и
`VENDORA_DEPLOY_KNOWN_HOSTS` удалены после проверки нового SSH-доступа.
Перед подключением CI подтверждено отсутствие repository secrets. Registration
токены передавались только на stdin, долгоживущий GitHub credential оставался
в штатном хранилище Windows. Секреты не сохранены в коде или логах.

PR job допускает только тот же репозиторий и OWNER/MEMBER/COLLABORATOR;
fork jobs не включались. Checkout не сохраняет credentials. Репозиторий остаётся
приватным на GitHub Free: branch protection недоступна по API, environment
production без protection rules. Тариф и видимость не менялись. Доверие к людям
с правом записи остаётся частью модели безопасности постоянных runners.

## Подтверждённые проверки

- В GitHub прошли Ruff lint и форматирование 164 Python-файлов, shell/Compose/
  dashboard/JavaScript проверки, **177 Chromium-тестов** и **1163 Python-теста
  с PostgreSQL 18** (230 секунд). Ни один тест не пропущен.
- CI и deploy назначены разным VM с правильными метками. Старые никогда не
  запускавшиеся workflows отменены; выполнявшиеся deployment jobs не отменялись.
- У каждого тестового запуска свой Compose project, свободный localhost-порт
  и временный venv. Cleanup удаляет только свой проект/тома/venv. Проверена
  независимость параллельного PostgreSQL-проекта и отсутствие остатков после CI.
- Journald ограничен; на CI включён ежедневный timer удаления старого build
  cache, dangling images и diagnostics. Он не удаляет Docker volumes.
- Мониторинг Mini App прошёл как GitHub workflow на `vendora-ci-01`.
  Расписание в workflow сохранено: каждые 6 часов.

## Production после deployment

Существующий `remote-deploy.sh` проверил диск, создал резервную копию,
последовательно собрал три образа и только затем обновил сервисы.
[Лог deployment](https://github.com/reidjJava/vendora/actions/runs/39958721640/job/120433926512).

Бэкап: `/opt/vendora/data/backups/20261023-131452-4SzyFZpq/`.
`database.dump` — 489645 байт, `pg_restore --list` выполнен успешно;
`config.env` совпадает с production `.env`. Backup содержит секреты и остаётся
приватным. База не откатывалась и не восстанавливалась из старого снимка.

Контрольная сумма `.env` до/после одинакова, права root:0600;
`INVENTORY_KEY` не менялся. Сохранён исходный том `vendora_postgres-data`,
созданный 15 октября; PostgreSQL продолжил работать без пересоздания тома.
Счётчики до/после одинаковы: shops 2, products 17, orders 35, stock 25,
bonus_deliveries 6, finance_sale_costs 40.

Четыре контейнера работают, PostgreSQL и Mini App healthy; Playerok worker один.
Публичная проверка HTML, CSS, 25 JS-модулей и `/healthz` прошла после обновления.
После очистки сборки свободно около 10 ГБ диска. Реальные покупки, поднятия и
выдачи для тестирования CI/CD не выполнялись.

## Grafana

Файлы observability доставлены на VPS, Compose overlay и dashboard проверены.
Дополнительно полный стек запущен и проверен во временном CI-проекте:
Grafana требует аутентификацию, источники и dashboard загружены, три targets
Prometheus healthy, диагностический stdout CI прошёл через Alloy в Loki.
Обнаруженный неверный флаг Prometheus исправлен на `--no-web.enable-lifecycle`.
Контейнеры и тома временного проекта удалены; production-логи туда не подключались.

В PR #79 startup дополнен RAM-защитой, проверенной на шести сценариях,
включая текущий VPS. Доставка только ops/docs/test-изменений теперь сохраняет
работающие контейнеры; изменения приложения проходят полный деплой с бэкапом.

На production Grafana/Loki/Alloy/Prometheus/node-exporter **не запускались**: сумма memory limits
1376 МиБ превышает всю RAM VPS (955 МиБ), запаса для приложения недостаточно.
Поступление реальных логов в Loki не подтверждено.

В конфигурации Grafana требует пароль, anonymous login выключен, порт только на
loopback; Loki хранит 72 часа, Prometheus — 3 дня/256 МБ, container logs — два
файла по 5 МБ. Следующий безопасный вариант — отдельный monitoring-хост с
приватным каналом ingest и SSH tunnel/VPN для Grafana либо согласованное
увеличение ресурсов VPS. Дополнительные ресурсы и смена тарифа не выполнялись.
