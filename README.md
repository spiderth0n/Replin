# Replin

**Replin** (short for *repo and plugin*) converts any MCP server repository into an installable
plugin for AI client apps: Android and iOS app shells, Claude Desktop, any generic MCP client
(and Grok as an extra).

It reads a server's tool list from a static manifest or by talking to the live server over stdio,
optionally packages the server into a headless payload, writes the per-target plugin files, and
injects a sandbox profile matching each platform's runtime limits.

## Architecture

In auto mode a *Detect* and *Source* step runs first: Replin identifies the device, resolves and
launches the requested repo, and then runs the pipeline below.

```
 +-----------------+   +----------------+   +-----------+   +----------+   +-----------+
 | Manifest Parser |-->| Build Pipeline |-->|  Bundler  |-->|  Bridge  |-->|  Sandbox  |
 +-----------------+   +----------------+   +-----------+   +----------+   +-----------+
  from_file/from_live   python payload      android_shell    stdio (desktop) android: foreground service
  initialize+tools/list  (vendored wheels)  ios_shell        websocket (android)  ios: extension + daemon
  tool schema per target binary payload     claude_desktop   app group + URL      desktop: native stdio
                         (+ sha256)         generic_mcp      scheme (ios)
                         zip / tar.gz       grok
```

| Stage | Module | Role |
| --- | --- | --- |
| Detect | `replin.detect` | Finds the right targets for this machine: desktop OS, Claude Desktop, adb Android devices (model + ABI), iOS devices (devicectl / idevice_id); falls back to `generic_mcp` |
| Source | `replin.source` | Resolves a GitHub URL, owner/repo, local path or npm/PyPI spec and discovers the launch command |
| Manifest Parser | `replin.parser` | Builds a `ServerManifest` from JSON or a live handshake and converts tool definitions to each target's plugin schema |
| Build Pipeline | `replin.pipeline` | Packages the server as a Python environment (vendored wheels, launcher, entry manifest) or a prebuilt binary (copy + checksum) into a zip / tar.gz |
| Bundler | `replin.bundler` | Writes the per-target plugin package and attaches the payload |
| Bridge | `replin.bridge` | Transport: stdio passthrough (desktop), WebSocket 0.0.0.0:18765 (Android), App Group + `replin://` URL scheme (iOS) |
| Sandbox | `replin.sandbox` | Per-platform `SandboxProfile` injected into every bundle |

## Targets

| Target | Output | Bridge |
| --- | --- | --- |
| `android_shell` (alias `android`) | plugin.json, Kotlin foreground-service stub, manifest snippet, INTEGRATION.md | WebSocket |
| `ios_shell` (alias `ios`) | plugin.json, Swift bridge stub, Info.plist snippet, INTEGRATION.md | App Group + URL scheme |
| `claude_desktop` | claude_desktop_config.json (mcpServers), tools.json | stdio |
| `generic_mcp` | mcp.json (standard mcpServers config for any MCP client), tools.json | stdio |
| `grok` (extra) | grok-plugin.json | stdio |

## Quick start

```bash
git clone https://github.com/spiderth0n/Replin && cd Replin
make install            # creates .venv and installs Replin with dev extras
make test               # pytest
make demo               # builds the sample for every target into demo-out/

.venv/bin/replin convert examples/voice-coach-mcp/sample-manifest.json --target android_shell --out dist
.venv/bin/replin inspect "python3 examples/voice-coach-mcp/server.py"   # live handshake
.venv/bin/replin convert "npx -y some-mcp-server" --target claude_desktop --out dist
.venv/bin/replin serve --port 8787                                      # hosted builder API
```

`source` can be a manifest `.json`, a directory containing `replin.manifest.json` (or
`manifest.json`), or a command that starts a stdio MCP server.

## Auto mode: detect the device, package the repo

```bash
replin detect                                   # what fits this machine, and why
replin convert acme/voice-coach-mcp             # --target auto is the default
replin convert https://github.com/acme/tool --out dist
replin convert ./my-checkout --target android_shell --install
replin convert npm:@acme/some-mcp-server        # published packages work too
replin convert pypi:mcp-server-time
```

What `replin convert <source>` does with the default `--target auto`:

1. **Detect** (`replin.detect`) - desktop OS (`platform.system()`); Claude Desktop (known config
   paths on macOS, Windows and Linux); Android devices from `adb devices -l` plus
   `adb shell getprop ro.product.cpu.abi`; iOS devices from `xcrun devicectl list devices` or
   `idevice_id -l`. Every call has a timeout, and missing tools just mean "not detected". If nothing
   is found it falls back to `generic_mcp`.
2. **Resolve** (`replin.source`) - a GitHub URL or `owner/repo[@ref]` is shallow-cloned into
   `~/.cache/replin/sources` (override with `--cache-dir` or `REPLIN_CACHE_DIR`); local paths are used as-is;
   `npm:`/`pypi:` specs run via `npx -y`/`uvx`.
