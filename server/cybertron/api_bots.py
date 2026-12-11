"""Bot routes: CRUD, desktop, control, chat, files (SPEC 4.3)."""

from __future__ import annotations

import asyncio
import logging
import posixpath
from urllib.parse import quote

from aiohttp import web

from . import serialize
from .api_core import kill_on
from .api_util import (
    ApiError, as_str, get_ctx, json_response, path_int, query_int, read_json, require_bot, runtime_call,
)
from .botd_client import BotdError, image_mime

log = logging.getLogger("cybertron.api")

MAX_UPLOAD = 200 * 1024 * 1024
MAX_MESSAGE_CHARS = 100_000
_CHUNK = 64 * 1024


def _bot_reply(bot: dict, status: int = 200) -> web.Response:
    return json_response({"bot": bot, **bot}, status=status)


def _action_reply(ctx, bot_id: int) -> web.Response:
    return json_response({"ok": True, "bot": ctx.bots.get(bot_id)})


# -- CRUD ----------------------------------------------------------------------------------------
async def list_bots(request: web.Request) -> web.Response:
    return json_response({"bots": await get_ctx(request).bots.list_fresh()})


async def create_bot(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    bot = await ctx.bots.create(await read_json(request))
    return _bot_reply(bot, 201)


async def get_bot(request: web.Request) -> web.Response:
    bot = await get_ctx(request).bots.get_fresh(path_int(request, "id"))
    if bot is None:
        raise ApiError(404, "No such program")
    return _bot_reply(bot)


async def update_bot(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    return _bot_reply(await ctx.bots.update(row["id"], await read_json(request)))


async def delete_bot(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    await ctx.bots.delete(row["id"])
    return json_response({"ok": True})


# -- desktop / control -----------------------------------------------------------------------------
async def post_desktop(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    data = await read_json(request)
    bot = await ctx.bots.desktop_action(row["id"], data.get("action"))
    return json_response({"ok": True, "bot": bot})


async def post_control(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    data = await read_json(request)
    holder = data.get("holder")
    if holder not in ("user", "bot"):
        raise ApiError(400, "holder must be 'user' or 'bot'")
    await runtime_call(ctx.runtime.set_control(row["id"], holder), "control change")
    ctx.audit.log("user", "desktop.control", {"slug": row["slug"], "holder": holder})
    ctx.vnc.control_changed(ctx, row["id"], row["slug"], holder)
    ctx.bots.publish(row["id"])
    return _action_reply(ctx, row["id"])


async def get_screenshot(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    data, mime = await ctx.bots.screenshot(row["id"], row["slug"])
    return web.Response(body=data, content_type=mime, headers={"Cache-Control": "no-store"})


# -- chat --------------------------------------------------------------------------------------------
async def list_messages(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    limit = query_int(request, "limit", 100, 1, 500)
    before = query_int(request, "before", None, 1, 2**62)
    sql = f"SELECT {serialize.MESSAGE_COLUMNS} FROM messages WHERE bot_id=?"
    params: list = [row["id"]]
    if before is not None:
        sql += " AND id < ?"
        params.append(before)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit + 1)
    rows = ctx.db.q(sql, params)
    has_more = len(rows) > limit
    rows = rows[:limit]
    rows.reverse()
    messages = [serialize.message(r) for r in rows]
    # A message that is streaming right now: the stored text lags by up to two seconds. Serve
    # what has been published as deltas so far, so the client can join the next delta by offset.
    live_fn = getattr(ctx.runtime, "live_messages", None)
    live = live_fn(row["id"]) if live_fn is not None else {}
    if live:
        for message in messages:
            text = live.get(message["id"])
            if text is not None:
                message.update(content=text["content"], reasoning=text["reasoning"], streaming=True)
    return json_response({"messages": messages, "has_more": has_more})


async def post_message(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    data = await read_json(request)
    text = as_str(data, "text", max_len=MAX_MESSAGE_CHARS, required=True)
    if kill_on(ctx):
        raise ApiError(409, "The kill switch is on. Turn it off to run programs.")
    message = await runtime_call(ctx.runtime.submit(row["id"], text), "message")
    return json_response({"ok": True, "message": message})


async def post_stop(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    await runtime_call(ctx.runtime.stop(row["id"]), "stop")
    ctx.audit.log("user", "bot.stop", {"slug": row["slug"]})
    ctx.bots.publish(row["id"])
    return _action_reply(ctx, row["id"])


async def post_pause(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    await ctx.bots.set_paused(row["id"], True)
    return _action_reply(ctx, row["id"])


async def post_resume(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    await ctx.bots.set_paused(row["id"], False)
    return _action_reply(ctx, row["id"])


async def post_reset(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    await runtime_call(ctx.runtime.reset(row["id"]), "reset")
    ctx.audit.log("user", "bot.reset", {"slug": row["slug"]})
    ctx.bots.publish(row["id"])
    return _action_reply(ctx, row["id"])


async def get_message_image(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    mid = path_int(request, "mid")
    msg = ctx.db.one("SELECT image FROM messages WHERE id=? AND bot_id=?", (mid, row["id"]))
    if msg is None or msg["image"] is None:
        raise ApiError(404, "No image for that message")
    data = bytes(msg["image"])
    mime = image_mime(data)
    if not mime.startswith("image/"):
        raise ApiError(404, "No image for that message")
    return web.Response(body=data, content_type=mime, headers={"Cache-Control": "private, max-age=86400"})


# -- files -------------------------------------------------------------------------------------------
def _botd_api_error(exc: BotdError) -> ApiError:
    if exc.status == 503:
        return ApiError(503, "The desktop is not running")
    if 400 <= exc.status < 500:
        return ApiError(exc.status, exc.message)
    return ApiError(502, exc.message)


def _file_path(request: web.Request, required: bool) -> str:
    path = request.query.get("path", "")
    if len(path) > 4096 or "\x00" in path:
        raise ApiError(400, "Invalid path")
    if required and not path.strip():
        raise ApiError(400, "path is required")
    return path


async def list_files(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    try:
        listing = await ctx.botd.list_files(row["slug"], _file_path(request, False))
    except BotdError as exc:
        raise _botd_api_error(exc)
    return json_response(listing)


def _disposition(name: str) -> str:
    name = name.replace("\r", "").replace("\n", "") or "file"
    fallback = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in name)
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


async def get_file(request: web.Request) -> web.StreamResponse:
    ctx = get_ctx(request)
    row = require_bot(request)
    path = _file_path(request, True)
    try:
        async with ctx.botd.open_file(row["slug"], path) as stream:
            # Bot-written content is untrusted: always a download, never rendered in our origin.
            headers = {
                "Content-Type": "application/octet-stream",
                "Content-Disposition": _disposition(stream.name or posixpath.basename(path)),
                "Cache-Control": "no-store",
            }
            if stream.size is not None:
                headers["Content-Length"] = str(stream.size)
            response = web.StreamResponse(headers=headers)
            await response.prepare(request)
            # The declared size came from the bot's side of the socket. Never put more bytes on
            # the wire than the Content-Length we sent (the surplus would be read by the browser
            # as the next response on this connection), and never leave a short body open.
            remaining = stream.size
            try:
                async for chunk in stream.chunks():
                    if remaining is not None:
                        if len(chunk) > remaining:
                            chunk = chunk[:remaining]
                        remaining -= len(chunk)
                    if chunk:
                        await response.write(chunk)
                    if remaining == 0:
                        break
                if remaining:
                    raise ConnectionError("file ended before its declared size")
                await response.write_eof()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Headers are already out; all we can do is cut the connection short.
                log.info("download of %s from %s aborted: %s", path, row["slug"], exc)
                if request.transport is not None:
                    request.transport.close()
            return response
    except BotdError as exc:
        raise _botd_api_error(exc)


async def put_file(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    path = _file_path(request, True)
    length = request.content_length
    if length is not None and length > MAX_UPLOAD:
        raise ApiError(413, "File is larger than 200 MB")
    state = {"too_big": False, "size": 0}

    async def body():
        async for chunk in request.content.iter_chunked(_CHUNK):
            state["size"] += len(chunk)
            if state["size"] > MAX_UPLOAD:
                state["too_big"] = True
                raise ApiError(413, "File is larger than 200 MB")
            yield chunk

    try:
        result = await ctx.botd.write_file(row["slug"], path, body())
    except BotdError as exc:
        if state["too_big"]:
            raise ApiError(413, "File is larger than 200 MB")
        raise _botd_api_error(exc)
    except ApiError:
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if state["too_big"]:
            raise ApiError(413, "File is larger than 200 MB")
        log.exception("upload to %s failed", row["slug"])
        raise ApiError(502, f"Upload failed: {exc}")
    ctx.audit.log("user", "file.upload", {"slug": row["slug"], "path": path, "size": state["size"]})
    out = {"ok": True, "size": state["size"]}
    if isinstance(result, dict):
        out.update({k: v for k, v in result.items() if k in ("path", "size", "name")})
    return json_response(out)


def setup_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/bots", list_bots)
    r.add_post("/api/bots", create_bot)
    r.add_get(r"/api/bots/{id:\d+}", get_bot)
    r.add_put(r"/api/bots/{id:\d+}", update_bot)
    r.add_delete(r"/api/bots/{id:\d+}", delete_bot)
    r.add_post(r"/api/bots/{id:\d+}/desktop", post_desktop)
    r.add_post(r"/api/bots/{id:\d+}/control", post_control)
    r.add_get(r"/api/bots/{id:\d+}/screenshot", get_screenshot)
    r.add_get(r"/api/bots/{id:\d+}/messages", list_messages)
    r.add_post(r"/api/bots/{id:\d+}/messages", post_message)
    r.add_post(r"/api/bots/{id:\d+}/stop", post_stop)
    r.add_post(r"/api/bots/{id:\d+}/pause", post_pause)
    r.add_post(r"/api/bots/{id:\d+}/resume", post_resume)
    r.add_post(r"/api/bots/{id:\d+}/reset", post_reset)
    r.add_get(r"/api/bots/{id:\d+}/messages/{mid:\d+}/image", get_message_image)
    r.add_get(r"/api/bots/{id:\d+}/files", list_files)
    r.add_get(r"/api/bots/{id:\d+}/file", get_file)
    r.add_put(r"/api/bots/{id:\d+}/file", put_file)
