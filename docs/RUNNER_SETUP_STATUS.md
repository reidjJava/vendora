# Состояние настройки CI/CD — 23 октября 2026

**Оба runner Online, первый CI успешно выполнен в GitHub.** CD временно выключен
до слияния и проверки новой схемы. Первый production deployment ещё не выполнен.

После отдельного разрешения владельца публичный ключ deploy VM добавлен в root
SSH-доступ с `restrict` (нет forwarding/PTY), key-only SSH и проверка host key
работают. Приватный ключ остаётся только в deploy VM. Устаревшие repository
secrets удалены, до регистрации проверено отсутствие production secrets в CI.
Оба runner 2.338.1 зарегистрированы, службы enabled/active, `User=actions`,
`Restart=always`. Старые никогда не запускавшиеся workflows отменены.

[Первый успешный CI](https://github.com/reidjJava/vendora/actions/runs/39954969209)
назначен `vendora-ci-01`; запуск мониторинга проверяется отдельно. Следующий шаг —
проверка последовательной сборки и production deployment через `vendora-deploy-01`.

Ниже сохранён архив подготовки до активации; его прежние состояния не являются
текущим Online-состоянием runners.

## Продолжение после PR #76

PR #76 объединён в main (`58bf2af`); созданный push-run
[39952467326](https://github.com/reidjJava/vendora/actions/runs/39952467326)
ожидает, зарегистрированных runners всё ещё 0.

По просьбе владельца восстановить деплой подготовлен переход на отдельный
SSH-ключ deploy VM: workflow не передаёт production secrets, transport требует
key-only SSH, pinned host key и файлы владельца `actions` с режимом 600.
Новый приватный ключ создан только внутри deploy VM, на сервер не установлен.
Автоматическая проверка отклонила добавление публичного root-ключа без
отдельного согласия. Запрошено разрешение на этот доступ, последующее удаление
устаревших repository secrets, регистрацию runners и управляемый запуск CD.

Новые shell/workflow проверки прошли. Тест transport с подставными SSH/rsync
без сети подтвердил обязательные SSH flags, сохранение `.env`/data/backups,
вызов существующего `remote-deploy.sh` и отказ при режиме ключа 644.
Никакой deployment или проверка нового SSH-доступа в production не выполнены.
Ниже — зафиксированные результаты подготовки и предшествующего аудита.

## Подготовленные ресурсы

Хост: Windows ПК владельца, Ryzen 7 5800X, 16 логических процессоров,
32 ГБ RAM. Использован уже установленный VirtualBox 7.2.6.
Существующая VM `windows12` не изменялась. Платные ресурсы не создавались.

| VM | ОС | CPU / RAM / диск | SSH только с хоста |
| --- | --- | --- | --- |
| `vendora-ci-01` | Ubuntu 24.04 x64 | 4 / 8 ГБ / 60 ГБ | `127.0.0.1:22441` |
| `vendora-deploy-01` | Ubuntu 24.04 x64 | 1 / 2 ГБ / 16 ГБ | `127.0.0.1:22442` |

ОС и диски независимы, сеть NAT; нет общих папок, clipboard, drag-and-drop и
проброса USB. Приватный bootstrap SSH key хранится только в игнорируемом
`data/runners/`, Windows ACL ограничен владельцем. Host keys закреплены по
локальным serial consoles, SSH использует строгую проверку.

На обеих VM установлен официальный Actions Runner **2.338.1** с проверкой
SHA-256. Проверено отсутствие `.runner`, `.credentials`, runner services,
production `.env` и production SSH key/password files. Пользователь `actions`
не root; в группе Docker состоит только на CI VM. На deploy VM у него нет
sudo/Docker. На CI настроены ограничение journald и ежедневная очистка старого
неиспользуемого build cache, dangling images и diagnostics, без удаления томов.

CI: Python 3.12, Docker Engine/Compose plugin, Node 24 LTS, npm, Chromium и
системные библиотеки Playwright. Deploy: Git, SSH, rsync, sshpass.
После установки на дисках было свободно около 52 ГБ и 12 ГБ соответственно.
После успешных проверок обе VM штатно выключены, чтобы освободить 10 ГБ RAM
Windows-хоста. Их диски и конфигурация сохранены.

Команды создания, установки, ручной проверки, запуска и остановки VM:
[deploy/runners/README.md](../deploy/runners/README.md).
Автозапуск VM при входе в Windows не настроен. Службы runner будут созданы
только при отдельно разрешённой регистрации.

## Изменения в предлагаемом PR

- Постоянный CI runner принимает только PR из этого репозитория от
  OWNER/MEMBER/COLLABORATOR; credentials checkout не сохраняются.
- Разные Compose project и свободные localhost-порты для каждого запуска,
  cleanup только собственного проекта, отдельный временный Python venv.
- Проверка PostgreSQL ждёт TCP-сервер после завершения init scripts, а не
  временный Unix-socket сервер entrypoint.
- Проверки shell/Compose/dashboard/JavaScript; ограничение параллельных
  браузерных файлов и исправление виртуального времени браузерных тестов.
  Тест изоляции зависшего заказа больше не требует дисковых операций за 20 мс.
- Deploy transport сохраняет `.env`, `data`, `backups`, Docker volumes и
  вызывает существующий `remote-deploy.sh`. Host key проверяется строго;
  пароль по-прежнему должен поступать через разрешённое окружение job.
  Копии production пароля на VM и обхода проверки SSH нет.
- Мониторинг Mini App использует отдельную concurrency group.

## Проверки

Финальный `bash deploy/runners/validate.sh` завершился с кодом 0:
**1163 Python-теста с PostgreSQL 18 прошли за 239 секунд; 177 браузерных тестов
прошли за 100 секунд**, без пропусков и отмен. Actionlint, Ruff (163 файла),
bash syntax, Compose overlay, dashboard JSON и JavaScript syntax проверены
в CI VM. После завершения нет тестовых контейнеров и Docker volumes.
Локальная копия лога: игнорируемый `data/runners/validation-final.log`.
Отдельный тест PostgreSQL с `SELECT 1` подтвердил
независимый порт/project и удаление только своего контейнера, не затрагивая
одновременно работающий тестовый проект.

Публичная проверка `deploy/check_miniapp.py` прошла: HTML, CSS, 25 версионированных
JS modules и `/healthz`. Реальные покупки, продвижения и выдачи не выполнялись.

## GitHub — состояние сохранено

- Зарегистрированных runners: **0**, подходящие jobs находятся в `queued`.
- `VENDORA_DEPLOY_ENABLED=true` оставлен без изменений.
- Repository secrets `VENDORA_DEPLOY_PASSWORD` и
  `VENDORA_DEPLOY_KNOWN_HOSTS` не изменены и не удалены.
- Репозиторий приватный, GitHub Free. API branch protection ответил 403 с
  требованием сменить тариф или открыть репозиторий; `production` не имеет
  protection rules. Тариф и видимость не менялись.
- Успешного GitHub Actions run на новых VM пока нет. До регистрации невозможно
  подтвердить распределение jobs или снятие прежней Billing-блокировки.
  [Ожидающий main run](https://github.com/reidjJava/vendora/actions/runs/39944288643).

Repository-level production secrets доступны workflow репозитория; метка
runner и имя job не обеспечивают изоляцию. Поэтому CI не подключён к GitHub.
Для завершения нужен отдельно согласованный способ отделить deploy credentials
от CI и разрешение на регистрацию. До отдельного согласования изменений доступа
регистрация и перенос секретов не выполняются.
См. [модель доступа](SELF_HOSTED_RUNNERS.md#3-контроль-доступа-и-секреты) и
[ограничения environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments).

## Production и Grafana

VPS: 1 CPU, около 955 МиБ RAM, диск 15 ГБ, свободно около 10 ГБ.
SSH доступ проверен с закреплённым host key. В `/opt/vendora` нет `.git`.
Единственное изменение production — права `.env` исправлены с 0644 на
root:0600; содержимое и `INVENTORY_KEY` не менялись.

Контейнеры `playerok`, `telegram`, `miniapp`, `postgres` работают;
Mini App и PostgreSQL healthy. Playerok worker один. Контейнеры не
перезапускались, миграции и restore БД не выполнялись. Резервное копирование
перед новым deployment и сам deployment пока не проверены исполнением.

Grafana overlay проверен статически, но отсутствует на VPS и не запущен.
Сумма memory limits его пяти контейнеров — 1376 МиБ при общей RAM VPS 955 МиБ;
запас для приложения недостаточен. Поэтому поступление реальных логов в Loki
не подтверждено. Конфигурация выключает anonymous login, публикует Grafana
только на loopback, ограничивает Loki 72 часами, Prometheus — 3 днями/256 МБ,
container logs — 2 файлами по 5 МБ.

Безопасный следующий вариант: отдельная доверенная monitoring VM с выделенными
RAM/диском; Grafana доступна через SSH tunnel/VPN, ingest Loki — только через
закрытый канал с аутентификацией. Сначала согласовать ресурсы и сеть, настроить
retention и дисковые пороги, затем подключить read-only сбор реальных логов и
проверить очистку. Другой вариант — согласовать увеличение ресурсов VPS.
Ни аренда, ни смена тарифа, ни дополнительная monitoring VM не выполнялись.

## Невыполненные критерии

Оба runner Online, автоматические CI/CD и мониторинг по расписанию,
production deployment из новой схемы и реальные логи в Grafana **не подтверждены**.
Готовые VM и локальные проверки сохранены; для продолжения требуется решение
по изоляции доступов GitHub. Если после разрешённой регистрации GitHub вновь
отклонит jobs до назначения runner из-за Billing, исправлять ограничение
нужно в GitHub Billing/Support, а не обходить его инфраструктурой.
