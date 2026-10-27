import asyncio
import os
import sys
import threading
from dataclasses import asdict
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet, InvalidToken
from PlayerokAPI.exceptions import ServerError as SDKServerError

from shopbot.commands import CommandQueue
from shopbot.config import Settings
from shopbot.contracts import LoginResult, ResultUnknown, ServerError, WorkerUnavailable
from shopbot.playerok.commands import CommandWorker
from shopbot.playerok.platform import ShopPlatform
from shopbot.telegram.platform import ControlPlatform
from tests.fakes import MockMarketplace
from tests.test_postgres import URL, setup_sale
from tests.test_postgres import database as database

pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL to disposable PostgreSQL")


@pytest.fixture
async def bots(database, monkeypatch):
    owner = int(uuid4().hex[:12], 16)
    settings = Settings(
        "98765:test-token", (owner,), "", Fernet.generate_key().decode(), database_url=URL
    )
    playerok = ShopPlatform(database, settings)
    telegram = ControlPlatform(database, settings)
    shop = await playerok.registry.create(
        owner, "Profile name", "live", str(uuid4()), {"token": "fake"}
    )
    service = await playerok.service_for(owner, shop)
    await service.marketplace.close()
    service.marketplace = MockMarketplace(service.store)
    queue = CommandQueue(database, playerok.vault)
    worker = CommandWorker(playerok, queue)
    tasks = []

    async def transport(**options):
        return "graphql"

    monkeypatch.setattr(playerok.login, "select_transport", transport)

    def serve():
        tasks.append(asyncio.create_task(worker.run()))
        queue.heartbeat()

    yield playerok, telegram, queue, worker, service, owner, shop, serve
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    with queue.context(owner) as conn:
        conn.execute(
            "UPDATE worker_commands SET status='cancelled',payload_cipher=NULL,completed_at=now() "
            "WHERE owner_id=%s AND status IN ('pending','claimed')",
            (owner,),
        )
    queue.offline()
    await playerok.close()


async def test_command_payloads_are_encrypted_and_owner_isolation_is_enforced(bots):
    _, _, queue, _, _, owner, shop, _ = bots
    request = queue.submit(
        owner, shop, "shop.check", {"token": "private-token", "code": "123456"}, 60
    )
    assert queue.read(owner + 1, request) is None
    with queue.database.platform() as conn:
        assert conn.execute("SELECT * FROM worker_commands").fetchall() == []
    with queue.context(owner) as conn:
        row = conn.execute("SELECT * FROM worker_commands WHERE id=%s", (request,)).fetchone()
    assert "private-token" not in repr(row) and "123456" not in repr(row)
    with pytest.raises(InvalidToken):
        queue.vault.scoped(owner + 1).decrypt(row["payload_cipher"])
    queue.cancel_pending(owner, request)
    with queue.context(owner) as conn:
        assert (
            conn.execute(
                "SELECT payload_cipher FROM worker_commands WHERE id=%s", (request,)
            ).fetchone()["payload_cipher"]
            is None
        )


async def test_manager_executes_commands_as_self_and_owner_is_preserved(bots):
    _, telegram, _, _, service, owner, shop, serve = bots
    manager = owner + 1
    token = await telegram.registry.invite(owner, shop)
    await telegram.registry.accept_invite(manager, token, "Manager")
    control = await telegram.service_for(manager, shop)
    product = await control.store.create_product("Managed account", "account", owner)
    serve()
    await control.bind(product, "demo:rockstar", owner)
    await control.store.add_stock(product, ["login:password", "other:password"], owner)
    listing = (await control.store.listings(product))[0]
    await control.bump(listing["id"], manual=True)
    sale = await service.marketplace.create_sale("demo:rockstar")
    await service.store.observe(sale)
    await control.process(sale.id)
    assert (await control.store.order(sale.id))["state"] == "delivered"
    actions = await service.store.all(
        "SELECT actor,action FROM audit WHERE action LIKE 'command.%'"
    )
    assert {row["action"] for row in actions} == {
        "command.shop.bind",
        "command.shop.bump",
        "command.shop.process",
    }
    assert {row["actor"] for row in actions} == {manager}
    assert (await telegram.registry.owned(owner, shop))["owner_id"] == owner
    assert {
        row["actor"]
        for row in await service.store.all("SELECT actor FROM audit WHERE action='listing.bind'")
    } == {manager}


