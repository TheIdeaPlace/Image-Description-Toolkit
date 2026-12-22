# Image Description Toolkit v4.5 — Developer Guide

## Architecture Overview

IDT is a dual-app suite built on a shared library:

- **`idt`** — CLI tool at `cli/main.py` with 13 commands (describe, embed, watch, combine, export, etc.)
- **`ImageDescriber`** — wxPython GUI batch processor at `imagedescriber/imagedescriber_wx.py`
- **`idt_core`** — Shared library: configuration, workspace, image/video detection, AI provider interface, embedder, exporter

Both apps open and write the same `.idtw` bundle format. Users' source images are never modified — copies are stored in the bundle with full provenance.

### Supported AI Providers

- Ollama (local/cloud models: llama3.2-vision, qwen2-vl, llava, etc.)
- OpenAI (GPT-6, GPT-5.x and older GPT models)
- Anthropic Claude (claude-opus-5-6, claude-sonnet-5-6, claude-haiku-5-5, claude-fable-5-2)
- Claude Code (`claude-code`): Claude on the user's Pro/Max subscription through the `claude` CLI. Each request is one `claude -p` run with stream-json input, a short `--system-prompt` and no tools, so an image costs about what it does through the API (1,876 input tokens for a 12-megapixel photo, measured). Earlier chat turns are sent as a labelled transcript, because the CLI ignores assistant turns on stdin. See `idt_core/providers/claude_code.py` and `idt_core/chat/claude_code.py`.
  - Finding the native `claude` program, the child's environment, the sign-in check, the `system/init` event check and the process tree come from app-kit's `theideaplace_appkit.cli_agents` (TheIdeaPlace/app-kit, pinned to a commit in every requirements file), shared with The Chat Place. `find_claude` never returns an npm `claude.cmd` shim or a Node script, and looks in the Homebrew, npm and native installers' folders by name. `claude_child_environment` drops API keys, other endpoints, Bedrock, Vertex and Foundry settings, and what a host Claude Code session injects (`CLAUDECODE` among them). A run whose init event shows an API key or a token that isn't a claude.ai sign-in (`CLAUDE_CODE_OAUTH_TOKEN` included) is stopped with `ClaudeCodeSignInError`, a setup failure that ends an `idt describe` run. Claude Code sends the init event only after it has read the message, so that one request may already have gone; checking the account in the `initialize` handshake first, as The Chat Place does, is tracked separately. Each run is a `ProcessTree`: a kill-on-close Job Object on Windows, a process group elsewhere.
  - IDT keeps its own wording and its own rule: only `authMethod == "claude.ai"` counts. `ClaudeSignIn.subscription` also accepts `"oauth_token"`, which IDT refuses on purpose.
  - The specs list `theideaplace_appkit` and `theideaplace_appkit.cli_agents` in `hiddenimports`, and bundle the package's data files with `collect_data_files('theideaplace_appkit')`, and the build workflows run `idt models --provider claude-code --json` on the frozen CLI to prove the import.
