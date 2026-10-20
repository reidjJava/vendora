from unittest.mock import AsyncMock

import pytest

from shopbot.config import Settings
from shopbot.telegram.handlers import configure_bot_menu
from tests.test_config_and_runtime import prepare


@pytest.mark.parametrize(
    "url",
    [
        "http://app.example.com",
        "https://user:pass@app.example.com",
        "https://app.example.com/path",
        "https://app.example.com?token=secret",
        "https://app.example.com#data",
        "https://app.example.com:invalid",
    ],
)
def test_public_url_requires_https_and_has_no_credentials_or_query(monkeypatch, tmp_path, url):
    prepare(monkeypatch, tmp_path)
    monkeypatch.setenv("MINIAPP_URL", url)
    with pytest.raises(ValueError, match="MINIAPP_URL"):
        Settings.load("miniapp")


def test_miniapp_and_worker_configuration_are_independent(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    monkeypatch.setenv("MINIAPP_URL", "https://app.example.com/")
    monkeypatch.setenv("MINIAPP_PORT", "8090")
    monkeypatch.setenv("TELEGRAM_TRANSPORT", "bad-transport-irrelevant-for-miniapp")
    settings = Settings.load("miniapp")
    assert settings.miniapp_url == "https://app.example.com" and settings.miniapp_port == 8090
    assert settings.telegram_transport == "direct"
    monkeypatch.setenv("MINIAPP_URL", "bad-unused-miniapp-url")
    monkeypatch.setenv("MINIAPP_PORT", "bad-unused-port")
    assert Settings.load("playerok").miniapp_url == ""


@pytest.mark.parametrize("port", ["0", "65536", "not-a-port"])
def test_invalid_miniapp_port_is_rejected(monkeypatch, tmp_path, port):
    prepare(monkeypatch, tmp_path)
    monkeypatch.setenv("MINIAPP_PORT", port)
    with pytest.raises(ValueError):
        Settings.load("miniapp")


@pytest.mark.parametrize("url", ["", "https://app.example.com"])
async def test_telegram_menu_opens_panel_and_hides_start_command(url):
    bot = AsyncMock()
    await configure_bot_menu(bot, url)
    menu = bot.set_chat_menu_button.call_args.kwargs["menu_button"]
    if url:
        assert menu.type == "web_app"
        assert menu.text == "🚀 Открыть панель"
        assert menu.web_app.url == url
    else:
        assert menu.type == "commands"
    assert [item.command for item in bot.set_my_commands.call_args.args[0]] == [
        "help",
        "status",
        "pause",
    ]