@pytest.mark.parametrize(
    "operation,method,payload,result",
    [
        ("shop.chats", "conversations", {"cursor": None}, {"chats": [], "next_cursor": None}),
        (
            "shop.chat",
            "conversation",
            {"target": "chat", "cursor": None},
            {"chat": {"id": "chat"}, "messages": []},
        ),
        ("shop.reply", "reply", {"target": "chat", "text": "Reply"}, {"id": "sent"}),
        ("shop.chat_read", "read_conversation", {"target": "chat"}, None),
        ("shop.chat_deal", "chat_deal", {"target": "chat", "deal_id": "deal"}, {"id": "deal"}),
        (
            "shop.chat_deal_action",
            "chat_deal_action",
            {"target": "chat", "deal_id": "deal", "action": "refund"},
            {"id": "deal", "status": "ROLLED_BACK"},
        ),
    ],
)
async def test_chat_commands_support_owner_manager_and_reject_revoked_access(
    bots, operation, method, payload, result
):
    _, telegram, queue, _, service, owner, shop, serve = bots
    manager = owner + 1
    token = await telegram.registry.invite(owner, shop)
    await telegram.registry.accept_invite(manager, token, "Manager")
    remote = AsyncMock(return_value=result)
    setattr(service.marketplace, method, remote)
    serve()
    for actor in (owner, manager):
        assert await telegram.client.call(actor, shop, operation, **payload) == result
    assert remote.await_count == 2
    await telegram.registry.revoke_member(owner, shop, manager)
    with pytest.raises(ValueError):
        queue.submit(manager, shop, operation, payload, 60)
    assert remote.await_count == 2


@pytest.mark.parametrize("waiting", ["control", "delivery", "promotion", "discontinue"])
async def test_revoked_manager_waiting_for_lock_cannot_call_playerok(bots, monkeypatch, waiting):
    playerok, telegram, queue, worker, service, owner, shop, _ = bots
    manager = owner + 1
    token = await telegram.registry.invite(owner, shop)
    await telegram.registry.accept_invite(manager, token, "Manager")
    product, market, _, sale = await setup_sale(service.store)
    service.marketplace = market
    market.check_connection = AsyncMock(wraps=market.check_connection)
    market.sale = AsyncMock(wraps=market.sale)
    market.promote = AsyncMock(wraps=market.promote)
    market.discontinue = AsyncMock(wraps=market.discontinue)
    operation, payload, gate = "shop.check", {}, service.control_lock
    if waiting == "delivery":
        operation, payload, gate = "shop.process", {"deal_id": sale.id}, service.lock
    elif waiting in {"promotion", "discontinue"}:
        listing = (await service.store.listings(product))[0]
        operation = "shop.bump" if waiting == "promotion" else "shop.discontinue"
        payload, gate = {"listing_id": listing["id"]}, service.promotion_lock
        if waiting == "promotion":
            payload["manual"] = True
    await gate.acquire()
    request = queue.submit(manager, shop, operation, payload, 60)
    row = queue.claim()
    reached = asyncio.Event()
    original_service_for = playerok.service_for

    async def service_for(*args, **kwargs):
        result = await original_service_for(*args, **kwargs)
        reached.set()
        return result

    monkeypatch.setattr(playerok, "service_for", service_for)
    task = asyncio.create_task(worker.handle(row))
    try:
        await asyncio.wait_for(reached.wait(), 3)
        await telegram.registry.revoke_member(owner, shop, manager)
        gate.release()
        await asyncio.wait_for(task, 3)
        assert queue.read(manager, request)["status"] == "cancelled"
        market.check_connection.assert_not_awaited()
        market.sale.assert_not_awaited()
        market.promote.assert_not_awaited()
        market.discontinue.assert_not_awaited()
        assert await service.store.stock_count(product) == 2
        with pytest.raises(ValueError):
            queue.submit(manager, shop, "shop.check", {}, 60)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_manager_can_disable_restore_but_only_owner_can_delete_through_worker(bots):
    playerok, telegram, queue, _, service, owner, shop, serve = bots
    manager = owner + 1
    token = await telegram.registry.invite(owner, shop)
    await telegram.registry.accept_invite(manager, token, "Manager")
    await service.store.create_product("Before deletion", "account", owner)
    serve()
    await telegram.disable(manager, shop)
    assert not (await telegram.registry.managed(manager, shop, include_disabled=True))["enabled"]
    await telegram.registry.restore(manager, shop)
    for platform in (telegram, playerok):
        with pytest.raises(ValueError):
            await platform.delete(manager, shop)
    with pytest.raises(ValueError, match="только владельцу"):
        queue.submit(manager, shop, "shop.delete", {}, 60)
    assert (await telegram.registry.owned(owner, shop))["enabled"]
    result = await telegram.delete(owner, shop)
    assert result["products"] == 1
    assert await telegram.registry.shops(owner) == []
    assert await telegram.registry.shops(manager) == []


