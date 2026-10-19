import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from shopbot.autoreplies import DEFAULT_SETTINGS, normalize, render, rule_config, working
from shopbot.catalog import CatalogConflict
from shopbot.contracts import ResultUnknown
from shopbot.domain import utcnow
from shopbot.playerok.service import ShopService
from shopbot.store import Store
from tests.conftest import stocked


def event(key="one", **extra):
    return dict(
        key=key,
        kind="message",
        chat_id="chat",
        buyer_id="buyer",
        buyer_name="Алексей",
        shop_name="Магазин",
        first=True,
        created_at=utcnow(),
        text="КАК ВОЙТИ?",
        **extra,
    )


def setup(store, **extra):
    store.reply_settings_save({"enabled": True}, 123)
    return store.reply_rule_save(
        dict(
            name="Помощь",
            event="keywords",
            keywords=["войти"],
            text="Здравствуйте, {buyer_name}!",
            enabled=True,
        )
        | extra,
        123,
    )


class ReplyMarket:
    def __init__(self):
        self.messages = []
        self.calls = 0
        self.failure = ""

    async def conversation(self, target, cursor=None):
        return {
            "chat": {"id": target, "buyer": "Алексей"},
            "messages": [m for m in self.messages if m["chat"] == target],
            "next_cursor": None,
        }

    async def reply(self, target, text, images=None):
        self.calls += 1
        if self.failure == "before":
            raise ResultUnknown("Lost response")
        message = dict(
            id=f"sent-{self.calls}",
            text=text,
            outgoing=True,
            system=False,
            chat=target,
            created_at=utcnow(),
        )
        self.messages.append(message)
        if self.failure == "after":
            raise ResultUnknown("Lost response")
        return message


@pytest.mark.parametrize(
    "text",
    [
        "{token}",
        "{payload}",
        "{password}",
        "{buyer_name.__class__}",
        "{buyer_name!r}",
        "{{ITEM_PAID}}",
        "null",
        "undefined",
        "{buyer_name",
    ],
)
def test_public_renderer_rejects_internal_or_unresolved_values(text):
    with pytest.raises(ValueError):
        render(text, {"buyer_name": "Алексей", "token": "secret"})


@pytest.mark.parametrize("value", [None, "", "null", "undefined", "{secret}", "Buyer\nHeader"])
def test_missing_or_service_values_never_leave_renderer(value):
    with pytest.raises(ValueError):
        render("Здравствуйте, {buyer_name}!", {"buyer_name": value})


def test_renderer_and_normalization():
    assert render(
        "{buyer_name}, {shop_name}",
        {"buyer_name": "Иван", "shop_name": "Товары", "token": "hidden"},
    ) == ("Иван, Товары", {"buyer_name": "Иван", "shop_name": "Товары"})
    assert normalize("  ЁЖИК, ВОЙТИ?!  ") == "ежик войти"


def test_schedule_overnight_and_timezone():
    settings = DEFAULT_SETTINGS | dict(
        timezone="Europe/Moscow", days=[0], start="22:00", end="06:00"
    )
    assert working(datetime(2026, 10, 19, 20, tzinfo=UTC), settings)  # Monday 23:00
    assert working(datetime(2026, 10, 20, 1, tzinfo=UTC), settings)  # Tuesday 04:00
    assert not working(datetime(2026, 10, 20, 5, tzinfo=UTC), settings)


def test_rule_template_crud_revisions_and_shared_links(shop):
    store, _, _ = shop
    template = store.reply_template_save(
        dict(name="Приветствие", text="Здравствуйте", category="Приветствия"), 123
    )
    rule = setup(store, template_id=template["id"])
    assert store.reply_templates()[0]["rules"][0]["id"] == rule["id"]
    with pytest.raises(ValueError):
        store.reply_template_delete(template["id"], 123)
    with pytest.raises(CatalogConflict):
        store.reply_rule_save(
            {k: rule[k] for k in rule_config(dict(name="Тест", text="Тест"))}, 123, rule["id"], 999
        )
    store.reply_rule_delete(rule["id"], 123)
    store.reply_template_delete(template["id"], 123)
    assert store.reply_rules() == store.reply_templates() == []


