"""Buyer conversations; all Playerok requests go through the command worker."""

from aiohttp import web

from ..chat import chat_cursor, chat_id, reply_text
from .http import body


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
        value = await body(request, {"text"}, {"text"})
        text = reply_text(value["text"])
        return web.json_response(await current.reply(target, text), status=201)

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
    app.router.add_post(prefix + "/{chat}/read", read)