- Codex (`codex`): OpenAI's models on the user's ChatGPT subscription through the `codex` CLI. Describing only: the registry's `chat=False` keeps it out of `idt chat`, IDT Chat and ImageDescriber's chat window (`provider_picker_choices(needs_chat=True)`). See `idt_core/providers/codex.py`.
  - Each picture is one `codex exec --json --ephemeral --skip-git-repo-check --sandbox read-only --ignore-user-config --ignore-rules --color never -c model_instructions_file="<file>" --image=<file> [--model M] [-c model_reasoning_effort="E"] -`, run in an empty scratch folder with the prompt on stdin. `--image=` is written joined because `--image` takes several values and would swallow the `-`. The picture is written to a scratch file (scaled down first if over 5 MB, as for Claude).
  - Events, as recorded from Codex 0.172 in `pytest_tests/fixtures/codex_exec/`: `thread.started`, `turn.started`, `item.completed` with an `agent_message` item holding the whole answer, and `turn.completed` with `usage` (`input_tokens`, which includes `cached_input_tokens`, and `output_tokens`). A failure is `error` events then `turn.failed`; a warning is an `item.completed` whose item type is `error`. No text deltas, so the registry says `streaming=False`.
  - Overhead: about 18,100 input tokens for a tiny picture with Codex's own instructions; replacing them through `model_instructions_file` brings it to about 13,300. The rest is tool definitions `exec` can't turn off.
  - Billing guard: `codex login status` (app-kit's `check_codex_login`) must report a ChatGPT sign-in before the provider is made and before every request; it answers in about 50 ms. An API key in Codex's `auth.json` makes Codex 0.172 print "API key configured - …" then "Authentication is checked when you send a request.", which app-kit's `check_codex_login` doesn't recognize (it reports no answer, with the last line as its detail); IDT refuses that as an API-key sign-in, and refuses any other status it can't read as ChatGPT, both as `CodexSignInError`. `codex_child_environment` strips `OPENAI_*`, `AZURE_OPENAI_*`, `CODEX_API_KEY`, `CODEX_BASE_URL` and the rest of its list. `--ignore-user-config` keeps `config.toml` out (a `model_provider` there could move billing, and `notify` would run per picture); the sign-in still comes from `CODEX_HOME`. Any `error` or `turn.failed` event naming `api.openai.com` or an invalid API key kills the run as `CodexSignInError`, a setup failure that ends `idt describe`; against a real Codex with an API-key home this stopped the run after 1.3 seconds, where Codex itself retries for about a minute. A model ChatGPT doesn't offer ("model is not supported when using Codex with a ChatGPT account") is `CodexModelError`, also a setup failure. `forced_login_method="chatgpt"` is deliberately not used: given an API-key sign-in, Codex logs the user out. One gap: `codex login status` and `codex app-server` still read `config.toml` (`login status` rejects `--ignore-user-config`), so the run-time check is the backstop.
  - Tools: `exec` keeps its tool definitions and 0.172 has no switch to drop the shell tool, so besides `--sandbox read-only` a run is killed as soon as it starts any item other than `agent_message`, `reasoning`, `error` or `todo_list` (a command, a file change, an MCP or web-search call): text in a picture could ask for one. An older Codex that rejects an option ("unexpected argument") raises `CodexVersionError`, a setup failure.
  - Models: there is no built-in list. `list_models_live` asks `codex app-server` through app-kit's `codex_app_server.list_models`, keeps the models that take pictures, and marks Codex's default as recommended. `catalog` caches it like Claude's and OpenAI's (`_LIVE_PROVIDERS`, `_KEYLESS_LIVE`), keeps showing an expired copy rather than an empty picker, and refreshes it at ImageDescriber's start, from Refresh AI Models, and from `idt models`. With no model given, `default_model()` uses Codex's default.
  - Each run is a `ProcessTree`, so a cancel or timeout ends what Codex started. The specs list `idt_core.providers.codex` and `theideaplace_appkit.codex_app_server`, and the build workflows run `idt models --provider codex --json` on the frozen CLI.
- Apple Intelligence (`apple`): Apple's on-device model on macOS 27+, reached through a local `fm serve` the app starts on a Unix socket and kills at exit. The wire format is OpenAI's, but the endpoint is **not** a drop-in for the OpenAI SDK: `stream` defaults to *true*, `max_tokens` is ignored in favour of `max_completion_tokens`, and requests serialize server-side. Needs a one-time machine-wide `sudo fm license`, which the provider detects and reports. See `idt_core/providers/apple.py` and `idt_core/chat/apple.py`. Safety refusals also arrive as HTTP 500 and are rewritten as permanent errors naming the fix — measurements in `docs/apple-intelligence-safety-refusals.md`.
- Windows AI (key `windows-ai`, written `Windows-AI` wherever someone reads or types it -- a screen reader says a lowercase "ai" as a word; `registry.typed_name()` gives that form, and `--provider` takes any case): Windows' on-device `ImageDescriptionGenerator` on Copilot+ PCs. The API only works from a packaged app, so the provider drives a small packaged C# helper (`windows_ai_helper/`, the `idt-windows-ai` command) over JSON lines on stdin and stdout, one long-lived `--serve` process shared by every request. It takes no prompt: its models are the four description kinds, runs record the prompt as `none`, and the registry's `chat=False` and `uses_prompt=False` keep it out of chat and every prompt-only surface. The installer installs the signed `.msix`. See `idt_core/providers/windows_ai.py` and `windows_ai_helper/README.md`.
- MLX (macOS Apple Silicon, GUI only — Qwen3-VL and compatible models via mlx-vlm)

### Dual Execution Model

All code must support two modes:

1. **Development**: `python cli/main.py describe ...` or `python imagedescriber/imagedescriber_wx.py`
2. **Production**: PyInstaller frozen executables (`idt.exe` on Windows, `./idt` on macOS)

Detection: `getattr(sys, 'frozen', False)`

**Critical import pattern for PyInstaller compatibility** (applies to `idt_core`, `cli`, `imagedescriber` modules):

```python
# At module level — NOT inside functions
try:
    from config_loader import load_json_config   # frozen mode
except ImportError:
    from scripts.config_loader import load_json_config  # dev mode
```

## `idt_core` Module Inventory

### `config.py`

Central configuration system shared across CLI, GUI, and workspace.

**`UserConfig` class:**
- `default_provider` — "ollama", "anthropic", "openai"
- `default_model` — model name for the provider
- `default_prompt_name` — built-in prompt key ("narrative", "detailed", etc.)
- `custom_prompts` — user-defined prompt overrides
- `workspace_root` — custom workspace location (defaults to `~/Documents/idt`)

**Methods:**
- `UserConfig.load()` — read from `~/.idt/config.json`
- `.save()` — write configuration
- `.get_prompt_text(name)` — resolve a prompt by name (custom overrides built-ins)
- `.list_prompts()` — all available prompts

**Module-level constants** (loaded once at import from `scripts/image_describer_config.json`):
- `BUILT_IN_PROMPTS` — dict of prompt name → text
- `DEFAULT_PROMPT_NAME` — default prompt key
- `DEFAULT_OLLAMA_MODEL` — fallback Ollama model (e.g., "llama3.2-vision")

### `workspace.py`

The `.idtw` bundle — a self-contained directory holding images, descriptions, chats, and metadata.

**Core classes:**

- **`WorkspaceDescription`** — one AI-generated description with provider/model/prompt metadata, token counts, UUID, and timestamp. Supports tool-specific `extra` fields for lossless round-trips.

- **`WorkspaceItem`** — one image in the bundle:
  - `image` — filename in `images/` subdirectory (the primary key)
  - `source_path` — original absolute path (provenance only)
  - `descriptions` — list of `WorkspaceDescription`
  - `active_description_id` — which description is currently selected
  - `exif_datetime`, `file_mtime` — EXIF priority: DateTimeOriginal > DateTimeDigitized > DateTime > mtime
  - `metadata`, `tags`, `notes` — user annotations
  - `embedded_at` — timestamp of last embed-to-image operation
  - `extra` — tool-specific fields (e.g., GUI batch state)

- **`Workspace`** — the bundle itself:
  - `.idtw/manifest.json` — format version, name, created/modified timestamps, defaults, CLI command history
  - `.idtw/images/` — copies of source images (collision-safe names)
  - `.idtw/descriptions/` — JSON sidecars, one per image
  - `.idtw/chats/` — chat session JSON files
  - `.idtw/derived/` — generated artifacts (frames/, converted/, etc.)
  - `.idtw/logs/` — operation logs

**Key methods:**
- `Workspace.create(path)` — create new bundle
- `Workspace.open(path)` — open existing or create if missing
- `.add_image(source_path)` — copy image into bundle (idempotent)
- `.add_source_folder(folder, recursive=True)` — batch scan and add
- `.items()` — list all `WorkspaceItem` in the bundle
- `.status()` — quick stats (total, described, undescribed)

### `scanner.py`

Image and video detection without descending into `.idt*` or hidden directories.

- `scan_images(directory, include_videos=False)` — recursive generator of supported media paths
- `is_image(path)`, `is_video(path)` — extension checks
- `IMAGE_EXTENSIONS`, `VIDEO_EXTENSIONS` — frozensets of supported types (JPEG, PNG, WebP, TIFF, HEIC/HEIF, GIF, BMP, MP4, MOV, AVI, MKV, etc.)

### `providers/` — AI Provider Interface

Base provider signature at `providers/base.py`:

```python
class BaseProvider:
    @property
    def provider_name(self) -> str: ...        # "ollama", "anthropic", etc.
    
    @property
    def model_name(self) -> str: ...           # "gpt-4o", "llama3.2-vision", etc.
    
    def describe(self, image_bytes: bytes, mime_type: str, prompt: str) -> DescriptionResult:
        """Return DescriptionResult(text, model, provider, tokens, etc.)"""
```

`list_models()` is **not** part of this ABC, despite what this guide used to say. Only `OllamaProvider` has it (plus `list_chat_models()`), because only Ollama needs an instance — a host — to answer the question. For Claude and OpenAI, listing is a module-level function and the answer is assembled by the catalog; see below.

**Implementations:**
- `ollama.py` — connects to `http://127.0.0.1:11434` by default
- `openai_provider.py` — gets its key from `idt_core/keys.py` (environment, credential store, config file, legacy key file)
- `claude.py` — gets its key from `idt_core/keys.py`, the same way

**`ChatProvider`** — a second ABC in the same module, for multi-turn streaming:

```python
class ChatProvider(ABC):
    def chat(self, request: ChatRequest) -> Iterator[ChatDelta | ChatUsage]: ...
    provider_name -> str
    model_name -> str
```

Parallel to `BaseProvider`, not derived from it: making `BaseProvider` abstract over chat would break all three concrete providers at import, and MLX has no clean `describe()` form. The intended endgame is that `describe()` becomes a one-turn `chat()` and `BaseProvider` retires — stated in the module docstring so this does not quietly become a permanent second interface.

### `providers/registry.py` — Capability Registry

The single source of truth for what each provider supports. Replaces the deleted `models/provider_configs.py`, whose loss silently disabled chat attachments for every provider.

- `capabilities_for(name) -> ProviderCapabilities` — streaming, system prompt, API key requirement, attachment MIME types. Case-insensitive, alias-aware (`anthropic` → `claude`), and returns a conservative all-False record for unknown names rather than raising.
- `supports_attachments(name)`, `attachment_wildcard(name)` — what the GUI file dialogs need
- `model_limits(provider, model) -> (context_window, max_output)` — **returns `None` rather than guessing.** Callers apply their own documented fallback. Delegates to the catalog below; it is called on every chat turn, so it is free of network *and* disk access.

### `providers/catalog.py` + `providers/model_cache.py` — Model Catalog

Which models a provider offers, and what we know about each (issue #267). Claude and OpenAI model lists used to be hardcoded, so a model released today stayed invisible until someone edited a file and cut a build, while a retired one stayed in every picker and failed at request time.

Both APIs list their models; neither reports context window, max output, cost, or capability flags. So the split is:

- **The live list decides what exists.** `GET /v1/models`, via `claude.list_models_live()` / `openai_provider.list_models_live()`.
- **The curated tables decide what we know.** `CLAUDE_MODELS` / `OPENAI_MODELS` and their `*_MODEL_METADATA` dicts are now the metadata layer, the display ordering, and the offline fallback — not the source of truth for existence.
- **Unrecognised models still appear**, labelled, with `context_window`/`max_output` left `None` so they flow through the documented fallbacks rather than a guess.

**Curated always wins.** A live listing contributes existence, a display name, and a creation timestamp for ordering — never limits. If a fetched entry could blank a recorded context window, the token budgeter would silently drop to a flat guess.

Reading, cheapest first:

| Call | Network | Disk | Safe on the UI thread |
|---|---|---|---|
| `model_entry(provider, id)` | no | no | yes |
| `cached_models(provider, keep=…)` | no | once per process | yes |
| `refresh_models(provider)` / `refresh_if_stale(provider)` | yes | yes | **no — worker threads only** |

`keep=` names models that must survive every filter — pass the user's current selection, so a retired model cannot vanish and silently move them onto a different one.

The cache lives in `~/.idt/models/<provider>.json`, one file per provider, keyed by a hash of the API key so switching accounts never serves the wrong entitlements. A corrupt, stale, foreign, or future-dated cache all read as "nothing cached", falling back to the curated list. `IDT_MODEL_CACHE_DIR` overrides the location (the test suite points it at a tmp_path). `IDT_SKIP_STARTUP_MODEL_REFRESH`, set to any non-empty value, stops ImageDescriber refreshing the model lists in the background (at startup and from Configure Settings); the test suite sets it in `pytest_tests/conftest.py`, because that thread outlived the test that started it and changed the shared catalog under later tests. Refresh AI Models still works.

OpenAI's endpoint returns ~126 ids for a normal account, most of them not chat models. `openai_provider.filter_chat_model_ids()` is a pure function with a table test: it drops non-chat ids by **whole-token** match (never substring — that would hide a future `gpt-6-audio-native`) and collapses dated snapshots behind their base id, keeping the newest when no base exists. `idt models --all` bypasses it.

### `chat/` — Chat Engine

Provider-agnostic, wx-free, and the backing for three surfaces: `idt chat`, the standalone IDT Chat app, and (eventually) ImageDescriber's chat window.

| Module | Role |
|---|---|
| `messages.py` | `Role`, `Attachment`, `ChatMessage`, `ChatSession` |
| `events.py` | `ChatStarted`/`Delta`/`Usage`/`Retrying`/`Finished`/`Cancelled`/`Failed` |
| `engine.py` | `ChatEngine` — turn loop, retry, budget, persistence, cancellation |
| `providers.py` | Pure message formatters plus the three streaming implementations |
| `store.py` | `ChatStore` protocol, `DirectoryChatStore`, `WorkspaceChatStore` |
| `tokens.py` | Estimation, context-budget truncation, attachment de-duplication |
| `errors.py` | Failure classification and retry policy |
| `attachments.py` | MIME inference, HEIC→JPEG, provider acceptance, size limits |
| `mlx.py` | Apple Silicon local inference (macOS only, imported lazily) |

**`attachments.prepare_attachments(paths, provider, workdir)`** returns `(attachments, converted_paths, errors)`. One unusable file does not discard the rest — nine good photos and one oversized PDF yields nine attachments and one message. Size limits come from `ProviderCapabilities.size_limit_for()`; `None` there means "no published limit", so no threshold is invented. A provider with `fits_images` (Claude, Claude Code) scales pictures to fit when sending, so a picture is not refused for its size, only if it cannot be read. Callers own `workdir` and delete it.

`mlx.py` is separate from `providers.py` so that macOS-only code does not drag down a coverage measurement taken on Windows. It has no floor for the same reason.

**`ChatEngine.send()` is a generator of events.** Same idiom as `WorkspacePipeline.run()`: yield, and let the caller decide on output. A CLI prints deltas; a wx worker forwards each event with `wx.CallAfter`; a test collects them.

**Cancellation is `gen.close()`.** `GeneratorExit` propagates to the provider, whose `finally` closes the HTTP stream. No flag to poll, no half-torn SDK state. Partial responses are always persisted — a stopped reply is kept, not discarded.

**Two token totals, deliberately.** `ChatSession.context_tokens` is the last exchange (what occupies the window); `billed_tokens` is the sum (what you pay). The old chat window summed per-call `input_tokens`, which already include all prior turns, so its gauge over-counted roughly quadratically.

**Non-streaming providers yield one large delta**, so consumers never branch on whether a provider streams.

### `keys.py`

`resolve_api_key(provider)` — the single key resolver. Order: environment variable, then the system's credential store, then `image_describer_config.json` → `api_keys` (case-insensitive), then legacy `claude.txt` / `openai_api_key.txt`. Replaced five divergent lookups, one of which checked only the config file and so broke Summarize & Compact for anyone using an environment variable.

It's a thin layer over app-kit's `theideaplace_appkit.ai.keys` and `ai.secrets` (TheIdeaPlace/app-kit#51), shared with The Chat Place. app-kit does the environment and the store; IDT passes its config file and legacy files as `extra_sources`, so `key_source()` still says "environment", "credential store", "config file" or "legacy file".

- **The store** is built by `_store()` (None when the computer has none).
  - Windows: app-kit's `SecretStore("Image Description Toolkit", user_name="idt")`, Credential Manager target `Image Description Toolkit/<name>`.
  - macOS: `_MacSecurityToolStore`, the Keychain through the `security` tool, service `Image Description Toolkit`, account `<name>`. Not app-kit's Security-framework store on purpose: a Keychain item trusts the program that created it. IDT's items were made by `/usr/bin/security`, so idt, ImageDescriber and IDT Chat all read them through it with no prompt. Read through the framework, each item would ask each program, once per key, on the UI thread, and items the framework made would ask the other programs and older versions.
  - Linux: app-kit's `SecretStore`, the Secret Service through `secret-tool`, when it's installed. Otherwise there's no store and `store_api_key` falls back to the config file, as before.
- **Names** are IDT's: `claude`, `openai`, `ollama.com` (app-kit's `STORE_ENTRIES`). These are the names IDT always used, so keys saved by older versions are read where they are, with nothing to migrate or enter again. On Windows and the Mac, a key saved now is also readable by an older IDT. On Linux an older IDT had no store, so it doesn't see a key saved there now.
- **No key on a command line.** IDT used to save Mac keys with `security add-generic-password -w <key>`. Now the command goes to `security -i` on standard input; a key with spaces, quotes or backslashes is refused rather than quoted. `secret-tool` also gets the key on standard input.
- **A store that refuses a key** (a locked keyring) makes `store_api_key` return "", not fall back to the config file, where the old stored key would still outrank it.
- **Key reads run where they're called**, including on the wx UI thread in the key dialogs. That's quick on Windows and through `security` on a Mac. On Linux, a locked keyring's unlock prompt holds the dialog until it's answered.
- Tests replace `_store` (a `FakeStore`, or `lambda: None`), fake the `security` tool, or point `_CRED_SERVICE` at a scratch name for the real Windows store and, on macOS CI, the real Keychain.

### `pricing.py`

What descriptions cost, for `idt stats`, ImageDescriber's cost meter and Test Key. The prices are app-kit's one table, `theideaplace_appkit.ai.prices` (`prices.json`), shared with The Chat Place; IDT keeps no table of its own.

- `rates_for(model)` — (input, output) USD per million tokens now, or None. A promotional price is used until it ends, then the list price after it. A dated snapshot is priced as its model.
- `estimate(provider, model, input, output)` — (cost or None, note); the note says why there's no cost ("no charge", "Ollama plan", "your plan", "ChatGPT plan", "no price"). `NO_PER_TOKEN_CHARGE` is app-kit's plus Codex.
- `cost_of(model, input, output, one_request=False)` — for totals over many descriptions (`idt stats`): standard rates, never a long-context rate.
- `format_dollars(amount)` — app-kit's `cost_words(style=FIGURES)`: "0.096 cents", "2.1 cents", "$1.24", and "less than 0.0001 cents" below that (never scientific notation).
- `CostMeter`, `running_cost` — the batch window's running total.
- `provider_prices(provider)`, `kept_for_old_workspaces()` — the table for one provider, and models priced only so old workspaces can be costed.

`idt stats` prices every description at today's prices, as it always has, not at the price in force when it was described.

**Keeping prices current.** app-kit's weekly Model prices workflow compares `prices.json` with Anthropic's and OpenAI's pricing pages and keeps an issue open in app-kit while they differ. A price fix goes into app-kit, then IDT's pinned app-kit commit (in all four requirements files) moves to it. IDT's weekly app-kit prices workflow (`.github/workflows/appkit-prices.yml`) compares the pinned `prices.json` with app-kit's main and keeps an issue open in IDT while the pin is behind. A model added to IDT's Claude or OpenAI list needs its price in app-kit first: `test_pricing_and_price_check.py` fails until it has one.

### `embedder.py`

Embeds AI descriptions into image EXIF metadata (PNG/JPEG) and metadata sidecar files.

- `EmbedStrategy` — target location for embed (image file, sidecar, etc.)
- `embed_descriptions(workspace, item_ids, strategy)` — applies descriptions to images

### `exporter.py`

Exports workspace to HTML (with gallery, search, EXIF display, styling options).

- `export_workspace(workspace, output_path, formats)` — generates viewer HTML and optional data JSON

### `downloader.py`

Downloads images from URLs (used by `idt download` command).

### `pipeline.py`

Orchestrates the full describe pipeline: load images, call provider, save results.

### `video.py`

Extracts frames from video files using OpenCV.

### `metadata.py`

Reads and writes EXIF metadata (DateTimeOriginal, DateTimeDigitized, DateTime, custom tags).

### `converter.py`

Handles HEIC/HEIF → JPEG conversion for providers that don't support HEIC natively.

## `.idtw` Workspace Bundle Format

Location: User's workspace root (default: `~/Documents/idt/MyProject.idtw`)

```
MyProject.idtw/
├── manifest.json           # Bundle metadata (format version, created, defaults)
├── images/
│   ├── photo1.jpg
│   ├── vacation__photo2.png
│   └── IMG_001_1.heic      # Collision-safe names for duplicates
├── descriptions/
│   ├── photo1.jpg.json     # One sidecar per image
│   └── IMG_001_1.heic.json
├── chats/
│   └── chat_abc123.json    # Chat sessions not tied to images
├── derived/
│   ├── frames/             # Extracted video frames
│   └── converted/          # HEIC→JPEG conversions
└── logs/
    └── idt_describe_20250622.log
```

**manifest.json schema:**

```json
{
  "format": "idtw",
  "version": "1.0",
  "name": "MyProject",
  "created": "2025-06-22T15:30:00+00:00",
  "modified": "2025-06-22T15:35:00+00:00",
  "sources": [
    { "path": "/Users/kelly/Pictures", "recursive": true, "added": "2025-06-22T15:30:00+00:00" }
  ],
  "defaults": {
    "provider": "ollama",
    "model": "llama3.2-vision",
    "prompt_name": "detailed",
    "prompt_text": ""
  },
  "has_any_descriptions": true,
  "batch_state": { ... },
  "cached_ollama_models": [ "llama3.2-vision", "qwen2-vl" ],
  "geocode_enabled": false,
  "cli_commands": [
    { "command": "idt describe . --model gpt-4o", "timestamp": "2025-06-22T15:30:00+00:00" }
  ]
}
```

**description sidecar schema:**

```json
{
  "image": "photo1.jpg",
  "source_path": "/absolute/path/to/original.jpg",
  "storage": "copy",
  "item_type": "image",
  "descriptions": [
    {
      "id": "uuid-abc123",
      "text": "A sunny beach scene with...",
      "provider": "ollama",
      "model": "llama3.2-vision",
      "prompt_name": "detailed",
      "prompt_text": "Describe this image...",
      "created": "2025-06-22T15:30:00+00:00",
      "input_tokens": 500,
      "output_tokens": 150,
      "metadata_context": "..."
    }
  ],
  "active_description_id": "uuid-abc123",
  "exif_datetime": "2025-06-22T14:25:00",
  "embedded_at": "2025-06-22T15:32:00+00:00"
}
```

## CLI Command Surface

### Main Commands

- **`idt guideme`** — Interactive setup wizard; takes no options
- **`idt describe <directory|bundle.idtw|-> [--provider Z] [--model X] [--prompt Y]`** — Describe images into a `.idtw` workspace; `-` reads paths from stdin
- **`idt download <url> [workspace] [--describe] [--embed]`** — Download a page's images into a workspace
- **`idt video <file|directory> [--interval S | --scene T] [--describe]`** — Extract video frames into a workspace
- **`idt status <directory> [--all] [--json]`** — Described and undescribed counts
- **`idt show <directory|image> [--json]`** — Print descriptions to stdout
- **`idt embed <directory> [--force] [--dry-run]`** — Write descriptions into image copies in `<bundle>.idtw/embedded/`
- **`idt export <directory> [--format html|csv|txt]`** — Write a report to `<bundle>.idtw/reports/`
- **`idt combine <directory> [--output FILE] [--format csv|tsv] [--sort ...]`** — Merge every workspace under a folder into one CSV or TSV
- **`idt watch <directory> [--interval S]`** — Describe new images as they arrive
- **`idt stats <directory> [--all] [--json]`** — Token counts and estimated cost
- **`idt chat`** — Terminal chat through the shared chat engine
- **`idt models [--provider NAME]`** — List available models for each provider
- **`idt prompts`** — List all available prompts
- **`idt config [--set key=value]`** — View or change `~/.idt/config.json`
- **`idt version`**, **`idt update`** — Print the version; check GitHub for a newer release

Run `idt <command> --help` for every option. The user guide's Part 2 is the full reference.

Implementation: `cli/main.py` (command dispatcher), `cli/guide.py` (wizard)

## Changing the Default Model

Default model is loaded **once at import time** from `scripts/image_describer_config.json`:

```json
{
  "default_model": "llama3.2-vision",
  "default_prompt_style": "detailed",
  "prompt_variations": { ... }
}
```

**To change the default across all surfaces (CLI + GUI):**

1. Edit `scripts/image_describer_config.json` → set `"default_model"` to your choice
2. Edit `BuildAndRelease/WinBuilds/installer.iss` → update the bundled config in the installer (search for `[InstallDelete]` section)
3. Rebuild the executables

**All Python code picks up the new default automatically** — no code changes needed. The exception is anyone whose saved settings (in the user config dir, see Configuration Resolution Order) already name a model: theirs wins. That includes a developer whose copy Configure created from an older `scripts/`. If the old default must give way, add it to `_OLD_SHIPPED_MODELS` in `idt_core/config_loader.py` and bump the fix-up marker so it runs again. The pre-build validation script (`tools/pre_build_validation.py`) checks that the JSON is well-formed and the model is recognized.

## Model Registry

Model lists live in the provider modules under `idt_core/providers/`:

- `claude.py` — the built-in Claude list (`CLAUDE_MODELS`, newest first, `claude-haiku-5-5` the default and first, since pickers fall back to index 0) and its metadata. It is the offline fallback; `catalog.py` merges it with Anthropic's live `GET /v1/models`, and the metadata (limits, cost, recommended) always wins. When Anthropic releases models, add them here, then price them in app-kit: add each to `python/theideaplace_appkit/ai/prices.json` in TheIdeaPlace/app-kit, merge, and move the app-kit pin to that commit in `requirements.txt`, `idt/requirements.txt`, `imagedescriber/requirements.txt`, `chatapp/requirements.txt` and `pyproject.toml`. `STATS_COST_TABLE` in `cli/main.py` is a read-only view of those prices. `test_claude_model_list.py` checks that every offered model is listed and priced.
- `openai_provider.py` — OpenAI models, the same way.
- `catalog.py` — the merge, the disk cache and `model_entry()`.

**Never duplicate model lists elsewhere.** The CLI, GUI, and provider factory all import from these files.

## Build System

### PyInstaller Spec Files

- `idt/idt.spec` — CLI executable (17 commands powered by `cli/main.py` + `idt_core`)
- `imagedescriber/imagedescriber_wx.spec` — GUI executable

Both specs:
- Bundle `idt_core/` as importable package
- Include `scripts/image_describer_config.json` and `scripts/workflow_config.json`
- List provider dependencies (ollama, openai, anthropic, etc.) in `hiddenimports`
- On macOS, optionally include MLX libraries for on-device acceleration

### Windows Build

```batch
BuildAndRelease\WinBuilds\builditall_wx.bat   # both apps
cd idt && build_idt.bat                        # CLI only
cd imagedescriber && build_imagedescriber_wx.bat
```

### macOS Build

```bash
./BuildAndRelease/MacBuilds/builditall_macos.command   # both apps
cd imagedescriber && ./build_imagedescriber_wx.sh
```

### Smoke Test

```bash
dist/idt/idt.exe version                          # Windows: version, Python, exe path
./dist/idt version                            # macOS
dist/idt/idt.exe prompts                          # reads the shipped config; lists the prompt styles
```

### Post-Build Validation

The pre-build validation script (`tools/pre_build_validation.py`) ensures:
- Config JSON is well-formed
- Default model is recognized
- Required dependencies are installed
- No syntax errors in core files

## Testing

```bash
pytest pytest_tests/                      # run all tests
python run_unit_tests.py                  # Python 3.13-compatible runner
pytest --cov=scripts pytest_tests/        # coverage report
pytest -m unit pytest_tests/              # run tests by marker (unit/slow/integration/regression)
```

## Key Conventions & Gotchas

### PyInstaller Frozen Mode Imports

When working with `idt_core/`, `cli/`, or `imagedescriber/` modules:

```python
# Correct pattern
try:
    from config_loader import load_json_config          # frozen mode
except ImportError:
    from scripts.config_loader import load_json_config  # dev mode
```

Frozen-mode imports fail if you use `from scripts.X` — the `scripts/` directory is not on the path inside frozen exes.

### wxPython Silent Failures

**wxPython swallows all exceptions** in event handlers. A button click that does nothing probably raised an exception silently.

**When debugging GUI issues:**

1. Run in dev mode to see the exception:
   ```bash
   cd imagedescriber && .winenv/Scripts/python imagedescriber_wx.py   # Windows
   cd imagedescriber && python imagedescriber_wx.py                    # macOS
   ```
2. Reproduce the action (click the button, select menu, etc.)
3. The exception prints to stderr immediately
4. Fix and test again

Example: If a logger is initialized inside a function instead of at module level, all event handlers calling `logger.info(...)` silently fail with `NameError`. Discovery time in dev mode: under 30 seconds.

### Date Format

All timestamps use ISO 8601 format for JSON storage (`2025-06-22T15:30:00+00:00`).

When displaying to users, format as: **`M/D/YYYY H:MMP`** (no leading zeros, A/P suffix)
- ✓ `3/25/2025 7:35P`
- ✓ `10/16/2025 8:03A`
- ✗ `03/25/2025 19:35` (leading zeros, 24-hour format)

### EXIF Datetime Priority

Extract image EXIF date in this order:
1. `DateTimeOriginal` (preferred — captured time)
2. `DateTimeDigitized` (edited time)
3. `DateTime` (generic datetime)
4. File `mtime` (fallback)

See `metadata.py` for implementation.

### Virtual Environment (Windows)

On Windows, the virtual env directory uses a **dot prefix**: `.winenv`

```batch
call .winenv\Scripts\activate.bat   ✓ Correct
call winenv\Scripts\activate.bat    ✗ Wrong (ignores the dot)
```

### Window Titles (GUI)

Always show progress stats in window titles:

- `"45%, 45 of 100 images described"` — normal mode
- `"45%, 45 of 100 images described (Live)"` — live watch mode

### Configuration Resolution Order

`idt_core/config_loader.py` has two layers, the user's saved settings over the shipped defaults:

1. Explicit path from caller
2. File environment variable, when a caller passes one
3. The user config dir: `%APPDATA%\IDT` (Windows), `~/Library/Application Support/IDT` (macOS), `~/.config/IDT` (Linux). `IDT_USER_CONFIG_DIR` replaces it. Configure, the Prompt Editor and Import Configuration all save here, through `writable_config_path()`.
4. The shipped defaults: `IDT_CONFIG_DIR`, then the frozen exe's `scripts/`, `_MEIPASS/scripts/`, the repo's `scripts/` when run from source, and the cwd.

`load_json_config()` fills any top-level section the user copy lacks from the defaults. Only the top level, so a prompt style the user deleted stays deleted. Never save beside the exe: the installer replaces `{app}\scripts` on every upgrade.

Running from source shares the user config dir with any installed copy on the same PC, so a setting changed while developing changes the installed app too. The test suite points `IDT_USER_CONFIG_DIR` at a scratch folder and clears `IDT_CONFIG_DIR`.

See `scripts/config_loader.py` for full details.

### Before Any Code Change

1. **Find all usages** — `grep -r "name"` before renaming or changing signatures
2. **Check all callers** — incomplete refactors caused 23% of past bugs
3. **Verify PyInstaller compatibility** — test the frozen import pattern
4. **Extra scrutiny for functions >500 lines** — core files like `workspace.py` are complex

### After Core File Changes

For changes to `idt_core/`, `cli/main.py`, `imagedescriber/imagedescriber_wx.py`:

1. `python -m py_compile <file>` — syntax check
2. Build the executable
3. Run with test data: `dist\idt\idt.exe describe testimages/`
4. Check logs in `wf_*/logs/` for errors
5. Only then claim the fix is complete

### When Something Regresses

1. Find the breaking commit: `git log v<tag>..HEAD --oneline -- <file>`
2. Run in dev mode, reproduce, read the exception
3. Only then look at architecture

## Additional Reference

- `CLAUDE.md` — AI agent guidelines, critical rules, and architecture principles
- `.github/copilot-instructions.md` — full agent protocols
- `docs/worktracking/PRE_COMMIT_VERIFICATION_CHECKLIST.md` — pre-commit checklist
- `BuildAndRelease/BUILD_SYSTEM_REFERENCE.md` — build troubleshooting
- `docs/archive/AI_AGENT_REFERENCE.md` — CLI reference, image optimization, provider limits
