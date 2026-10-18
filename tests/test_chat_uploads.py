import base64
from unittest.mock import AsyncMock

import pytest

from shopbot.miniapp import uploads as upload_module
from shopbot.miniapp.uploads import IMAGE_PART_SIZE, ImageUploads
from tests.test_chat_features import CHAT, PNG
from tests.test_miniapp_http import headers
from tests.test_miniapp_http import panel as panel

SCOPE = (123, 1, CHAT)
DATA = base64.b64encode(PNG).decode()


def part(data=DATA, *, token=None, offset=0, total=None):
    result = {
        "name": "image.png",
        "data": data,
        "offset": offset,
        "total": len(DATA) if total is None else total,
    }
    if token is not None:
        result["upload_id"] = token
    return result


@pytest.mark.parametrize("scope", [(456, 1, CHAT), (123, 2, CHAT), (123, 1, "other-chat")])
def test_image_parts_cannot_be_read_or_appended_from_another_scope(scope):
    uploads = ImageUploads()
    token = uploads.append(SCOPE, part(DATA[:64]))["upload_id"]
    with pytest.raises(ValueError):
        uploads.append(scope, part(DATA[64:], token=token, offset=64))
    with pytest.raises(ValueError):
        uploads.take(scope, [token])
    uploads.discard(scope, [token])
    uploads.append(SCOPE, part(DATA[64:], token=token, offset=64))
    assert uploads.take(SCOPE, [token]) == [{"name": "image.png", "data": DATA}]
    with pytest.raises(ValueError):
        uploads.take(SCOPE, [token])


def test_out_of_order_parts_and_incomplete_image_cannot_send_a_message():
    uploads = ImageUploads()
    token = uploads.append(SCOPE, part(DATA[:64]))["upload_id"]
    with pytest.raises(ValueError):
        uploads.append(SCOPE, part(DATA[64:], token=token, offset=0))
    with pytest.raises(ValueError):
        uploads.take(SCOPE, [token])
    uploads.append(SCOPE, part(DATA[64:], token=token, offset=64))
    assert uploads.take(SCOPE, [token])[0]["data"] == DATA
    assert uploads.pending == {}


def test_expired_uploads_are_removed_and_cannot_be_sent(monkeypatch):
    clock = [1.0]
    monkeypatch.setattr(upload_module.time, "monotonic", lambda: clock[0])
    uploads = ImageUploads()
    token = uploads.append(SCOPE, part())["upload_id"]
    clock[0] += 601
    with pytest.raises(ValueError):
        uploads.take(SCOPE, [token])
    assert uploads.pending == {}


def test_pending_image_sizes_are_reserved_and_bounded_per_actor_and_globally(monkeypatch):
    monkeypatch.setattr(upload_module, "MAX_CHAT_REQUEST_BYTES", 150)
    monkeypatch.setattr(upload_module, "MAX_PENDING_BYTES", 200)
    uploads = ImageUploads()
    uploads.append(SCOPE, part(DATA[:64]))
    with pytest.raises(ValueError):
        uploads.append(SCOPE, part(DATA[:64]))
    uploads.append((456, 1, CHAT), part(DATA[:64]))
    with pytest.raises(ValueError):
        uploads.append((789, 1, CHAT), part(DATA[:64]))


def test_invalid_completed_image_is_discarded():
    uploads = ImageUploads()
    with pytest.raises(ValueError):
        uploads.append(SCOPE, part("AAAA", total=4))
    assert uploads.pending == {}


def test_cancelled_upload_releases_its_reserved_space():
    uploads = ImageUploads()
    token = uploads.append(SCOPE, part(DATA[:64]))["upload_id"]
    uploads.discard(SCOPE, [token])
    assert uploads.pending == {}
    with pytest.raises(ValueError):
        uploads.take(SCOPE, [token])


async def test_real_http_upload_assembles_large_image_and_sends_it_exactly_once(panel):
    client, platform = panel
    platform.service.reply = AsyncMock(return_value={"id": "sent-image"})
    data = base64.b64encode(PNG.ljust(3 * 1024 * 1024, b"\0")).decode()
    base = f"/api/shops/1/chats/{CHAT}"
    token = None
    for offset in range(0, len(data), IMAGE_PART_SIZE):
        response = await client.post(
            base + "/images",
            headers=headers(),
            json=part(
                data[offset : offset + IMAGE_PART_SIZE], token=token, offset=offset, total=len(data)
            ),
        )
        assert response.status == 200
        result = await response.json()
        token = result["upload_id"]
        assert result["received"] == min(len(data), offset + IMAGE_PART_SIZE)
    assert result["complete"]
    platform.service.reply.assert_not_awaited()
    other_chat = "22222222-2222-4222-8222-222222222222"
    assert (
        await client.post(
            f"/api/shops/1/chats/{other_chat}/messages",
            headers=headers(),
            json={"text": "", "image_uploads": [token]},
        )
    ).status == 400
    assert (
        await client.post(
            base + "/messages", headers=headers(456), json={"text": "", "image_uploads": [token]}
        )
    ).status == 403
    response = await client.post(
        base + "/messages", headers=headers(), json={"text": "", "image_uploads": [token]}
    )
    assert response.status == 201
    platform.service.reply.assert_awaited_once_with(
        CHAT, "", images=[{"name": "image.png", "data": data}]
    )
    replay = await client.post(
        base + "/messages", headers=headers(), json={"text": "", "image_uploads": [token]}
    )
    assert replay.status == 400
    assert platform.service.reply.await_count == 1
