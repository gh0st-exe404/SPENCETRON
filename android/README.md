# SPENCETRON for Android

Android app for **SPENCETRON** — your own self-hosted grid of AI programs. The app is a native
WebView shell (the same role the Windows WPF launcher and the Mac `Spencetron.app` play on those
platforms) that connects to a SPENCETRON control server.

For the Android app the server is **SPENCETRON local mode**: `local-server/run_local.py` runs the
upstream control server natively on this Windows PC with the PC's own Python, CPU, memory and disk
— **no VM, no WSL** — and serves a simple, touch-first mobile UI that the app loads. See
[`../local-server/README.md`](../local-server/README.md) for the backend.

```
 Android phone (Spencetron APK)                Windows PC — SPENCETRON local mode (no VM)
┌───────────────────────────┐   USB tunnel  ┌──────────────────────────────────────────────┐
│ Spencetron 1.0.2           │──────────────▶│ python local-server/run_local.py  :7727      │
│  WebView: simple mobile UI│ adb reverse   │  upstream control server (agent loop, LLM    │
│  Programs / Chat / Settings  7727→7727    │  providers, SSE, brain, routines, audit)     │
│  native menu handle (⋮)   │               │  LocalBackend: PowerShell + file tools in    │
│                           │               │  %LOCALAPPDATA%\Spencetron-Android\bots\bot-* │
└───────────────────────────┘               └──────────────────────────────────────────────┘
```

This is completely independent of the **INTERSPENCE SPENCETRON** WSL installation (distribution
`Spencetron`, port 7717, `%LOCALAPPDATA%\Spencetron`), which is never touched. The earlier
`Spencetron-Android` WSL distribution was removed.

## The app

| Feature | How it works |
| --- | --- |
| **Connect screen** | Splash/connect screen with server address, recent servers and "How to connect". The app remembers `http://127.0.0.1:7727` (the local grid) and probes the server before loading it, showing the server's own `403`/`421`/`503` explanations if it refuses. |
| **Simple mobile UI** | The app appends `SpencetronAndroid/1.0` to its User-Agent; the local server answers `/` with its simple mobile UI (`local-server/mobile/`): **Programs** list, **Chat** with tool cards and approvals, **Settings** (AI models with presets/test, About). Advanced features stay in the full upstream UI (`Settings → Open full SPENCETRON UI`, or `/?ui=full`). |
| **Phone-width CSS layer** | For any *other* SPENCETRON server (the full upstream desktop UI) the shell injects a CSP-safe phone-width stylesheet via `document.adoptedStyleSheets` (CSSOM works under `default-src 'self'`; inline `<style>` is blocked) with rules for `<=760px` and `<=380px`, plus a clipboard-paste shim for plain-HTTP origins. |
| **File uploads** | Hidden `<input type=file>` pickers (chat pictures, brain files, Files tab) open the Android document picker with multi-select; images-only pickers filter to images, everything else allows all files. |
| **Downloads** | Files-tab downloads go through Android's `DownloadManager` into `Downloads/Spencetron/` (cookies + notification + completion toast; storage permission requested only on Android 8–9). |
| **Live desktop / Take control** | On the full upstream UI the noVNC canvas and same-origin WebSocket render in the WebView; touch drives the bot desktop. (Not applicable to local mode, which has no virtual desktop.) |
| **External links** | Only the configured server origin loads in the WebView; other http(s)/mailto/tel links open in the system browser. |
| **Native menu** | Slim cyan handle on the right screen edge (⋮) → Reload page, Change server…, Open in browser, Clear cookies & site data, About, Exit. Back navigates WebView history, then double-back exits. |
| **System integration** | Edge-to-edge insets on Android 11+ (status bar, nav bar, display cutout, IME), config-change handling without reload, cookie flush on pause, WebView renderer-crash recovery, adaptive vector launcher icon (SPENCETRON diamond mark). |

## Start the grid and connect the phone

```powershell
powershell -ExecutionPolicy Bypass -File .\android\Start-Spencetron-Android.ps1
# optional: -InstallApk  (adb install -r dist\Spencetron-Android-1.0.2.apk)
# optional: -Open       (open http://127.0.0.1:7727/m/ on this PC)
# stop:     -Stop
```

The script finds this PC's Python (installing `aiohttp` once if missing), starts
`local-server\run_local.py` hidden on `127.0.0.1:7727`, waits until it answers and runs
`adb reverse tcp:7727 tcp:7727` for a USB-connected phone. In the app connect to
**`http://127.0.0.1:7727`** (it auto-connects on later launches).

