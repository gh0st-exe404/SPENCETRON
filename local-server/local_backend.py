"""Windows-native tool backend for SPENCETRON "local mode" (no WSL, no VM).

The upstream server normally talks to a per-bot Linux tool daemon (``botd``) over a unix
socket and to a root helper (``gridctl``) that creates Linux users and XFCE/VNC desktops. In
local mode the control server runs as a normal Python process on the Windows PC itself and this
module takes the place of botd: every program gets a plain directory under the local state
folder and its tools run on the host's own resources:

* ``shell_exec`` / ``shell_background`` / ``shell_job`` - Windows PowerShell, working directory
  persists per program, output capped like botd's terminal log;
* ``file_read`` / ``file_write`` / ``file_edit`` / ``file_list`` / ``image_view`` - confined to
  the program's own home directory (``<state>/bots/bot-<slug>``);
* browser and desktop tools are not offered in local mode (there is no virtual desktop);
* command (stdio) MCP servers are refused; HTTP MCP servers keep working (the server talks to
  them itself).

The class implements the same duck-typed backend interface as ``botd_client.FakeBackend`` /
``botd_client._RealBackend`` so it can be dropped into ``ctx.botd.backend``.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator

from spencetron_common import images as imagelib

from spencetron.botd_client import BotdError, FileStream, tool_error

POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell") or "powershell.exe"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

TEXT_LIMIT = 16000                 # botd caps tool text at 16 000 chars; mirror that
OUTPUT_HEAD = int(TEXT_LIMIT * 0.5)
OUTPUT_TAIL = int(TEXT_LIMIT * 0.4)
READ_MAX_BYTES = 1024 * 1024
WRITE_MAX_BYTES = 1024 * 1024
READ_DEFAULT_LINES = 2000
READ_MAX_OUTPUT_CHARS = 120000
LIST_MAX_ENTRIES = 2000
JOB_TAIL_CHARS = 6000
TERMINAL_LOG_ROTATE = 2 * 1024 * 1024
IMAGE_MAX_BYTES = imagelib.MAX_IMAGE_BYTES
CHUNK = 64 * 1024

_CD_RE = re.compile(r"^\s*(?:cd|chdir|set-location|sl)\s+(.+?)\s*$", re.IGNORECASE)
_PS_PREAMBLE = (
    "$ErrorActionPreference = 'Continue'; "
    "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
    "$OutputEncoding = [Console]::OutputEncoding; "
    "$ProgressPreference = 'SilentlyContinue'; "
)
_ENV_LINE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")


class LocalJob:
    def __init__(self, job_id: str, slug: str, command: str, proc: subprocess.Popen,
                 out_path: Path) -> None:
        self.id = job_id
        self.slug = slug
        self.command = command
        self.proc = proc
        self.out_path = out_path
        self.started = time.time()


def _human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024
    return f"{n}B"


def _clip_middle(text: str, limit: int = TEXT_LIMIT) -> str:
    if len(text) <= limit:
        return text
    head = int(limit * 0.55)
    tail = max(0, limit - head - 80)
    cut = len(text) - head - tail
    return text[:head] + f"\n[... {cut} characters cut ...]\n" + (text[-tail:] if tail else "")


def _kill_tree(pid: int) -> None:
    if not pid:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        else:
            os.kill(pid, 15)
    except Exception:
        pass


class LocalBackend:
    """botd replacement that executes tools directly on the Windows host."""

    def __init__(self, bots_root: str | os.PathLike, *, desktop_up=None) -> None:
        self.bots_root = Path(bots_root)
        self.bots_root.mkdir(parents=True, exist_ok=True)
        self.desktop_up = desktop_up
        self._cwd: dict[str, Path] = {}
        self._jobs: dict[str, LocalJob] = {}
        self._active: dict[tuple[str, str], subprocess.Popen] = {}
        self._cancelled: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    # -- paths ---------------------------------------------------------------------------------

    def home(self, slug: str) -> Path:
        return self.bots_root / f"bot-{slug}"

    def _ensure_home(self, slug: str) -> Path:
        home = self.home(slug)
        (home / ".spencetron" / "inbox").mkdir(parents=True, exist_ok=True)
        (home / ".spencetron" / "jobs").mkdir(parents=True, exist_ok=True)
        return home

    def _cwd_of(self, slug: str) -> Path:
        home = self._ensure_home(slug)
        cwd = self._cwd.get(slug)
        if cwd is None or not cwd.is_dir():
            cwd = home
            self._cwd[slug] = cwd
        return cwd

    def _confine(self, slug: str, path: Path, what: str = "path") -> Path:
        home_real = os.path.normcase(os.path.realpath(self._ensure_home(slug)))
        full = os.path.realpath(str(path))
        full_norm = os.path.normcase(full)
        try:
            common = os.path.commonpath([home_real, full_norm])
        except ValueError:
            common = ""
        if common != home_real:
            raise BotdError(403, f"{what} is outside this program's home directory ({self.home(slug)}). "
                                 "In local mode file tools only work inside your own home.")
        return Path(full)

    def _resolve(self, slug: str, path: str | os.PathLike | None, *,
                 base: Path | None = None, what: str = "path") -> Path:
        home = self._ensure_home(slug)
        raw = "" if path is None else str(path).strip()
        if not raw:
            target = base if base is not None else self._cwd_of(slug)
        else:
            if raw == "~" or raw.startswith("~/") or raw.startswith("~\\"):
                raw = str(home) + raw[1:]
            raw = os.path.expandvars(raw)
            p = Path(raw)
            if not p.is_absolute():
                anchor = base if base is not None else self._cwd_of(slug)
                p = anchor / p
            target = p
        if os.name == "nt" and re.match(r"^[A-Za-z]:$", str(target)):
            target = Path(str(target) + "\\")
        return self._confine(slug, Path(os.path.abspath(str(target))), what)

    def _abs_for_shell(self, slug: str, path: str | None) -> Path | None:
        """Shell working directories may live anywhere on the PC (documented local-mode trust)."""
        if path is None or not str(path).strip():
            return None
        home = self._ensure_home(slug)
        raw = str(path).strip()
        if raw == "~" or raw.startswith("~/") or raw.startswith("~\\"):
            raw = str(home) + raw[1:]
        raw = os.path.expandvars(raw)
        p = Path(raw)
        if not p.is_absolute():
            p = self._cwd_of(slug) / p
        return Path(os.path.abspath(str(p)))

    def _load_env(self, slug: str) -> dict[str, str]:
        env = os.environ.copy()
        env["SPENCETRON_HOME"] = str(self.home(slug))
        env["SPENCETRON_BOT_HOME"] = str(self.home(slug))
        env["PYTHONIOENCODING"] = "utf-8"
        env["NO_COLOR"] = "1"
        env_file = self.home(slug) / ".spencetron" / "env"
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                if line and _ENV_LINE_RE.match(line):
                    key, _, value = line.partition("=")
                    env[key] = value
        except OSError:
            pass
        return env

    def _terminal_log(self, slug: str, text: str) -> None:
        path = self._ensure_home(slug) / ".spencetron" / "terminal.log"
        try:
            if path.exists() and path.stat().st_size > TERMINAL_LOG_ROTATE:
                rotated = path.with_name("terminal.log.1")
                with contextlib.suppress(OSError):
                    rotated.unlink()
                with contextlib.suppress(OSError):
                    path.rename(rotated)
            with open(path, "a", encoding="utf-8", errors="replace") as fh:
                fh.write(text)
                if not text.endswith("\n"):
                    fh.write("\n")
        except OSError:
            pass

    # -- process helpers -----------------------------------------------------------------------

    def _ps_command(self, script: str) -> list[str]:
        # -EncodedCommand takes base64 UTF-16LE: no quoting/escaping surprises for any script.
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        return [POWERSHELL, "-NoLogo", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]

    def _decode(self, data: bytes) -> str:
        if not data:
            return ""
        # Windows PowerShell writes UTF-16LE when redirected on some builds; real UTF-8 from the
        # preamble almost never contains NUL bytes, so NULs at even offsets identify UTF-16.
        if len(data) >= 4 and (b"\x00" in data[:400]) and data[1:2] == b"\x00":
            try:
                text = data.decode("utf-16-le")
            except UnicodeDecodeError:
                text = data.decode("utf-8", "replace")
        else:
            text = data.decode("utf-8", "replace")
        return text.replace("\r\n", "\n").replace("\r", "\n")

    def _run_shell_sync(self, slug: str, call_id: str, command: str,
                        timeout_s: int, cwd_arg: str | None) -> dict:
        self._ensure_home(slug)
        timeout_s = max(1, min(int(timeout_s or 120), 1800))
        if cwd_arg is not None and str(cwd_arg).strip():
            new_cwd = self._abs_for_shell(slug, cwd_arg)
            if new_cwd is None or not new_cwd.is_dir():
                return tool_error(f"cwd is not a directory: {cwd_arg}", error="bad_cwd")
            self._cwd[slug] = new_cwd
        run_dir = self._cwd_of(slug)

        # A plain "cd <dir>" changes the persistent working directory, like botd's shell.
        match = _CD_RE.match(command)
        if match and "\n" not in command and ";" not in command and "&&" not in command:
            target_raw = match.group(1).strip().strip('"').strip("'")
            target = self._abs_for_shell(slug, target_raw)
            if target is None or not target.is_dir():
                return tool_error(f"cd: no such directory: {target_raw}", exit_code=1)
            self._cwd[slug] = target
            self._terminal_log(slug, f"PS> {command}")
            return {"ok": True, "text": "exit code: 0\n(no output)", "images": [],
                    "meta": {"exit_code": 0, "cwd": str(target)}}

        script = _PS_PREAMBLE + "\n" + command
        env = self._load_env(slug)
        started = time.monotonic()
        wrote_log = f"PS> {command}\n"
        try:
            proc = subprocess.Popen(
                self._ps_command(script), cwd=str(run_dir), env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            )
        except OSError as exc:
            return tool_error(f"could not start PowerShell: {exc}", error="shell")
        key = (slug, call_id)
        with self._lock:
            self._active[key] = proc
        timed_out = False
        cancelled = False
        try:
            out, _ = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc.pid)
            with contextlib.suppress(Exception):
                proc.kill()
            with contextlib.suppress(Exception):
                out, _ = proc.communicate(timeout=5)
            if out is None:
                out = b""
        except BaseException:
            _kill_tree(proc.pid)
            raise
        finally:
            with self._lock:
                self._active.pop(key, None)
                cancelled = key in self._cancelled
                self._cancelled.discard(key)

        output = self._decode(out or b"")
        # Drop the PowerShell CLIXML progress preface if Windows PowerShell emitted one.
        if output.startswith("#< CLIXML"):
            output = re.sub(r"#< CLIXML\r?\n?", "", output)
        output = _clip_middle(output)
        elapsed = round(time.monotonic() - started, 2)
        code = proc.returncode
        meta: dict[str, Any] = {"exit_code": code, "cwd": str(run_dir), "duration_s": elapsed}
        if cancelled:
            self._terminal_log(slug, wrote_log + output + "\n[cancelled]\n")
            return {"ok": False, "text": f"Command cancelled.\n{output}".rstrip(), "images": [],
                    "meta": {**meta, "cancelled": True}}
        if timed_out:
            self._terminal_log(slug, wrote_log + output + f"\n[timed out after {timeout_s}s - killed]\n")
            text = (f"Command timed out after {timeout_s} s and was killed. Use a larger timeout_s "
                    f"(max 1800) or shell_background for long-running commands.\n{output}").rstrip()
            return {"ok": False, "text": _clip_middle(text), "images": [],
                    "meta": {**meta, "timed_out": True}}
        status = f"exit code: {code}"
        body = output if output.strip() else "(no output)"
        tail_log = wrote_log + output + (f"\n[{status}]\n" if code != 0 else "\n")
        self._terminal_log(slug, tail_log)
        return {"ok": True, "text": _clip_middle(f"{status}\n{body}".rstrip()), "images": [], "meta": meta}

    # -- tools ---------------------------------------------------------------------------------

    def _file_read(self, slug: str, args: dict) -> dict:
        p = self._resolve(slug, args.get("path"), what="path")
        if p.is_dir():
            raise BotdError(400, f"{p} is a directory; use file_list")
        if not p.exists():
            raise BotdError(404, f"{p}: no such file")
        try:
            size = p.stat().st_size
        except OSError as exc:
            raise BotdError(400, f"{p}: {exc}") from exc
        offset = max(1, int(args.get("offset") or 1))
        limit = max(1, min(int(args.get("limit") or READ_DEFAULT_LINES), 100000))
        with open(p, "rb") as fh:
            head = fh.read(8192)
            if b"\x00" in head:
                raise BotdError(400, f"{p} is a binary file, {size} bytes; not shown. Use shell tools to inspect it.")
        if size > READ_MAX_BYTES and "offset" not in args and "limit" not in args:
            raise BotdError(400, f"{p} is {size} bytes (over 1 MB); pass offset and limit to read a range.")
        lines: list[str] = []
        emitted = 0
        total = 0
        more = False
        try:
            with open(p, "r", encoding="utf-8", errors="replace", newline=None) as fh:
                for total, line in enumerate(fh, 1):
                    line = line.rstrip("\r\n")
                    if total < offset:
                        continue
                    if len(lines) >= limit:
                        more = True
                        break
                    if len(line) > 4000:
                        chunk = line[:4000]
                        extra = len(line) - len(chunk)
                        line = chunk + f" [... line cut, {extra} more characters]"
                    lines.append(f"{total:>6}\t{line}")
                    emitted += len(line) + 10
                    if emitted >= READ_MAX_OUTPUT_CHARS:
                        more = True
                        break
        except OSError as exc:
            raise BotdError(400, f"{p}: {exc}") from exc
        if not lines:
            if total == 0:
                return {"ok": True, "text": f"{p} is empty (0 bytes).", "images": [], "meta": {"lines": 0}}
            return {"ok": True, "text": f"{p}: no lines at offset {offset} (file has {total} lines).",
                    "images": [], "meta": {"lines": 0}}
        header = f"{p} ({size} bytes), lines {offset}-{offset + len(lines) - 1}:\n"
        footer = f"\n[more lines follow - continue with offset={offset + len(lines)}]" if more else ""
        return {"ok": True, "text": header + "\n".join(lines) + footer, "images": [],
                "meta": {"lines": len(lines), "truncated": more}}

    def _file_write(self, slug: str, args: dict) -> dict:
        p = self._resolve(slug, args.get("path"), what="path")
        content = args.get("content", "")
        if not isinstance(content, str):
            raise BotdError(400, "content must be a string")
        data = content.encode("utf-8")
        if len(data) > WRITE_MAX_BYTES:
            raise BotdError(413, f"content too large ({len(data)} bytes; limit {WRITE_MAX_BYTES})")
        if p.is_dir():
            raise BotdError(400, f"{p} is a directory")
        existed = p.exists()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        except OSError as exc:
            raise BotdError(400, f"cannot write {p}: {exc}") from exc
        verb = "Overwrote" if existed else "Created"
        line_count = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
        return {"ok": True, "text": f"{verb} {p} ({len(data)} bytes, {line_count} lines).", "images": [],
                "meta": {"bytes": len(data), "path": str(p)}}

    def _file_edit(self, slug: str, args: dict) -> dict:
        p = self._resolve(slug, args.get("path"), what="path")
        if not p.exists():
            raise BotdError(404, f"{p}: no such file")
        if p.is_dir():
            raise BotdError(400, f"{p} is a directory")
        raw = p.read_bytes()
        if len(raw) > WRITE_MAX_BYTES:
            raise BotdError(413, f"{p} is larger than {WRITE_MAX_BYTES} bytes; file_edit will not load it.")
        if b"\x00" in raw[:8192]:
            raise BotdError(400, f"{p} is a binary file; file_edit only works on text")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BotdError(400, f"{p} is not valid UTF-8 text; edit it with shell tools") from exc
        old = str(args.get("old", ""))
        new = str(args.get("new", ""))
        replace_all = bool(args.get("replace_all"))
        if not old:
            raise BotdError(400, "old must not be empty")
        count = text.count(old)
        if count == 0:
            hint = ""
            if "\r\n" in text and "\r\n" not in old and old.replace("\n", "\r\n") in text:
                hint = " (the file uses Windows line endings: \\r\\n)"
            raise BotdError(400, f"old text not found in {p}{hint}. Read the file and copy the exact text.")
        if count > 1 and not replace_all:
            raise BotdError(400, f"old text occurs {count} times in {p}. Add surrounding context to make it "
                                 "unique, or set replace_all=true.")
        updated = (text.replace(old, new) if replace_all else text.replace(old, new, 1)).encode("utf-8")
        if len(updated) > WRITE_MAX_BYTES:
            raise BotdError(413, f"the edited file would be {len(updated)} bytes (limit {WRITE_MAX_BYTES}); "
                                 "nothing was changed")
        try:
            p.write_bytes(updated)
        except OSError as exc:
            raise BotdError(400, f"cannot write {p}: {exc}") from exc
        n = count if replace_all else 1
        return {"ok": True, "text": f"Edited {p}: {n} replacement{'s' if n != 1 else ''}.", "images": [],
                "meta": {"replacements": n, "path": str(p)}}

    def _file_list(self, slug: str, args: dict) -> dict:
        p = self._resolve(slug, args.get("path"), what="path")
        if not p.exists():
            raise BotdError(404, f"{p}: no such file or directory")
        if not p.is_dir():
            st = p.stat()
            return {"ok": True, "text": f"{p} is a file ({st.st_size} bytes).", "images": [], "meta": {"count": 1}}
        try:
            entries = list(p.iterdir())
        except OSError as exc:
            raise BotdError(400, f"{p}: {exc}") from exc
        rows = []
        for entry in entries:
            try:
                st = entry.stat()
                is_dir = entry.is_dir()
            except OSError:
                continue
            rows.append({"name": entry.name, "dir": is_dir, "size": 0 if is_dir else st.st_size,
                         "mtime": st.st_mtime})
        rows.sort(key=lambda e: (not e["dir"], e["name"].lower()))
        lines = [f"{p} - {len(rows)} entries"]
        for e in rows[:LIST_MAX_ENTRIES]:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(e["mtime"]))
            if e["dir"]:
                lines.append(f"dir   {'-':>8}  {when}  {e['name']}/")
            else:
                lines.append(f"file  {_human_size(e['size']):>8}  {when}  {e['name']}")
        if len(rows) > LIST_MAX_ENTRIES:
            lines.append(f"[... {len(rows) - LIST_MAX_ENTRIES} more entries not shown]")
        if not rows:
            lines.append("(empty)")
        return {"ok": True, "text": "\n".join(lines), "images": [], "meta": {"count": len(rows)}}

    def _image_view(self, slug: str, args: dict) -> dict:
        p = self._resolve(slug, args.get("path"), what="path")
        if not p.exists():
            raise BotdError(404, f"{p}: no such file")
        if p.is_dir():
            raise BotdError(400, f"{p} is a directory")
        size = p.stat().st_size
        if size > IMAGE_MAX_BYTES:
            raise BotdError(413, f"{p} is {size} bytes; image_view takes images of at most "
                                  f"{IMAGE_MAX_BYTES} bytes (10 MB). Make a smaller copy with shell tools first.")
        data = p.read_bytes()
        try:
            info = imagelib.inspect(data)
        except imagelib.ImageError as exc:
            return {"ok": False, "text": f"{p} cannot be viewed: {exc}. image_view takes {imagelib.ACCEPTED}.",
                    "images": [], "meta": {}}
        return {"ok": True,
                "text": f"{p}: {info.label} image, {info.width}x{info.height} px, {info.size} bytes.",
                "images": [{"mime": info.mime, "b64": base64.b64encode(data).decode("ascii")}],
                "meta": {"mime": info.mime, "width": info.width, "height": info.height, "bytes": info.size}}

    # -- background jobs -----------------------------------------------------------------------

    def _shell_background(self, slug: str, command: str) -> dict:
        home = self._ensure_home(slug)
        job_id = "j" + secrets.token_hex(4)
        out_path = home / ".spencetron" / "jobs" / f"{job_id}.log"
        script = _PS_PREAMBLE + "\n" + command
        try:
            out_fh = open(out_path, "wb")
        except OSError as exc:
            raise BotdError(400, f"cannot start background job: {exc}") from exc
        try:
            proc = subprocess.Popen(
                self._ps_command(script), cwd=str(self._cwd_of(slug)), env=self._load_env(slug),
                stdin=subprocess.DEVNULL, stdout=out_fh, stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            )
        except OSError as exc:
            out_fh.close()
            raise BotdError(400, f"could not start PowerShell: {exc}") from exc
        job = LocalJob(job_id, slug, command, proc, out_path)
        self._jobs[job_id] = job
        self._terminal_log(slug, f"PS> [background {job_id}] {command}")
        return {"ok": True,
                "text": f"started background job (pid {proc.pid})\njob_id: {job_id}\n"
                        "Use shell_job with this job_id to read its output or kill it.",
                "images": [], "meta": {"job_id": job_id, "pid": proc.pid}}

    def _shell_job(self, slug: str, args: dict) -> dict:
        job_id = str(args.get("job_id") or "").strip()
        action = str(args.get("action") or "read").lower()
        job = self._jobs.get(job_id)
        if job is None or job.slug != slug:
            raise BotdError(404, f"no such job: {job_id}")
        if action == "kill":
            _kill_tree(job.proc.pid)
            with contextlib.suppress(Exception):
                job.proc.kill()
            return {"ok": True, "text": f"killed job {job_id}", "images": [],
                    "meta": {"job_id": job_id, "killed": True}}
        code = job.proc.poll()
        running = code is None
        try:
            data = job.out_path.read_bytes()
        except OSError:
            data = b""
        text = data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        if len(text) > JOB_TAIL_CHARS:
            text = "[... earlier output not shown ...]\n" + text[-JOB_TAIL_CHARS:]
        state = f"running (pid {job.proc.pid})" if running else f"finished, exit code: {code}"
        body = text.strip() if text.strip() else "(no output yet)"
        return {"ok": True, "text": f"job {job_id}: {state}\n{body}", "images": [],
                "meta": {"job_id": job_id, "running": running, "exit_code": code}}

    # -- botd backend interface ----------------------------------------------------------------

    async def call_tool(self, slug: str, call_id: str, name: str, args: dict, timeout: float) -> dict:
        args = args or {}
        try:
            if name == "shell_exec":
                command = str(args.get("command", ""))
                timeout_s = int(args.get("timeout_s") or 120)
                cwd_arg = args.get("cwd")
                return await asyncio.to_thread(self._run_shell_sync, slug, call_id, command,
                                               timeout_s, str(cwd_arg) if cwd_arg is not None else None)
            if name == "shell_background":
                return self._shell_background(slug, str(args.get("command", "")))
            if name == "shell_job":
                return self._shell_job(slug, args)
            if name == "file_read":
                return self._file_read(slug, args)
            if name == "file_write":
                return self._file_write(slug, args)
            if name == "file_edit":
                return self._file_edit(slug, args)
            if name == "file_list":
                return self._file_list(slug, args)
            if name == "image_view":
                return self._image_view(slug, args)
            if name.startswith("browser_") or name.startswith("desktop_"):
                return tool_error(
                    f"Tool {name} is not available in local Windows mode: there is no separate bot "
                    "browser or virtual desktop. Use shell_exec (PowerShell: curl.exe, "
                    "Invoke-WebRequest) and the file tools instead.",
                    error="unavailable_local_mode")
            return tool_error(f"Unknown tool {name!r}.", error="unknown_tool")
        except BotdError as exc:
            return tool_error(exc.message, status=exc.status)
        except Exception as exc:  # never raise out of a tool call
            return tool_error(f"{type(exc).__name__}: {exc}", error="local_backend")

    async def cancel(self, slug: str, call_id: str) -> dict:
        key = (slug, call_id)
        with self._lock:
            self._cancelled.add(key)
            proc = self._active.get(key)
        if proc is not None:
            _kill_tree(proc.pid)
            with contextlib.suppress(Exception):
                proc.kill()
            return {"ok": True, "cancelled": True}
        return {"ok": True, "cancelled": False}

    async def health(self, slug: str) -> dict:
        return {"ok": True, "slug": slug, "display": "", "browser": "down", "browser_sandbox": "unknown"}

    async def screenshot(self, slug: str, max_width: int, fmt: str) -> bytes:
        raise BotdError(501, "No virtual desktop exists in local Windows mode.")

    async def list_files(self, slug: str, path: str = "") -> dict:
        target = self._resolve(slug, path, what="path")
        if not target.is_dir():
            raise BotdError(404, f"no such directory: {target}")
        entries = []
        for entry in target.iterdir():
            try:
                st = entry.stat()
                is_dir = entry.is_dir()
            except OSError:
                continue
            entries.append({"name": entry.name, "type": "dir" if is_dir else "file",
                            "size": 0 if is_dir else st.st_size, "mtime": st.st_mtime})
        entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
        return {"path": str(target), "home": str(self._ensure_home(slug)), "entries": entries}

    @contextlib.asynccontextmanager
    async def open_file(self, slug: str, path: str) -> AsyncIterator[FileStream]:
        target = self._resolve(slug, path, what="path")
        if not target.exists():
            raise BotdError(404, f"no such file: {target}")
        if target.is_dir():
            raise BotdError(400, f"{target} is a directory")
        size = target.stat().st_size

        async def chunks():
            with open(target, "rb") as fh:
                while True:
                    data = fh.read(CHUNK)
                    if not data:
                        break
                    yield data

        yield FileStream(target.name, size, "application/octet-stream", chunks())

    async def write_file(self, slug: str, path: str, data) -> dict:
        if isinstance(data, (bytes, bytearray)):
            body = bytes(data)
        else:
            buf = bytearray()
            async for chunk in data:
                buf += chunk
            body = bytes(buf)
        raw = str(path or "").strip()
        if not raw or ("/" not in raw and "\\" not in raw):
            target = self._confine(slug, self._inbox(slug) / raw)
        else:
            target = self._resolve(slug, raw, base=self._inbox(slug), what="path")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
        except OSError as exc:
            raise BotdError(400, f"cannot write {target}: {exc}") from exc
        return {"ok": True, "path": str(target), "size": len(body)}

    def _inbox(self, slug: str) -> Path:
        inbox = self._ensure_home(slug) / ".spencetron" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        return inbox

    async def mcp_start(self, slug: str, spec: dict) -> dict:
        raise BotdError(501, "Command (stdio) MCP servers are not available in local Windows mode. "
                             "HTTP MCP servers work.")

    async def mcp_request(self, slug: str, sid: str, send: list, wait_id: Any, timeout: float) -> dict:
        raise BotdError(501, "Command (stdio) MCP servers are not available in local Windows mode.")

    async def mcp_stop(self, slug: str, sid: str | None = None) -> dict:
        return {"ok": True, "stopped": 0}

    async def mcp_status(self, slug: str) -> dict:
        return {"ok": True, "servers": []}

    async def forget(self, slug: str) -> None:
        self._cwd.pop(slug, None)
        for job_id in [jid for jid, job in self._jobs.items() if job.slug == slug]:
            job = self._jobs.pop(job_id)
            _kill_tree(job.proc.pid)

    async def close(self) -> None:
        for job in list(self._jobs.values()):
            _kill_tree(job.proc.pid)
        self._jobs.clear()