def test_product_specific_priority_categories_and_unknown_context(shop):
    store, _, _ = shop
    product = store.create_product("Первый", "account")
    other = store.create_product("Второй", "account")
    store.bind(product, "lot-one", "Первый", 123)
    store.bind(other, "lot-two", "Второй", 123)
    category = store.reply_category_save("Игры", [product], 123)[0]
    general = setup(store, priority=1000)
    scoped = store.reply_rule_save(
        dict(
            name="Товар",
            text="Ответ",
            enabled=True,
            scope="products",
            product_ids=[product],
            priority=-1000,
        ),
        123,
    )
    cat = store.reply_rule_save(
        dict(
            name="Категория",
            text="Ответ",
            enabled=True,
            scope="categories",
            category_ids=[category["id"]],
        ),
        123,
    )
    _, decisions = store.reply_decisions(event(item_id="lot-one"))
    assert [r["rule_id"] for r in decisions if r["matched"]] == [scoped["id"]]
    _, decisions = store.reply_decisions(event(item_id="lot-two"))
    assert [r["rule_id"] for r in decisions if r["matched"]] == [general["id"]]
    store.reply_rule_delete(scoped["id"], 123)
    _, decisions = store.reply_decisions(event(item_id="lot-one"))
    assert [r["rule_id"] for r in decisions if r["matched"]] == [cat["id"]]
    _, decisions = store.reply_decisions(event())
    assert [r["rule_id"] for r in decisions if r["matched"]] == [general["id"]]


def test_delete_category_requires_removing_dependent_rules(shop):
    store, _, _ = shop
    product = store.create_product("Аккаунт", "account")
    category = store.reply_category_save("Игры", [product], 123)[0]
    rule = store.reply_rule_save(
        {
            "name": "Инструкция для игр",
            "event": "message",
            "scope": "categories",
            "category_ids": [category["id"]],
            "text": "Ответ",
            "enabled": True,
        },
        123,
    )
    with pytest.raises(ValueError, match="Инструкция для игр"):
        store.reply_category_delete(category["id"], 123)
    assert store.reply_categories() == [category]
    assert store.reply_rules()[0]["id"] == rule["id"]

    store.reply_rule_delete(rule["id"], 123)
    store.reply_category_delete(category["id"], 123)
    assert store.reply_categories() == []
    assert store.product(product)["id"] == product
    assert not store.all(
        "SELECT * FROM reply_category_products WHERE category_id=?", (category["id"],)
    )
    with pytest.raises(ValueError, match="недоступна"):
        store.reply_category_delete(category["id"], 123)


