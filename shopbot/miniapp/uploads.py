"""Bounded, short-lived image parts scoped to the authenticated actor, shop and chat."""

import re
import secrets
import time
from dataclasses import dataclass, field

from ..chat import MAX_CHAT_IMAGE_BYTES, MAX_CHAT_REQUEST_BYTES, reply_images

IMAGE_PART_SIZE = 512 * 1024  # Base64 characters; each HTTP body stays below 1 MB.
MAX_PENDING_BYTES = 64 * 1024 * 1024
MAX_PENDING_IMAGES = 128
MAX_ACTOR_IMAGES = 8
UPLOAD_LIFETIME = 600


@dataclass
class PendingImage:
    scope: tuple[int, int, str]
    name: str
    total: int
    expires: float
    size: int = 0
    parts: list[str] = field(default_factory=list)


class ImageUploads:
    def __init__(self):
        self.pending: dict[str, PendingImage] = {}

    def _expire(self):
        now = time.monotonic()
        for token, image in list(self.pending.items()):
            if image.expires <= now:
                del self.pending[token]

    def discard(self, scope: tuple[int, int, str], tokens):
        self._expire()
        if (
            not isinstance(tokens, list)
            or len(tokens) > 4
            or not all(isinstance(token, str) for token in tokens)
        ):
            raise ValueError("Проверьте прикреплённые изображения.")
        for token in tokens:
            image = self.pending.get(token)
            if image is not None and image.scope == scope:
                del self.pending[token]

    def append(self, scope: tuple[int, int, str], value: dict) -> dict:
        self._expire()
        name, data = value.get("name"), value.get("data")
        offset, total, token = value.get("offset"), value.get("total"), value.get("upload_id")
        if (
            not isinstance(name, str)
            or not 1 <= len(name) <= 200
            or not isinstance(data, str)
            or not 1 <= len(data) <= IMAGE_PART_SIZE
            or re.fullmatch(r"[A-Za-z0-9+/]*={0,2}", data) is None
            or type(offset) is not int
            or offset < 0
            or offset % 4
            or type(total) is not int
            or not 0 < total <= (MAX_CHAT_IMAGE_BYTES + 2) // 3 * 4
            or total % 4
            or len(data) % 4
            or offset + len(data) > total
            or ("=" in data and offset + len(data) != total)
        ):
            raise ValueError("Не удалось прочитать часть изображения. Выберите файл заново.")
        if token is None:
            if offset != 0:
                raise ValueError("Начните загрузку изображения заново.")
            reserved = sum(image.total for image in self.pending.values())
            actor_reserved = sum(
                image.total for image in self.pending.values() if image.scope[0] == scope[0]
            )
            actor_images = sum(image.scope[0] == scope[0] for image in self.pending.values())
            if (
                reserved + total > MAX_PENDING_BYTES
                or actor_reserved + total > MAX_CHAT_REQUEST_BYTES
                or len(self.pending) >= MAX_PENDING_IMAGES
                or actor_images >= MAX_ACTOR_IMAGES
            ):
                raise ValueError(
                    "Дождитесь завершения текущей загрузки или повторите через 10 минут."
                )
            token = secrets.token_urlsafe(32)
            image = PendingImage(scope, name, total, time.monotonic() + UPLOAD_LIFETIME)
            self.pending[token] = image
        else:
            image = self.pending.get(token) if isinstance(token, str) else None
            if image is None or image.scope != scope:
                raise ValueError("Загрузка недоступна или истекла. Отправьте изображение заново.")
        if image.name != name or image.total != total or image.size != offset:
            raise ValueError("Порядок частей изображения нарушен. Начните загрузку заново.")
        image.parts.append(data)
        image.size += len(data)
        if image.size == image.total:
            try:
                reply_images([{"name": image.name, "data": "".join(image.parts)}])
            except ValueError:
                del self.pending[token]
                raise
        return {"upload_id": token, "received": image.size, "complete": image.size == image.total}

    def take(self, scope: tuple[int, int, str], tokens) -> list[dict]:
        self._expire()
        if (
            not isinstance(tokens, list)
            or not 1 <= len(tokens) <= 4
            or not all(isinstance(token, str) for token in tokens)
            or len(set(tokens)) != len(tokens)
        ):
            raise ValueError("Проверьте прикреплённые изображения.")
        images = [self.pending.get(token) for token in tokens]
        if any(
            image is None or image.scope != scope or image.size != image.total for image in images
        ):
            raise ValueError("Загрузка недоступна или не завершена. Отправьте изображение заново.")
        result = [{"name": image.name, "data": "".join(image.parts)} for image in images]
        reply_images(result)
        # Consume before queuing the message: a replay cannot send the same upload twice.
        for token in tokens:
            del self.pending[token]
        return result
