"""Validation shared by the HTTP boundary and the Playerok worker."""

import base64
import binascii
from uuid import UUID


def chat_id(value):
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Неверный идентификатор чата.") from exc


def chat_cursor(value):
    if value is not None and (not isinstance(value, str) or not 1 <= len(value) <= 2048):
        raise ValueError("Неверная страница переписки.")
    return value


def reply_text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        raise ValueError("Введите сообщение от 1 до 4000 символов.")
    return value.strip()


MAX_CHAT_IMAGE_BYTES = 5 * 1024 * 1024
MAX_CHAT_IMAGES_BYTES = 10 * 1024 * 1024
MAX_CHAT_REQUEST_BYTES = 14 * 1024 * 1024 + 65536


def reply_images(value):
    """Validate again in the worker; command payloads are not a trust boundary."""
    if not isinstance(value, list) or len(value) > 4:
        raise ValueError("Можно прикрепить до четырёх изображений.")
    result, total = [], 0
    for image in value:
        if (
            not isinstance(image, dict)
            or set(image) != {"name", "data"}
            or not isinstance(image["name"], str)
            or not 1 <= len(image["name"]) <= 200
            or not isinstance(image["data"], str)
            or len(image["data"]) > (MAX_CHAT_IMAGE_BYTES + 2) // 3 * 4
        ):
            raise ValueError("Проверьте изображение: размер до 5 МБ.")
        try:
            content = base64.b64decode(image["data"], validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("Не удалось прочитать изображение.") from exc
        if content.startswith(b"\x89PNG\r\n\x1a\n"):
            mime, suffix = "image/png", ".png"
        elif content.startswith(b"\xff\xd8\xff"):
            mime, suffix = "image/jpeg", ".jpg"
        elif content.startswith((b"GIF87a", b"GIF89a")):
            mime, suffix = "image/gif", ".gif"
        elif content[:4] == b"RIFF" and content[8:12] == b"WEBP":
            mime, suffix = "image/webp", ".webp"
        else:
            raise ValueError("Поддерживаются изображения JPEG, PNG, GIF и WebP.")
        total += len(content)
        if len(content) > MAX_CHAT_IMAGE_BYTES or total > MAX_CHAT_IMAGES_BYTES:
            raise ValueError("До 5 МБ на изображение и до 10 МБ на сообщение.")
        result.append((content, "image" + suffix, mime))
    return result


def chat_reply(text, images):
    if images is not None:
        reply_images(images)
    if not images:
        return reply_text(text)
    if not isinstance(text, str) or len(text) > 4000:
        raise ValueError("Введите сообщение до 4000 символов.")
    return text.strip()