async def test_legacy_manager_delete_is_rejected_on_begin_and_execution(bots):
    _, telegram, queue, worker, service, owner, shop, _ = bots
    manager = owner + 1
    token = await telegram.registry.invite(owner, shop)
    await telegram.registry.accept_invite(manager, token, "Manager")
    product = await service.store.create_product("Must remain", "account", owner)
    request = queue.submit(manager, shop, "shop.check", {}, 60)
    with queue.context(manager) as conn:
        conn.execute("UPDATE worker_commands SET operation='shop.delete' WHERE id=%s", (request,))
    row = queue.claim()
    with pytest.raises(ValueError):
        await worker.execute(row)
    assert not queue.begin(request)
    assert queue.read(manager, request)["status"] == "cancelled"
    assert (await telegram.registry.owned(owner, shop))["enabled"]
    assert (await service.store.product(product))["name"] == "Must remain"


async def test_claim_is_atomic_and_crashed_commands_are_never_replayed(bots):
    _, _, queue, _, _, owner, shop, _ = bots
    request = queue.submit(owner, shop, "shop.bump", {"listing_id": 1, "manual": True}, 60)
    claims = await asyncio.gather(asyncio.to_thread(queue.claim), asyncio.to_thread(queue.claim))
    assert sum(row is not None for row in claims) == 1
    assert queue.begin(request)
    queue.recover()
    assert queue.read(owner, request)["status"] == "unknown"
    assert queue.claim() is None


async def test_expired_commands_are_scrubbed_without_execution(bots):
    _, _, queue, _, _, owner, shop, _ = bots
    request = queue.submit(owner, shop, "shop.check", {}, 60)
    with queue.context(owner) as conn:
        conn.execute(
            "UPDATE worker_commands SET expires_at=now()-interval '1 second' WHERE id=%s",
            (request,),
        )
    assert queue.claim() is None
    assert queue.read(owner, request)["status"] == "cancelled"


async def test_only_started_commands_become_unknown_after_recovery(bots):
    _, _, queue, _, _, owner, shop, _ = bots
    request = queue.submit(owner, shop, "shop.check", {}, 60)
    assert queue.claim() is not None
    assert queue.read(owner, request)["status"] == "claimed"
    queue.recover()
    assert queue.read(owner, request)["status"] == "pending"
    row = queue.claim()
    assert str(row["id"]) == request and queue.payload(row) == {}
    assert queue.begin(request)
    queue.recover()
    assert queue.read(owner, request)["status"] == "unknown"
    assert queue.claim() is None


async def test_begin_and_cancellation_are_mutually_exclusive(bots):
    _, _, queue, _, _, owner, shop, _ = bots
    request = queue.submit(owner, shop, "shop.check", {}, 60)
    queue.claim()
    started, cancelled = await asyncio.gather(
        asyncio.to_thread(queue.begin, request),
        asyncio.to_thread(queue.cancel_pending, owner, request),
    )
    assert started != cancelled
    assert queue.read(owner, request)["status"] == ("running" if started else "cancelled")
    if started:
        queue.abort(request)


