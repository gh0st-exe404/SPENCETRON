# SPENCETRON

**SPENCETRON is a self-hosted AI agent workspace.** Every program (bot) gets its own isolated Linux
desktop, browser, terminal, files and brain, while you chat with it, watch its screen live, take
control when needed, and point it at any OpenAI-compatible or Anthropic model. It runs entirely on
your own machine — no SPENCETRON cloud account and no hosted backend.

![SPENCETRON desktop — native Windows shell with the full SPENCETRON workspace](docs/screenshots/spencetron-desktop.png)

*The SPENCETRON desktop app on Windows: orange-on-charcoal theme, program sidebar, chat/tool timeline,
and the selected program's live computer on the right.*

---

## Highlights

- **Live Linux desktops per program** — each program runs as its own Linux user with an XFCE
  desktop, Chromium browser, terminal and home folder. Watch it work over VNC-in-the-browser or take
  over mouse and keyboard.
- **Full workspace UI** — Chat, Brain (markdown instruction/memory files), Resources (secrets, MCP
  servers), Routines (scheduled prompts), Files, program settings and Grid View.
- **SPENCETRON desktop shell** — a self-contained single-file Windows WPF/WebView2 app
  (`dist\SPENCETRON.exe`). Auto-starts the WSL service when needed and opens the complete web UI.
- **SPENCETRON branding** — charcoal base with Interspence orange `#EE9E20`, warm gray `#58595B`,
  a custom two-arc mark, matching SVG favicon, WPF vector icon and splash.
- **Rich chat attachments** — pictures, Word `.docx` documents and Windows `.exe`/`.dll` binaries
  (static PE inspection only — binaries are **never executed**).
- **Multiple clients** — native Windows desktop, browser UI, compact WPF chat client, Android
  WebView shell, and a no-VM local mode that runs the server natively on Windows.
- **Bring your own model** — OpenAI-compatible servers (DeepSeek, OpenAI, OpenRouter, Groq, local
  Ollama/LM Studio, corporate gateways) and Anthropic Claude.
- **No external web dependencies** — all CSS, JavaScript and images are served locally under a
  strict Content Security Policy.

---

## Architecture

```
 Windows PC / host                       Ubuntu 24.04 VM or WSL2 distro
┌─────────────────────────┐  HTTP/WS   ┌──────────────────────────────────────────────────────┐
│ SPENCETRON.exe          │───────────▶│ spencetron.service          port 7717                 │
│  WebView2 native shell  │   :7717    │  control server: UI, API, SSE, agent loop,           │
│                         │            │  scheduler, SQLite /var/lib/spencetron/grid.db, brain  │
│ Browser UI              │            │  holds LLM API keys ─────────▶ LLM endpoint           │
└─────────────────────────┘            │       │ sudo gridctl                               │
                                       │       ▼                                              │
                                       │  per program: bot-<slug> (own Linux user/home)       │
                                       │  ┌────────────────────────────────────────────────┐  │
                                       │  │ spencetron-desktop@<slug>  Xtigervnc + XFCE     │  │
                                       │  │ spencetron-botd@<slug>     shell/file/browser   │  │
                                       │  │ Chromium (CDP on loopback 9300+N)              │  │
                                       │  └────────────────────────────────────────────────┘  │
                                       │  nftables guard: programs cannot reach the server,   │
                                       │  each other's browser ports, or optionally internet  │
                                       └──────────────────────────────────────────────────────┘
```

- The **agent loop** runs in the control server; LLM API keys stay in its database and never enter a
  program's home.
- **botd** is the per-program tool daemon (shell, file read/write/edit/list, browser via CDP,
  mouse/keyboard, screenshots) executing as that program's Linux user.
- **Live view** uses `/api/bots/<id>/vnc`, a same-origin WebSocket relayed to the program's VNC
  Unix socket — there is no public VNC TCP port.
- Legacy internal names such as the WSL distro/service `Spencetron` and `SPENCETRON_URL` are kept for
  compatibility; the user-facing product is **SPENCETRON**.

---

## Repository layout

