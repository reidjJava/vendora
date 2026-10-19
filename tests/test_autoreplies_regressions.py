"""Regressions for event-time scheduling, recurring answers and bounded recovery."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

from shopbot.autoreplies import DEFAULT_SETTINGS, match, normalize, rule_config
from shopbot.domain import utcnow
from shopbot.playerok.service import ShopService
from tests.test_autoreplies import ReplyMarket, event, setup


def test_keyword_matching_uses_whole_normalized_phrases():
    rule = rule_config(
        dict(name="Ответ", event="keywords", keywords=["войти", "получить товар"], text="Ответ")
    )
    rule.update(enabled=True, activated_at="2026-01-01T00:00:00+00:00")
    incoming = dict(kind="message", created_at=utcnow(), text="ПеревОЙТИ нельзя")
    assert "Нет подходящих" in match(rule, incoming, DEFAULT_SETTINGS, datetime.now(UTC))
    incoming["text"] = "Как получить   ТОВАР?"
    assert match(rule, incoming, DEFAULT_SETTINGS, datetime.now(UTC)) == ""
    assert normalize("Получить-Товар") == "получить товар"


def test_schedule_is_checked_at_incoming_message_time():
    settings = DEFAULT_SETTINGS | {
        "timezone": "Europe/Moscow",
        "days": [0],
        "start": "09:00",
        "end": "18:00",
    }
    rule = rule_config(
        dict(name="Рабочие часы", event="message", text="На связи", schedule="working")
    )
    rule.update(enabled=True, activated_at="2026-01-01T00:00:00+00:00")
    # 09:30 Moscow: in business hours. Processing occurs at 20:00 Moscow.
    incoming = dict(kind="message", created_at="2026-10-19T06:30:00+00:00", text="Привет")
    assert match(rule, incoming, settings, datetime(2026, 10, 19, 17, tzinfo=UTC)) == ""
    incoming["created_at"] = "2026-10-19T05:59:00+00:00"
    assert "нерабочее" in match(rule, incoming, settings, datetime(2026, 10, 19, 9, tzinfo=UTC))


def test_daily_limit_allows_another_answer_after_24_hours(shop):
    store, _, _ = shop
    rule = setup(store, once="day", max_replies=2, cooldown=10)
    store.reply_settings_save({"chat_interval": 10}, 123)
    past = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    for index in range(2):
        store.reply_ingest([event(key=f"daily:{index}")])
        store.reply_process_events()
        row = store.reply_history()[0]
        assert row["status"] == "pending"
        store.db.execute(
            "UPDATE reply_history SET status='sent',created_at=?,updated_at=? WHERE id=?",
            (past, past, row["id"]),
        )
    store.reply_ingest([event(key="daily:limit")])
    store.reply_process_events()
    assert store.reply_history()[0]["status"] == "skipped"
    assert "уже" in store.reply_history()[0]["reason"].lower()
    # A record older than the sliding window doesn't consume today's quota.
    old = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    store.db.execute(
        "UPDATE reply_history SET created_at=?,updated_at=? WHERE rule_id=? AND status='sent'",
        (old, old, rule["id"]),
    )
    store.reply_ingest([event(key="daily:new-day")])
    store.reply_process_events()
    assert store.reply_history()[0]["status"] == "pending"


def test_review_reconciliation_stops_and_alerts_after_five_checks(shop):
    store, _, _ = shop
    setup(store)
    store.reply_ingest([event()])
    store.reply_process_events()
    row = store.reply_pending()[0]
    assert store.reply_before_send(row["id"], [])
    for _ in range(5):
        store.reply_result(row["id"], "review", reason="History inconclusive")
    result = store.one("SELECT * FROM reply_history WHERE id=?", (row["id"],))
    assert result["status"] == "review"
    assert result["review_checks"] == 5
    assert not store.reply_pending()
    outbox = store.all("SELECT event_key FROM outbox WHERE event_key LIKE 'reply-review:%'")
    assert outbox
    store.reply_resolve(row["id"], 123)
    assert store.reply_history()[0]["status"] == "skipped"


def test_retention_compacts_payload_but_preserves_send_and_event_identity(shop):
    store, _, _ = shop
    setup(store)
    store.reply_ingest([event(key="retained")])
    store.reply_process_events()
    row = store.reply_history()[0]
    old = (datetime.now(UTC) - timedelta(days=100)).isoformat()
    store.db.execute(
        "UPDATE reply_history SET status='sent',created_at=?,updated_at=?,"
        "message_id='receipt' WHERE id=?",
        (old, old, row["id"]),
    )
    store.db.execute("UPDATE reply_events SET created_at=? WHERE event_key='retained'", (old,))
    store.reply_cleanup()
    entry = store.one("SELECT * FROM reply_history WHERE id=?", (row["id"],))
    assert entry["status"] == "sent"
    assert entry["message_cipher"] is None
    assert (
        store.one("SELECT context_cipher FROM reply_events WHERE event_key='retained'")[
            "context_cipher"
        ]
        == ""
    )
    store.reply_ingest([event(key="retained")])
    assert store.one("SELECT COUNT(*) AS n FROM reply_events WHERE event_key='retained'")["n"] == 1


async def test_optimized_history_lookup_avoids_delivery_enrichment(shop):
    store, _, _ = shop
    market = ReplyMarket()
    market.automation_outgoing = AsyncMock(return_value=[])
    market.conversation = AsyncMock(side_effect=AssertionError("heavy chat lookup"))
    service = ShopService(store, market)
    assert await service._reply_message_ids("chat", "Здравствуйте", since=utcnow()) == []
    market.automation_outgoing.assert_awaited_once()
    market.conversation.assert_not_called()