@pytest.mark.parametrize("interrupt", [False, True])
async def test_an_already_started_delivery_is_not_replayed_or_reclassified_as_unstarted(
    bots, monkeypatch, interrupt
):
    _, _, queue, worker, service, owner, shop, _ = bots
    product, market, _, sale = await setup_sale(service.store)
    service.marketplace = market
    sending, release = asyncio.Event(), asyncio.Event()
    original = market.send_delivery

    async def send(sale, text):
        sending.set()
        await release.wait()
        return await original(sale, text)

    monkeypatch.setattr(market, "send_delivery", send)
    request = queue.submit(owner, shop, "shop.process", {"deal_id": sale.id}, 60)
    row = queue.claim()
    task = asyncio.create_task(worker.handle(row))
    try:
        await asyncio.wait_for(sending.wait(), 3)
        assert not queue.cancel_pending(owner, request)
        with queue.context(owner) as conn:
            conn.execute(
                "UPDATE worker_commands SET expires_at=clock_timestamp()-interval '1 second' "
                "WHERE id=%s",
                (request,),
            )
        assert queue.claim() is None  # Expiry only removes commands which have not started.
        assert queue.read(owner, request)["status"] == "running"
        if interrupt:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
            assert queue.read(owner, request)["status"] == "unknown"
            assert (await service.store.order(sale.id))["state"] == "uncertain"
            queue.recover()
            assert queue.claim() is None
        else:
            release.set()
            await asyncio.wait_for(task, 3)
            assert queue.read(owner, request)["status"] == "done"
            assert (await service.store.order(sale.id))["state"] == "delivered"
        assert await service.store.stock_count(product) == 1
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("waiting", ["network", "control", "delivery", "promotion", "discontinue"])
async def test_expiry_after_waiting_does_not_start_any_api_write(bots, monkeypatch, waiting):
    playerok, _, queue, worker, service, owner, shop, _ = bots
    product, market, _, sale = await setup_sale(service.store)
    service.marketplace = market
    market.sale = AsyncMock(wraps=market.sale)
    market.check_connection = AsyncMock(wraps=market.check_connection)
    market.promote = AsyncMock(wraps=market.promote)
    market.discontinue = AsyncMock(wraps=market.discontinue)
    listing = (await service.store.listings(product))[0]
    operation, payload = "shop.check", {}
    gate = service.control_lock
    if waiting == "network":
        playerok.network_slots = gate = asyncio.Semaphore(0)
    elif waiting == "delivery":
        gate = service.lock
        operation, payload = "shop.process", {"deal_id": sale.id}
    elif waiting in {"promotion", "discontinue"}:
        gate = service.promotion_lock
        operation = "shop.bump" if waiting == "promotion" else "shop.discontinue"
        payload = {"listing_id": listing["id"]}
        if waiting == "promotion":
            payload["manual"] = True
    if waiting != "network":
        await gate.acquire()
    request = queue.submit(owner, shop, operation, payload, 60)
    row = queue.claim()
    reached = asyncio.Event()
    original_service_for = playerok.service_for

    async def service_for(*args, **options):
        result = await original_service_for(*args, **options)
        reached.set()
        return result

    monkeypatch.setattr(playerok, "service_for", service_for)
    task = asyncio.create_task(worker.handle(row))
    try:
        if waiting != "network":
            await asyncio.wait_for(reached.wait(), 3)
        with queue.context(owner) as conn:
            conn.execute(
                "UPDATE worker_commands SET expires_at=clock_timestamp()-interval '1 second' "
                "WHERE id=%s",
                (request,),
            )
        gate.release()
        await asyncio.wait_for(task, 3)
        assert queue.read(owner, request)["status"] == "cancelled"
        market.sale.assert_not_awaited()
        market.check_connection.assert_not_awaited()
        market.promote.assert_not_awaited()
        market.discontinue.assert_not_awaited()
        assert await service.store.stock_count(product) == 2
        assert (await service.store.order(sale.id))["state"] == "received"
        assert (await service.store.listing(listing["id"]))["enabled"] == 1
        assert await service.store.all("SELECT * FROM promotions") == []
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_client_cancel_during_committing_sql_cancels_a_waiting_worker(bots, monkeypatch):
    playerok, telegram, queue, worker, service, owner, shop, _ = bots
    playerok.network_slots = asyncio.Semaphore(0)
    committed, release = threading.Event(), threading.Event()
    original = telegram.queue.submit
    requests = []

    def delayed_submit(*args, **kwargs):
        request = original(*args, **kwargs)
        requests.append(request)
        committed.set()
        assert release.wait(5)
        return request

    monkeypatch.setattr(telegram.queue, "submit", delayed_submit)
    queue.heartbeat()
    client = asyncio.create_task(telegram.client.call(owner, shop, "shop.check"))
    handling = None
    try:
        assert await asyncio.to_thread(committed.wait, 3)
        row = queue.claim()
        handling = asyncio.create_task(worker.handle(row))
        client.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(client, 3)
        assert queue.read(owner, requests[0])["status"] == "cancelled"
        service.marketplace.check_connection = AsyncMock()
        playerok.network_slots.release()
        await asyncio.wait_for(handling, 3)
        service.marketplace.check_connection.assert_not_awaited()
    finally:
        release.set()
        for task in (client, handling):
            if task and not task.done():
                task.cancel()
        await asyncio.gather(client, *([handling] if handling else []), return_exceptions=True)


