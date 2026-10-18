import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet

from shopbot.commands import CommandClient
from shopbot.config import Settings
from shopbot.playerok.platform import ShopPlatform
from shopbot.telegram.notifications import NotificationSupervisor


@pytest.mark.parametrize("repeat_cancel", [False, True])
async def test_cancellation_waits_for_sql_submission_and_cancels_its_actual_id(repeat_cancel):
    entered, release = threading.Event(), threading.Event()
    inserted, cancelled = [], []

    def submit(*args, request_id):
        entered.set()
        assert release.wait(5)
        inserted.append(request_id)
        return request_id

    queue = SimpleNamespace(
        available=lambda: True,
        submit=submit,
        cancel_pending=lambda owner, request: cancelled.append((owner, request)),
    )
    task = asyncio.create_task(CommandClient(queue).call(12, 34, "shop.bump", listing_id=56))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        if repeat_cancel:
            task.cancel()
            await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        assert len(inserted) == 1 and cancelled == [(12, inserted[0])]
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def fake_service():
    return SimpleNamespace(
        active=True,
        control_lock=asyncio.Lock(),
        lock=asyncio.Lock(),
        promotion_lock=asyncio.Lock(),
        marketplace=SimpleNamespace(close=AsyncMock()),
    )


@pytest.mark.parametrize("exit_kind", ["error", "normal", "cancelled"])
async def test_supervisor_restarts_an_exited_shop_once_and_closes_its_old_session(exit_kind):
    platform = ShopPlatform(None, Settings("", (), "", Fernet.generate_key().decode()))
    row = {"id": 1, "credentials_cipher": "version"}
    platform.registry = SimpleNamespace(enabled=AsyncMock(return_value=[row]))
    old_service, new_service = fake_service(), fake_service()

    async def exit_task():
        if exit_kind == "error":
            raise ConnectionError("private-error")
        if exit_kind == "cancelled":
            raise asyncio.CancelledError

    old_job = asyncio.create_task(exit_task())
    await asyncio.gather(old_job, return_exceptions=True)
    platform.services[1] = old_service
    platform.jobs[1] = old_job
    platform._session_versions[1] = "version"
    started = asyncio.Event()

    async def replacement(service):
        assert service is new_service
        started.set()
        await asyncio.Event().wait()

    platform.load = AsyncMock(return_value=new_service)
    platform._shop_job = replacement
    try:
        await platform.sync_jobs()
        await asyncio.wait_for(started.wait(), 1)
        replacement_job = platform.jobs[1]
        assert replacement_job is not old_job and not replacement_job.done()
        assert not old_service.active
        old_service.marketplace.close.assert_awaited_once()
        await platform.sync_jobs()
        assert platform.jobs[1] is replacement_job
        platform.load.assert_awaited_once_with(row)
    finally:
        await platform.close()


async def test_supervisor_does_not_restart_a_disabled_shop():
    platform = ShopPlatform(None, Settings("", (), "", Fernet.generate_key().decode()))
    platform.registry = SimpleNamespace(enabled=AsyncMock(return_value=[]))
    old_job = asyncio.create_task(asyncio.sleep(0))
    await old_job
    service = fake_service()
    platform.jobs[1], platform.services[1] = old_job, service
    platform.load = AsyncMock()
    await platform.sync_jobs()
    platform.load.assert_not_awaited()
    assert platform.jobs == {} and platform.services == {}
    service.marketplace.close.assert_awaited_once()


async def test_failed_session_close_cannot_leave_an_inactive_service_cached():
    platform = ShopPlatform(None, Settings("", (), "", Fernet.generate_key().decode()))
    service = fake_service()
    service.marketplace.close.side_effect = ConnectionError("private-close-error")
    platform.services[1] = service
    platform._session_versions[1] = "version"
    with pytest.raises(ConnectionError):
        await platform.stop_shop(1)
    assert platform.services == {} and platform._session_versions == {}


async def test_notification_shops_keep_polling_independently_while_one_send_is_slow():
    first_started, release_first = asyncio.Event(), asyncio.Event()
    second_sent, second_sent_again = asyncio.Event(), asyncio.Event()
    pending = {1: [1], 2: [2]}
    active = [{"id": 1}, {"id": 2}]
    results = []

    async def enabled():
        return list(active)

    async def load(row):
        shop = row["id"]

        async def due():
            return [
                {
                    "id": item,
                    "admin_id": shop,
                    "event_key": "test",
                    "text": "purchase",
                    "attempts": 0,
                }
                for item in list(pending[shop])
            ]

        async def result(item, success, **options):
            assert success
            pending[shop].remove(item["id"])
            results.append(item["id"])
            if item["id"] == 2:
                second_sent.set()
            elif item["id"] == 3:
                second_sent_again.set()

        return SimpleNamespace(
            store=SimpleNamespace(
                due_notifications=due,
                prepare_notification=AsyncMock(return_value=True),
                notification_result=result,
            )
        )

    async def send(owner, text, **options):
        if owner == 1:
            first_started.set()
            await release_first.wait()

    supervisor = NotificationSupervisor(
        SimpleNamespace(registry=SimpleNamespace(enabled=enabled), load=load),
        SimpleNamespace(send_message=send),
        interval=0.01,
        concurrency=2,
    )
    try:
        await supervisor.sync_jobs()
        await asyncio.wait_for(first_started.wait(), 1)
        await asyncio.wait_for(second_sent.wait(), 1)
        pending[2].append(3)
        await asyncio.wait_for(second_sent_again.wait(), 1)
        assert results == [2, 3]
        assert len(supervisor.jobs) == 2
        active.pop(0)
        await supervisor.sync_jobs()
        assert set(supervisor.jobs) == {2}
        assert pending[1] == [1]  # Cancelling an unfinished send does not mark it delivered.
    finally:
        release_first.set()
        await supervisor.close()
    assert supervisor.jobs == {}


async def test_notification_http_parallelism_is_bounded_without_duplicate_shop_jobs():
    in_flight, maximum = 0, 0
    release, saturated = asyncio.Event(), asyncio.Event()
    rows = [{"id": i} for i in range(6)]

    async def load(row):
        async def due():
            return [
                {
                    "id": row["id"],
                    "admin_id": row["id"],
                    "event_key": "test",
                    "text": "purchase",
                    "attempts": 0,
                }
            ]

        return SimpleNamespace(
            store=SimpleNamespace(
                due_notifications=due,
                prepare_notification=AsyncMock(return_value=True),
                notification_result=AsyncMock(),
            )
        )

    async def send(*args, **options):
        nonlocal in_flight, maximum
        in_flight += 1
        maximum = max(maximum, in_flight)
        if in_flight == 2:
            saturated.set()
        try:
            await release.wait()
        finally:
            in_flight -= 1

    supervisor = NotificationSupervisor(
        SimpleNamespace(registry=SimpleNamespace(enabled=AsyncMock(return_value=rows)), load=load),
        SimpleNamespace(send_message=send),
        interval=60,
        concurrency=2,
    )
    try:
        await supervisor.sync_jobs()
        await asyncio.wait_for(saturated.wait(), 1)
        original_jobs = dict(supervisor.jobs)
        await supervisor.sync_jobs()
        assert supervisor.jobs == original_jobs and maximum == 2
    finally:
        release.set()
        await supervisor.close()
    assert in_flight == 0
