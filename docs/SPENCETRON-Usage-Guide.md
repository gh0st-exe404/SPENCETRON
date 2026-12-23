# SPENCETRON — Usage Guide

**Version 1.0 · December 2026 · For team use**

SPENCETRON is an AI agent workspace. Each **program** (bot) — Scout, SAR, and any new
ones you create — is an autonomous assistant with its own Linux desktop, browser, terminal and a
private set of memory/brain files. You chat with a program, attach files, watch its desktop live,
and it uses tools to get real work done.

This guide explains how to start the app, chat with programs, upload files (images, Word
documents, Windows `.exe`/`.dll`), and fix common problems.

---

## 1. Starting the app

| Way | How |
| --- | --- |
| **Desktop exe (recommended)** | Double-click `dist\SPENCETRON.exe`. It opens the full Spencetron UI in a native window. |
| **Browser** | Open `http://localhost:7717` on this PC. |

Notes:

- The exe is self-contained (no .NET install needed). It requires the **Spencetron WSL
  distribution** on this machine and the Microsoft Edge WebView2 Runtime (pre-installed on
  Windows 11).
- If the Spencetron server is not running, the exe shows a splash screen, starts
  `spencetron.service` inside WSL automatically, and loads the UI when it is ready. If it still
  cannot connect, click **Retry**.
- `SPENCETRON_URL` environment variable overrides the address (for a grid on another machine).
- The exe is unsigned, so Windows may show "unknown publisher" the first time: click **More info
  → Run anyway**.
- After an update, press **Ctrl+F5** in the window (or close and reopen the exe) to load the new
  UI files.

---

## 2. The Spencetron screen at a glance

- **Top bar** — app name, grid status (PC name, number of programs, how many are working),
  **Grid View**, **Settings**, **Kill** (emergency stop for all programs).
- **Left sidebar** — search box and the list of programs (e.g. **Scout**, **SAR**) with their
  status: `IDLE`, `WORKING`, `WAITING`, `PAUSED`, `ERROR`.
- **Centre** — the selected program's tabs: **Chat**, **Brain**, **Resources**, **Routines**,
  **Files**, **Settings**.
- **Right pane (Computer)** — the program's live desktop. You can watch it work and click **Take
  Control** to use its mouse/keyboard yourself; hand control back when done.

### Current programs

| Program | Role | Model | Provider |
| --- | --- | --- | --- |
| **Scout** | Research assistant (browses, runs commands, answers with evidence) | `glm-5.4` | OpenCode Go |
| **SAR** | Summarizer and research aide (reads documents, summarises, binary triage) | `deepseek-v4.1-flash` | OpenCode Go |

You can create more programs from **Grid View → New program** and pick any provider/model.

---

## 3. Chatting with a program

1. Click the program in the sidebar.
2. Type your message in the box at the bottom and press **Enter** (use **Shift+Enter** for a new
   line).
3. While the program is working:
   - **Send** is disabled; **Stop** cancels the current run; **Pause/Resume** pauses work.
   - You can still type another message — it is delivered as a steering instruction at the next
     step.
   - **Tool cards** (Shell exec, Browser, File read, …) show what the program is doing and its
     output; **Thinking** rows show its reasoning where the model provides it.
   - If the program asks a question (question card), answer in the message box; the run resumes.
   - If a tool needs approval (approval mode `ask`), an approval card appears with Approve/Deny.
4. **Reset conversation** (refresh icon near the composer) clears the chat history and chat
   attachments. Brain files, memory, resources and files on the program's desktop are kept.