async def test_shop_worker_restart_reconciles_existing_delivery_without_consuming_more_stock(
    bots, monkeypatch
):
    playerok, _, _, _, service, owner, shop, _ = bots
    product, market, _, sale = await setup_sale(service.store)
    service.marketplace = market
    reserved = await service.store.reserve(sale)
    text = service.store.vault.decrypt(reserved["delivery_cipher"])
    await service.store.prepare_delivery_send(sale.id, [])
    await market.send_delivery(sale, text)

    async def crash():
        raise ConnectionError("injected-health-failure")

    old_job = asyncio.create_task(crash())
    await asyncio.gather(old_job, return_exceptions=True)
    playerok.jobs[shop] = old_job
    row = await playerok.registry.owned(owner, shop)
    monkeypatch.setattr(playerok.registry, "enabled", AsyncMock(return_value=[row]))
    replacement = MockMarketplace(service.store)
    replacement.send_delivery = AsyncMock(wraps=replacement.send_delivery)
    monkeypatch.setattr(
        "shopbot.playerok.platform.PlayerokMarketplace", lambda *a, **kw: replacement
    )
    await playerok.sync_jobs()
    new_service = playerok.services[shop]

    async def delivered():
        while (await new_service.store.order(sale.id))["state"] != "delivered":
            await asyncio.sleep(0.01)

    await asyncio.wait_for(delivered(), 5)
    assert playerok.jobs[shop] is not old_job
    assert await new_service.store.stock_count(product) == 1
    replacement.send_delivery.assert_not_awaited()


async def test_telegram_catalog_works_while_playerok_is_offline(bots):
    _, telegram, queue, _, _, owner, shop, _ = bots
    queue.offline()
    control = await telegram.service_for(owner, shop)
    product = await control.store.create_product("Offline product", "account")
    await control.store.add_stock(product, ["login:password"], owner)
    assert await control.store.stock_count(product) == 1
    with pytest.raises(WorkerUnavailable, match="не запущен"):
        await control.check_connection()


async def test_remote_processing_uses_the_worker_and_does_not_issue_twice(bots):
    _, telegram, _, _, service, owner, shop, serve = bots
    product, market, _, sale = await setup_sale(service.store)
    service.marketplace = market
    serve()
    control = await telegram.service_for(owner, shop)
    await control.process(sale.id)
    assert (await service.store.order(sale.id))["state"] == "delivered"
    assert await control.store.stock_count(product) == 1
    await control.process(sale.id)
    assert await control.store.stock_count(product) == 1
    assert await control.store.due_notifications()  # Outbox waits for Telegram, not the issuer.


async def test_binding_bumping_and_discontinuing_are_owned_worker_commands(bots):
    _, telegram, _, _, service, owner, shop, serve = bots
    product = await service.store.create_product("Generic account", "account")
    await service.store.add_stock(product, ["login:password"], owner)
    serve()
    control = await telegram.service_for(owner, shop)
    lot = await control.bind(product, "demo:custom", owner)
    listing = (await control.store.listings(product))[0]
    assert lot.id == "demo:custom"
    assert "Поднят" in await control.bump(listing["id"], manual=True)
    await control.discontinue(listing["id"], owner)
    assert (await control.store.listing(listing["id"]))["enabled"] == 0
    assert await service.store.setting("mock:lot:demo:custom") == "DISCONTINUED"


async def test_foreign_shop_commands_are_rejected_on_submit_and_execution(bots):
    _, _, queue, worker, _, owner, shop, _ = bots
    with pytest.raises(ValueError, match="недоступен"):
        queue.submit(owner + 1, shop, "shop.delete", {}, 60)
    row = {
        "owner_id": owner + 1,
        "store_id": shop,
        "operation": "shop.delete",
        "payload_cipher": queue.vault.scoped(owner + 1).encrypt("{}"),
    }
    with pytest.raises(ValueError, match="недоступен"):
        await worker.execute(row)