| Path | What it contains |
| --- | --- |
| `server/spencetron/` | Python control server: REST API, SSE events, agent runtime, LLM clients, auth, SQLite, attachments, MCP, scheduler |
| `botd/spencetron_botd/` | Per-program tool daemon: shell, files, browser CDP, desktop/GUI tools, MCP supervisor |
| `common/spencetron_common/` | Shared constants, tool schemas, network helpers, image handling |
| `web/` | Vanilla HTML/CSS/JS UI (SPENCETRON theme in `web/css/tron.css`) |
| `vm/` | Ubuntu provisioning, systemd units, root helper `gridctl`, firewall rules, session scripts |
| `windows/` | Windows installer/launcher scripts and local-LLM setup for the WSL2 grid |
| `mac/` | macOS Lima VM launcher and tooling |
| `SpencetronDesktop/` | Native Windows WPF/WebView2 desktop shell with SPENCETRON icon/manifest/metadata |
| `src/SpencetronChat/` | Compact standalone WPF chat client with streaming, attachments and DPAPI-protected keys |
| `tools/` | C# smoke tests, UI harness, SPENCETRON icon generator |
| `local-server/` | Windows-local, no-VM control server + mobile-first UI on port 7727 |
| `android/` | Android WebView shell, build scripts and JVM unit tests |
| `docs/` | SPENCETRON usage guide and screenshots |
| `tests/` | Python test suite (web UI, static/attachment limits, runtime, MCP, VM scripts, etc.) |
| `scripts/` | Development helpers, mock LLM, mock MCP and E2E smoke tests |
| `SPEC.md` | Detailed interface and behaviour contract |
| `LICENSE` | MIT license |

---

## Quick start

### 1. SPENCETRON server + desktop app (Windows, WSL2)

Requirements: Windows 10 2004+ or Windows 11, virtualization enabled, WSL2, about 6 GB free disk
and 8 GB+ RAM (each active desktop with a browser uses roughly 0.5–1 GB).

```powershell
# One-time provisioning of the WSL2 grid (creates the "Spencetron" distribution and service)
powershell -ExecutionPolicy Bypass -File .\windows\Install-Spencetron.ps1
```

Then open the desktop app:

```powershell
# Build the self-contained native Windows shell
dotnet publish SpencetronDesktop\SpencetronDesktop.csproj -c Release -r win-x64 `
  --self-contained true -p:PublishSingleFile=true `
  -p:IncludeNativeLibrariesForSelfExtract=true -p:DebugType=None -p:DebugSymbols=false `
  -o dist

# Launch it
.\dist\SPENCETRON.exe
```

- The app starts `spencetron.service` in the WSL distribution automatically and shows a splash/retry
  screen until `http://localhost:7717` is ready.
- Override the UI address with `SPENCETRON_URL` (the legacy `SPENCETRON_URL` is also accepted).
- The exe is self-contained and needs only Microsoft Edge WebView2 Runtime (preinstalled on Windows
  11). Its metadata is SPENCETRON-only: ProductName/CompanyName `SPENCETRON`, copyright
  `© 2026 SPENCETRON. All rights reserved.`
- On any Ubuntu 24.04 machine or VM, `sudo bash vm/provision.sh` provisions the Linux side directly.
- macOS Lima VM setup: see [`mac/README.md`](mac/README.md).

### 2. Compact WPF chat client

`src/SpencetronChat` is a lightweight DirectChat-style WPF client that streams tokens from any
OpenAI-compatible `/chat/completions` endpoint, stores the API key encrypted with Windows DPAPI
under `%APPDATA%\Spencetron`, and supports image/document attachments.

```powershell
dotnet run --project src\SpencetronChat
```

### 3. Local mode on Windows (no VM / no WSL)

`local-server/` runs the control server natively with Python on Windows and serves a touch-first
mobile UI at `/m/`, plus the full UI at `/?ui=full`.

```powershell
pip install -r local-server\requirements.txt
python local-server\run_local.py        # http://127.0.0.1:7727
```

See [`local-server/README.md`](local-server/README.md) for the Windows PowerShell tool backend,
state folders and security notes.

### 4. Android app

The Android app is a native WebView shell for either local mode (`http://127.0.0.1:7727` over
`adb reverse`) or any full SPENCETRON server.

```powershell
powershell -ExecutionPolicy Bypass -File .\android\build-apk.ps1
powershell -ExecutionPolicy Bypass -File .\android\Start-Spencetron-Android.ps1 -InstallApk
```

Details: [`android/README.md`](android/README.md).

---

## Attachments and binary analysis

The web UI and server handle attachments in `server/spencetron/attachments.py` and
`server/spencetron/binaries.py`; the Files tab uses the same **1 GB** per-file ceiling.

