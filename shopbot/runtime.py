import asyncio
import logging
import subprocess
import sys

from .config import Settings
from .lifecycle import wait_for_exit
from .logging_config import configure_logging

log = logging.getLogger(__name__)


async def run(settings: Settings):
    """Convenience launcher. Both bots still execute in separate Python processes."""
    configure_logging(settings.log_level)
    children, tasks = [], []
    try:
        for module in ("playerok", "telegram"):
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "shopbot",
                f"run-{module}",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            children.append(process)
            tasks.append(asyncio.create_task(process.wait()))
        log.info("Independent Telegram and Playerok processes started")
        done = await wait_for_exit(tasks)
        for task in done:
            if task.result():
                raise RuntimeError("Один из модулей завершился с ошибкой; проверьте его журнал")
    finally:
        for child in children:
            if child.returncode is None:
                try:
                    child.terminate()
                except ProcessLookupError:
                    pass
        try:
            await asyncio.wait_for(asyncio.gather(*(child.wait() for child in children)), 30)
        except TimeoutError:
            for child in children:
                if child.returncode is None:
                    try:
                        child.kill()
                    except ProcessLookupError:
                        pass
            await asyncio.gather(*(child.wait() for child in children), return_exceptions=True)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