async def test_sdk_errors_cross_the_boundary_without_private_bodies(bots, monkeypatch, caplog):
    playerok, telegram, _, _, _, owner, shop, serve = bots

    async def fail(owner_id, **payload):
        exc = SDKServerError(503, "https://private-host", message="private-session-and-code")
        exc.login_transport = "graphql"
        raise exc

    monkeypatch.setattr(playerok.login, "send_code", fail)
    serve()
    with pytest.raises(ServerError) as error:
        await telegram.login.send_code(owner, "owner@example.com")
    assert error.value.status_code == 503 and error.value.login_transport == "graphql"
    assert "private-" not in caplog.text and "owner@example.com" not in caplog.text


async def test_email_and_second_factor_return_encrypted_sessions_via_worker(bots, monkeypatch):
    playerok, telegram, queue, _, _, owner, shop, serve = bots

    async def confirm(email, code, **options):
        assert email == "owner@example.com" and code == "123456"
        return LoginResult(second_factor_session="temporary-private-session")

    async def second(session, code, **options):
        assert session == "temporary-private-session" and code == "654321"
        return LoginResult(token="private-token")

    monkeypatch.setattr(playerok.login, "confirm_code", confirm)
    monkeypatch.setattr(playerok.login, "confirm_second_factor", second)
    serve()
    result = await telegram.confirm_login(owner, "owner@example.com", "123456")
    assert result.second_factor_session == "temporary-private-session"
    result = await telegram.confirm_second_factor(owner, result.second_factor_session, "654321")
    assert asdict(result)["token"] == "private-token"
    with queue.context(owner) as conn:
        assert (
            conn.execute("SELECT * FROM worker_commands WHERE owner_id=%s", (owner,)).fetchall()
            == []
        )


async def test_recovered_unknown_result_is_reported_without_retry(bots, monkeypatch):
    _, telegram, queue, _, _, owner, shop, _ = bots
    queue.heartbeat()
    original = queue.submit

    def submit(*args, **kwargs):
        request = original(*args, **kwargs)
        queue.claim()
        queue.begin(request)
        queue.recover()
        return request

    monkeypatch.setattr(telegram.queue, "submit", submit)
    with pytest.raises(ResultUnknown):
        await telegram.client.call(owner, shop, "shop.check")


async def test_opening_a_telegram_panel_does_not_recover_inflight_delivery(bots):
    _, telegram, _, _, service, owner, shop, _ = bots
    _, _, _, sale = await setup_sale(service.store)
    await service.store.reserve(sale)
    await service.store.state(sale.id, "sending", "inflight")
    await telegram.service_for(owner, shop)
    assert (await service.store.order(sale.id))["state"] == "sending"


async def test_old_worker_cleanup_does_not_remove_a_new_workers_heartbeat(bots):
    _, _, queue, _, _, _, _, _ = bots
    replacement = CommandQueue(queue.database, queue.vault)
    queue.heartbeat()
    replacement.heartbeat()
    queue.offline()
    assert replacement.available()
    replacement.offline()
    assert not replacement.available()


async def test_remote_deletion_waits_for_delivery_and_preserves_its_command_result(
    bots, monkeypatch
):
    playerok, telegram, _, _, service, owner, shop, serve = bots
    _, market, _, sale = await setup_sale(service.store)
    service.marketplace = market
    started, release = asyncio.Event(), asyncio.Event()
    original = market.send_delivery

    async def send(sale, text):
        started.set()
        await release.wait()
        return await original(sale, text)

    monkeypatch.setattr(market, "send_delivery", send)
    serve()
    control = await telegram.service_for(owner, shop)
    processing = asyncio.create_task(control.process(sale.id))
    deleting = None
    try:
        await asyncio.wait_for(started.wait(), 10)
        deleting = asyncio.create_task(telegram.delete(owner, shop))
        for _ in range(100):
            row = await playerok.registry.owned(owner, shop, include_disabled=True)
            if not row["enabled"]:
                break
            await asyncio.sleep(0.02)
        assert not row["enabled"] and not deleting.done()
        release.set()
        await asyncio.wait_for(processing, 10)
        result = await asyncio.wait_for(deleting, 10)
        assert result["orders"] == 1 and await playerok.registry.shops(owner) == []
    finally:
        release.set()
        if not processing.done():
            processing.cancel()
        if deleting and not deleting.done():
            deleting.cancel()
        await asyncio.gather(processing, *([deleting] if deleting else []), return_exceptions=True)