def test_intake_deduplicates_and_skips_old_history(shop):
    store, _, _ = shop
    setup(store)
    old = event("old")
    old["created_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    store.reply_ingest([old, event(), event()])
    store.reply_process_events()
    store.reply_process_events()
    history = store.reply_history()
    assert len(history) == 2
    assert sum(row["status"] == "pending" for row in history) == 1
    assert sum(row["status"] == "skipped" for row in history) == 1


def test_first_message_is_proven_not_just_first_observed(shop):
    store, _, _ = shop
    setup(store, event="first_message", keywords=[])
    first = event()
    first["first"] = False
    store.reply_ingest([first])
    store.reply_process_events()
    assert store.reply_history()[0]["status"] == "skipped"


async def test_duplicate_events_concurrent_dispatch_and_restart(shop):
    store, _, _ = shop
    setup(store)
    store.reply_ingest([event(), event()])
    store.reply_process_events()
    market = ReplyMarket()
    first = ShopService(store, market)
    second = ShopService(first.store, market)
    await asyncio.gather(first.automation_tick([]), second.automation_tick([]))
    assert market.calls == 1
    assert store.reply_history()[0]["status"] == "sent"
    path = Path(store.db.execute("PRAGMA database_list").fetchone()["file"])
    reopened = Store(path, store.vault, store.admins)
    try:
        await ShopService(reopened, market).automation_tick([])
        assert market.calls == 1
        assert reopened.reply_settings()["enabled"]
    finally:
        reopened.close()


@pytest.mark.parametrize("failure,expected", [("after", "sent"), ("before", "review")])
async def test_unknown_send_is_only_reconciled_never_retried(shop, failure, expected):
    store, _, _ = shop
    setup(store)
    store.reply_ingest([event()])
    market = ReplyMarket()
    market.failure = failure
    service = ShopService(store, market)
    await service.automation_tick([])
    assert store.reply_history()[0]["status"] == "review"
    store.db.execute("UPDATE reply_history SET due_at=?", (utcnow(),))
    await ShopService(service.store, market).automation_tick([])
    await service.automation_tick([])
    assert store.reply_history()[0]["status"] == expected
    assert market.calls == 1


async def test_crash_after_claim_does_not_repeat_send(shop):
    store, _, _ = shop
    setup(store)
    store.reply_ingest([event()])
    store.reply_process_events()
    row = store.reply_pending()[0]
    assert store.reply_before_send(row["id"], [])
    market = ReplyMarket()
    await ShopService(store, market).automation_tick([])
    assert market.calls == 0
    assert store.reply_history()[0]["status"] == "review"


async def test_delayed_answer_canceled_after_employee_reply(shop):
    store, _, _ = shop
    setup(store)
    store.reply_ingest([event()])
    store.reply_process_events()
    market = ReplyMarket()
    service = ShopService(store, market)
    await service.reply("chat", "Сейчас помогу")
    await service.automation_tick([])
    assert market.calls == 1
    assert store.reply_history()[0]["status"] == "skipped"
    assert not store.reply_chat("chat")["active"]
    store.reply_chat_save("chat", {"paused": False}, 123)
    await service.automation_tick([])
    assert market.calls == 1


async def test_manual_pause_resume_and_limit_once_per_buyer(shop):
    store, _, _ = shop
    setup(store, once="buyer")
    store.reply_chat_save("chat", {"paused": True}, 123)
    store.reply_ingest([event()])
    service = ShopService(store, ReplyMarket())
    await service.automation_tick([])
    assert store.reply_history()[0]["status"] == "skipped"
    store.reply_chat_save("chat", {"paused": False}, 123)
    store.reply_ingest([event("second")])
    await service.automation_tick([])
    third = event("third")
    third["chat_id"] = "other-chat"
    store.reply_ingest([third])
    await service.automation_tick([])
    assert service.marketplace.calls == 1
    assert store.reply_history()[0]["status"] == "skipped"


async def test_pending_answer_invalidated_by_shared_template_edit(shop):
    store, _, _ = shop
    template = store.reply_template_save(dict(name="Общий", text="Старый ответ"), 123)
    setup(store, template_id=template["id"], delay=60)
    store.reply_ingest([event()])
    store.reply_process_events()
    store.reply_template_save(
        dict(name="Общий", text="Новый ответ"), 123, template["id"], template["revision"]
    )
    assert store.reply_history()[0]["status"] == "skipped"


async def test_auto_delivery_event_is_atomic_and_never_consumes_extra_stock(shop):
    store, market, service = shop
    product, sale = await stocked(shop)
    rule = setup(
        store,
        event="delivered",
        keywords=[],
        text="Инструкция",
        scope="products",
        product_ids=[product],
        once="order",
    )
    await service.process(sale.id)
    events = store.all("SELECT * FROM reply_events WHERE kind='delivered'")
    assert len(events) == 1
    context = json.loads(store.vault.decrypt(events[0]["context_cipher"]))
    assert context["order_id"] == sale.id and "secret" not in str(context)
    store.reply_process_events()
    assert store.reply_pending()[0]["rule_id"] == rule["id"]
    assert store.stock_count(product) == 1
    await service.process(sale.id)
    assert len(store.all("SELECT * FROM reply_events WHERE kind='delivered'")) == 1


def test_paid_greeting_suppressed_when_fulfillment_exists(shop):
    store, _, _ = shop
    setup(store, event="paid", keywords=[])
    value = event(has_delivery=True)
    value["kind"] = "paid"
    store.reply_ingest([value])
    store.reply_process_events()
    assert store.reply_history()[0]["status"] == "skipped"


def test_help_marks_chat_and_queues_existing_team_notification(shop):
    store, _, _ = shop
    setup(store, attention=True)
    store.reply_ingest([event()])
    store.reply_process_events()
    assert store.reply_chat("chat")["needs_attention"]
    assert len(store.all("SELECT * FROM outbox WHERE event_key LIKE 'reply-help:%'")) == 2


def test_frequency_and_missing_variables_produce_safe_skips(shop):
    store, _, _ = shop
    setup(store, text="Заказ {order_id}")
    store.reply_ingest([event()])
    store.reply_process_events()
    assert "Нет данных" in store.reply_history()[0]["reason"]
    assert not store.reply_pending()


async def test_read_failure_does_not_claim_or_send(shop):
    store, _, _ = shop
    setup(store)
    store.reply_ingest([event()])
    market = ReplyMarket()
    market.conversation = AsyncMock(side_effect=OSError)
    await ShopService(store, market).automation_tick([])
    assert store.reply_history()[0]["status"] == "pending"
    assert market.calls == 0


async def test_delay_and_disabling_store_cancel_existing_queue(shop):
    store, _, _ = shop
    setup(store, delay=120)
    store.reply_ingest([event()])
    market = ReplyMarket()
    service = ShopService(store, market)
    await service.automation_tick([])
    assert market.calls == 0
    assert store.reply_history()[0]["status"] == "pending"
    store.reply_settings_save({"enabled": False}, 123)
    store.reply_settings_save({"enabled": True}, 123)
    store.db.execute("UPDATE reply_history SET due_at=?", (utcnow(),))
    await service.automation_tick([])
    assert market.calls == 0 and store.reply_history()[0]["status"] == "skipped"


async def test_global_chat_limit_uses_actual_send_time_for_delayed_messages(shop):
    store, _, _ = shop
    setup(store, once="none", max_replies=10)
    store.reply_ingest([event()])
    market = ReplyMarket()
    await ShopService(store, market).automation_tick([])
    old = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    store.db.execute("UPDATE reply_history SET created_at=?", (old,))
    store.reply_ingest([event("next")])
    store.reply_process_events()
    assert "Слишком мало времени" in store.reply_history()[0]["reason"]
    assert market.calls == 1


async def test_loop_prevention_and_manual_identical_text_after_auto_reply(shop):
    store, _, _ = shop
    setup(store)
    store.reply_ingest([event()])
    market = ReplyMarket()
    service = ShopService(store, market)
    await service.automation_tick([])
    own = dict(
        key="manual:own",
        kind="manual",
        chat_id="chat",
        message_id="sent-1",
        created_at=utcnow(),
        text_hash=hashlib.sha256(market.messages[0]["text"].encode()).hexdigest(),
    )
    store.reply_ingest([own])
    store.reply_process_events()
    assert store.reply_chat("chat")["active"]
    manual = own | dict(key="manual:employee", message_id="external-employee", created_at=utcnow())
    store.reply_ingest([manual])
    store.reply_process_events()
    assert not store.reply_chat("chat")["active"]


async def test_lifecycle_rules_do_not_duplicate_the_same_order_text(shop):
    store, _, _ = shop
    setup(store, event="delivered", keywords=[], text="Спасибо", once="order")
    store.reply_rule_save(
        dict(
            name="Завершение",
            event="completed",
            keywords=[],
            text="Спасибо",
            enabled=True,
            once="order",
        ),
        123,
    )
    value = event(order_id="order")
    value["kind"] = "delivered"
    store.reply_ingest([value])
    store.reply_process_events()
    old = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    store.db.execute("UPDATE reply_history SET created_at=?,updated_at=?", (old, old))
    store.reply_ingest([value | dict(key="completed", kind="completed", created_at=utcnow())])
    store.reply_process_events()
    assert "Такой ответ" in store.reply_history()[0]["reason"]


async def test_uncertain_delivery_blocks_automation_without_consuming_stock(shop):
    store, market, service = shop
    product, sale = await stocked(shop)
    setup(store)
    store.reserve(sale)
    store.state(sale.id, "uncertain")
    value = event()
    value["chat_id"] = sale.chat_id
    store.reply_ingest([value])
    replies = ReplyMarket()
    await ShopService(store, replies).automation_tick([])
    assert replies.calls == 0 and store.reply_history()[0]["status"] == "skipped"
    assert store.stock_count(product) == 1


async def test_reconnect_retries_failed_intake_without_advancing_cursor(shop):
    from shopbot.domain import BuyerChat

    store, _, service = shop
    setup(store)
    value = event()
    snapshot = BuyerChat("chat", "buyer", "Алексей", "one", value["created_at"])
    market = ReplyMarket()
    market.automation_events = AsyncMock(side_effect=OSError)
    service = ShopService(store, market)
    with pytest.raises(OSError):
        await service.automation_tick([snapshot])
    assert not store.reply_chat("chat")["initialized"]
    market.automation_events.side_effect = None
    market.automation_events.return_value = dict(events=[value], first_message_id="one")
    await service.automation_tick([snapshot])
    await service.automation_tick([snapshot])
    assert store.reply_chat("chat")["first_message_id"] == "one"
    assert market.automation_events.await_count == 2
    assert market.calls == 1


async def test_review_can_be_explicitly_closed_without_resend(shop):
    store, _, _ = shop
    setup(store)
    store.reply_ingest([event()])
    market = ReplyMarket()
    market.failure = "before"
    await ShopService(store, market).automation_tick([])
    row = store.reply_history()[0]
    store.reply_resolve(row["id"], 123)
    await ShopService(store, market).automation_tick([])
    assert store.reply_history()[0]["status"] == "skipped" and market.calls == 1


async def test_seller_reply_after_poll_snapshot_is_caught_before_send(shop):
    store, _, _ = shop
    setup(store)
    store.reply_ingest([event()])
    store.reply_process_events()
    market = ReplyMarket()
    market.messages.append(
        dict(
            id="external-manual",
            text="Уже помогаю",
            outgoing=True,
            system=False,
            chat="chat",
            created_at=utcnow(),
        )
    )
    await ShopService(store, market).automation_tick([])
    assert market.calls == 0 and store.reply_history()[0]["status"] == "skipped"
    assert not store.reply_chat("chat")["active"]
