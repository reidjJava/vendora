"""Buyer conversations; all Playerok requests go through the command worker."""

from aiohttp import web

from ..chat import MAX_CHAT_REQUEST_BYTES, chat_cursor, chat_id, chat_reply, reply_text
from .http import ApiError, body


def register_chats(app, service):
    async def chats(request):
        current = await service(request)
        cursor = chat_cursor(request.query.get("cursor"))
        return web.json_response(await current.chats(cursor=cursor))

    async def history(request):
        current = await service(request)
        target = chat_id(request.match_info["chat"])
        cursor = chat_cursor(request.query.get("cursor"))
        return web.json_response(await current.chat_history(target, cursor=cursor))

    async def reply(request):
        current = await service(request)
        target = chat_id(request.match_info["chat"])
        # Only the image-enabled route accepts a larger body; catalog limits stay intact.
        value = await body(
            request.clone(client_max_size=MAX_CHAT_REQUEST_BYTES), {"text", "images"}, {"text"}
        )
        images = value.get("images")
        text = chat_reply(value["text"], images)
        options = {"images": images} if "images" in value else {}
        return web.json_response(await current.reply(target, text, **options), status=201)

    async def change_message(request):
        current = await service(request)
        target, message_id = (
            chat_id(request.match_info["chat"]),
            chat_id(request.match_info["message"]),
        )
        remove = request.method == "DELETE"
        value = await body(request, set() if remove else {"text"}, set() if remove else {"text"})
        text = None if remove else reply_text(value["text"])
        return web.json_response(
            await current.change_chat_message(target, message_id, text=text, remove=remove)
        )

    async def deal(request):
        current = await service(request)
        target, deal_id = chat_id(request.match_info["chat"]), chat_id(request.match_info["deal"])
        return web.json_response(await current.chat_deal(target, deal_id))

    async def deal_action(request):
        current = await service(request)
        target, deal_id = chat_id(request.match_info["chat"]), chat_id(request.match_info["deal"])
        value = await body(request, {"action", "problem_type", "text"}, {"action"})
        if value["action"] not in ("sent", "refund", "problem"):
            raise ApiError(400, "Выберите действие со сделкой.")
        options = {}
        if value["action"] == "problem":
            options = {
                "text": reply_text(value.get("text")),
                "problem_type": chat_id(value.get("problem_type")),
            }
        elif set(value) != {"action"}:
            raise ApiError(400, "Проверьте поля действия.")
        return web.json_response(
            await current.chat_deal_action(target, deal_id, value["action"], **options)
        )

    async def read(request):
        current = await service(request)
        target = chat_id(request.match_info["chat"])
        await body(request, set())
        await current.read_chat(target)
        return web.json_response({"read": True})

    prefix = "/api/shops/{shop}/chats"
    app.router.add_get(prefix, chats)
    app.router.add_get(prefix + "/{chat}", history)
    app.router.add_post(prefix + "/{chat}/messages", reply)
    app.router.add_patch(prefix + "/{chat}/messages/{message}", change_message)
    app.router.add_delete(prefix + "/{chat}/messages/{message}", change_message)
    app.router.add_get(prefix + "/{chat}/deals/{deal}", deal)
    app.router.add_post(prefix + "/{chat}/deals/{deal}/actions", deal_action)
    app.router.add_post(prefix + "/{chat}/read", read)
