"""Foundation unit tests: database, password hashing, rate limiter, event bus, serializers,
brain store, slug derivation, gridctl client and the fake botd."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_foundation_support  # noqa: F401,E402  (sets sys.path)

from spencetron import auth, brain, serialize  # noqa: E402
from spencetron.botd_client import BotdClient, image_mime, make_png  # noqa: E402
from spencetron.bots import BotDict, slugify  # noqa: E402
from spencetron.db import Database  # noqa: E402
from spencetron.events import MAX_QUEUE, EventBus  # noqa: E402
from spencetron.gridctl import Gridctl, GridctlError, _RealBackend  # noqa: E402


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ngdb-")
        self.db = Database(Path(self.tmp) / "sub" / "grid.db")

    def tearDown(self):
        self.db.close()

    def test_schema_and_wal(self):
        tables = {r["name"] for r in self.db.q("SELECT name FROM sqlite_master WHERE type='table'")}
        for name in ("settings", "sessions", "providers", "bots", "messages", "history", "runs",
                     "approvals", "brain_meta", "resources", "routines", "audit", "bot_avatars"):
            self.assertIn(name, tables)
        self.assertEqual(self.db.one("PRAGMA journal_mode")["journal_mode"], "wal")
        self.assertEqual(self.db.get_setting("schema_version"), "1")
        cols = {r["name"] for r in self.db.q("PRAGMA table_info(bots)")}
        self.assertEqual(cols, {
            "id", "slug", "name", "role", "color", "provider_id", "model", "approval_mode", "allowed_tools",
            "allow_sudo", "allow_internet", "max_steps", "display", "paused", "created_at", "last_activity_at",
            "brain_review", "position", "avatar_version", "local_network"})

    def test_q_one_x(self):
        rid = self.db.x("INSERT INTO audit(at, actor, action, detail) VALUES(?,?,?,?)", ("t", "user", "a", "d"))
        self.assertEqual(rid, 1)
        self.assertEqual(self.db.x("INSERT INTO audit(at, actor, action, detail) VALUES('t','user','b','')"), 2)
        self.assertEqual(self.db.one("SELECT action FROM audit WHERE id=?", (1,)), {"action": "a"})
        self.assertIsNone(self.db.one("SELECT * FROM audit WHERE id=99"))
        self.assertEqual([r["action"] for r in self.db.q("SELECT action FROM audit ORDER BY id")], ["a", "b"])
        self.assertEqual(self.db.x("UPDATE audit SET detail='x'"), 2)
        self.assertEqual(self.db.x("DELETE FROM audit WHERE id=1"), 1)

    def test_tx_commit_rollback_and_nesting(self):
        with self.db.tx():
            self.db.set_setting("a", "1")
            with self.db.tx():
                self.db.set_setting("b", "2")
        self.assertEqual(self.db.get_setting("b"), "2")
        with self.assertRaises(RuntimeError):
            with self.db.tx():
                self.db.set_setting("a", "changed")
                with self.db.tx():
                    self.db.set_setting("c", "3")
                raise RuntimeError("boom")
        self.assertEqual(self.db.get_setting("a"), "1")
        self.assertIsNone(self.db.get_setting("c"))
        with self.db.tx():      # usable again after a rollback
            self.db.set_setting("a", None)
        self.assertIsNone(self.db.get_setting("a"))

    def test_file_is_private_and_reopens(self):
        mode = stat.S_IMODE(os.stat(self.db.path).st_mode)
        self.assertEqual(mode, 0o600)
        self.db.set_setting("k", "v")
        self.db.close()
        self.db = Database(self.db.path)
        self.assertEqual(self.db.get_setting("k"), "v")


class PasswordTests(unittest.TestCase):
    def test_hash_and_verify(self):
        hashed = auth.hash_password("hunter2hunter2")
        self.assertTrue(hashed.startswith("scrypt$"))
        self.assertNotIn("hunter2", hashed)
        self.assertNotEqual(hashed, auth.hash_password("hunter2hunter2"))  # salted
        self.assertTrue(auth.verify_password("hunter2hunter2", hashed))
        self.assertFalse(auth.verify_password("hunter2hunter3", hashed))
        for bad in (None, "", "plain", "scrypt$1$2", "md5$a$b$c$d$e", "scrypt$x$8$1$AAAA$AAAA"):
            self.assertFalse(auth.verify_password("x", bad))

    def test_rate_limiter_window(self):
        now = [1000.0]
        rl = auth.RateLimiter(limit=5, window=60, clock=lambda: now[0])
        for _ in range(4):
            rl.fail("ip")
        self.assertEqual(rl.retry_after("ip"), 0)
        rl.fail("ip")
        self.assertGreater(rl.retry_after("ip"), 0)
        self.assertEqual(rl.retry_after("other"), 0)
        now[0] += 61
        self.assertEqual(rl.retry_after("ip"), 0)
        for _ in range(5):
            rl.fail("ip")
        rl.reset("ip")
        self.assertEqual(rl.retry_after("ip"), 0)


class EventBusTests(unittest.IsolatedAsyncioTestCase):
    async def test_publish_fanout_and_frame_format(self):
        bus = EventBus()
        a, b = bus.subscribe(), bus.subscribe()
        bus.publish("bot.deleted", {"id": 3})
        bus.publish("providers.updated")
        self.assertEqual(await a.get(1), b'event: bot.deleted\ndata: {"id":3}\n\n')
        self.assertEqual(await a.get(1), b"event: providers.updated\ndata: {}\n\n")
        self.assertEqual(await b.get(1), b'event: bot.deleted\ndata: {"id":3}\n\n')
        bus.unsubscribe(b)
        self.assertEqual(bus.subscriber_count, 1)
        bus.publish("x", {"text": "line1\nline2 ☃"})
        frame = await a.get(1)
        self.assertEqual(frame.count(b"\n"), 3)   # newlines in payloads stay escaped
        bus.close()
        self.assertIsNone(await a.get(1))

    async def test_slow_subscriber_is_dropped(self):
        bus = EventBus()
        slow = bus.subscribe()
        for i in range(MAX_QUEUE + 5):
            bus.publish("n", {"i": i})
        self.assertEqual(bus.subscriber_count, 0)
        self.assertTrue(slow.closed)

    async def test_publish_from_thread(self):
        bus = EventBus()
        bus.bind_loop(asyncio.get_running_loop())
        sub = bus.subscribe()
        await asyncio.get_running_loop().run_in_executor(None, bus.publish, "t", {"ok": True})
        self.assertIn(b"event: t\n", await sub.get(2))


class SerializeTests(unittest.TestCase):
    def test_provider_never_exposes_key(self):
        out = serialize.provider({"id": 1, "name": "P", "base_url": "u", "api_key": "sk-123", "model": "m",
                                  "headers": '{"X-A":"b"}', "verify_tls": 1, "vision": 0, "context_tokens": 1000,
                                  "max_output_tokens": 10, "temperature": None, "extra_body": "{}", "is_default": 1})
        self.assertNotIn("api_key", out)
        self.assertNotIn("sk-123", repr(out))
        self.assertTrue(out["has_key"])
        self.assertEqual(out["headers"], {"X-A": ""})          # header values are write-only too
        self.assertEqual(out["header_keys"], ["X-A"])
        self.assertIs(out["is_default"], True)

    def test_message_and_approval(self):
        row = {"id": 5, "bot_id": 1, "run_id": 2, "role": "tool", "kind": "tool_call", "content": None,
               "reasoning": None, "tool": '{"call_id":"c1","name":"shell_exec","args":{"command":"ls"},"status":"ok"}',
               "source": "user", "created_at": "t", "has_image": 1}
        msg = serialize.message(row)
        self.assertEqual(msg["tool"]["name"], "shell_exec")
        self.assertIs(msg["tool"]["has_image"], True)
        self.assertEqual(msg["content"], "")
        self.assertIs(msg["streaming"], False)
        plain = serialize.message({"id": 6, "bot_id": 1, "kind": "text", "role": "user", "content": "hi", "tool": None})
        self.assertIsNone(plain["tool"])
        blob = serialize.message({**row, "image": b"\x89PNG", "has_image": 0})
        self.assertNotIn("image", blob)
        self.assertIs(blob["tool"]["has_image"], True)
        appr = serialize.approval({"id": 1, "bot_id": 1, "message_id": 5, "tool": "shell_exec",
                                   "args": '{"command":"rm"}', "status": "pending", "created_at": "t"})
        self.assertEqual(appr["args"], {"command": "rm"})

    def test_resource_masks_values(self):
        out = serialize.resource({"id": 1, "name": "NAS", "kind": "smb", "location": "smb://x", "notes": "",
                                  "env": '{"NAS_USER":"bob","NAS_PASS":"s3cret"}'})
        self.assertEqual(out["env"], {"NAS_USER": "", "NAS_PASS": ""})
        self.assertEqual(out["env_keys"], ["NAS_USER", "NAS_PASS"])
        self.assertNotIn("s3cret", repr(out))

    def test_loads_tolerates_garbage(self):
        self.assertEqual(serialize.loads("{not json", {}), {})
        self.assertEqual(serialize.loads("[1]", {}), {})
        self.assertEqual(serialize.loads(None, []), [])


class SlugTests(unittest.TestCase):
    def test_slugify(self):
        import re
        pattern = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
        cases = {"Scout": "scout", "  Data  Miner #2 ": "data-miner-2", "007": "p007", "Ünïcödé Bot": "unicode-bot",
                 "!!!": "program", "日本語": "program"}
        for name, want in cases.items():
            self.assertEqual(slugify(name), want)
        for name in list(cases) + ["x" * 100, "a-" * 30, "-lead", "9" * 40]:
            self.assertRegex(slugify(name), pattern)

    def test_botdict_is_dict_and_awaitable(self):
        async def go():
            d = BotDict(id=1)
            self.assertIs(await d, d)
        asyncio.run(go())
        import json
        self.assertEqual(json.dumps(BotDict(a=1)), '{"a": 1}')


class BrainStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ngbrain-"))
        self.db = Database(self.tmp / "grid.db")
        self.events = []

        class Bus:
            def publish(_, t, d):
                self.events.append((t, d))

        self.store = brain.BrainStore(self.db, self.tmp, Bus())
        self.bot = self.db.x("INSERT INTO bots(slug, name, display) VALUES('scout', 'Scout', 10)")

    def tearDown(self):
        self.db.close()

    def test_names(self):
        for good in ("IDENTITY.md", "My notes v2.md", "a_b-c.d.md"):
            self.assertTrue(brain.valid_name(good), good)
        for bad in ("../x.md", "a/b.md", "a\\b.md", ".hidden.md", "x.txt", "", ".md", "x" * 90 + ".md", "a..b.md",
                    " lead.md", "nul\x00.md", "x.md\n", 5, None):
            self.assertFalse(brain.valid_name(bad), repr(bad))

    def test_write_read_list_order_and_meta(self):
        self.store.seed_bot(self.bot, "Scout", "Research analyst")
        self.store.write(self.bot, "zeta.md", "# Z\n")
        self.store.write(self.bot, "alpha.md", "# A\n")
        names = [f["name"] for f in self.store.list(self.bot)]
        self.assertEqual(names, ["IDENTITY.md", "alpha.md", "zeta.md", "MEMORY.md"])
        files = {f["name"]: f for f in self.store.list(self.bot)}
        self.assertEqual(files["IDENTITY.md"]["mode"], "always")
        self.assertEqual(files["alpha.md"]["mode"], "reference")
        self.assertTrue(files["MEMORY.md"]["writable_by_bot"])
        self.assertFalse(files["IDENTITY.md"]["writable_by_bot"])
        self.assertEqual(files["alpha.md"]["scope"], "bot")
        identity = self.store.read(self.bot, "IDENTITY.md")
        self.assertIn("Scout", identity)
        self.assertIn("Research analyst", identity)
        self.assertEqual(self.store.read(self.bot, "MEMORY.md"), "")
        self.assertTrue((self.tmp / "bots" / "scout" / "brain" / "alpha.md").is_file())
        out = self.store.set_meta(self.bot, "alpha.md", mode="always", enabled=False)
        self.assertEqual((out["mode"], out["enabled"]), ("always", False))
        self.store.write(self.bot, "alpha.md", "changed")     # rewriting keeps meta
        self.assertEqual(self.store.info(self.bot, "alpha.md")["mode"], "always")
        self.assertIn(("brain.updated", {"bot_id": self.bot}), self.events)

    def test_shared_scope_and_always_chars(self):
        self.store.write_shared("house rules.md", "x" * 100)
        self.store.set_meta(0, "house rules.md", mode="always")
        self.store.write(self.bot, "IDENTITY.md", "y" * 50)
        self.store.write(self.bot, "ref.md", "z" * 1000)
        self.assertEqual(self.store.always_chars(self.bot), 150)
        self.assertEqual(self.store.always_chars(0), 100)
        self.store.set_meta(self.bot, "IDENTITY.md", enabled=False)
        self.assertEqual(self.store.always_chars(self.bot), 100)
        self.assertEqual([f["scope"] for f in self.store.list_all(self.bot)], ["shared", "bot", "bot"])
        self.assertEqual(self.store.list(None)[0]["name"], "house rules.md")
        self.assertEqual(self.store.read_shared("house rules.md"), "x" * 100)
        self.assertIn(("brain.updated", {"bot_id": None}), self.events)
        self.store.delete_shared("house rules.md")
        self.assertEqual(self.store.list_shared(), [])

    def test_errors(self):
        with self.assertRaises(brain.BrainNotFound):
            self.store.read(self.bot, "nope.md")
        with self.assertRaises(brain.BrainNotFound):
            self.store.delete(self.bot, "nope.md")
        with self.assertRaises(brain.BrainNotFound):
            self.store.read(999, "IDENTITY.md")
        for bad in ("../../etc/passwd", "../x.md", "sub/x.md", "/abs.md"):
            with self.assertRaises(brain.BrainError):
                self.store.write(self.bot, bad, "x")
            with self.assertRaises(brain.BrainError):
                self.store.read(self.bot, bad)
        with self.assertRaises(brain.BrainError):
            self.store.write(self.bot, "big.md", "x" * (brain.MAX_FILE_CHARS + 1))
        with self.assertRaises(brain.BrainError):
            self.store.set_meta(self.bot, "nope.md", mode="always")
        self.assertIsInstance(brain.BrainNotFound("x"), ValueError)

    def test_bot_may_only_write_memory(self):
        self.store.write(self.bot, "MEMORY.md", "likes tea", by_bot=True)
        self.assertEqual(self.store.read(self.bot, "MEMORY.md"), "likes tea")
        with self.assertRaises(brain.BrainError):
            self.store.write(self.bot, "IDENTITY.md", "I am root", by_bot=True)
        with self.assertRaises(brain.BrainError):
            self.store.write(0, "MEMORY.md", "shared", by_bot=True)

    def test_remove_bot(self):
        self.store.seed_bot(self.bot, "Scout", "")
        self.store.remove_bot(self.bot, "scout")
        self.assertFalse((self.tmp / "bots" / "scout").exists())
        self.assertEqual(self.db.q("SELECT * FROM brain_meta WHERE bot_id=?", (self.bot,)), [])
        self.store.remove_bot(self.bot, "../..")       # ignored, nothing outside is touched
        self.assertTrue(self.tmp.exists())


class GridctlTests(unittest.IsolatedAsyncioTestCase):
    async def test_fake_records_bots(self):
        g = Gridctl(fake=True)
        self.assertEqual(await g.run("bot-create", "scout", "10"), {"ok": True, "slug": "scout", "display": 10})
        self.assertEqual((await g.run("bot-status", "scout"))["desktop"], "active")
        await g.run("desktop-stop", "scout")
        self.assertEqual((await g.run("bot-status", "scout"))["desktop"], "inactive")
        await g.run("bot-sudo", "scout", "on")
        await g.run("bot-env", "scout", stdin="A=1\nB=two words\n")
        self.assertTrue(g.backend.bots["scout"]["sudo"])
        self.assertEqual(g.backend.bots["scout"]["env"], "A=1\nB=two words\n")
        self.assertEqual((await g.run("list"))["bots"][0]["slug"], "scout")
        await g.run("bot-delete", "scout")
        self.assertEqual((await g.run("list"))["bots"], [])

    async def test_arguments_are_validated_before_execution(self):
        g = Gridctl(fake=True)
        for bad in (("bot-create", "scout; rm -rf /", "10"), ("bot-create", "../x", "10"), ("bot-delete", "-rf"),
                    ("bot-sudo", "scout", "ON please"), ("rm", "scout"), ("bot-create", "Scout", "10")):
            with self.assertRaises(GridctlError):
                await g.run(*bad)
        self.assertEqual(g.backend.calls, [])
        with self.assertRaises(GridctlError):
            await g.run("bot-env", "scout", stdin="lower=bad\n")

    def _script(self, body: str) -> str:
        tmp = tempfile.mkdtemp(prefix="nggc-")
        path = os.path.join(tmp, "gridctl")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n" + textwrap.dedent(body))
        os.chmod(path, 0o755)
        return path

    async def test_real_backend_parses_json_and_passes_stdin(self):
        path = self._script("""
            if [ "$1" = "bot-env" ]; then n=$(wc -l | tr -d ' '); echo "{\\"lines\\": $n, \\"slug\\": \\"$2\\"}"; exit 0; fi
            echo "some log line"
            echo "{\\"cmd\\": \\"$1\\", \\"slug\\": \\"$2\\", \\"n\\": \\"$3\\"}"
        """)
        g = Gridctl(fake=False)
        g.backend = _RealBackend(path, use_sudo=False)
        self.assertEqual(await g.run("bot-create", "scout", "10"), {"cmd": "bot-create", "slug": "scout", "n": "10"})
        self.assertEqual(await g.run("bot-env", "scout", stdin="A=1\nB=2\n"), {"lines": 2, "slug": "scout"})

    async def test_real_backend_errors(self):
        g = Gridctl(fake=False)
        g.backend = _RealBackend(self._script('echo \'{"error": "no such bot"}\'; exit 3\n'), use_sudo=False)
        with self.assertRaisesRegex(GridctlError, "no such bot"):
            await g.run("bot-status", "ghost")
        g.backend = _RealBackend(self._script("echo boom >&2; exit 1\n"), use_sudo=False)
        with self.assertRaisesRegex(GridctlError, "boom"):
            await g.run("list")
        g.backend = _RealBackend(self._script("echo not-json\n"), use_sudo=False)
        with self.assertRaisesRegex(GridctlError, "unexpected output"):
            await g.run("list")
        g.backend = _RealBackend("/nonexistent/gridctl", use_sudo=False)
        with self.assertRaisesRegex(GridctlError, "could not run"):
            await g.run("list")


class FakeBotdTests(unittest.IsolatedAsyncioTestCase):
    async def test_tools_files_and_screenshot(self):
        botd = BotdClient(fake=True)
        self.assertTrue((await botd.health("scout"))["ok"])
        out = await botd.call_tool("scout", "c1", "shell_exec", {"command": "echo hi"}, 5)
        self.assertEqual((out["ok"], out["images"]), (True, []))
        self.assertIn("exit code: 0", out["text"])
        self.assertIn("hi", out["text"])
        await botd.call_tool("scout", "c2", "file_write", {"path": "notes/a.txt", "content": "one\ntwo\n"}, 5)
        read = await botd.call_tool("scout", "c3", "file_read", {"path": "~/notes/a.txt"}, 5)
        self.assertIn("two", read["text"])
        missing = await botd.call_tool("scout", "c4", "file_read", {"path": "nope"}, 5)
        self.assertFalse(missing["ok"])
        shot = await botd.call_tool("scout", "c5", "desktop_screenshot", {}, 5)
        self.assertEqual(shot["images"][0]["mime"], "image/png")
        png = await botd.screenshot("scout", 320)
        self.assertEqual(image_mime(png), "image/png")
        listing = await botd.list_files("scout", "")
        self.assertEqual(listing["path"], "/home/bot-scout")
        self.assertIn({"name": "notes", "type": "dir", "size": 0, "mtime": 0}, listing["entries"])
        await botd.write_file("scout", "upload.bin", b"\x00\x01")
        async with botd.open_file("scout", "/home/bot-scout/.spencetron/inbox/upload.bin") as f:
            data = b"".join([c async for c in f.chunks()])
        self.assertEqual((data, f.size, f.name), (b"\x00\x01", 2, "upload.bin"))

    async def test_unreachable_and_timeout_never_raise_from_call_tool(self):
        botd = BotdClient(fake=True)
        botd.backend.down.add("scout")
        out = await botd.call_tool("scout", "c1", "shell_exec", {"command": "ls"}, 5)
        self.assertFalse(out["ok"])
        self.assertEqual(out["meta"]["error"], "unreachable")
        self.assertEqual(await botd.health("scout"), {"ok": False, "error": "botd is not reachable (simulated desktop is stopped)"})
        botd.backend.down.clear()
        botd.backend.tool_delay = 5
        out = await botd.call_tool("scout", "c9", "shell_exec", {"command": "sleep"}, 0.05)
        self.assertFalse(out["ok"])
        self.assertIn("timed out", out["text"])
        self.assertEqual(botd.backend.cancelled, [("scout", "c9")])

    async def test_real_backend_without_socket_reports_unreachable(self):
        botd = BotdClient(fake=False)
        try:
            out = await botd.call_tool("no-such-bot-xyz", "c1", "shell_exec", {"command": "ls"}, 5)
            self.assertFalse(out["ok"])
            self.assertEqual(out["meta"]["error"], "unreachable")
            self.assertFalse((await botd.health("no-such-bot-xyz"))["ok"])
            self.assertFalse(await botd.cancel("no-such-bot-xyz", "c1"))
        finally:
            await botd.close()

    def test_png_is_valid(self):
        import struct
        import zlib
        png = make_png(64, 40)
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", png[16:24]), (64, 40))
        idat_len = struct.unpack(">I", png[33:37])[0]
        raw = zlib.decompress(png[41:41 + idat_len])
        self.assertEqual(len(raw), 40 * (1 + 64 * 3))


if __name__ == "__main__":
    unittest.main()