- **PC browser (same mobile UI):** `http://127.0.0.1:7727/m/`
- **Full upstream UI in a browser:** `http://127.0.0.1:7727/?ui=full`
- **Emulator on this PC:** `http://10.0.2.2:7727`
- **Another SPENCETRON server (VM / LAN):** use *Change server* in the app menu and enter its address
  (e.g. `http://192.168.1.20:7717`); the same app works as a full-grid client too.

Local mode has no VM isolation: programs run PowerShell as your Windows user in their own folder
per program under `%LOCALAPPDATA%\Spencetron-Android\bots\bot-<slug>`. Tick **Ask before actions**
when creating a program (or in the chat menu) to approve each tool call first. Details and limits:
[`../local-server/README.md`](../local-server/README.md).

## Project layout

```
android/
├── app/
│   ├── build.gradle                 compileSdk 35, minSdk 26, targetSdk 35, no third-party deps
│   └── src/
│       ├── main/
│       │   ├── AndroidManifest.xml  INTERNET, ACCESS_NETWORK_STATE, old-API storage for downloads
│       │   ├── java/com/spencetron/app/
│       │   │   ├── MainActivity.java      shell: connect flow, WebView clients, CSS/clipboard shim, menu, downloads, insets
│       │   │   ├── ServerUrl.java         origin parsing/normalisation + same-origin checks (pure Java)
│       │   │   ├── ServerProbe.java       pre-load HTTP probe with server explanations (pure Java)
│       │   │   └── ClipboardBridge.java   one-method @JavascriptInterface for clipboard paste
│       │   └── res/                       layout, drawables, strings, theme, adaptive vector icon
│       └── test/java/com/spencetron/app/   JVM unit tests for ServerUrl and ServerProbe (21 tests)
├── build-apk.ps1                    finds JDK 17 / SDK / Gradle, runs tests + lint, builds, copies APK
├── Start-Spencetron-Android.ps1      starts the native local SPENCETRON server (port 7727) + USB tunnel
├── keystore/                        optional local signing key (not committed; set SPENCETRON_KEYSTORE*)
├── build.gradle / settings.gradle / gradle.properties
└── README.md
```

The app uses **only the Android framework** (no AndroidX, no Kotlin, no third-party runtime
libraries), so the APK is ~46 KB.

## Build

Requirements: JDK 17 and the Android SDK with `platforms;android-35` and `build-tools;35.0.0`.

```powershell
powershell -ExecutionPolicy Bypass -File .\android\build-apk.ps1
# or directly (Gradle 8.9+; built with Gradle 8.11.1 and AGP 8.7.3):
gradle -p android testDebugUnitTest assembleRelease
```

The signed APK is written to `android/app/build/outputs/apk/release/app-release.apk` and copied to
`dist\Spencetron-Android-1.0.2.apk`. Release signing expects a project-local self-signed keystore
at `android/keystore/spencetron-release.jks` (alias `spencetron`, store/key password `spencetron`) —
it is intentionally not committed; generate it with `keytool` or override the path and credentials
with `SPENCETRON_KEYSTORE`, `SPENCETRON_KEYSTORE_PASSWORD`, `SPENCETRON_KEY_ALIAS` and
`SPENCETRON_KEY_PASSWORD`.

When a new version should be installed on the phone and copied to its Download folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\android\Start-Spencetron-Android.ps1 -InstallApk
adb push dist\Spencetron-Android-1.0.2.apk /sdcard/Download/
```

## Tests

- `ServerUrlTest` — address normalisation (`192.168.1.20:7717`, pasted URLs with paths/fragments,
  IPv6 literals, rejected schemes/credentials/bad ports) and same-origin checks (scheme, host,
  effective port, subdomain tricks, `ws://` rejected).
- `ServerProbeTest` — the probe against a local `Socket`-based HTTP server: 200 OK, 403/421/503
  bodies surfaced verbatim, 404, 500, HTML error squashing, redirect following and loops,
  connection refused with the default-port hint, timeout, invalid input.
- Android Lint (release): clean.

## Review notes on the upstream repositories

- `MrLazerus/Spencetron` and `MrLazerus/Spencetron-Mac` are the same project: 197 files are shared
  and identical except `Makefile`, `README.md`, `SPEC.md`, `windows/make-icon.py`; `Spencetron-Mac`
  is the newer superset (it also contains `windows/`, plus the `mac/` Lima launcher).
- The upstream server is Linux-only at runtime (`grp`, `pwd`, `/proc/net/tcp`, nftables, systemd,
  per-bot Linux users, Xtigervnc/XFCE). Local mode keeps its entire control server/agent loop and
  replaces only the Linux tool daemon with `local-server/local_backend.py`; the full VM/WSL
  deployment remains available upstream for people who need per-bot Linux isolation.