async def test_commands_execute_in_a_separate_python_process_and_survive_restart(bots):
    playerok, telegram, queue, _, service, owner, shop, _ = bots
    product, _, _, sale = await setup_sale(service.store)
    env = os.environ.copy()
    env.update(
        TEST_MODULE_KEY=playerok.settings.inventory_key,
        TEST_MODULE_OWNER=str(owner),
        TEST_MODULE_SHOP=str(shop),
    )
    script = """
import asyncio, os
from shopbot.async_store import AsyncStore
from shopbot.commands import CommandQueue
from shopbot.config import Settings
from shopbot.playerok.commands import CommandWorker
from shopbot.playerok.platform import ShopPlatform
from shopbot.playerok.service import ShopService
from shopbot.postgres import PostgresDatabase, PostgresStore
from tests.fakes import MockMarketplace
async def main():
    owner, shop = int(os.environ['TEST_MODULE_OWNER']), int(os.environ['TEST_MODULE_SHOP'])
    settings = Settings('', (owner,), '', os.environ['TEST_MODULE_KEY'],
                        database_url=os.environ['TEST_DATABASE_URL'])
    db = PostgresDatabase(settings.database_url)
    platform = ShopPlatform(db, settings)
    store = AsyncStore(PostgresStore(db, shop, platform.vault.scoped(shop), (owner,)))
    await store.recover()
    platform.services[shop] = ShopService(store, MockMarketplace(store))
    queue = CommandQueue(db, platform.vault)
    queue.heartbeat()
    print('READY', flush=True)
    await CommandWorker(platform, queue).run()
asyncio.run(main())
"""
    for _ in range(2):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            script,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            assert (await asyncio.wait_for(process.stdout.readline(), 15)).strip() == b"READY"
            control = await telegram.service_for(owner, shop)
            await control.process(sale.id)
            assert (await control.store.order(sale.id))["state"] == "delivered"
            assert await control.store.stock_count(product) == 1
        finally:
            process.terminate()
            await asyncio.wait_for(process.wait(), 15)


async def test_finance_facade_reaches_worker_and_restores_profit_from_explicit_reference(bots):
    from tests.test_finance_wallet_sync import recent_wallet_tx

    _, telegram, _, _, service, owner, shop, serve = bots
    product, market, _, sale = await setup_sale(service.store)
    service.marketplace = market
    await service.store.finance_set_product_cost(product, "main", "fixed", 2000, 0, owner)
    await service.process(sale.id)
    receipt = recent_wallet_tx("direct-tx", value=7200, fee=1800)
    market.finance_transactions = AsyncMock(return_value={"transactions": [], "next_cursor": None})
    market.finance_verified_deal_transaction = AsyncMock(
        return_value={
            "deal_id": sale.id,
            "item_id": sale.item_id,
            "transaction_id": "direct-tx",
            "deal_status": "CONFIRMED",
            "deal_completed_at": receipt["completed_at"],
        }
    )
    market.finance_transaction = AsyncMock(return_value=receipt)
    control = await telegram.service_for(owner, shop)
    serve()
    assert (await control.finance_transactions("older"))["transactions"] == []
    market.finance_transactions.assert_awaited_once_with("older")
    assert (await control.finance_sync_wallet_page())["received"] == 0
    result = await control.finance_reconcile_pending()
    assert result == {"checked": 1, "matched": 1, "failed": 0, "remaining": 0}
    market.finance_transaction.assert_awaited_once_with("direct-tx")
    assert (await control.finance_reconcile_deal(sale.id))["verified"] is True
    dashboard = await control.store.finance_dashboard(7)
    assert dashboard["profit_cents"] == 5200
    assert dashboard["cost_cents"] == 2000
    assert dashboard["profit"]["sales_count"] == 1


async def test_finance_queue_commands_reject_manager_even_with_direct_queue_access(bots):
    from shopbot.commands import FINANCE_OPERATIONS

    _, telegram, queue, _, _, owner, shop, _ = bots
    manager = owner + 1
    token = await telegram.registry.invite(owner, shop)
    await telegram.registry.accept_invite(manager, token, "Manager")
    for operation in FINANCE_OPERATIONS:
        with pytest.raises(ValueError):
            queue.submit(manager, shop, operation, {}, 60)
