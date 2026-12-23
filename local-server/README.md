# SPENCETRON local mode (Windows, no VM)

Runs the SPENCETRON control server **natively on this Windows PC** with the system's own Python,
CPU, memory and disk — no WSL, no VM, no Linux accounts. It is the backend for the Android app
(`android/`) and serves a simple mobile-first UI at `/m/` (and at `/` for the app).

```
┌──────────────────────────┐   HTTP/SSE  ┌─────────────────────────────────────────────────────┐
│ Spencetron Android (APK)  │────────────▶│ local-server/run_local.py  (Python on Windows)       │
│  WebView: mobile UI      │ 127.0.0.1   │  upstream SPENCETRON control server (vendored, MIT): │
│  (over USB adb reverse)  │   :7727     │  agent loop, providers, SSE, brain, routines,       │
└──────────────────────────┘             │  compaction, audit, resources, MCP (HTTP)           │
                                         │  ── replaces botd with local_backend.LocalBackend ──│
                                         │  per program folder: %LOCALAPPDATA%\Spencetron-      │
                                         │  Android\bots\bot-<slug>\  (PowerShell + file tools)│
                                         └─────────────────────────────────────────────────────┘
```

## What is upstream and what is local

| Piece | Source | Notes |
| --- | --- | --- |
| Control server (agent loop, LLM providers, SSE, chat history, brain files, routines, resources, audit, MCP over HTTP) | `vendor/server/spencetron`, `vendor/common`, `vendor/botd` (copied from `MrLazerus/Spencetron-Mac`, MIT) | Runs unmodified; `SPENCETRON_FAKE=1` keeps the in-memory `gridctl` + VNC fakes and two tiny Windows shims (`pwd`, `grp`, `os.statvfs`, `os.getloadavg`) make the imports work on Windows. |
| Tool execution (`botd`) | `local_backend.py` | Replaces the per-bot Linux daemon: real PowerShell `shell_exec` / `shell_background` / `shell_job`, `file_read` / `file_write` / `file_edit` / `file_list` / `image_view` inside the program's own folder, MCP stdio refused (HTTP MCP works through the server). |
| Desktop / browser tools | — | Not offered in local mode (there is no virtual desktop or separate bot browser). The system prompt tells the model to use PowerShell (`curl.exe`, `Invoke-WebRequest`) for the web. |
| Mobile UI | `mobile/` | Single-page, touch-first UI: Programs, Chat, Settings (add/test AI models), New program sheet, approvals, streaming replies and tool cards. Served at `/m/`, and at `/` when the client sends `SpencetronAndroid` in its User-Agent. The full upstream UI stays available in a browser at `/?ui=full`. |

## Run it

Requirements: Python 3.10+ on Windows and the `aiohttp` package (`pip install -r local-server/requirements.txt`).
The Android helper `android\Start-Spencetron-Android.ps1` finds Python, installs `aiohttp` if missing, starts the
server hidden on port 7727, sets `adb reverse tcp:7727 tcp:7727` and optionally reinstalls the APK.

```powershell
python local-server\run_local.py                       # http://127.0.0.1:7727/m/  (port 7727)
python local-server\run_local.py --port 7730 --state-dir D:\cyb-state
```

| Location | What |
| --- | --- |
| `%LOCALAPPDATA%\Spencetron-Android\data` | SQLite database + brain files (providers, API keys, chats, bots) |
| `%LOCALAPPDATA%\Spencetron-Android\bots\bot-<slug>\` | Each program's home folder: shell working directory, files it writes, `.spencetron/inbox` (uploads), `.spencetron/terminal.log`, `.spencetron/env` (resource secrets) |
| `%LOCALAPPDATA%\Spencetron-Android\logs\` | Server stdout/stderr logs when started by the helper script |

## First use on the phone

1. `powershell -ExecutionPolicy Bypass -File android\Start-Spencetron-Android.ps1`
2. Open the Spencetron app → **Programs** → **Set up** → pick a preset (DeepSeek, OpenAI, Claude, Local Ollama,
   Custom), enter the API key and model, **Save model** (it tests the model and tool calls immediately).
3. **+ New program** → name, optional role, colour, model → **Create program**.
4. Chat: type and send; tool calls appear as compact cards you can tap to see arguments/output; the ⋮ button in the
   chat header has Stop, Pause/Resume, Ask-before-actions, Reset conversation, Open in full UI, Delete program.

## Security model (local mode)

- The server listens on **127.0.0.1 only**; no login, like upstream's default (`SPENCETRON_AUTH=none`).
- There is **no VM or per-program OS user**. Programs run PowerShell as your Windows account, so a program's shell
  can read and change anything your account can. File tools are confined to that program's folder, and the system
  prompt scopes it there, but PowerShell itself is not sandboxed.
- Use **Ask before actions** (in the New program sheet or the chat ⋮ menu) when you want to approve every
  command/file change first: pending approvals appear as cards on the Programs screen and at the top of the chat.
- API keys stay in the server's SQLite database under your user profile; they are never sent to the program.
- Only add MCP HTTP servers you trust; stdio command servers are not supported in local mode.

## Files

```
local-server/
├── run_local.py        entry point: shims, prompt/tool patches, mobile routing, server startup
├── local_backend.py    Windows tool backend (PowerShell + files + images + background jobs)
├── mobile/             index.html, mobile.css, mobile.js, icon.svg (the simple mobile UI)
├── vendor/             upstream server/common/botd/web + LICENSE (MIT, MrLazerus/Spencetron-Mac)
├── requirements.txt
└── README.md
```