| Kind | Accepted formats | Max size each | Limit per message |
| --- | --- | --- | --- |
| Pictures | PNG, JPEG, GIF, WebP (magic-byte checked) | **10 MB** | **15 attachments total** (pictures + documents + binaries) |
| Word documents | `.docx` (Office Open XML) | **1 GB** | included in the 15 total |
| Windows binaries | `.exe`, `.dll` (PE32/PE32+) | **1 GB** | included in the 15 total |

- File type is judged by content, not just extension; renamed/fake files are rejected.
- Uploads larger than **64 MB** spill to disk instead of being buffered in memory.
- `.docx` text is extracted up to **30,000 characters per document** and **48,000 characters across
  one message**; the original is saved in the program's inbox for on-demand reading.
- `.exe`/`.dll` files are **statically parsed only** (PE headers, sections, imports, strings,
  overlay/signature indicators, hashes). They are never executed on the server, host or bot.
- A message may contain attachments only; no caption text is required.

---

## AI providers and models

Open **Settings → LLM providers** in the UI. Each provider stores its base URL, model, optional
headers and API key server-side in SQLite (`/var/lib/spencetron/grid.db`), encrypted where
configured. Supported protocols:

- **OpenAI Chat Completions** — streaming and tool calls (`openai` protocol, default).
- **Anthropic Messages API** — Claude models (`anthropic` protocol).

Use **LIST MODELS** to query an endpoint's model list and **TEST** to check both a plain reply and
tool calling. Local Ollama / LM Studio servers work without an API key. If a provider returns
`HTTP 429` (quota/usage limit) or `401` (invalid key), the error is shown in the chat and the agent
loop stops until the provider is fixed in Settings.

---

## Testing

```bash
# Python server/web tests (use unittest for the focused web checks)
cd /opt/spencetron
PYTHONPATH=common:server:botd:scripts:tests python3 -m unittest \
  tests.test_web_static tests.test_web_attachments

# Full Python suite / static checks
PYTHONPATH=common:server:botd:scripts:tests python3 -m pytest
make lint
make smoke-fake
```

```powershell
# C# client smoke tests
dotnet run --project tools\ChatClient.SmokeTests

# Android JVM unit tests + release APK
# (supply a signing key via SPENCETRON_KEYSTORE* env vars, or create the local keystore first)
gradle -p android testDebugUnitTest assembleRelease
```

**Verified in the build environment (December 2026):** `test_web_static` and
`test_web_attachments` ran **40 tests: OK (1 skipped)** — the skipped case requires Node.js ≥ 22 for
the JavaScript attachment harness. The desktop exe was built, launched, metadata-checked and
screenshot-verified on Windows with the live UI at `http://localhost:7717` returning HTTP 200.

See [`docs/SPENCETRON-Usage-Guide.md`](docs/SPENCETRON-Usage-Guide.md) for the day-to-day user guide
(chat, attachments, take-control, troubleshooting), and [`windows/README.md`](windows/README.md)
and [`mac/README.md`](mac/README.md) for platform setup details.

---

## Security model (summary)

- The server listens on loopback/local-only interfaces; default install has no login and relies on
  the host's own sign-in. Password login can be enabled for network-exposed installs
  (`--auth password` / `SPENCETRON_AUTH=password`).
- Programs are separate Linux accounts with their own home directories. `nftables` rules block
  programs from reaching the control server, each other's browser debugging ports and (optionally)
  the internet.
- `gridctl` is the only privileged helper and validates every argument; the server reaches it
  through a single sudoers rule.
- API keys belong to the server database, not programs. A program's shell can read anything inside
  its own account, so treat each program as a separate trust boundary.
- **Local mode (`local-server/`) has no VM or per-program OS user**: programs run PowerShell as your
  Windows account. Enable **Ask before actions** and only add trusted MCP servers. See
  [`local-server/README.md`](local-server/README.md).
- `SpencetronDesktop` is signed only by its build environment/self-signed identity; Windows
  SmartScreen may show an "unknown publisher" prompt for locally built binaries.

Full details, limits and threat model: [`SPEC.md`](SPEC.md) and the platform READMEs.

---

## License and credits

MIT — see [`LICENSE`](LICENSE). SPENCETRON is a rebranded and extended build of the open-source
Spencetron workspace by MrLazerus, with SPENCETRON theming, desktop shell, attachment handling,
local mode and Android client additions.
