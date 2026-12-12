"""BotService: bot records + live state (SPEC 4.2 Bot, 4.6).

``get(bot_id)`` merges the stored row, ``ctx.runtime.status(bot_id)`` and the desktop state.
``get``/``list``/``publish`` are synchronous and use the cached desktop state so the agent loop
can call them freely; their results may also be awaited. Route handlers use ``get_fresh`` /
``list_fresh`` which first refresh a stale desktop state (cached ~3 s).

Desktop state: "running" once botd answers its health check; otherwise gridctl bot-status decides
between "starting", "stopped" and "failed".
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
import unicodedata

from . import serialize
from .api_util import ApiError, as_bool, as_int, as_str, runtime_call
from .botd_client import BotdError, image_mime
from .gridctl import GridctlError

log = logging.getLogger("cybertron.bots")

DISPLAY_BASE = 10
MAX_BOTS = 64
DESKTOP_TTL = 3.0
SCREENSHOT_TTL = 2.0
POLL_INTERVAL = 5.0
IDLE_RECHECK = 20.0        # how often the poller re-checks a stopped/failed desktop
WATCH_SECONDS = 240.0
FIREWALL_RECHECK = 60.0    # how often a running bot's isolation rules are re-checked via gridctl

ALERT_NO_SANDBOX = ("The browser on this desktop is running WITHOUT its sandbox (--no-sandbox). Web pages it "
                    "opens are not contained. Fix the sandbox (re-run provisioning) and restart the desktop.")
ALERT_FIREWALL = ("This program's firewall rules are not active on the VM: its network isolation is not "
                  "enforced right now. gridctl reloads them within a minute; if this stays, check "
                  "'systemctl status cybertron-firewall' on the VM.")
_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_SLUG_MAX = 24

EDITABLE = (
    "name", "role", "color", "provider_id", "model", "approval_mode", "allowed_tools",
    "allow_sudo", "allow_internet", "max_steps",
)


class BotDict(dict):
    """A Bot dict that can also be awaited (yields itself), so both call styles work."""

    def __await__(self):
        async def _self():
            return self
        return _self().__await__()


class _Done:
    """Awaitable no-op returned by synchronous methods that callers might await."""

    def __await__(self):
        return None
        yield  # pragma: no cover - makes this a generator


_DONE = _Done()


def slugify(name: str) -> str:
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if not slug:
        slug = "program"
    if not slug[0].isalpha():
        slug = "p" + slug
    return slug[:_SLUG_MAX].rstrip("-")


class BotService:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._desk: dict[str, tuple[str, float]] = {}
        # Operator-facing warnings per slug: {"browser": text, "firewall": text} (SPEC 4.2 Bot.alerts).
        self._alerts: dict[str, dict[str, str]] = {}
        self._fw_checked: dict[str, float] = {}
        self._probes: dict[str, asyncio.Task] = {}
        self._watchers: dict[str, asyncio.Task] = {}
        self._shots: dict[int, tuple[float, bytes, str]] = {}
        self._shot_locks: dict[int, asyncio.Lock] = {}
        self._create_lock = asyncio.Lock()
        self._poller: asyncio.Task | None = None

    # -- lifecycle -----------------------------------------------------------------------------
    def start(self) -> None:
        if self._poller is None:
            self._poller = asyncio.get_running_loop().create_task(self._poll_loop())
            # A first-start brain review still owed after a restart: watch those desktops, so it
            # starts once they answer even when no browser is open.
            for row in self.ctx.db.q("SELECT slug FROM bots WHERE brain_review='pending'"):
                self._watch(row["slug"])

    async def close(self) -> None:
        tasks = [t for t in [self._poller, *self._watchers.values(), *self._probes.values()] if t]
        self._poller = None
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._watchers.clear()
        self._probes.clear()

    # -- reading -------------------------------------------------------------------------------
    def row(self, bot_id: int) -> dict | None:
        return self.ctx.db.one("SELECT * FROM bots WHERE id=?", (int(bot_id),))

    def _live(self, bot_id: int) -> dict:
        runtime = getattr(self.ctx, "runtime", None)
        live = None
        if runtime is not None:
            try:
                live = runtime.status(bot_id)
            except Exception:
                log.exception("runtime.status(%s) failed", bot_id)
        return live if isinstance(live, dict) else {}

    def _last_message(self, bot_id: int) -> str:
        row = self.ctx.db.one(
            "SELECT content FROM messages WHERE bot_id=? AND kind IN ('text','question','error') "
            "AND content IS NOT NULL AND content != '' ORDER BY id DESC LIMIT 1",
            (bot_id,),
        )
        if not row:
            return ""
        text = " ".join(str(row["content"])[:400].split())
        return text[:160]

    def desktop_cached(self, slug: str) -> str:
        entry = self._desk.get(slug)
        if entry is None:
            self._schedule_probe(slug)
            return "starting"
        return entry[0]

    def _serialize(self, row: dict) -> BotDict:
        bot = BotDict(serialize.bot_static(row))
        desktop = self.desktop_cached(row["slug"])
        live = self._live(row["id"])
        status = live.get("status") or "idle"
        detail = live.get("status_detail") or ""
        if status in ("idle", "offline", "starting", "paused"):
            if desktop == "running":
                status = "paused" if (bot["paused"] or status == "paused") else "idle"
            elif desktop == "starting":
                status = "starting"
            elif desktop == "failed":
                status, detail = "error", detail or "The desktop failed to start"
            else:
                status = "offline"
        bot["status"] = status
        bot["status_detail"] = str(detail)
        bot["desktop"] = desktop
        bot["control"] = "user" if live.get("control") == "user" else "bot"
        bot["alerts"] = [text for _, text in sorted(self._alerts.get(row["slug"], {}).items())]
        bot["last_message"] = self._last_message(row["id"])
        return bot

    def get(self, bot_id: int) -> BotDict | None:
        row = self.row(bot_id)
        return self._serialize(row) if row else None

    def list(self) -> list[BotDict]:
        return [self._serialize(r) for r in self.ctx.db.q("SELECT * FROM bots ORDER BY id")]

    def publish(self, bot_id: int) -> _Done:
        """Emit bot.updated for the bot (no-op if it no longer exists)."""
        bot = self.get(bot_id)
        if bot is not None:
            self.ctx.events.publish("bot.updated", {"bot": bot})
        return _DONE

    async def get_fresh(self, bot_id: int) -> BotDict | None:
        row = self.row(bot_id)
        if row is None:
            return None
        await self.refresh(row["slug"])
        return self._serialize(row)

    async def list_fresh(self) -> list[BotDict]:
        rows = self.ctx.db.q("SELECT * FROM bots ORDER BY id")
        if rows:
            await asyncio.gather(*(self.refresh(r["slug"]) for r in rows), return_exceptions=True)
        return [self._serialize(r) for r in rows]

    # -- desktop state ---------------------------------------------------------------------------
    def _schedule_probe(self, slug: str) -> asyncio.Task | None:
        task = self._probes.get(slug)
        if task is not None and not task.done():
            return task
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        task = loop.create_task(self._probe(slug))
        self._probes[slug] = task
        task.add_done_callback(lambda t, s=slug: self._probe_done(s, t))
        return task

    def _probe_done(self, slug: str, task: asyncio.Task) -> None:
        if self._probes.get(slug) is task:
            self._probes.pop(slug, None)
        if not task.cancelled() and task.exception() is not None:
            log.error("desktop probe for %s failed", slug, exc_info=task.exception())

    def _set_alert(self, slug: str, kind: str, text: str) -> bool:
        """Set or clear (empty text) one warning of a bot. True if it changed; a new warning
        is written to the audit log once, when it appears."""
        current = self._alerts.get(slug, {})
        if current.get(kind, "") == text:
            return False
        if text:
            self._alerts.setdefault(slug, {})[kind] = text
            self.ctx.audit.log("system", "security.bot_alert", {"slug": slug, "kind": kind, "alert": text})
        else:
            current.pop(kind, None)
            if not current:
                self._alerts.pop(slug, None)
            self.ctx.audit.log("system", "security.bot_alert_cleared", {"slug": slug, "kind": kind})
        return True

    async def _probe(self, slug: str) -> str:
        health = await self.ctx.botd.health(slug)
        changed = False
        if health.get("ok"):
            state = "running"
            problem = ""
            if health.get("browser_sandbox") == "off":
                problem = ALERT_NO_SANDBOX
            elif health.get("browser_error"):
                problem = "Browser problem on this desktop: " + str(health["browser_error"])[:400]
            changed = self._set_alert(slug, "browser", problem)
            now = time.monotonic()
            if (not getattr(self.ctx.gridctl, "fake", False)
                    and now - self._fw_checked.get(slug, -FIREWALL_RECHECK) >= FIREWALL_RECHECK):
                self._fw_checked[slug] = now
                try:
                    st = await self.ctx.gridctl.run("bot-status", slug)
                except GridctlError as exc:
                    log.warning("bot-status %s: %s", slug, exc)
                else:
                    changed = self._set_alert(
                        slug, "firewall", ALERT_FIREWALL if st.get("firewall") == "missing" else "") or changed
        else:
            try:
                st = await self.ctx.gridctl.run("bot-status", slug)
            except GridctlError as exc:
                log.warning("bot-status %s: %s", slug, exc)
                st = {"desktop": "failed"}
            changed = self._set_alert(slug, "browser", "")
            if "firewall" in st:
                self._fw_checked[slug] = time.monotonic()
                changed = self._set_alert(
                    slug, "firewall", ALERT_FIREWALL if st.get("firewall") == "missing" else "") or changed
            desktop, botd = st.get("desktop"), st.get("botd")
            if desktop == "failed" or (desktop == "active" and botd == "failed"):
                state = "failed"
            elif desktop in ("active", "activating"):
                state = "starting"
            else:
                state = "stopped"
        self._set_desktop(slug, state, republish=changed)
        return state

    def _set_desktop(self, slug: str, state: str, republish: bool = False) -> None:
        previous = self._desk.get(slug, ("starting", 0.0))[0]
        self._desk[slug] = (state, time.monotonic())
        if state != previous or republish:
            row = self.ctx.db.one("SELECT id FROM bots WHERE slug=?", (slug,))
            if row:
                if state != "running":
                    self._shots.pop(row["id"], None)
                self.publish(row["id"])
        if state == "running":
            review = getattr(self.ctx, "review", None)
            if review is not None:
                row = self.ctx.db.one("SELECT id FROM bots WHERE slug=?", (slug,))
                if row:
                    review.bot_ready(row["id"])

    async def refresh(self, slug: str, force: bool = False) -> str:
        """Desktop state for the slug, probing if the cached value is older than ~3 s."""
        entry = self._desk.get(slug)
        # "starting" is transitional, so it is always re-probed (probes are de-duplicated).
        if (not force and entry is not None and entry[0] != "starting"
                and time.monotonic() - entry[1] < DESKTOP_TTL):
            return entry[0]
        task = self._schedule_probe(slug)
        if task is None:
            return entry[0] if entry else "starting"
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        except Exception:
            return self._desk.get(slug, ("failed", 0.0))[0]

    def _watch(self, slug: str, until: tuple[str, ...] = ("running", "failed")) -> None:
        """Poll once a second until the desktop settles, so the UI sees it come up promptly."""
        old = self._watchers.pop(slug, None)
        if old is not None:
            old.cancel()

        async def run() -> None:
            deadline = time.monotonic() + WATCH_SECONDS
            while time.monotonic() < deadline:
                await asyncio.sleep(1.0)
                if await self.refresh(slug, force=True) in until:
                    return

        task = asyncio.get_running_loop().create_task(run())
        self._watchers[slug] = task
        task.add_done_callback(
            lambda t, s=slug: self._watchers.pop(s, None) if self._watchers.get(s) is t else None
        )

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(POLL_INTERVAL)
            try:
                if self.ctx.events.subscriber_count == 0:
                    continue  # nobody is watching; states refresh on demand
                now = time.monotonic()
                for row in self.ctx.db.q("SELECT slug FROM bots"):
                    slug = row["slug"]
                    state, at = self._desk.get(slug, ("", 0.0))
                    age = now - at
                    if age < DESKTOP_TTL or (state in ("stopped", "failed") and age < IDLE_RECHECK):
                        continue
                    await self.refresh(slug, force=True)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("desktop poll failed")

    # -- validation ------------------------------------------------------------------------------
    def _check_provider(self, value) -> int | None:
        if value is None or value == "":
            return None
        if isinstance(value, str) and value.isdigit() and len(value) < 12:
            value = int(value)   # form controls often send ids as strings
        if isinstance(value, bool) or not isinstance(value, int):
            raise ApiError(400, "provider_id must be an integer or null")
        if not self.ctx.db.one("SELECT id FROM providers WHERE id=?", (value,)):
            raise ApiError(400, "No such provider")
        return value

    @staticmethod
    def _check_color(value) -> str:
        if value not in serialize.BOT_COLORS:
            raise ApiError(400, "color must be one of: " + ", ".join(serialize.BOT_COLORS))
        return value

    @staticmethod
    def _check_mode(value) -> str:
        if value not in serialize.APPROVAL_MODES:
            raise ApiError(400, "approval_mode must be 'auto' or 'ask'")
        return value

    @staticmethod
    def _check_model(data: dict) -> str | None:
        return as_str(data, "model", max_len=200) or None

    @staticmethod
    def _check_tools(value) -> list[str]:
        if not isinstance(value, list) or len(value) > 200:
            raise ApiError(400, "allowed_tools must be a list of tool names")
        out: list[str] = []
        for item in value:
            if not isinstance(item, str) or not _TOOL_NAME_RE.match(item):
                raise ApiError(400, "allowed_tools must be a list of tool names")
            if item not in out:
                out.append(item)
        return out

    def _unique_slug(self, name: str) -> str:
        base = slugify(name)
        taken = {r["slug"] for r in self.ctx.db.q("SELECT slug FROM bots")}
        if base not in taken:
            return base
        for n in range(2, 1000):
            suffix = f"-{n}"
            candidate = base[: _SLUG_MAX - len(suffix)].rstrip("-") + suffix
            if candidate not in taken:
                return candidate
        raise ApiError(409, "Could not derive a unique slug for that name")

    def _next_display(self) -> int:
        used = {r["display"] for r in self.ctx.db.q("SELECT display FROM bots")}
        n = DISPLAY_BASE
        while n in used:
            n += 1
        return n

    # -- create / update / delete ------------------------------------------------------------------
    async def create(self, data: dict) -> BotDict:
        ctx = self.ctx
        name = as_str(data, "name", max_len=60, required=True)
        role = as_str(data, "role", max_len=400)
        provider_id = self._check_provider(data.get("provider_id"))
        model = self._check_model(data)
        mode = self._check_mode(data.get("approval_mode") or "auto")
        identity = data.get("identity")
        if identity is not None and not isinstance(identity, str):
            raise ApiError(400, "identity must be text")
        if identity and len(identity) > 200_000:
            raise ApiError(400, "identity is too long")
        max_steps = as_int(data, "max_steps", 80, 1, 1000)
        review = "pending" if as_bool(data, "brain_review") else "off"

        async with self._create_lock:
            count = ctx.db.one("SELECT COUNT(*) AS n FROM bots")["n"]
            if count >= MAX_BOTS:
                raise ApiError(409, f"The grid is full ({MAX_BOTS} programs)")
            color = data.get("color") or serialize.BOT_COLORS[count % len(serialize.BOT_COLORS)]
            self._check_color(color)
            slug = self._unique_slug(name)
            display = self._next_display()
            now = serialize.now_iso()
            bot_id = ctx.db.x(
                "INSERT INTO bots(slug, name, role, color, provider_id, model, approval_mode, allowed_tools, "
                "allow_sudo, allow_internet, max_steps, display, paused, created_at, last_activity_at, "
                "brain_review) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (slug, name, role, color, provider_id, model, mode, "[]", 0, 1, max_steps, display, 0, now, now,
                 review),
            )
            self._desk[slug] = ("starting", time.monotonic())
            created: dict = {}
            try:
                created = await ctx.gridctl.run("bot-create", slug, str(display)) or {}
            except BaseException as exc:
                ctx.db.x("DELETE FROM bots WHERE id=?", (bot_id,))
                self._desk.pop(slug, None)
                if isinstance(exc, GridctlError):
                    ctx.audit.log("system", "bot.create_failed", {"slug": slug, "error": str(exc)})
                    # A half-created bot (Linux user + conf) would keep its display number
                    # reserved in gridctl while the server hands the same number to the next
                    # bot. Roll it back, unless gridctl refused because the name/display
                    # already belongs to something we did not just create.
                    if not any(w in str(exc) for w in ("already", "not a Cybertron bot", "invalid")):
                        try:
                            await ctx.gridctl.run("bot-delete", slug)
                        except GridctlError as cleanup_exc:
                            log.warning("rollback of %s failed: %s", slug, cleanup_exc)
                    raise ApiError(502, f"Could not create the desktop: {exc}")
                raise
        try:
            ctx.brain.seed_bot(bot_id, name, role, identity)
        except Exception:
            log.exception("could not seed brain for %s", slug)
        ctx.audit.log("user", "bot.create", {"id": bot_id, "slug": slug, "name": name, "display": display})
        warning = str(created.get("warning") or "")[:400] if isinstance(created, dict) else ""
        if warning:
            # The bot exists and is isolated, but something cosmetic did not apply (gridctl
            # fails the whole command for anything that matters, e.g. firewall rules).
            log.warning("bot-create %s: %s", slug, warning)
            ctx.audit.log("system", "bot.create_warning", {"slug": slug, "warning": warning})
        await self._deliver_shared_env(bot_id, slug)
        self._watch(slug)
        self.publish(bot_id)
        bot = self.get(bot_id)
        if warning and bot is not None:
            bot["warning"] = warning        # only in the reply to the create request
        return bot

    async def _deliver_shared_env(self, bot_id: int, slug: str) -> None:
        """A new bot starts with an empty env file; the variables of the shared resources
        belong in it from the start. A failure is not fatal: it is retried with the next
        resource change (``ctx.env_dirty``)."""
        ctx = self.ctx
        from . import api_resources     # late: api modules import this one's helpers

        try:
            if not api_resources.bot_env_text(ctx, bot_id):
                return
            await api_resources.sync_bot_env(ctx, {"id": bot_id, "slug": slug})
        except GridctlError as exc:
            getattr(ctx, "env_dirty", set()).add(bot_id)
            log.warning("could not write the shared resource variables for %s: %s", slug, exc)
            ctx.audit.log("system", "resources.env_failed", {"slug": slug, "error": str(exc)})
        except Exception:
            log.exception("delivering shared resource variables to %s failed", slug)

    async def _stop_mcp(self, bot_id: int, slug: str) -> None:
        """End the bot's MCP sessions and stdio servers (its desktop is going away)."""
        manager = getattr(self.ctx, "mcp", None)
        if manager is None:
            return
        try:
            await manager.stop_bot(bot_id, slug)
        except Exception:
            log.exception("stopping MCP servers of %s failed", slug)

    async def update(self, bot_id: int, data: dict) -> BotDict:
        ctx = self.ctx
        row = self.row(bot_id)
        if row is None:
            raise ApiError(404, "No such program")
        slug = row["slug"]
        changes: dict[str, object] = {}
        if "name" in data:
            changes["name"] = as_str(data, "name", max_len=60, required=True)
        if "role" in data:
            changes["role"] = as_str(data, "role", max_len=400)
        if "color" in data:
            changes["color"] = self._check_color(data["color"])
        if "provider_id" in data:
            changes["provider_id"] = self._check_provider(data["provider_id"])
        if "model" in data:
            changes["model"] = self._check_model(data)
        if "approval_mode" in data:
            changes["approval_mode"] = self._check_mode(data["approval_mode"])
        if "allowed_tools" in data:
            changes["allowed_tools"] = serialize.dumps(self._check_tools(data["allowed_tools"]))
        if "max_steps" in data:
            changes["max_steps"] = as_int(data, "max_steps", 80, 1, 1000)
        if "allow_sudo" in data:
            changes["allow_sudo"] = 1 if as_bool(data, "allow_sudo") else 0
        if "allow_internet" in data:
            changes["allow_internet"] = 1 if as_bool(data, "allow_internet") else 0
        changes = {k: v for k, v in changes.items() if row.get(k) != v}

        # Privilege changes go to gridctl first; the row only changes if they took effect.
        for key, cmd in (("allow_sudo", "bot-sudo"), ("allow_internet", "bot-internet")):
            if key in changes:
                state = "on" if changes[key] else "off"
                try:
                    await ctx.gridctl.run(cmd, slug, state)
                except GridctlError as exc:
                    raise ApiError(502, f"Could not change {key.replace('allow_', '')} access: {exc}")
                ctx.db.x(f"UPDATE bots SET {key}=? WHERE id=?", (changes[key], bot_id))
                ctx.audit.log("user", f"bot.{key}", {"slug": slug, "value": state})
        rest = {k: v for k, v in changes.items() if k not in ("allow_sudo", "allow_internet")}
        if rest:
            assert all(k in EDITABLE for k in rest)
            sets = ", ".join(f"{k}=?" for k in rest)
            ctx.db.x(f"UPDATE bots SET {sets} WHERE id=?", (*rest.values(), bot_id))
            ctx.audit.log("user", "bot.update", {"slug": slug, "fields": sorted(rest)})
        if "paused" in data:
            await self.set_paused(bot_id, as_bool(data, "paused"))
        self.publish(bot_id)
        return self.get(bot_id)

    async def set_paused(self, bot_id: int, paused: bool) -> None:
        ctx = self.ctx
        row = self.row(bot_id)
        if row is None:
            raise ApiError(404, "No such program")
        await runtime_call(ctx.runtime.set_paused(bot_id, paused), "pause")
        # The runtime normally records this itself; make sure the row agrees either way.
        ctx.db.x("UPDATE bots SET paused=? WHERE id=? AND paused IS NOT ?", (1 if paused else 0, bot_id, 1 if paused else 0))
        ctx.audit.log("user", "bot.pause" if paused else "bot.resume", {"slug": row["slug"]})
        self.publish(bot_id)

    async def delete(self, bot_id: int) -> None:
        ctx = self.ctx
        row = self.row(bot_id)
        if row is None:
            raise ApiError(404, "No such program")
        slug = row["slug"]
        # Before anything is awaited: the row still exists while the runtime and the desktop are
        # torn down, and a first-start brain review still owed must not start a run on it.
        watcher = self._watchers.pop(slug, None)
        if watcher is not None:
            watcher.cancel()
        review = getattr(ctx, "review", None)
        if review is not None:
            review.forget(bot_id)
        try:
            await ctx.runtime.bot_deleted(bot_id)
        except Exception:
            log.exception("runtime.bot_deleted(%s) failed", bot_id)
        await self._stop_mcp(bot_id, slug)
        vnc = getattr(ctx, "vnc", None)
        if vnc is not None:
            await vnc.close_bot(bot_id)
        try:
            await ctx.gridctl.run("bot-delete", slug)
        except GridctlError as exc:
            ctx.audit.log("system", "bot.delete_failed", {"slug": slug, "error": str(exc)})
            self._desk.pop(slug, None)
            if review is not None:
                # The bot lives on: a review it is still owed can happen after all.
                review.unforget(bot_id)
                if review.state(bot_id) == "pending":
                    self._watch(slug)
            raise ApiError(502, f"Could not remove the desktop: {exc}")
        watcher = self._watchers.pop(slug, None)       # a desktop action during the delete
        if watcher is not None:
            watcher.cancel()
        with ctx.db.tx():
            for table in ("message_images", "messages", "history", "runs", "approvals", "resources", "routines"):
                ctx.db.x(f"DELETE FROM {table} WHERE bot_id=?", (bot_id,))
            ctx.db.x("DELETE FROM bots WHERE id=?", (bot_id,))
        if review is not None:
            review.forget(bot_id)       # anything registered during the awaits above
            review.unforget(bot_id)     # the row is gone; the id may be reused by a new bot
        try:
            ctx.brain.remove_bot(bot_id, slug)
        except Exception:
            log.exception("could not remove brain of %s", slug)
        self._desk.pop(slug, None)
        self._alerts.pop(slug, None)
        self._fw_checked.pop(slug, None)
        self._shots.pop(bot_id, None)
        self._shot_locks.pop(bot_id, None)
        getattr(ctx, "env_dirty", set()).discard(bot_id)
        with contextlib.suppress(Exception):
            await ctx.botd.forget(slug)
        ctx.audit.log("user", "bot.delete", {"id": bot_id, "slug": slug, "name": row["name"]})
        ctx.events.publish("bot.deleted", {"id": bot_id})

    # -- desktop -----------------------------------------------------------------------------------
    async def desktop_action(self, bot_id: int, action: str) -> BotDict:
        ctx = self.ctx
        row = self.row(bot_id)
        if row is None:
            raise ApiError(404, "No such program")
        if action not in ("start", "stop", "restart"):
            raise ApiError(400, "action must be start, stop or restart")
        slug = row["slug"]
        if action == "stop":
            # A run cannot continue without its desktop.
            try:
                await ctx.runtime.stop(bot_id)
            except Exception:
                log.exception("runtime.stop(%s) failed", bot_id)
        if action != "start":
            await self._stop_mcp(bot_id, slug)
        vnc = getattr(ctx, "vnc", None)
        if vnc is not None and action != "start":
            await vnc.close_bot(bot_id)
        try:
            await ctx.gridctl.run(f"desktop-{action}", slug)
        except GridctlError as exc:
            ctx.audit.log("system", "desktop.action_failed", {"slug": slug, "action": action, "error": str(exc)})
            await self.refresh(slug, force=True)
            raise ApiError(502, f"Could not {action} the desktop: {exc}")
        self._shots.pop(bot_id, None)
        ctx.audit.log("user", f"desktop.{action}", {"slug": slug})
        if action == "stop":
            self._set_desktop(slug, "stopped")
            self._watch(slug, until=("stopped", "failed"))
        else:
            if action == "restart" or self._desk.get(slug, ("", 0))[0] != "running":
                self._set_desktop(slug, "starting")
            self._watch(slug)
        self.publish(bot_id)
        return self.get(bot_id)

    async def screenshot(self, bot_id: int, slug: str) -> tuple[bytes, str]:
        """Thumbnail of the bot's desktop, cached for 2 s. Raises ApiError(503) if unavailable."""
        cached = self._shots.get(bot_id)
        if cached and time.monotonic() - cached[0] < SCREENSHOT_TTL:
            return cached[1], cached[2]
        lock = self._shot_locks.setdefault(bot_id, asyncio.Lock())
        async with lock:
            cached = self._shots.get(bot_id)
            if cached and time.monotonic() - cached[0] < SCREENSHOT_TTL:
                return cached[1], cached[2]
            try:
                data = await self.ctx.botd.screenshot(slug, 640)
            except (BotdError, asyncio.TimeoutError) as exc:
                raise ApiError(503, f"Desktop is not available: {exc}")
            mime = image_mime(data)
            if not mime.startswith("image/"):
                raise ApiError(502, "The desktop returned an invalid screenshot")
            self._shots[bot_id] = (time.monotonic(), data, mime)
            return data, mime
