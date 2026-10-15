import asyncio
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from dotenv import dotenv_values

from shopbot.__main__ import initialize
from shopbot.config import Settings
from shopbot.playerok.jobs import periodic


def prepare(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    values = {
        "TELEGRAM_BOT_TOKEN": "98765:test-token",
        "TELEGRAM_ADMIN_IDS": "123,456",
        "PLAYEROK_TOKEN": "",
        "PLAYEROK_MODE": "mock",
        "INVENTORY_KEY": Fernet.generate_key().decode(),
        "POLL_INTERVAL": "15",
        "BUMP_CHECK_INTERVAL": "60",
        "NOTIFICATION_INTERVAL": "5",
        "LOG_LEVEL": "INFO",
        "DATABASE_URL": "postgresql://shopbot:test@127.0.0.1:5432/playerok",
        "REGISTRATION_OPEN": "false",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)


def test_platform_accepts_no_global_playerok_token(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    assert Settings.load().mode == "live"
    monkeypatch.setenv("PLAYEROK_MODE", "live")
    assert Settings.load().playerok_token == ""


def test_config_rejects_non_numeric_admins_and_overly_frequent_polling(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    monkeypatch.setenv("TELEGRAM_ADMIN_IDS", "@somebody")
    with pytest.raises(ValueError, match="числовые"):
        Settings.load()
    monkeypatch.setenv("TELEGRAM_ADMIN_IDS", "123")
    monkeypatch.setenv("POLL_INTERVAL", "1")
    with pytest.raises(ValueError, match="POLL_INTERVAL"):
        Settings.load()


def test_initialize_preserves_key_and_existing_secrets(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    Path(".env.example").write_text("TELEGRAM_BOT_TOKEN=\nINVENTORY_KEY=\n")
    initialize()
    key = dotenv_values(".env")["INVENTORY_KEY"]
    with Path(".env").open("a") as handle:
        handle.write("PLAYEROK_TOKEN=private-token\n")
    initialize()
    assert dotenv_values(".env")["INVENTORY_KEY"] == key
    assert dotenv_values(".env")["PLAYEROK_TOKEN"] == "private-token"
    output = capsys.readouterr().out
    assert key not in output
    assert "private-token" not in output


def test_legacy_mode_setting_cannot_enable_training(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    assert Settings.load().mode == "live"
    monkeypatch.setenv("PLAYEROK_MODE", "live")
    assert Settings.load().mode == "live"


@pytest.mark.parametrize("name", ["Playerok", "Поднятие", "Telegram"])
async def test_worker_failure_and_recovery_retry_without_telegram_alerts(
    shop, monkeypatch, caplog, name
):
    store, _, service = shop
    calls = 0
    sleeps = []

    async def callback():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("private-token")

    async def sleep(delay):
        sleeps.append(delay)
        assert store.setting(f"health:{name}") == ("failed" if calls == 1 else "ok")
        if calls == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr("shopbot.playerok.jobs.asyncio.sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await periodic(name, callback, 15, service)
    assert calls == 2 and sleeps == [30, 15]
    assert store.all("SELECT * FROM outbox") == []
    assert service.last_error == ""
    assert f"Worker {name}: ConnectionError" in caplog.text
    assert "private-token" not in caplog.text


@pytest.mark.parametrize("value", ["4", "121", "invalid"])
def test_playerok_request_timeout_rejects_invalid_range(monkeypatch, tmp_path, value):
    prepare(monkeypatch, tmp_path)
    monkeypatch.setenv("PLAYEROK_REQUEST_TIMEOUT", value)
    with pytest.raises(ValueError, match="PLAYEROK_REQUEST_TIMEOUT"):
        Settings.load()


def test_playerok_request_timeout_uses_default_and_can_be_configured(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    monkeypatch.delenv("PLAYEROK_REQUEST_TIMEOUT", raising=False)
    assert Settings.load().playerok_request_timeout == 30
    monkeypatch.setenv("PLAYEROK_REQUEST_TIMEOUT", "45")
    assert Settings.load().playerok_request_timeout == 45


def test_debug_log_level_is_available(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    assert Settings.load().log_level == "DEBUG"
