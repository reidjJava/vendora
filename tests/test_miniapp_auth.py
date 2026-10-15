import pytest

from shopbot.miniapp.auth import AuthenticationError, authenticate
from tests.miniapp_support import TOKEN, signed


def test_verified_telegram_user_and_signature_field():
    actor = authenticate(signed(timestamp=1000, signature="telegram-ed25519"), TOKEN, now=1050)
    assert actor.id == 123 and actor.name == "Алексей"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "auth_date=1",
        "invalid",
        "a" * 16385,
        signed(timestamp=1000) + "&user=forged",
        signed(timestamp=1000).replace("123", "456"),
        signed(timestamp=1000).replace("hash=", "hash=z"),
    ],
)
def test_forged_or_malformed_identity_is_rejected(value):
    with pytest.raises(AuthenticationError):
        authenticate(value, TOKEN, now=1050)


@pytest.mark.parametrize(
    "user",
    [
        {"id": True},
        {"id": -1},
        {"id": 2**63},
        {"id": "123"},
        {"id": 123, "is_bot": True},
        {},
        None,
        [],
        "user",
    ],
)
def test_invalid_user_types_are_rejected(user):
    value = signed(timestamp=1000, user=user)
    with pytest.raises(AuthenticationError):
        authenticate(value, TOKEN, now=1050)


@pytest.mark.parametrize(("timestamp", "now"), [(1000, 4601), (1031, 1000), (-1, 1000)])
def test_expired_and_future_authentication(timestamp, now):
    with pytest.raises(AuthenticationError):
        authenticate(signed(timestamp=timestamp), TOKEN, now=now)


def test_signature_is_bound_to_this_bot():
    with pytest.raises(AuthenticationError):
        authenticate(signed(timestamp=1000), "different-bot-token", now=1050)
