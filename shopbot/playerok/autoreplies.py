"""Automation uses the existing Playerok reply transport and shop polling lifecycle."""

import asyncio
import hashlib
import json
import logging

from PlayerokAPI.exceptions import ForbiddenError

from ..contracts import ResultUnknown
from ..domain import utcnow

log = logging.getLogger(__name__)


class AutoReplyRuntime:
    async def automation_tick(self, chats):
        await self.store.reply_cleanup()
        settings = await self.store.reply_settings()
        first_error = None
        if settings["enabled"] and hasattr(self.marketplace, "automation_events"):
            activated = await self.store.setting("replies:activated_at") or utcnow()
            await self.store.setting("replies:shop_name", getattr(self, "shop_name", ""))
            states = await self.store.reply_chat_states([chat.id for chat in chats])
            for chat in chats:
                try:
                    state = states[chat.id]
                    if state["initialized"] and state["last_message_id"] == chat.last_message_id:
                        continue
                    boundary = max(activated, state["checkpoint"])
                    snapshot = await self.marketplace.automation_events(
                        chat,
                        boundary,
                        initialized=bool(state["initialized"]),
                        first_message_id=state["first_message_id"],
                    )
                    # Intake and cursor commit together. A read failure never advances the cursor.
                    await self.store.reply_ingest(
                        snapshot["events"], chat=chat, first_message_id=snapshot["first_message_id"]
                    )
                except Exception as exc:
                    log.warning("Automation intake failed error=%s", type(exc).__name__)
                    if first_error is None:
                        first_error = exc
        await self.store.reply_process_events()
        # The fulfillment lock also serializes manual replies and automation sends.
        for row in await self.store.reply_pending():
            async with self.lock:
                if not self.active:
                    return
                await self._dispatch_auto_reply(row)
        if first_error is not None:
            raise first_error

    async def _reply_message_ids(self, target, text, *, since):
        found, cursor, seen = set(), None, set()
        manual_events = []
        optimized = getattr(self.marketplace, "automation_outgoing", None)
        # In production the marketplace can read just recent outgoing messages,
        # avoiding the expensive delivery-card enrichment of conversation().
        lightweight = (
            {"messages": await optimized(target, since=since), "next_cursor": None}
            if optimized is not None
            else None
        )
        while True:
            data = (
                lightweight
                if lightweight is not None
                else await self.marketplace.conversation(target, cursor=cursor)
            )
            for message in data["messages"]:
                outgoing = (
                    message.get("outgoing")
                    and not message.get("deleted")
                    and not message.get("system")
                )
                if outgoing and message.get("created_at", "") >= since:
                    manual_events.append(
                        dict(
                            key="message:" + message["id"],
                            kind="manual",
                            message_id=message["id"],
                            chat_id=target,
                            created_at=message["created_at"],
                            text_hash=hashlib.sha256(
                                (message.get("text") or "").encode()
                            ).hexdigest(),
                        )
                    )
                if outgoing and message.get("text") == text:
                    found.add(message["id"])
            cursor = data.get("next_cursor")
            if not cursor:
                if manual_events:
                    # A seller can answer after the chat-list snapshot was fetched.
                    # Recheck that intervention immediately before the send claim too.
                    await self.store.reply_ingest(manual_events)
                    await self.store.reply_process_events()
                return sorted(found)
            if cursor in seen:
                raise ValueError("Playerok вернул повторяющуюся страницу истории.")
            seen.add(cursor)

    async def _dispatch_auto_reply(self, row):
        text = self.store.vault.decrypt(row["message_cipher"])
        try:
            matches = set(
                await self._reply_message_ids(row["chat_id"], text, since=row["created_at"])
            )
        except Exception as exc:
            # Read-only failures leave the durable send state untouched.
            log.warning("Automation history unavailable error=%s", type(exc).__name__)
            await self.store.reply_defer_check(row["id"])
            return
        if row["status"] in {"sending", "review"}:
            new_ids = matches - set(json.loads(row["baseline"] or "[]"))
            if len(new_ids) == 1:
                await self.store.reply_result(
                    row["id"],
                    "sent",
                    message_id=new_ids.pop(),
                    reason="Отправка подтверждена историей Playerok",
                )
            else:
                await self.store.reply_result(
                    row["id"],
                    "review",
                    reason=(
                        "Результат отправки не подтверждён однозначно. "
                        "Автоматический повтор отключён."
                    ),
                )
            return
        if not await self.store.reply_before_send(row["id"], sorted(matches)):
            return
        try:
            message = await self.marketplace.reply(row["chat_id"], text)
            if (
                not isinstance(message, dict)
                or not isinstance(message.get("id"), str)
                or not message["id"]
            ):
                raise ResultUnknown("Playerok не подтвердил отправку.")
        except ForbiddenError:
            await self.store.reply_result(
                row["id"],
                "error",
                reason="Playerok запретил отправку в этот чат. Проверьте доступ к переписке.",
            )
            return
        except BaseException as exc:
            # Cancellation/crash after the claim must also remain non-retryable.
            await asyncio.shield(
                self.store.reply_result(
                    row["id"],
                    "review",
                    reason=(
                        "Playerok не подтвердил результат. "
                        "Проверяем историю без повторной отправки."
                    ),
                )
            )
            if isinstance(exc, asyncio.CancelledError):
                raise
            log.warning("Automation send needs review error=%s", type(exc).__name__)
            return
        await self.store.reply_result(
            row["id"], "sent", message_id=message["id"], reason="Сообщение отправлено"
        )
