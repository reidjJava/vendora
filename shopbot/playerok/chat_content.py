"""Public chat fields, without leaking raw SDK objects or executable platform markup."""

from urllib.parse import urlsplit

from .chat_events import TEMPLATE, present_message

# Selections are taken from the site's RegularChatMessage fragment. The SDK's
# default selection drops the item, transaction, and deal context of system events.
MESSAGE_FIELDS = """
    id text createdAt deletedAt isRead isEdited isSuspicious
    isBulkMessaging isAutoResponse event imageLinks plTokenAmount
    file { id url filename mime } images { id url filename mime }
    user { id username } eventByUser { id username } eventToUser { id username }
    buttons { text type url }
    item { id slug name price }
    transaction { id value status operation }
    deal {
        id status direction hasProblem
        item { id slug name price }
    }
"""
MESSAGES_QUERY = """
query ChatMessages($pagination: Pagination, $filter: ChatMessageFilter) {
    chatMessages(pagination: $pagination, filter: $filter) {
        edges { node { MESSAGE_FIELDS } }
        pageInfo { hasNextPage endCursor }
    }
}
""".replace("MESSAGE_FIELDS", MESSAGE_FIELDS)
EDIT_MESSAGE_QUERY = """
mutation UpdateChatMessage($input: UpdateChatMessageInput!) {
    updateChatMessage(input: $input) { MESSAGE_FIELDS }
}
""".replace("MESSAGE_FIELDS", MESSAGE_FIELDS)
REMOVE_MESSAGE_QUERY = """
mutation RemoveChatMessage($id: UUID!) {
    removeChatMessage(id: $id) { id deletedAt }
}
"""


def public_url(value):
    if not isinstance(value, str) or len(value) > 8192:
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme == "https"
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not any(ord(char) < 33 for char in value)
        ):
            return value
    except ValueError:
        pass
    return None


def media(message):
    result, seen = [], set()
    sources = [(image.url, image.filename, "image") for image in message.images]
    sources += [(url, None, "image") for url in message.image_links]
    if message.file:
        sources.append((message.file.url, message.file.filename, "file"))
    for url, name, kind in sources:
        safe = public_url(url)
        if safe and safe not in seen:
            seen.add(safe)
            result.append({"url": safe, "name": name or "Вложение", "kind": kind})
    return result


def message_content(message, seller_id):
    template = TEMPLATE.fullmatch((message.text or "").strip())
    event = message.event.value if message.event else template[1] if template else None
    text, system = present_message(
        message.text, message.event.value if message.event else None, message.is_system
    )
    outgoing = message.author_id == seller_id and not system
    deleted = message.deleted_at is not None
    result = {
        "event": event,
        "text": "Сообщение удалено" if deleted else text,
        "outgoing": outgoing,
        "system": system,
        "read": message.is_read,
        "can_edit": outgoing and not deleted and bool(message.text),
        "can_delete": outgoing and not deleted,
        "attachments": [] if deleted else media(message),
        "buttons": [],
    }
    if deleted:
        return result
    for button in message.buttons:
        url = public_url(button.url)
        result["buttons"].append(
            {
                "text": button.text or "Открыть",
                "url": url,
                "type": button.type.value if button.type else None,
            }
        )
    if message.event_by_user:
        result["event_by"] = message.event_by_user.username
    if message.event_to_user:
        result["event_to"] = message.event_to_user.username
    if message.pl_token_amount:
        result["token_amount"] = message.pl_token_amount
    if message.transaction:
        result["transaction"] = {
            "id": message.transaction.id,
            "amount": message.transaction.value,
            "status": message.transaction.status.value if message.transaction.status else "",
            "operation": message.transaction.operation.value
            if message.transaction.operation
            else "",
        }
    item = message.item or (message.deal.item if message.deal else None)
    if item:
        result["item"] = {
            "name": item.name or "Товар",
            "price": item.price,
            "url": "https://playerok.com/products/" + item.slug if item.slug else None,
        }
    if message.deal:
        result["deal"] = deal_content(message.deal)
    return result


def deal_content(deal):
    return {
        "id": deal.id,
        "status": deal.status.value if deal.status else "UNKNOWN",
        "has_problem": deal.has_problem,
        "name": deal.item.name if deal.item else "Сделка",
        "amount": deal.item.price if deal.item else None,
    }