5. Status line below the chat tells you what is happening ("SAR is working · thinking", "waiting
   for you", etc.).

---

## 4. Attaching files to a message

You can attach files to any chat message. There are three ways:

- Click the **attach button** (picture icon) next to the message box.
- **Drag & drop** files onto the chat.
- **Paste** an image from the clipboard.

Draft attachments appear above the message box. Documents and programs show as a name chip
(images show a thumbnail); click **×** to remove. Press **Send** to upload and send them.

### Supported file types and limits

| Attachment | Accepted formats | Max size per file | Max count |
| --- | --- | --- | --- |
| Pictures | PNG, JPEG, GIF, WebP | **10 MB** | 15 attachments per message in total (pictures + documents + programs together) |
| Word documents | `.docx` (Office Open XML) | **1 GB** | same 15 total |
| Windows programs | `.exe`, `.dll` (PE files) | **1 GB** | same 15 total |

- The file type is judged by its **content**, not by its name or extension — a renamed file is
  still recognised, and a fake file is rejected.
- The older Word `.doc` format is not accepted; open it in Word and **Save as `.docx`** first.
- A message can consist of attachments only (no text needed).
- The 16th attachment in one message is refused: split it into another message.

### What happens to an uploaded Word document

- The text is extracted on the server and given to the model with your message: up to **30,000
  characters per document** and **48,000 characters across all documents of one message**. Extra
  text is marked as truncated.
- The original `.docx` is saved in the program's inbox
  (`~/.spencetron/inbox/chat-<date>-<id>-<n>.docx`) so the program can read the rest with its own
  tools (Python, shell, etc.).
- In the chat transcript the document appears as a **chip with its name and size**; click it to
  download the original file.

### What happens to an uploaded `.exe` / `.dll` (binary analysis)

- The program is **never executed**. Spencetron parses the PE header and gives the model a static
  analysis summary:
  - PE format (PE32 / PE32+), machine (x86 / x64 / ARM64), kind (executable / DLL), subsystem,
    compile timestamp
  - Entry point RVA, image base, file size, **SHA-256**
  - Section table (name, virtual/raw size, flags)
  - Imported DLLs
  - A sample of printable strings (for very large files, scanned from the first and last 32 MB)
- The original file is saved in the program's inbox (`chat-...-<n>.exe` or `.dll`) so the program
  can run deeper analysis with its Linux tools (`strings`, Python, `file`, disassemblers) in its
  own sandboxed desktop.
- The chat chip downloads the original exe with content type
  `application/vnd.microsoft.portable-executable`.
- Example prompt: *"Attached whoami.exe ka binary analysis karo: PE format, sections, SHA-256 aur
  koi suspicious imports/strings batao."*

### Large files (above 64 MB, up to 1 GB)

- Files over 64 MB are stored by the Spencetron server on disk under
  `/var/lib/spencetron/attachments/` (not in the SQLite database, which has a ~1 GB per-value
  limit). Download and deletion work exactly the same.
- Uploading a 1 GB file over the local connection can take some seconds; the inbox copy to the
  program is allowed up to 1 GB as well.
- The **Files** tab of a program also accepts uploads up to **1 GB**.

---

## 5. Program tabs

| Tab | What it is for |
| --- | --- |
| **Chat** | Conversation, attachments, tool activity, steering, stop/pause/reset. |
| **Brain** | The program's persistent knowledge files, e.g. `IDENTITY.md` (who it is), `USER.md` (your preferences), `RESEARCH.md` (how to research), `MEMORY.md` (what it remembers). Edit them to "teach" the program — changes apply from the next run. |
| **Resources** | Shared or per-program notes, URLs, API credentials (values are write-only, never shown again) and MCP servers. Credentials appear in the program's shell as environment variables. |
| **Routines** | Scheduled prompts that run the program automatically (e.g. "every Monday check …"). |
| **Files** | Browse, upload and download files in the program's home directory and inbox. |
| **Settings** | Name, role, colour, picture, provider/model, approval mode, allowed tools, internet access, max steps. |

---

## 6. AI providers (models and keys)

Open **Settings → Providers** (top bar) to view and edit providers.

- **OpenCode Go** (current): base URL `https://opencode.ai/inference/go/v1`, API key starts with
  `oc_sk_`. Models used: `glm-5.4` (Scout) and `deepseek-v4.1-flash` (SAR). Other Go models are
  available too (`kimi-k3.1-pro`, `minimax-m4`, `deepseek-v4-pro`, …).
- A Go subscription key works on the `/inference/go/v1` endpoint. The Zen endpoint
  (`https://opencode.ai/inference/openai/v1`) is billed separately from account balance.
- To add another provider: **Add provider**, pick a preset (OpenCode Go, Groq, Google Gemini,
  OpenRouter, Cerebras, Local server, Custom) or enter a base URL and model yourself, paste your
  own API key, **Save**, then **Test**. Use **List models** to discover model IDs.
- **Local server** (loopback URL such as `http://localhost:11434/v1`) needs no API key. Local
  Ollama models are installed in WSL (`qwen2.5:3b`, `qwen2.5:7b`, `qwen2.5:14b`,
  `llama3.1:8b`) and can be used when you want to work offline.
- Keys are stored in Spencetron's database on the server and are never displayed again. Do not
  paste keys into chat messages or brain files.

---

## 7. Everyday workflows

### A. Summarise or review Word documents (SAR)

1. Open **SAR** (or Scout).
2. Attach one or more `.docx` files (up to 15 per message) and type your request, e.g.
   *"In documents ke top 5 risks bullet points me batao, har point ke saath document ka naam."*
3. SAR reads the extracted text directly; for very long documents it can open the saved inbox
   copy with its tools. Ask follow-up questions in the same chat.
4. Use the chip on your message to download any attached file again.

### B. Binary analysis of an `.exe` / `.dll` (SAR or Scout)

1. Attach the program (up to 1 GB) and ask for a triage, e.g. *"Is exe ka static analysis karo:
   PE info, sections, imports, SHA-256 aur suspicious strings."*
2. The model immediately sees the static summary (format, machine, sections, imports, hash,
   strings sample). It can use shell/Python in its desktop to inspect the inbox copy further
   (e.g. more strings, entropy, disassembly).
3. The executable stays on the Linux side — it is never run on Windows.

### C. Research with Scout

Ask a research question. Scout drives its browser and terminal in the **Computer** pane, collects
evidence, and reports with links and dates. You can watch or take control of its desktop at any
time.

### D. Mixed batch review

Attach images and documents together (15 files total). Pictures are shown to vision-capable
models; documents/executables are given as text/static analysis. If pictures are attached to a
model without vision, a warning appears — the pictures still reach the program's inbox.

---

## 8. Limits quick reference

| Item | Limit |
| --- | --- |
| Attachments per message (pictures + documents + programs) | **15** |
| Picture size | **10 MB** each |
| Word document (`.docx`) size | **1 GB** each |
| Windows program (`.exe` / `.dll`) size | **1 GB** each |
| Files tab upload | **1 GB** |
| Document text shown to the model | 30,000 characters per document; 48,000 per message |
| Document main XML part read | 24 MiB decompressed (zip-bomb guard) |
| Executable strings sample | first + last 32 MB scanned; up to 120 strings / 6,000 chars |
| Brain files budget | 48,000 characters always loaded per run |
| Programs (bots) | up to 64 |
| Grid access | local machine only (`http://localhost:7717`) |

---

## 9. Troubleshooting

| Problem | Fix |
| --- | --- |
| Exe shows "Spencetron is not reachable" | Click **Retry**. If WSL was stopped, start it: `wsl.exe -d Spencetron -u root -e systemctl start spencetron`. Check status with `wsl.exe -d Spencetron -u root -e systemctl status spencetron`. |
| App shows old UI after an update | Press **Ctrl+F5** in the window, or close and reopen the exe. |
| Windows blocks the exe ("unknown publisher") | The exe is unsigned: **More info → Run anyway**, or sign it for your organisation. |
| "X is not a PNG, JPEG, GIF or WebP image, a Word (.docx) document or a Windows (.exe/.dll) program" | Unsupported or damaged file. Save old `.doc` files as `.docx`; use PNG/JPEG/GIF/WebP for images. |
| "At most 15 attachments can be attached…" | Split the files across two messages. |
| "File 1 (… ) is larger than 1 GB" | Compress/split the file, or upload only the needed part. |
| Model answers about the exe without details | Ask it to use its tools on the saved inbox path, or check Settings → Providers that the program's model is running. |
| Model "cannot see images" | The program's provider has Vision off. Turn it on in Settings → Providers (only for models that support images) or use a vision model. |
| HTTP 401 / 402 from provider | Check the API key and model in Settings → Providers. A 402 on OpenCode usually means using the Zen endpoint with empty balance instead of `/inference/go/v1`. |
| Bot seems stuck | Click **Stop**; if needed **Reset conversation**; check the Computer pane for a waiting dialog. |
| "The kill switch is on" | A global Kill is active — turn **Kill** off in the top bar. |

### Useful commands (for admins)

```powershell
# Start / restart the Spencetron server in WSL
wsl.exe -d Spencetron -u root -e systemctl restart spencetron

# Server logs
wsl.exe -d Spencetron -u root -e journalctl -u spencetron -n 80 --no-pager

# Where data lives inside WSL
#   /var/lib/spencetron/grid.db          database (providers, bots, chats, keys)
#   /var/lib/spencetron/attachments/     chat attachments larger than 64 MB
#   /home/bot-<slug>/                   each program's desktop files and inbox
```

---

## 10. Security notes

- Chat attachments are scanned/validated by content (images, `.docx`, PE). Executables are only
  parsed statically on the server — never launched on Windows.
- Each program runs on its own Linux desktop with its own home directory; internet access and
  local-network access can be controlled per program in its Settings.
- Provider API keys are stored server-side and never returned by the API; brain files and chat
  should not contain secrets.
- The current install has login disabled and listens on `127.0.0.1` only — do not expose port
  7717 to the network.
- **Kill** in the top bar halts every running program immediately.

---

*For technical details see `SPEC.md` in the Spencetron repository (`/opt/spencetron` inside WSL).
For the desktop exe see `README.md` in this folder.*
