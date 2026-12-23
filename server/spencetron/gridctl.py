"""Client for the root helper ``gridctl`` (SPEC section 2).

    await gridctl.run("bot-create", slug, str(display)) -> dict
    await gridctl.run("bot-env", slug, stdin="KEY=value\\n") -> dict
    await gridctl.run("bot-localnet", slug, stdin="192.168.1.20:8080\\n") -> dict

The real backend runs ``sudo -n /opt/spencetron/vm/gridctl <cmd> ...``. With ``SPENCETRON_FAKE=1``
an in-memory fake stands in so the server runs on a development machine.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re

log = logging.getLogger("spencetron.gridctl")

try:  # constants shared with the rest of the system
    from spencetron_common import paths as _paths

    _GRIDCTL_PATH = str(_paths.GRIDCTL)
    _SLUG_RE = _paths.SLUG_RE
except Exception:  # pragma: no cover - common package is always installed in production
    _GRIDCTL_PATH = "/opt/spencetron/vm/gridctl"
    _SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{0,23}$")

_ENV_LINE_RE = re.compile(r"^[A-Z_][A-Z0-9_]*=.*$")

# Read-only commands may run concurrently; everything else is serialized.
_READ_COMMANDS = frozenset({"bot-status", "list"})
_TIMEOUTS = {"bot-create": 300.0, "bot-delete": 180.0, "bot-status": 20.0, "list": 30.0}
_DEFAULT_TIMEOUT = 120.0

COMMANDS = frozenset({
    "bot-create", "bot-delete", "desktop-start", "desktop-stop", "desktop-restart", "bot-status",
    "bot-env", "bot-sudo", "bot-internet", "bot-localnet", "firewall-sync", "list",
})


class GridctlError(RuntimeError):
    """gridctl exited non-zero, timed out or could not be started."""


def fake_mode() -> bool:
    return os.environ.get("SPENCETRON_FAKE", "").strip().lower() in ("1", "true", "yes", "on")


class _RealBackend:
    def __init__(self, path: str | None = None, use_sudo: bool = True):
        self.path = path or os.environ.get("SPENCETRON_GRIDCTL") or _GRIDCTL_PATH
        self.use_sudo = use_sudo

    async def run(self, cmd: str, args: tuple[str, ...], stdin: str | None) -> dict:
        argv = (["sudo", "-n"] if self.use_sudo else []) + [self.path, cmd, *args]
        timeout = _TIMEOUTS.get(cmd, _DEFAULT_TIMEOUT)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise GridctlError(f"could not run gridctl: {exc}") from exc
        try:
            out, err = await asyncio.wait_for(
                proc.communicate(stdin.encode("utf-8") if stdin is not None else None), timeout
            )
        except asyncio.TimeoutError:
            _kill(proc)
            raise GridctlError(f"gridctl {cmd} timed out after {int(timeout)} s")
        except asyncio.CancelledError:
            _kill(proc)
            raise
        text = out.decode("utf-8", "replace").strip()
        data = _parse_json_object(text)
        if proc.returncode != 0:
            message = ""
            if isinstance(data, dict) and data.get("error"):
                message = str(data["error"])
            if not message:
                message = (err.decode("utf-8", "replace").strip() or text or "no output")[-500:]
            raise GridctlError(f"gridctl {cmd} failed: {message}")
        if not isinstance(data, dict):
            raise GridctlError(f"gridctl {cmd} returned unexpected output: {text[:200]!r}")
        if data.get("error"):
            raise GridctlError(f"gridctl {cmd} failed: {data['error']}")
        return data


def _kill(proc) -> None:
    # sudo runs as root, so the unprivileged server may not be allowed to signal it (EPERM);
    # gridctl then finishes on its own and its lock file keeps later commands in order.
    try:
        proc.kill()
    except (ProcessLookupError, PermissionError):
        pass


def _parse_json_object(text: str):
    """gridctl prints one JSON object; tolerate stray lines printed before it."""
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


class FakeBackend:
    """In-memory gridctl. Desktops are 'active' as soon as they are created."""

    def __init__(self) -> None:
        self.bots: dict[str, dict] = {}
        self.calls: list[tuple] = []      # (cmd, *args) in order, for tests
        self.fail: dict[str, str] = {}    # cmd -> error message to raise, for tests
        self.firewall_syncs = 0

    def _bot(self, slug: str, create: bool = False) -> dict:
        bot = self.bots.get(slug)
        if bot is None:
            if not create:
                raise GridctlError(f"gridctl: unknown bot {slug}")
            bot = self.bots[slug] = {
                "display": 0, "desktop": "active", "botd": "active", "sudo": False,
                "internet": True, "env": "", "localnet": [],
            }
        return bot

    async def run(self, cmd: str, args: tuple[str, ...], stdin: str | None) -> dict:
        self.calls.append((cmd, *args))
        if cmd in self.fail:
            raise GridctlError(f"gridctl {cmd} failed: {self.fail[cmd]}")
        if cmd == "list":
            return {"bots": [
                {"slug": s, "display": b["display"], "desktop": b["desktop"], "botd": b["botd"]}
                for s, b in sorted(self.bots.items())
            ]}
        if cmd == "firewall-sync":
            self.firewall_syncs += 1
            return {"ok": True}
        if not args or not _SLUG_RE.match(args[0]):
            raise GridctlError(f"gridctl {cmd} failed: invalid slug")
        slug = args[0]
        if cmd == "bot-create":
            if len(args) not in (2, 3) or not args[1].isdigit() or args[2:] not in ((), ("on",), ("off",)):
                raise GridctlError("gridctl bot-create failed: invalid display number")
            bot = self._bot(slug, create=True)
            bot.update(display=int(args[1]), desktop="active", botd="active")
            if len(args) == 3:
                bot["internet"] = args[2] == "on"
            out = {"ok": True, "slug": slug, "display": bot["display"]}
            if len(args) == 3:
                out["internet"] = args[2]
            return out
        if cmd == "bot-delete":
            self.bots.pop(slug, None)
            return {"ok": True}
        if cmd == "bot-status":
            # A dev server restarted with an existing database has no memory of its bots;
            # treat them as up so the UI stays usable.
            bot = self._bot(slug, create=True)
            return {"desktop": bot["desktop"], "botd": bot["botd"], "display": bot["display"]}
        bot = self._bot(slug, create=True)
        if cmd in ("desktop-start", "desktop-restart"):
            bot.update(desktop="active", botd="active")
        elif cmd == "desktop-stop":
            bot.update(desktop="inactive", botd="inactive")
        elif cmd == "bot-env":
            text = stdin or ""
            for line in text.splitlines():
                if line and not _ENV_LINE_RE.match(line):
                    raise GridctlError("gridctl bot-env failed: invalid env line")
            bot["env"] = text
        elif cmd == "bot-localnet":
            from spencetron_common import localnet

            try:
                bot["localnet"] = localnet.clean_list(stdin or "")
            except localnet.LocalNetError as exc:
                raise GridctlError(f"gridctl bot-localnet failed: {exc}")
            return {"ok": True, "slug": slug, "localnet": list(bot["localnet"])}
        elif cmd in ("bot-sudo", "bot-internet"):
            if len(args) != 2 or args[1] not in ("on", "off"):
                raise GridctlError(f"gridctl {cmd} failed: expected on|off")
            bot["sudo" if cmd == "bot-sudo" else "internet"] = args[1] == "on"
        return {"ok": True}


class Gridctl:
    def __init__(self, fake: bool | None = None, path: str | None = None):
        self.fake = fake_mode() if fake is None else bool(fake)
        self.backend = FakeBackend() if self.fake else _RealBackend(path)
        self._lock = asyncio.Lock()

    async def run(self, cmd: str, *args, stdin: str | None = None) -> dict:
        """Run one gridctl command and return its JSON object. Raises GridctlError."""
        if cmd not in COMMANDS:
            raise GridctlError(f"unknown gridctl command: {cmd}")
        str_args = tuple(str(a) for a in args)
        for arg in str_args:
            # Arguments are slugs, integers and on/off; refuse anything else before sudo sees it.
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", arg):
                raise GridctlError(f"invalid gridctl argument: {arg!r}")
        if cmd in _READ_COMMANDS:
            return await self.backend.run(cmd, str_args, stdin)
        async with self._lock:
            log.info("gridctl %s %s", cmd, " ".join(str_args))
            return await self.backend.run(cmd, str_args, stdin)
