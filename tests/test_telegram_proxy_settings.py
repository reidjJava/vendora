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
    monkeypatch.delenv("TELEGRAM_PROXY", raising=False)


def test_telegram_proxy_is_independent_of_playerok_proxy(configured_env, monkeypatch):
    monkeypatch.setenv("TELEGRAM_PROXY", "socks5://alice:secret@proxy.example:1080")
    settings = Settings.load("telegram")

    assert settings.telegram_proxy == "socks5://alice:secret@proxy.example:1080"
    assert settings.proxy == "http://playerok-proxy.example:3128"
    assert "alice" not in repr(settings)
    assert "secret" not in repr(settings)


def test_telegram_proxy_defaults_to_direct_connection(configured_env):
    assert Settings.load("telegram").telegram_proxy == ""


@pytest.mark.parametrize(
    "proxy",
    [
        "https://proxy.example:443",
        "socks4://proxy.example:1080",
        "socks5://",
        "socks5://alice:secret@proxy.example:notaport",
    ],
)
def test_invalid_telegram_proxy_uses_secret_free_error(configured_env, monkeypatch, proxy):
    monkeypatch.setenv("TELEGRAM_PROXY", proxy)
    with pytest.raises(ValueError, match="TELEGRAM_PROXY") as err:
        Settings.load("telegram")
    assert "alice:secret" not in str(err.value)
    assert "proxy.example:notaport" not in str(err.value)


def test_playerok_module_ignores_telegram_proxy(configured_env, monkeypatch):
    monkeypatch.setenv("TELEGRAM_PROXY", "something-invalid://credentials@other.example")
    assert Settings.load("playerok").telegram_proxy == ""


def test_http_proxy_is_supported(configured_env, monkeypatch):
    monkeypatch.setenv("TELEGRAM_PROXY", "http://proxy.example:3128")
    assert Settings.load("telegram").telegram_proxy == "http://proxy.example:3128"
