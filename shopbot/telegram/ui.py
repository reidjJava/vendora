"""Shared Telegram buttons and message splitting."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message

from .context import callback_data

STATE_NAMES = {
    "received": "Новая",
    "waiting_stock": "Ожидает склад",
    "unmapped": "Лот не привязан",
    "paused": "Пауза",
    "queued": "В резерве",
    "sending": "Отправка",
    "uncertain": "Нужна проверка",
    "sent": "Данные отправлены",
    "delivered": "Выдано",
    "held": "Остановлено",
    "cancelled": "Возврат",
}


def keyboard(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=text, callback_data=callback_data(data))
                for text, data in row
            ]
            for row in rows
        ]
    )


async def answer_blocks(message: Message, blocks: list[str], reply_markup):
    """Keep complete inventory entries while respecting Telegram's UTF-16 text limit."""
    texts = []
    for block in blocks:
        # An entire rendered preview can exceed Telegram's limit with non-BMP characters.
        start, size = 0, 0
        for index, char in enumerate(block):
            width = 2 if ord(char) > 0xFFFF else 1
            if size + width > 3900:
                texts.append(block[start:index])
                start, size = index, 0
            size += width
        block = block[start:]
        combined = texts[-1] + "\n\n" + block if texts else block
        if texts and len(combined.encode("utf-16-le")) // 2 <= 3900:
            texts[-1] = combined
        else:
            texts.append(block)
    for index, text in enumerate(texts):
        await message.answer(
            text,
            reply_markup=reply_markup if index == len(texts) - 1 else None,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