3. **Discover the launch command** - first match wins: `mcp.json` / `.mcp.json`, `server.json` (npm, PyPI or OCI
   package), `smithery.yaml`, `package.json` (`bin`, then `scripts.mcp/start:mcp/serve/start`, then an
   `@modelcontextprotocol/sdk` dependency), `pyproject.toml` (`[project.scripts]` or an `mcp`/`fastmcp`
   dependency), a `Dockerfile`, then `server.py`/`main.py`.
4. **Handshake** - `ManifestParser.from_live` starts that command, runs initialize, notifications/initialized
   and tools/list, and kills it.
5. **Package + bundle** - for a checked-out repo the pipeline builds a payload automatically (use
   `--bundle none` to skip), vendoring `requirements.txt` or the pyproject dependencies with pip tags
   for the connected device's ABI; then the bundler writes every detected target.

Notes and safety:

- Setup steps such as `npm install`, `npm run build` and `docker build` are **not** run for you, because they
  execute the repository's own scripts. If the handshake fails, the error lists them; pass
  `--setup` to run them.
- Starting the server for the handshake runs the repo's code. Only point Replin at code you trust.
- `--install` (Android) adb-pushes the payload archive to `/sdcard/Download/` on every detected
  device. It is a stub-safe convenience: with no adb or device it prints a note and carries on.
  Unpacking and launching the payload is done by the app shell (see the generated INTEGRATION.md).
- The hosted API accepts `"target": "auto"` (detection runs on the server host) and still refuses
  live and GitHub sources unless started with `--allow-live`.

### Build a headless payload

```bash
# Python environment: vendored dependencies + launcher + payload-manifest.json
replin build my-manifest.json android_shell --project ./my-server -r httpx --python-version 3.12 --out dist
# or from a requirements file; --download-only keeps wheels instead of installing
replin build my-manifest.json ios_shell --project ./my-server --requirements-file requirements.txt --download-only

# Prebuilt binary: copy + sha256
replin build my-manifest.json android_shell --mode binary --binary ./my-server-arm64 --out dist

# or attach a payload while converting
replin convert my-manifest.json --target android_shell --bundle python --project ./my-server
```

Payloads are `dist/<name>/payloads/<name>-<version>-<target>-payload.{zip,tar.gz}` (zip for
Android and iOS, tar.gz for desktop) with a `.sha256` next to them, and are copied into the
plugin folder. The payload contains `launcher.py` / `launcher.sh` and a `payload-manifest.json`
with the entry command and a checksum for every file. For Android and iOS, pip is invoked with
device platform tags (`--only-binary=:all:`), so dependencies need published wheels for that
platform. The pipeline accepts an injectable pip runner, so tests never touch the network.

### Hosted builder API

```bash
replin serve                     # 127.0.0.1:8787, manifest sources only
curl -X POST localhost:8787/convert -H 'content-type: application/json' \
  -d '{"source": "examples/voice-coach-mcp/sample-manifest.json", "target": "generic_mcp", "out": "my-build"}'
# {"plugin_path": ".../dist/my-build/voice-coach/generic_mcp", "tools": 4, "target": "generic_mcp"}
```

Live `source` commands are refused unless you start with `--allow-live`. That lets callers
execute programs on the host, so only use it in a trusted environment. Outputs are confined to
`--output-root`. The API does not build payloads.

### Bridges

```python
from replin.bridge import WebSocketBridge, AppGroupBridge, build_invoke_url
WebSocketBridge("python", ["server.py"]).run()          # ws://0.0.0.0:18765 (Android)
AppGroupBridge().handle_url(build_invoke_url("analyze_pitch", {"audio_id": "rec-0001"}))  # iOS
```

The WebSocket bridge has no authentication and binds all interfaces by default. Pass
`host="127.0.0.1"` or put it behind a firewall or tunnel.

## Sandboxing notes

- **Android** (`foreground_service`): runs inside a foreground service with a persistent
  notification (channel id `replin_mcp_service`, text "MCP server running"), declared with
  `foregroundServiceType="microphone"`. Needs `RECORD_AUDIO`, `FOREGROUND_SERVICE`,
  `FOREGROUND_SERVICE_MICROPHONE` (Android 14+) and `POST_NOTIFICATIONS`. Clients connect over a
  WebSocket on port 18765.
- **iOS** (`app_extension_plus_daemon`): iOS cannot spawn arbitrary child processes. Run the
  server in an app extension with a background budget of roughly 30 s of CPU, enable the
  `audio` background mode, and talk to the host app through an App Group container plus Darwin
  notifications, invoking tools with `replin://invoke?tool=<name>&args=<json>`. Suspension
  rules: flush replies and persist state on suspend; on resume re-register observers, replay the
  inbox and re-activate the audio session.
- **Desktop** (`native_stdio`): Claude Desktop and other MCP clients spawn the server directly
  over stdio with the user's privileges. There is no extra isolation; review third-party servers.

The generated Kotlin and Swift files are integration stubs with TODOs, not finished apps.

## Development

```bash
make test
.venv/bin/ruff check src tests
```

## License

MIT. See [LICENSE](LICENSE).

## License and EULA

Source code is MIT-licensed (see [LICENSE](LICENSE)). End users of packaged or hosted builds, such as plugins installed on Android, iOS, Claude Desktop or other MCP clients, are also covered by the [EULA](EULA.md), which explains the permissions those plugins may request.
