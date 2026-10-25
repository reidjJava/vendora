# Приёмка надёжности автовыдачи — 25 октября 2026

Исходный аудит: [#68](https://github.com/reidjJava/vendora/issues/68).
Матрица отделяет проверку протокола восстановления от наблюдений реального Playerok.
Тестовая PostgreSQL одноразовая; production DATABASE_URL в тестах не использовалась.

## Критические сценарии

| Требование | Регрессионные доказательства | Результат и граница |
| --- | --- | --- |
| Таймаут до принятия сообщения | `tests/test_fulfillment.py::test_timeout_before_send_requires_explicit_retry_same_account`; `tests/test_fulfillment_faults_postgres.py` | Исходный резерв сохраняется; неизвестная отправка автоматически не повторяется. HTTP-сбой управляемый |
| Потеря ответа после принятия | `test_timeout_after_successful_send_reconciles_without_resending`, `test_ambiguous_messages_do_not_confirm_delivery_or_trigger_resend` в `tests/test_fulfillment.py` | Сверка точного текста и baseline; неоднозначность останавливает выдачу |
| Пауза, PENDING, спор, сбой SENT | `test_unknown_send_checkpoint_survives_order_state_changes`, `test_confirmed_message_is_never_resent_after_order_state_changes`, `test_mark_sent_failure_never_resends_credentials` | Durable checkpoint и receipt переживают смену отображаемого состояния |
| Аварийное завершение | `tests/test_fulfillment_crash_postgres.py` | 23 настоящих subprocess hard-exit на SQL/HTTP/receipt/частях/статусах; удалённый журнал синтетический |
| Многосообщенческая выдача | `tests/test_delivery_parts.py`; crash-набор | План сохраняется до отправки, receipt отдельный для части, одинаковые тексты различаются baseline |
| Два независимых воркера | `tests/test_delivery_sessions_postgres.py` | Независимые PostgreSQL-пулы/session locks, manual/auto, отмена; SQL-транзакции не охватывают HTTP |
| Отмена, возврат, повторный PAID | `tests/test_fulfillment_isolation_postgres.py`; `test_refund_after_delivery_refreshes_market_status_without_reissuing` | Потенциально раскрытый резерв не возвращается в свободный склад |
| Исторические сделки и простой | `test_purchase_made_while_worker_is_off_is_delivered_once_after_restart`, `test_status_sync_does_not_import_historical_or_foreign_sales`; `tests/test_sales_history.py` | Новая PAID обрабатывается; исторические/чужие завершённые не становятся новой выдачей |
| Изоляция магазинов | `tests/test_fulfillment_isolation_postgres.py`; `tests/test_security.py` | Настоящая FORCE RLS от роли без BYPASSRLS/SUPERUSER; изоляция ciphertext и финансовых строк |
| Остановка и фоновые задачи | `tests/test_fulfillment_stop.py` | Drain начатой отправки/receipt до отмены parent job и закрытия клиента |
| Ошибки сети и базы | `tests/test_fulfillment_faults_postgres.py`; `tests/test_fulfillment_stress.py` | 429/500/502/503/неполные ответы управляемые; SQL lock wait и terminate_backend настоящие |

Последний выпущенный набор: [main CI/CD #40182598010](https://github.com/reidjJava/vendora/actions/runs/40182598010),
1303 Python/PostgreSQL и 182 Chromium, Ruff и GitGuardian PR #95 успешны.

## Mini App и реальный Playerok

- По разрешению оператора использована переписка ElysiumStore1 с macroson.
  Отправлены только 25 строк `VENDORA QA 20261025-P01`…`P25`, с интервалом
  более трёх секунд; все получили разные подтверждённые message ID.
- Чистое открытие загрузило 24 сообщения; прокрутка вверх — 48, затем 49.
  Все ID уникальны, все 25 подтверждённых тестовых отправок найдены.
- Один ответ macroson появился при автоматическом опросе: 50 уникальных ID,
  прежние 49 сохранились, scrollTop остался 0. Исходящие помечены магазином,
  новый входящий — macroson. Это реальные три страницы и реальное входящее.
- По уточнению оператора для проверки цепочки статусов использована существующая
  покупка macroson у ElysiumStore1. Реальные системные события: PAID 16 октября
  в 02:22 МСК, передача и подтверждение покупателем в 02:24; текущий Playerok
  CONFIRMED. В Vendora та же покупка от 02:22 — delivered/CONFIRMED с причиной
  «Импортировано из истории Playerok; повторная выдача не требуется», без нового
  резерва, delivery payload/receipt и кнопок process/retry. Это проверка настоящих
  статусов, их отображения и безопасного импорта, а не новая выдача Vendora.
- В macroson созданы только две явно тестовые held/PENDING карточки 0 ₽:
  без резерва и с синтетическим резервом, без chat ID/claim/receipt/привязки лота.
  Их наличие не считается покупкой или выдачей Playerok.
- Все состояния queued/sending/uncertain/held/paused/sent/delivered проверены
  Chromium-набором `order recovery shows all local states…`; ручной повтор
  требует явной сверки и подтверждения. Live проверены обе held-карточки,
  существующие SENT/CONFIRMED и отдельное отображение статуса/состояния выдачи.
- #94 устранил ложное утверждение о резерве в подсказке held/paused;
  #95 — ложное «Нет сообщений» при отсутствии превью. Исправления доставлены,
  опубликованные versioned JS совпали с main; новая сессия Mini App проверена.

## Результат сверки старого проблемного заказа

По отдельному разрешению прочитана сделка ElysiumStore1 от 22 октября, 18:51 МСК.
Playerok показывает SENT; Vendora — held, исходный резерв и данные сохранены,
receipt отсутствует. В доступной истории три сообщения; полного точного совпадения
с сохранённым текстом нет. Штатные данные товара Playerok сами по себе не доказывают
отправку этого текста. Реквизиты, buyer/chat ID и содержимое переписки в отчёт не входят.

Сверка не дала оснований ни подтверждать receipt, ни повторять выдачу.
Заказ, checkpoint, резерв и статус не изменялись. Безопасный исход — сохранить
изоляцию и ручную остановку. Бизнес-решение о внешней выдаче требует отдельного
подтверждения владельца; технический аудит не должен создавать фиктивный receipt.

## Нагрузка, метрики и эксплуатация

- #91: настоящая PostgreSQL, 32 магазина, 64 заказа и 10000 дополнительных
  зашифрованных складских единиц. Ограниченные завершение/остановка, изоляция
  receipt/резервов/себестоимости и повторный tick без новых отправок проверены.
  Удалённая сторона синтетическая; live throughput Playerok не измерялся.
- Grafana читает реальные vendora_health из Loki. Проверены unknown count/age,
  paid without delivery, источники и выполнение LogQL. Пустая выборка не равна нулю.
- После отдельного разрешения один обычный process синтетической карточки
  `vendora-ui-test-v1-empty` завершился без изменения отображаемого заказа,
  без резерва/данных/времени попытки/receipt. В Loki наблюдалось `deferred=1`,
  p95 обработки магазина 2 — 717 мкс. Один образец подтверждает сбор/запрос/единицы,
  а не производительность реальной выдачи. Сверки и их длительности покрыты
  `tests/test_fulfillment_metrics.py`; отсутствие live recheck-событий не скрывается.
- CI VM с 1 vCPU прошла три штатных холодных старта с рабочими SSH/runner/Docker.
  Увеличение CPU возвращать без проверки нельзя; первопричина прежних зависаний
  не доказана. См. `docs/RUNNER_SETUP_STATUS.md`.
- После каждого релиза проверены main CI, последовательный deploy и внешний
  HTML/CSS/25 JS/health. Backup-каталог проверяется при deploy; restore rehearsal
  этим не заявляется. Migration033 и ограничение отката описаны в runbook.

## Границы live-приёмки

Новая реальная смена PAID → SENT → CONFIRMED и задержка статуса в этой приёмке
не создавались: оператор выбрал существующую завершённую покупку, описанную выше.
Время между её системными событиями не является замером задержки опроса или
распространения статуса в API. Реальные платные покупки, возвраты и отправка
товарных реквизитов для тестов не выполнялись. Сетевые ошибки площадки и
задержки статусов воспроизводились управляемым транспортом, а не искусственной
перегрузкой production Playerok. Абсолютная внешняя exactly-once гарантия не заявляется.
