import asyncio
import json
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import UTC, datetime
from time import monotonic
from weakref import WeakValueDictionary

from PlayerokAPI.exceptions import NetworkError, NotFoundError, RateLimitError, ServerError

from ..async_store import asynchronous
from ..concurrency import ReadWriteLock
from ..contracts import WorkerUnavailable
from ..delivery import KINDS, delivery_parts
from ..domain import Marketplace, Sale, utcnow
from ..store import Store
from .autoreplies import AutoReplyRuntime
from .bonus_parts import send_bonus_parts
from .fulfillment_metrics import observe_fulfillment, reconcile_ids
from .fulfillment_parts import send_delivery_parts
from .republication import republish_after_sales

log = logging.getLogger(__name__)

SNAPSHOT_FRESH_SECONDS = 30
SNAPSHOT_RETRY_SECONDS = 5
SNAPSHOT_MAX_STALE_SECONDS = 300
FINANCE_RECONCILE_TIMEOUT = 20
FINANCE_DEAL_TIMEOUT = 5
# Keep slow Playerok deals from occupying every worker indefinitely.
ORDER_PROCESS_WORKERS = 4
ORDER_PROCESS_TIMEOUT_SECONDS = 120


def _snapshot_response(data, *, cached=False, stale=False, age=0):
    return {**deepcopy(data), "cached": cached, "stale": stale, "age_seconds": max(0, int(age))}


