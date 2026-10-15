"""Split read-only status messages within Telegram's UTF-16 limit."""

from aiogram.types import LinkPreviewOptions, Message


async def answer_blocks(message: Message, blocks: list[str]):
    texts = []
    for block in blocks:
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
    for text in texts:
        await message.answer(text, link_preview_options=LinkPreviewOptions(is_disabled=True))
