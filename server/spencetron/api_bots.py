"""Bot routes: CRUD, desktop, control, chat, files (SPEC 4.3)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import posixpath
from urllib.parse import quote

from aiohttp import web

from spencetron_common import images as imagelib

from . import attachments, binaries, documents, serialize
from .bots import AVATAR_MAX_BYTES, AVATAR_TYPES
from .api_core import kill_on
from .api_util import (
    ApiError, as_str, get_ctx, json_response, path_int, query_int, read_json, require_bot, runtime_call,
)
from .botd_client import BotdError, image_mime
from .runtime import user_images_that_fit

log = logging.getLogger("spencetron.api")

MAX_UPLOAD = 1024 * 1024 * 1024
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


async def put_order(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    data = await read_json(request)
    return json_response({"bots": ctx.bots.reorder(data.get("order"))})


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


# -- picture -------------------------------------------------------------------------------------------
async def get_avatar(request: web.Request) -> web.Response:
    """The program's picture (SPEC Deviations "Program picture"): the image headers of the chat
    pictures, ETag = the bot's avatar_version, so a client asks with If-None-Match and an
    unchanged picture costs a 304."""
    ctx = get_ctx(request)
    row = require_bot(request)
    pic = ctx.db.one("SELECT data, version FROM bot_avatars WHERE bot_id=?", (row["id"],))
    if pic is None or pic["data"] is None:
        raise ApiError(404, "This program has no picture")
    data = bytes(pic["data"])
    mime = imagelib.sniff(data)
    if mime not in AVATAR_TYPES:
        raise ApiError(404, "This program has no picture")
    return _image_response(request, data, mime)


async def put_avatar(request: web.Request) -> web.Response:
    """Raw body: the picture. Judged by its content, never by Content-Type."""
    ctx = get_ctx(request)
    row = require_bot(request)
    if request.content_length is not None and request.content_length > AVATAR_MAX_BYTES:
        raise ApiError(413, "The picture is %s; the limit is %s" % (
            imagelib.human_size(request.content_length), imagelib.human_size(AVATAR_MAX_BYTES)))
    data = bytearray()
    async for chunk in request.content.iter_chunked(_CHUNK):
        data += chunk
        if len(data) > AVATAR_MAX_BYTES:
            raise ApiError(413, "The picture is larger than %s" % imagelib.human_size(AVATAR_MAX_BYTES))
    if not data:
        raise ApiError(400, "The upload is empty")
    return _action_reply_bot(ctx.bots.set_avatar(row["id"], bytes(data)))


async def delete_avatar(request: web.Request) -> web.Response:
    ctx = get_ctx(request)
    row = require_bot(request)
    return _action_reply_bot(ctx.bots.remove_avatar(row["id"]))


def _action_reply_bot(bot: dict) -> web.Response:
    return json_response({"ok": True, "bot": bot})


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
    messages = [serialize.message(r) for r in serialize.attach_images(ctx.db, rows)]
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
    """A chat message: JSON ``{"text"}``, or ``multipart/form-data`` with a ``text`` field and
    up to 8 ``image`` (pictures) and ``file`` (Word .docx) parts together (SPEC 4.3).
    Multipart rather than base64 in JSON: attachments are streamed part by part under their own
    size cap instead of raising the 4 MB JSON limit to over 100 MB for every route, and the
    CSRF header and Origin checks apply as to any POST."""
    ctx = get_ctx(request)
    row = require_bot(request)
    if request.content_type != "multipart/form-data":
        data = await read_json(request)
        text = as_str(data, "text", max_len=MAX_MESSAGE_CHARS, required=True)
        if kill_on(ctx):
            raise ApiError(409, "The kill switch is on. Turn it off to run programs.")
        message = await runtime_call(ctx.runtime.submit(row["id"], text), "message")
        return json_response({"ok": True, "message": message})

    if kill_on(ctx):                    # before megabytes are read for nothing
        raise ApiError(409, "The kill switch is on. Turn it off to run programs.")
    text, images, files = await attachments.read_multipart(request)
    text = as_str({"text": text}, "text", max_len=MAX_MESSAGE_CHARS)
    if not images and not files:
        if not text:
            raise ApiError(400, "text is required")
        message = await runtime_call(ctx.runtime.submit(row["id"], text), "message")
        return json_response({"ok": True, "message": message})
    vision, protocol, context_tokens = ctx.runtime.vision_info(row["id"])
    seen = 0
    if images and vision:
        # No imaging library, so nothing can be scaled down here: what the model's API would
        # reject is refused now, with the reason, instead of failing the run later. Documents
        # are plain text, so they need neither vision nor a picture provider's limits. Refused
        # before delivery: nothing is saved in the inbox for a message that is not accepted.
        for index, image in enumerate(images, 1):
            problem = attachments.provider_problem(protocol, image["size"], image["width"], image["height"])
            if problem:
                raise ApiError(413, 'Image %d ("%s") cannot be sent to this program\'s model: %s. '
                                    "Make it smaller and attach it again." % (index, image["name"], problem))
        # The same rule the runtime applies to the newest message with pictures (select_images).
        seen = user_images_that_fit(
            [attachments.image_tokens(image["width"], image["height"]) for image in images], context_tokens)
    reason = await attachments.deliver(ctx.botd, row["slug"], images, files)
    saved = sum(1 for image in images if image.get("path"))
    files_saved = sum(1 for item in files if item.get("path"))
    if images:
        ctx.audit.log("user", "message.images", {
            "slug": row["slug"], "count": len(images), "bytes": sum(image["size"] for image in images),
            "saved": saved, **({"not_saved": reason} if reason else {})})
    if files:
        ctx.audit.log("user", "message.files", {
            "slug": row["slug"], "count": len(files), "bytes": sum(item["size"] for item in files),
            "saved": files_saved, **({"not_saved": reason} if reason else {})})
    message = await runtime_call(
        ctx.runtime.submit(row["id"], text, images=images, files=files, delivery_error=reason), "message")
    notes = []
    if images and saved != len(images):
        notes.append("The images could not be saved to the program's inbox (%s). The message was still sent."
                     % (reason or "unknown reason"))
    if files and files_saved != len(files):
        noun = "documents" if all(item.get("kind") != "binary" for item in files) else "files"
        notes.append("The %s could not be saved to the program's inbox (%s). The message was still sent."
                     % (noun, reason or "unknown reason"))
    if vision and seen < len(images):
        # Said now, not discovered from a puzzled answer: the model is told the same thing.
        notes.append("%s: pictures may take up to a quarter of this model's context window (%d tokens), and "
                     "these need more. %s Smaller pictures, fewer at a time, or a model with a larger context "
                     "window avoid this." % (
                         "The model will not see %s" % ("this image" if len(images) == 1 else "these images")
                         if not seen else "The model will only see the first %d of these %d images" % (seen, len(images)),
                         context_tokens,
                         "The files are in the program's inbox, where it can open them one at a time."
                         if saved else ""))
    return json_response({"ok": True, "message": message, "attachments": {
        "count": len(images), "saved": saved, "files": len(files), "files_saved": files_saved,
        "vision": vision, "seen": seen, "note": " ".join(notes)}})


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
    return _image_response(request, data, mime)


# Stored pictures are served as what their bytes are (one of four raster types, never the type
# a client claimed), with sniffing off, and a policy that lets the response do nothing at all
# should a browser ever open it as a document.
#
# Row ids are not identities: SQLite hands the id of a deleted row out again, so after a
# conversation reset the same URL can name a different picture. Hence "no-cache" (a stored copy
# is only used after asking) with an ETag made from the bytes: an unchanged picture costs a 304.
_IMAGE_HEADERS = {
    "Cache-Control": "private, no-cache",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Content-Disposition": "inline",
}


def _image_response(request: web.Request, data: bytes, mime: str) -> web.Response:
    etag = '"%s"' % hashlib.sha256(data).hexdigest()[:32]
    headers = dict(_IMAGE_HEADERS, ETag=etag)
    asked = request.headers.get("If-None-Match", "")
    if etag in [tag.strip().removeprefix("W/") for tag in asked.split(",")]:
        return web.Response(status=304, headers=headers)
    return web.Response(body=data, content_type=mime, headers=headers)


async def get_message_attachment(request: web.Request) -> web.Response:
    """One picture the user attached to a message (SPEC 4.3)."""
    ctx = get_ctx(request)
    row = require_bot(request)
    mid = path_int(request, "mid")
    image = ctx.db.one("SELECT data FROM message_images WHERE id=? AND message_id=? AND bot_id=?",
                       (path_int(request, "iid"), mid, row["id"]))
    if image is None or image["data"] is None:
        raise ApiError(404, "No such image")
    data = bytes(image["data"])
    mime = imagelib.sniff(data)
    if not mime:
        raise ApiError(404, "No such image")
    return _image_response(request, data, mime)


def _not_modified(request: web.Request, etag: str) -> bool:
    asked = request.headers.get("If-None-Match", "")
    return etag in [tag.strip().removeprefix("W/") for tag in asked.split(",")]


def _file_download_headers(name: str, fallback: str, etag: str) -> dict[str, str]:
    filename = attachments.clean_name(name, fallback)
    return {
        "Cache-Control": "private, no-cache",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Content-Disposition": "attachment; filename=\"%s\"; filename*=UTF-8''%s"
                               % (fallback, quote(filename, safe="")),
        "ETag": etag,
    }


def _attached_file_type(data: bytes) -> tuple[str, str]:
    """(content type, fallback download name) from the first bytes, or 404."""
    if documents.is_docx(data):
        return documents.DOCX_MIME, "document.docx"
    if binaries.is_pe(data):
        return binaries.PE_MIME, "program.exe"
    raise ApiError(404, "No such file")


async def get_message_file(request: web.Request) -> web.Response:
    """One file the user attached to a message (Word .docx or a Windows .exe/.dll), always a
    download. Small files come from the ``data`` BLOB; files over the spill threshold are
    streamed from ``<data_dir>/attachments/<disk_name>`` in 1 MiB chunks."""
    ctx = get_ctx(request)
    row = require_bot(request)
    mid = path_int(request, "mid")
    found = ctx.db.one("SELECT data, name, disk_name FROM message_files WHERE id=? AND message_id=? AND bot_id=?",
                       (path_int(request, "fid"), mid, row["id"]))
    if found is None:
        raise ApiError(404, "No such file")

    if found["data"] is not None:
        data = bytes(found["data"])
        content_type, fallback = _attached_file_type(data)
        etag = '"%s"' % hashlib.sha256(data).hexdigest()[:32]
        headers = _file_download_headers(found["name"], fallback, etag)
        if _not_modified(request, etag):
            return web.Response(status=304, headers=headers)
        return web.Response(body=data, content_type=content_type, headers=headers)

    path = attachments.disk_file(ctx.data_dir, found["disk_name"])
    if path is None:
        raise ApiError(404, "No such file")
    try:
        stat = path.stat()
        with open(path, "rb") as handle:
            head = handle.read(1024 * 1024)
    except OSError:
        raise ApiError(404, "No such file")
    content_type, fallback = _attached_file_type(head)
    etag = '"d-%s-%d-%d"' % (found["disk_name"][:16], stat.st_size, stat.st_mtime_ns)
    headers = _file_download_headers(found["name"], fallback, etag)
    if _not_modified(request, etag):
        return web.Response(status=304, headers=headers)
    headers["Content-Type"] = content_type
    response = web.StreamResponse(status=200, headers=headers)
    response.content_length = stat.st_size
    await response.prepare(request)
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            await response.write(chunk)
    await response.write_eof()
    return response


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
        raise ApiError(413, "File is larger than 1 GB")
    state = {"too_big": False, "size": 0}

    async def body():
        async for chunk in request.content.iter_chunked(_CHUNK):
            state["size"] += len(chunk)
            if state["size"] > MAX_UPLOAD:
                state["too_big"] = True
                raise ApiError(413, "File is larger than 1 GB")
            yield chunk

    try:
        result = await ctx.botd.write_file(row["slug"], path, body())
    except BotdError as exc:
        if state["too_big"]:
            raise ApiError(413, "File is larger than 1 GB")
        raise _botd_api_error(exc)
    except ApiError:
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if state["too_big"]:
            raise ApiError(413, "File is larger than 1 GB")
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
    r.add_put("/api/bots/order", put_order)
    r.add_get(r"/api/bots/{id:\d+}", get_bot)
    r.add_put(r"/api/bots/{id:\d+}", update_bot)
    r.add_delete(r"/api/bots/{id:\d+}", delete_bot)
    r.add_get(r"/api/bots/{id:\d+}/avatar", get_avatar)
    r.add_put(r"/api/bots/{id:\d+}/avatar", put_avatar)
    r.add_delete(r"/api/bots/{id:\d+}/avatar", delete_avatar)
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
    r.add_get(r"/api/bots/{id:\d+}/messages/{mid:\d+}/images/{iid:\d+}", get_message_attachment)
    r.add_get(r"/api/bots/{id:\d+}/messages/{mid:\d+}/files/{fid:\d+}", get_message_file)
    r.add_get(r"/api/bots/{id:\d+}/files", list_files)
    r.add_get(r"/api/bots/{id:\d+}/file", get_file)
    r.add_put(r"/api/bots/{id:\d+}/file", put_file)