class ShopService(AutoReplyRuntime):
    def __init__(self, store: Store, marketplace: Marketplace):
        self.store, self.marketplace = (asynchronous(store), marketplace)
        self.lock = asyncio.Lock()
        # Share locks only for the same chat; weak refs drop inactive chat locks.
        self._chat_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self.promotion_lock = asyncio.Lock()
        self.control_lock = ReadWriteLock()
        self.message_lock = asyncio.Lock()
        self.bonus_lock = asyncio.Lock()
        self.finance_lock = asyncio.Lock()
        self.finance_reconcile_lock = asyncio.Lock()
        self._snapshot_locks = {key: asyncio.Lock() for key in ("all", "balance", "rating")}
        self._snapshots = {}
        self._snapshot_retry_at = {}
        self.last_poll = "Ещё не было"
        self.last_error = ""
        self.active = True

    def _chat_lock(self, chat_id: str) -> asyncio.Lock:
        lock = self._chat_locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._chat_locks[chat_id] = lock
        return lock

    async def save_health(self):
        await self.store.setting("worker:last_poll", self.last_poll)
        await self.store.setting("worker:last_error", self.last_error)

    async def account_snapshot(self, section="all") -> dict:
        if section not in self._snapshot_locks:
            raise ValueError("Неизвестный раздел профиля")
        async with self._snapshot_locks[section]:
            now = monotonic()
            cached = self._snapshots.get(section)
            if cached:
                data, fetched_at, ttl = cached
                if now - fetched_at < ttl:
                    return _snapshot_response(data, cached=True, age=now - fetched_at)
                if (
                    now < self._snapshot_retry_at.get(section, 0)
                    and now - fetched_at < SNAPSHOT_MAX_STALE_SECONDS
                ):
                    return _snapshot_response(data, cached=True, stale=True, age=now - fetched_at)
            if now < self._snapshot_retry_at.get(section, 0):
                raise WorkerUnavailable(
                    "Playerok временно недоступен. Повторите через несколько секунд."
                )
            try:
                # Keep the legacy no-argument contract for other Marketplace adapters.
                data = await (
                    self.marketplace.seller_account_snapshot()
                    if section == "all"
                    else self.marketplace.seller_account_snapshot(section=section)
                )
            except (TimeoutError, OSError, NetworkError, ServerError, RateLimitError) as exc:
                log.warning(
                    "Account snapshot unavailable section=%s error=%s", section, type(exc).__name__
                )
                self._snapshot_retry_at[section] = monotonic() + SNAPSHOT_RETRY_SECONDS
                if cached and monotonic() - cached[1] < SNAPSHOT_MAX_STALE_SECONDS:
                    return _snapshot_response(
                        cached[0], cached=True, stale=True, age=monotonic() - cached[1]
                    )
                raise
            except Exception:
                # Auth, identity and programming errors must not be hidden by old funds.
                self._snapshots.clear()
                self._snapshot_retry_at.clear()
                raise
            balance = data.get("balance", {})
            unavailable = (
                section == "balance"
                and all(balance.get(key) is None for key in ("total", "available"))
            ) or (section == "rating" and data.get("rating") is None)
            if (
                unavailable
                and cached
                and cached[2] == SNAPSHOT_FRESH_SECONDS
                and monotonic() - cached[1] < SNAPSHOT_MAX_STALE_SECONDS
            ):
                self._snapshot_retry_at[section] = monotonic() + SNAPSHOT_RETRY_SECONDS
                return _snapshot_response(
                    cached[0], cached=True, stale=True, age=monotonic() - cached[1]
                )
            complete = (
                section == "rating"
                or all(balance.get(key) is not None for key in ("total", "available"))
            ) and (section == "balance" or data.get("rating") is not None)
            self._snapshots[section] = (
                deepcopy(data),
                monotonic(),
                SNAPSHOT_FRESH_SECONDS if complete else SNAPSHOT_RETRY_SECONDS,
            )
            self._snapshot_retry_at.pop(section, None)
            return _snapshot_response(data)

    async def finance_maintenance_tick(self) -> None:
        """Refresh evidence and reconcile sales even if wallet history is unavailable."""
        try:
            async with asyncio.timeout(FINANCE_DEAL_TIMEOUT):
                await self.finance_sync_wallet_page()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # A failed history endpoint must not block explicit deal/transaction reads.
            log.warning(
                "Finance wallet page deferred shop_id=%s reason=%s",
                self.store.store_id,
                type(exc).__name__,
            )
        refresh = getattr(self.marketplace, "finance_transaction", None)
        if refresh is not None:
            transaction_id = await self.store.finance_wallet_next_refresh_candidate()
            if transaction_id:
                try:
                    async with asyncio.timeout(FINANCE_DEAL_TIMEOUT), self.finance_lock:
                        evidence = await refresh(transaction_id)
                        if evidence.get("id") != transaction_id:
                            raise ValueError("Playerok вернул другую транзакцию.")
                        await self.store.finance_wallet_refresh_transaction(evidence)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.warning(
                        "Finance transaction refresh deferred reason=%s", type(exc).__name__
                    )
        await self.finance_reconcile_pending(limit=3)

    async def finance_sync_wallet_page(self) -> dict:
        """Explicit one-page import of evidence; never alter settlement accounting."""
        async with self.finance_lock:
            if not self.active:
                raise ValueError("Магазин отключён.")
            state = await self.store.finance_wallet_state()
            cursor = state["checkpoint"]
            response = await self.finance_transactions(cursor or None)
            result = await self.store.finance_wallet_ingest_page(
                response["transactions"], cursor, response["next_cursor"]
            )
            return result

    async def finance_reconcile_deal(self, deal_id: str) -> dict:
        """Link a local order only if Playerok directly confirms the same transaction."""
        async with self.finance_lock:
            if not self.active:
                raise ValueError("Магазин отключён.")
            order = await self.store.order(deal_id)
            if not order:
                raise ValueError("Сделка не найдена в этом магазине.")
            evidence = await self.marketplace.finance_verified_deal_transaction(deal_id)
            if evidence.get("deal_id") != deal_id or evidence["item_id"] != order["item_id"]:
                raise ValueError("Привязка лота сделки отличается от сохранённой.")
            transaction_id = evidence["transaction_id"]
            refresh = getattr(self.marketplace, "finance_transaction", None)
            if refresh is not None:
                transaction = await refresh(transaction_id)
                if (
                    transaction.get("id") != transaction_id
                    or transaction.get("operation") != "SELL"
                    or transaction.get("direction") != "IN"
                ):
                    raise ValueError("Playerok не подтвердил транзакцию продажи.")
                await self.store.finance_wallet_refresh_transaction(transaction)
            return await self.store.finance_wallet_match(
                deal_id,
                transaction_id,
                deal_status=evidence.get("deal_status"),
                deal_completed_at=evidence.get("deal_completed_at"),
            )

    async def finance_reconcile_pending(self, *, limit=10):
        """Verify a bounded batch of explicit deal→transaction references, without delivery I/O."""
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("Проверьте лимит автоматической сверки.")
        async with self.finance_reconcile_lock:
            if not self.active:
                raise ValueError("Магазин отключён.")
            deadline = monotonic() + FINANCE_RECONCILE_TIMEOUT
            seen = set()
            matched = failed = 0
            while len(seen) < limit and monotonic() < deadline:
                candidate = await self.store.finance_wallet_next_match_candidate()
                if not candidate or candidate in seen:
                    break
                seen.add(candidate)
                try:
                    async with asyncio.timeout(min(FINANCE_DEAL_TIMEOUT, deadline - monotonic())):
                        await self.finance_reconcile_deal(candidate)
                except Exception as exc:
                    failed += 1
                    log.warning(
                        "Finance reconciliation deferred shop_id=%s error=%s",
                        self.store.store_id,
                        type(exc).__name__,
                    )
                else:
                    matched += 1
            remaining = await self.store.finance_wallet_pending_count()
            return {
                "checked": len(seen),
                "matched": matched,
                "failed": failed,
                "remaining": remaining,
            }

    async def finance_transactions(self, cursor: str | None = None) -> dict:
        """Explicit read-only finance request, separate from order polling."""
        if not self.active:
            raise ValueError("Магазин отключён.")
        return await self.marketplace.finance_transactions(cursor)

    async def seller_reviews(self, cursor: str | None = None) -> dict:
        return await self.marketplace.seller_reviews(cursor=cursor)

    async def check_connection(self) -> str:
        name = await self.marketplace.check_connection()
        self.last_error = ""
        await self.save_health()
        return name

    async def chats(self, cursor=None):
        data = await self.marketplace.conversations(cursor=cursor)
        states = await self.store.reply_chat_states([chat["id"] for chat in data["chats"]])
        for chat in data["chats"]:
            chat["automation"] = states[chat["id"]]
        return data

    async def chat_history(self, target, cursor=None):
        data = await self.marketplace.conversation(target, cursor=cursor)
        data["chat"]["automation"] = await self.store.reply_chat(target)
        annotations = await self.store.reply_annotations(
            target, [message["id"] for message in data["messages"]]
        )
        for message in data["messages"]:
            if message["id"] in annotations:
                message["automation_rule"] = annotations[message["id"]]
        return data

    async def reply(self, target, text, images=None):
        async with self._chat_lock(target):
            # Pause before the network call: even an unknown manual send takes precedence.
            await self.store.reply_manual(target)
            if images is None:
                result = await self.marketplace.reply(target, text)
            else:
                result = await self.marketplace.reply(target, text, images=images)
            result["chat_automation"] = await self.store.reply_chat(target)
            return result

    async def chat_deal(self, target, deal_id):
        return await self.marketplace.chat_deal(target, deal_id)

    async def chat_deal_action(self, target, deal_id, action, *, actor=0, **options):
        async with self._chat_lock(target):
            await self.store.check_chat_change(target)
            await self.store.audit(actor, "chat.deal." + action, deal_id)
            result = await self.marketplace.chat_deal_action(target, deal_id, action, **options)
            if await self.store.order(deal_id):
                if action == "refund":
                    await self.store.state(deal_id, "cancelled", "Возврат выполнен в чате")
                elif action == "sent":
                    await self.store.state(deal_id, "held", "Передача подтверждена вручную в чате")
            return result

    async def read_chat(self, target):
        return await self.marketplace.read_conversation(target)

    async def discontinue(
        self, listing_id: int, actor: int, *, start: Callable[[], Awaitable[None]] | None = None
    ):
        async with self.promotion_lock:
            if start:
                await start()
            if not self.active:
                raise ValueError("Магазин отключён")
            listing = await self.store.listing(listing_id)
            await self.store.change_listing(listing_id, enabled=False, actor=actor)
            await self.marketplace.discontinue(listing["item_id"])

    async def tick(self):
        # A failed bulk scan must not starve already known paid orders. Each
        # pending order is verified again by its own authenticated deal read.
        scan_error = None
        try:
            sales = await self.marketplace.sales()
        except (NetworkError, ServerError, TimeoutError, ConnectionError) as exc:
            scan_error = exc
            sales = []
            log.warning(
                "Playerok sales scan failed shop_id=%s error=%s; checking pending orders",
                self.store.store_id,
                type(exc).__name__,
            )
        await self.store.sync_market_statuses(sales)
        history_candidates = set(await self.store.import_sales_history(sales))
        for sale in sales:
            if sale.id not in history_candidates or not sale.wallet_transaction:
                continue
            evidence = sale.wallet_transaction
            if (
                evidence.get("operation") != "SELL"
                or evidence.get("direction") != "IN"
                or evidence.get("item_id") != sale.item_id
            ):
                continue
            try:
                # The authenticated deal list explicitly links this seller's deal/transaction.
                await self.store.finance_wallet_refresh_transaction(evidence)
                await self.store.finance_wallet_match(
                    sale.id,
                    evidence["id"],
                    deal_status=sale.status,
                    deal_completed_at=sale.completed_at or None,
                )
            except Exception as exc:
                log.warning("Historical sale finance deferred error=%s", type(exc).__name__)
        for sale in sales:
            if sale.seller_owned and sale.status == "PAID":
                await self.store.observe(sale)
        await self._process_pending()
        await republish_after_sales(self)
        await self.bonus_tick()
        if scan_error is not None:
            # Keep the worker health failed/backoff rather than reporting a
            # successful complete poll with missing new orders.
            raise scan_error
        self.last_poll = datetime.now(UTC).strftime("%d.%m.%Y %H:%M:%S UTC")
        self.last_error = ""
        await self.store.setting("worker:last_success_at", utcnow())
        await self.save_health()

    async def record_playerok_error(self, exc: Exception):
        if isinstance(exc, RateLimitError) or getattr(exc, "status_code", None) == 429:
            await self.store.monitor_record_error("rate_limit")
        elif isinstance(exc, (NetworkError, ServerError, ConnectionError, TimeoutError)):
            await self.store.monitor_record_error("network")

    async def monitor_tick(self, poll_interval: int = 15):
        snapshot = await self.store.monitor_check(poll_interval=poll_interval)
        # A low-volume, stable logfmt-like event (once/min per shop).
        # Never include buyers, chat text, stock payloads, or credentials.
        # Grafana reads these numeric gauges from Loki at the default INFO level.
        log.info(
            "vendora_health shop_id=%s pending_paid=%s uncertain=%s unfulfilled_paid=%s "
            "oldest_pending_seconds=%s oldest_uncertain_seconds=%s poll_lag_seconds=%s "
            "errors_429_10m=%s network_errors_10m=%s alerts=%s",
            self.store.store_id,
            snapshot["pending_paid_count"],
            snapshot["uncertain_count"],
            snapshot["unfulfilled_paid_count"],
            snapshot["oldest_pending_paid_seconds"],
            snapshot["oldest_uncertain_seconds"],
            snapshot["seconds_since_successful_poll"],
            snapshot["rate_limit_errors_10m"],
            snapshot["network_errors_10m"],
            ",".join(snapshot["active_alerts"]) or "none",
        )
        return snapshot

    async def _process_pending(self):
        orders = await self.store.pending()
        # Keep FIFO order inside each chat, but rotate active chats fairly.
        by_chat = {}
        for order in orders:
            by_chat.setdefault(order["chat_id"], deque()).append(order)
        ready = deque(by_chat)

        async def worker():
            # A chat is returned to the queue only after its active order finishes,
            # so two workers cannot reorder or interleave deliveries to that buyer.
            while ready:
                chat_id = ready.popleft()
                order = by_chat[chat_id].popleft()
                try:
                    async with asyncio.timeout(ORDER_PROCESS_TIMEOUT_SECONDS):
                        await self.process(order["id"])
                except Exception as exc:
                    code = type(exc).__name__
                    log.warning("Order %s: %s", order["id"], code)
                    await self.record_playerok_error(exc)
                    transient = (
                        isinstance(
                            exc,
                            (
                                RateLimitError,
                                NetworkError,
                                ServerError,
                                NotFoundError,
                                ConnectionError,
                                TimeoutError,
                            ),
                        )
                        or getattr(exc, "status_code", None) == 429
                    )
                    if transient:
                        # A newly paid deal can temporarily be missing from the
                        # authenticated detail endpoint even if it was listed in
                        # the seller's sales. Keep retrying without alarming the
                        # seller or changing the reserved inventory; monitor_tick
                        # still reports orders that remain unfulfilled.
                        continue
                    try:
                        name = await self.store.order_name(order["id"])
                        await self.store.notify(
                            f"processing-error:{order['id']}",
                            f"⚠️ Не удалось обработать сделку «{name}». "
                            f"Ошибка: {code}. Повторная проверка позже.",
                        )
                    except Exception as notice_exc:
                        log.warning(
                            "Order notification failed deal_id=%s error=%s",
                            order["id"],
                            type(notice_exc).__name__,
                        )
                finally:
                    if by_chat[chat_id]:
                        ready.append(chat_id)

        async with asyncio.TaskGroup() as group:
            for _ in range(min(ORDER_PROCESS_WORKERS, len(by_chat))):
                group.create_task(worker())

    async def bonus_tick(self):
        """At-most-once delivery, with read-only reconciliation after uncertain sends."""
        async with self.bonus_lock:
            if not self.active:
                return
            for candidate in await self.store.bonus_candidates():
                if candidate["trigger"] == "review":
                    await self.store.bonus_review_checked(candidate["id"])
                    sale = Sale(
                        candidate["id"],
                        candidate["item_id"],
                        candidate["chat_id"],
                        candidate["buyer"],
                        0,
                        "CONFIRMED",
                        "",
                        True,
                    )
                    try:
                        confirmed = await self.marketplace.review_confirmed_for_bonus(sale)
                    except Exception as exc:
                        log.warning(
                            "Bonus review verification failed deal_id=%s error=%s",
                            candidate["id"],
                            type(exc).__name__,
                        )
                        continue
                    if not confirmed:
                        continue
                try:
                    await self.store.bonus_prepare(candidate["id"], candidate["rule_version"])
                except Exception as exc:
                    log.warning(
                        "Bonus reservation failed deal_id=%s error=%s",
                        candidate["id"],
                        type(exc).__name__,
                    )
            for record in await self.store.bonus_pending():
                try:
                    async with self._chat_lock(record["chat_id"]):
                        await self._send_bonus(record)
                except Exception as exc:
                    log.warning(
                        "Bonus delivery failed deal_id=%s error=%s",
                        record["order_id"],
                        type(exc).__name__,
                    )

    async def _send_bonus(self, record: dict):
        deal_id = record["order_id"]
        if not record["message_cipher"]:
            return
        text = self.store.vault.decrypt(record["message_cipher"])
        sale = Sale(
            deal_id,
            record["item_id"],
            record["chat_id"],
            record["buyer"],
            0,
            "CONFIRMED",
            "",
            True,
        )
        plan = await self.store.bonus_prepare_parts(deal_id)
        if plan:
            message_id = await send_bonus_parts(self, sale, plan)
            if message_id:
                await self.store.bonus_sent(deal_id, message_id)
            return
        # For a send interrupted by process exit, reconcile the exact message
        # against the baseline stored before the network mutation.
        if record["state"] in {"sending", "uncertain"}:
            matches = set(await self.marketplace.delivery_message_ids(sale, text))
            baseline = set(json.loads(record["checkpoint"] or "[]"))
            matches -= baseline
            if len(matches) > 1:
                await self.store.bonus_undetermined(
                    deal_id, "Найдено несколько одинаковых бонусных сообщений"
                )
                return
            if matches:
                await self.store.bonus_sent(deal_id, next(iter(matches)))
            return
        if record["state"] != "reserved":
            return
        if not await self.store.bonus_delivery_allowed(deal_id):
            return
        previous = await self.marketplace.delivery_message_ids(sale, text)
        if not await self.store.bonus_prepare_send(deal_id, previous):
            return
        try:
            if not await self.store.bonus_delivery_allowed(deal_id):
                await self.store.bonus_abort_before_send(deal_id)
                return
            message_id = await self.marketplace.send_delivery(sale, text)
            if not isinstance(message_id, str) or not message_id:
                raise ValueError("Playerok не подтвердил отправку бонуса.")
        except BaseException as exc:
            if isinstance(exc, RateLimitError) and exc.status_code == 429:
                await self.store.bonus_rate_limited(deal_id, exc.retry_after)
                return
            await self.store.bonus_undetermined(
                deal_id, "Неизвестно, дошло ли бонусное сообщение до Playerok"
            )
            raise
        await self.store.bonus_sent(deal_id, message_id)

    async def message_tick(self):
        async with self.message_lock:
            if not self.active:
                return
            since = await self.store.buyer_messages_since()
            chats = await self.marketplace.buyer_chats()
            checkpoints = await self.store.buyer_message_checkpoint_values(
                [chat.id for chat in chats]
            )
            first_error = None
            for chat in chats:
                try:
                    raw = checkpoints.get(chat.id)
                    checkpoint = json.loads(raw) if raw else None
                    if checkpoint and checkpoint["last_message_id"] == chat.last_message_id:
                        continue
                    boundary = checkpoint["since"] if checkpoint else since
                    messages = (
                        await self.marketplace.buyer_messages(chat, boundary)
                        if datetime.fromisoformat(chat.last_message_at)
                        >= datetime.fromisoformat(boundary)
                        else []
                    )
                    await self.store.record_buyer_messages(chat, messages, boundary)
                except Exception as exc:
                    # One inaccessible conversation must not starve other buyers' notifications.
                    log.warning(
                        "Buyer message poll chat_id=%s error=%s", chat.id, type(exc).__name__
                    )
                    if first_error is None:
                        first_error = exc
            await self.automation_tick(chats)
            if first_error is not None:
                raise first_error

    async def process(
        self,
        deal_id: str,
        manual_retry: bool = False,
        actor: int = 0,
        *,
        start: Callable[[], Awaitable[None]] | None = None,
    ):
        # A shop stop/refresh takes the exclusive lifecycle lock. Hold a
        # reader throughout this order's network send and durable receipt so
        # the marketplace client cannot be closed mid-fulfillment.
        async with self.control_lock.read():
            return await self._process_with_lifecycle(
                deal_id, manual_retry=manual_retry, actor=actor, start=start
            )

    async def _process_with_lifecycle(
        self,
        deal_id: str,
        manual_retry: bool = False,
        actor: int = 0,
        *,
        start: Callable[[], Awaitable[None]] | None = None,
    ):
        initial = await self.store.order(deal_id)
        if initial is None:
            if start:
                await start()
            raise ValueError("Сделка не найдена")
        async with (
            self._chat_lock(initial["chat_id"]),
            self.store.delivery_session(initial["chat_id"]) as acquired,
        ):
            if start:
                await start()
            if not self.active:
                raise ValueError("Магазин отключён")
            if not acquired:
                # Another process owns this chat's reconciliation/send. Do not
                # reset its durable claims, even for an explicit manual retry.
                return
            order = await self.store.order(deal_id)
            if not order:
                raise ValueError("Сделка не найдена")
            if order["history_imported"] or order["state"] in {"delivered", "cancelled"}:
                return
            async with observe_fulfillment(self.store, deal_id, manual_retry=manual_retry):
                # A held order remains manual-only unless the seller already received
                # a confirmed delivery receipt; that case only needs status reconciliation.
                if (
                    order["state"] == "held"
                    and not manual_retry
                    and not order["delivery_message_id"]
                ):
                    return
                if manual_retry:
                    await self.store.audit(actor, "order.manual_retry", deal_id)
                sale = await self.marketplace.sale(deal_id)
                if sale.item_id != order["item_id"] or sale.chat_id != order["chat_id"]:
                    await self.store.state(deal_id, "held", "Реквизиты сделки изменились")
                    return
                if (
                    not sale.seller_owned
                    or sale.has_problem
                    or sale.automated
                    or (not sale.chat_id)
                ):
                    await self.store.state(
                        deal_id, "held", "Проверьте владельца, спор и встроенную выдачу Playerok"
                    )
                    return
                await self.store.observe(sale)
                if sale.status in {"ROLLED_BACK", "FAILED"}:
                    await self.store.state(
                        deal_id, "cancelled", "Отмена/возврат; резерв остаётся изолирован"
                    )
                    return
                if sale.status in {"SENT", "CONFIRMED"}:
                    if order["state"] == "sent":
                        await self.store.state(
                            deal_id, "delivered", "Товар выдан, статус Playerok подтверждён"
                        )
                    else:
                        message_id = await self._delivery_message(order, sale)
                        if message_id:
                            await self.store.commit_delivery(deal_id, message_id)
                            await self.store.state(deal_id, "delivered", "Выдача найдена в чате")
                        elif (
                            manual_retry
                            and sale.status == "SENT"
                            and order["delivery_cipher"]
                            and len(
                                delivery_parts(self.store.vault.decrypt(order["delivery_cipher"]))
                            )
                            > 1
                        ):
                            await self.store.state(deal_id, "queued", "Ручной повтор той же выдачи")
                            await self.store.prepare_delivery_parts(deal_id)
                            message_id = await send_delivery_parts(
                                self, order, sale, manual_retry=True
                            )
                            if message_id:
                                await self.store.commit_delivery(deal_id, message_id)
                                await self.store.state(
                                    deal_id, "delivered", "Товар передан покупателю"
                                )
                        elif await self.store.delivery_part_plan(deal_id):
                            # SENT can be set outside this worker before all parts arrive.
                            # Keep reconciling our durable plan instead of treating it as
                            # an unrelated manual handover and blocking future checks.
                            await self.store.state(
                                deal_id,
                                "uncertain",
                                "Не все части выдачи подтверждены; резерв сохранён",
                            )
                        else:
                            await self.store.state(
                                deal_id, "held", "Сделка уже выдана вне бота; проверьте вручную"
                            )
                    return
                if sale.status != "PAID":
                    await self.store.state(
                        deal_id, "held", "Оплата сделки не подтверждена в Playerok"
                    )
                    return
                # A recorded delivery receipt is definitive evidence that the buyer
                # already received these credentials. A dispute, status fluctuation,
                # or operator pause may have changed the local state after the send.
                # Restore the sent state and retry only the Playerok status update.
                if order["delivery_message_id"]:
                    if order["state"] != "sent":
                        await self.store.commit_delivery(deal_id)
                    await self._finish(sale)
                    return
                if order["state"] == "sent":
                    await self._finish(sale)
                    return
                if await self.store.delivery_part_plan(deal_id):
                    message_id = await send_delivery_parts(
                        self, order, sale, manual_retry=manual_retry
                    )
                    if message_id:
                        await self.store.commit_delivery(deal_id, message_id)
                        await self._finish(sale)
                    return
                # A pause, dispute or temporary PENDING status can overwrite the
                # display state without resolving a previous send. The durable
                # checkpoint still requires reconciliation before any retry.
                if (
                    order["state"] in {"uncertain", "sending"}
                    or order["delivery_checkpoint"] is not None
                ):
                    message_id = await self._delivery_message(order, sale)
                    if message_id:
                        await self.store.commit_delivery(deal_id, message_id)
                        await self._finish(sale)
                        return
                    if not manual_retry:
                        if order["state"] not in {"uncertain", "sending"}:
                            await self.store.state(
                                deal_id,
                                "uncertain",
                                "Результат отправки неизвестен; резерв сохранён",
                            )
                        return
                    await self.store.state(deal_id, "queued", "Ручной повтор той же выдачи")
                if manual_retry and order["state"] == "held" and (not order["delivery_cipher"]):
                    raise ValueError(
                        "Сделка остановлена до резерва; выдайте её вручную на Playerok"
                    )
                order = await self.store.reserve(sale)
                if not order["delivery_cipher"]:
                    return
                if not await self.store.delivery_allowed(order):
                    await self.store.state(
                        deal_id, "paused", "Выдача приостановлена; резерв сохранён"
                    )
                    return
                text = self.store.vault.decrypt(order["delivery_cipher"])
                if len(delivery_parts(text)) > 1:
                    if not await self.store.prepare_delivery_parts(deal_id):
                        return
                    message_id = await send_delivery_parts(self, order, sale)
                    if message_id:
                        await self.store.commit_delivery(deal_id, message_id)
                        await self._finish(sale)
                    return
                previous_messages = (
                    await self.marketplace.delivery_message_ids(sale, text)
                    if order["delivery_checkpoint"] is None
                    else []
                )
                # A disable/refresh can mark this service inactive while the
                # baseline request is pending. No new send may start after that.
                if not self.active:
                    await self.store.state(deal_id, "paused", "Магазин отключён; резерв сохранён")
                    return
                if not await self.store.prepare_delivery_send(deal_id, previous_messages):
                    return
                # Recheck after the database await: this is the last safe point
                # before starting a potentially irreversible Playerok send.
                if not self.active:
                    await self.store.state(deal_id, "paused", "Магазин отключён; резерв сохранён")
                    return
                try:
                    message_id = await self.marketplace.send_delivery(sale, text)
                    if not isinstance(message_id, str) or not message_id:
                        raise ValueError("Не получен ID отправленного сообщения Playerok")
                except BaseException:
                    await self.store.state(
                        deal_id, "uncertain", "Результат отправки неизвестен; резерв сохранён"
                    )
                    raise
                await self.store.commit_delivery(deal_id, message_id)
                await self._finish(sale)

    async def _delivery_message(self, order: dict, sale: Sale) -> str | None:
        if order["delivery_message_id"]:
            return order["delivery_message_id"]
        if not order["delivery_cipher"]:
            return None
        if await self.store.delivery_part_plan(sale.id):
            return await send_delivery_parts(self, order, sale, reconcile_only=True)
        text = self.store.vault.decrypt(order["delivery_cipher"])
        checkpoint = order["delivery_checkpoint"]
        # Previously prepared deliveries retain their original text and unique order marker.
        if checkpoint is None and not text.endswith(f"\n\n[Выдача: {sale.id}]"):
            return None
        matches = set(await reconcile_ids(self, sale, text))
        if checkpoint is not None:
            matches -= set(json.loads(checkpoint))
        if len(matches) > 1:
            raise ValueError("Найдено несколько одинаковых сообщений; проверьте выдачу вручную")
        return next(iter(matches), None)

    async def _finish(self, sale: Sale):
        await self.marketplace.mark_sent(sale)
        await self.store.state(sale.id, "delivered", "Товар передан покупателю")

    async def promotion_diagnostics(self, listing_id: int) -> dict:
        """Validate the linked listing before any read from Playerok."""
        if not self.active:
            raise ValueError("Магазин отключён")
        listing = await self.store.listing(listing_id)
        return await self.marketplace.promotion_diagnostics(listing["item_id"])

    async def bump(
        self,
        listing_id: int,
        manual: bool = False,
        *,
        start: Callable[[], Awaitable[None]] | None = None,
        max_cost: int | None = None,
    ) -> str:
        async with self.promotion_lock:
            if start:
                await start()
            if not self.active:
                raise ValueError("Магазин отключён")
            listing = await self.store.listing(listing_id)
            product = await self.store.product(listing["product_id"])
            if not listing["enabled"] or not product["enabled"]:
                raise ValueError("Лот или товар приостановлен")
            if not manual and (not listing["bump_enabled"]):
                return "Расписание отключено"
            kind = KINDS[product["kind"]]
            if (
                kind.unique_stock
                and (not await self.store.stock_count(product["id"]))
                or (not kind.unique_stock and (not product["link_cipher"]))
            ):
                result = "Пропущено: нет товара для выдачи"
                await self.store.bump_result(listing, result)
                return result
            ceiling = listing["bump_max_cost"]
            if max_cost is not None:
                if type(max_cost) is not int or not 0 <= max_cost <= 100000:
                    raise ValueError("Некорректный подтверждённый лимит поднятия")
                ceiling = min(ceiling, max_cost)
            positional = not manual and listing["bump_mode"] == "position"
            if positional:
                previous = await self.store.last_successful_promotion_at(listing_id)
                if (
                    previous
                    and (datetime.now(UTC) - datetime.fromisoformat(previous)).total_seconds()
                    < listing["bump_minutes"] * 60
                ):
                    result = "Ожидание минимального интервала после предыдущего поднятия"
                    await self.store.bump_result(listing, result)
                    return result
                promotion = await self.marketplace.position_renewal(
                    listing["item_id"],
                    listing["bump_renewal_tariff_id"],
                    listing["bump_position_threshold"],
                    ceiling,
                )
            else:
                promotion = await self.marketplace.promotion(listing["item_id"], ceiling)
            if promotion is None:
                result = (
                    "Пропущено: позиция в пределах порога, нет Premium "
                    "или не подтверждён тариф обновления"
                    if positional
                    else "Нет доступного тарифа в пределах лимита или лот не активен"
                )
                await self.store.bump_result(listing, result)
                if not positional:
                    await self.store.notify(
                        f"bump-unavailable:{listing_id}:{listing['bump_max_cost']}",
                        f"⬆️ Лот {listing['name']}: {result}",
                    )
                return result
            if promotion.cost > ceiling:
                raise ValueError("Цена поднятия выше подтверждённого лимита")
            promotion_id = await self.store.claim_promotion(
                listing_id,
                promotion.cost,
                position_tariff=listing["bump_renewal_tariff_id"] if positional else None,
                position_threshold=listing["bump_position_threshold"] if positional else None,
            )
            try:
                if positional:
                    await self.marketplace.promote(
                        listing["item_id"], promotion, require_premium=True
                    )
                else:
                    await self.marketplace.promote(listing["item_id"], promotion)
            except BaseException:
                await self.store.promotion_result(promotion_id, "uncertain")
                await self.store.bump_result(listing, "Результат неизвестен; повторы заблокированы")
                await self.store.notify(
                    f"bump-uncertain:{promotion_id}",
                    f"⚠️ Поднятие лота {listing['name']}: результат неизвестен. "
                    "Проверьте историю списаний Playerok и отметьте результат в карточке.",
                )
                raise
            await self.store.promotion_result(promotion_id, "succeeded")
            result = (
                f"{('Восстановлен' if promotion.restore else 'Поднят')}; {promotion.cost / 100:g} ₽"
            )
            if positional:
                # Follow-up is read only. Never undo a confirmed success because
                # a later status check fails or Playerok updates its ranking slowly.
                try:
                    check = await self.marketplace.promotion_diagnostics(listing["item_id"])
                    after = check["priority_position"]
                    log.info(
                        "Premium renewal checked shop_listing=%s "
                        "position_before=%s position_after=%s",
                        listing_id,
                        promotion.position_before,
                        after,
                    )
                    if type(after) is int:
                        result += f"; позиция API: {promotion.position_before} → {after}"
                except Exception as exc:
                    log.warning(
                        "Premium renewal position recheck unavailable listing_id=%s error=%s",
                        listing_id,
                        type(exc).__name__,
                    )
            await self.store.bump_result(listing, result)
            return result

    async def bump_tick(self):
        for listing in await self.store.due_bumps():
            try:
                await self.bump(listing["id"])
            except Exception as exc:
                result = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                await self.store.bump_result(listing, result)
                log.warning("Promotion %s: %s", listing["id"], type(exc).__name__)

    async def bind(self, product_id: int, reference: str, actor: int):
        lot = await self.marketplace.resolve_lot(reference)
        if not lot.owned:
            raise ValueError("Этот лот принадлежит другому продавцу")
        await self.store.bind(product_id, lot.id, lot.name, actor)
        return lot
