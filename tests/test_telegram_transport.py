import pytest
from cryptography.fernet import Fernet

from shopbot.config import Settings


@pytest.fixture
def configured_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456789:valid-looking-dummy-token")
    monkeypatch.setenv("TELEGRAM_ADMIN_IDS", "123456789")
    monkeypatch.setenv("INVENTORY_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("DATABASE_URL", "postgresql://shopbot:password@localhost:5432/playerok")
    monkeypatch.setenv("PLAYEROK_PROXY", "http://playerok-proxy.example:3128")
    monkeypatch.delenv("TELEGRAM_TRANSPORT", raising=False)


def test_telegram_defaults_to_direct_connection(configured_env):
    assert Settings.load("telegram").telegram_transport == "direct"


def test_unsupported_transport_is_rejected(configured_env, monkeypatch):
    monkeypatch.setenv("TELEGRAM_TRANSPORT", "proxy")
    with pytest.raises(ValueError, match="TELEGRAM_TRANSPORT"):
        Settings.load("telegram")


def test_cloudflare_is_independent_of_playerok_proxy(configured_env, monkeypatch):
    monkeypatch.setenv("TELEGRAM_TRANSPORT", "cloudflare")
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", "https://worker.example/")
    monkeypatch.setenv("PROXY_SECRET", "worker-secret")
    settings = Settings.load("telegram")
    assert settings.telegram_transport == "cloudflare"
    assert settings.proxy == "http://playerok-proxy.example:3128"
    assert settings.telegram_api_base_url == "https://worker.example"
    assert "worker-secret" not in repr(settings)
    assert Settings.load("playerok").telegram_transport == "direct"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://worker.example",
        "https://user:pass@worker.example",
        "https://worker.example/path",
        "https://worker.example?secret=x",
    ],
)
def test_cloudflare_rejects_invalid_url(configured_env, monkeypatch, url):
    monkeypatch.setenv("TELEGRAM_TRANSPORT", "cloudflare")
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", url)
    monkeypatch.setenv("PROXY_SECRET", "worker-secret")
    with pytest.raises(ValueError, match="TELEGRAM_API_BASE_URL"):
        Settings.load("telegram")


def test_cloudflare_requires_secret(configured_env, monkeypatch):
    monkeypatch.setenv("TELEGRAM_TRANSPORT", "cloudflare")
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", "https://worker.example")
    monkeypatch.delenv("PROXY_SECRET", raising=False)
    with pytest.raises(ValueError, match="PROXY_SECRET"):
        Settings.load("telegram")


async def test_cloudflare_session_authenticates_api_and_file_requests():
    from shopbot.telegram.transport import CloudflareSession

    session = CloudflareSession("https://worker.example", "worker-secret")
    try:
        assert session.api.api_url("123:token", "getUpdates") == (
            "https://worker.example/bot123:token/getUpdates"
        )
        assert session.api.file_url("123:token", "photos/test.jpg") == (
            "https://worker.example/file/bot123:token/photos/test.jpg"
        )
        client = await session.create_session()
        assert client.headers["X-Vendora-Secret"] == "worker-secret"
        await session.close()
        recreated = await session.create_session()
        assert recreated.headers["X-Vendora-Secret"] == "worker-secret"
    finally:
        await session.close()
