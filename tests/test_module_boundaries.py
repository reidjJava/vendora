import os
import subprocess
import sys

import pytest

from shopbot.config import Settings
from tests.test_config_and_runtime import prepare


@pytest.mark.parametrize(
    ("module", "blocked"),
    [
        ("telegram", ["PlayerokAPI", "shopbot.playerok"]),
        ("playerok", ["aiogram", "shopbot.telegram"]),
        ("miniapp", ["aiogram", "shopbot.telegram", "PlayerokAPI", "shopbot.playerok"]),
    ],
)
def test_each_module_imports_without_the_other_bot_or_sdk(module, blocked):
    script = """
import importlib
import importlib.abc
import sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == p or fullname.startswith(p + '.') for p in BLOCKED):
            raise ImportError('Forbidden dependency: ' + fullname)
sys.meta_path.insert(0, Block())
importlib.import_module('shopbot.' + MODULE + '.runtime')
importlib.import_module('shopbot.' + MODULE + '.__main__')
assert not any(n == p or n.startswith(p + '.') for p in BLOCKED for n in sys.modules)
print('OK')
"""
    result = subprocess.run(
        [sys.executable, "-c", f"MODULE={module!r}\nBLOCKED={blocked!r}\n" + script],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "OK"


def test_playerok_can_load_configuration_without_telegram_credentials(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_ADMIN_IDS", "")
    assert Settings.load("playerok").telegram_token == ""
    with pytest.raises(ValueError, match="TELEGRAM_BOT_TOKEN"):
        Settings.load("telegram")


def test_shared_command_deadline_is_configurable_and_validated(monkeypatch, tmp_path):
    prepare(monkeypatch, tmp_path)
    monkeypatch.setenv("COMMAND_TIMEOUT", "30")
    assert Settings.load("telegram").command_timeout == 30
    monkeypatch.setenv("COMMAND_TIMEOUT", "5")
    with pytest.raises(ValueError, match="COMMAND_TIMEOUT"):
        Settings.load()
