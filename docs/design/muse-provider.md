# Muse provider family — Design

**Status:** draft for review (2027-01-02, decisions recorded same day). No code on this branch; feedback goes on the PR, not here.
**Audience:** developers implementing Muse support in IDT.
**Tracks:** issue #605. That issue is the build tracker; this document is the plan it builds.

---

## 1. Goal and scope

Add Muse (Meta) as an IDT provider family in both shapes IDT already supports:

* `muse` — pay-per-token through the Meta Model API, with an API key. Shaped like the OpenAI provider.
* `muse-code` — billed to the user's Muse subscription through the `muse` CLI. Shaped like the Codex provider (closest: `--image` flag, subscription billing) with streaming borrowed from the Claude Code provider.

Both work everywhere a provider works today: `idt describe`, ImageDescriber batch runs, `idt chat`, IDT Chat, the model catalog with live refresh, cost reporting, `guideme`, and (API key only) Test Key.

Out of scope:

* Self-hosted open weights (Muse Glimmer, Muse Spark Open). No API, no CLI billing; a different project.
* Muse Wonder Full. API: not offered. CLI: restricted to Power/Maximum plans, and the selection mechanism is undocumented (`max` effort explicitly does not select it). Revisit if Meta documents it.
* Video, audio, and PDF inputs. The models take them; IDT describes still images. PDF chat attachments are a maybe (see §9).
* Contributor-mode model IDs. They were removed from the API on 12/16/2026 and requests to them fail; nothing to support. The CLI subscription's Contributor *setting* is a separate question (see §9).

---

## 2. What is already proven

Measured 2027-01-02 against the live service and CLI. No code changes were made to take these measurements.

| Fact | Evidence |
|---|---|
| Spark 1.3/1.2/1.1, Ember 1.1/1.0, Wonder 1.0 take image input, return text | [Models](https://dev.meta.ai/docs/models); 11/11 real photos described with Ember 1.1 and IDT's accessibility prompt |
| API is OpenAI-SDK compatible at `https://api.meta.ai/v1` | [SDKs](https://dev.meta.ai/docs/sdks); Chat Completions `image_url` shape identical to OpenAI's |
| `GET /v1/models` lists 12 models, all with `created: 0` | Live call with Kelly's key: 6 chat/vision + image-2.0/1.0, video-2.0, realtime-voice-1.0, voice-transcribe-1.0, sam-3.1 |
| CLI path works end to end | `muse exec --model muse-ember-1.1 --reasoning-effort minimal --image … --prompt-file … --workspace … --disable-web-tools --json`, one run per picture, ~27 s each, exit 0, deltas join into clean descriptions |
| CLI JSONL has text deltas and usage | `run.output.delta{text}`, `run.usage{models[]}`, `run.terminal.completed` (47 events/run observed) |
| `muse exec --list-models` lists 5 models | wonder-1.0, ember-1.1, ember-1.0, spark-1.3, spark-1.2 (spark-1.1 absent, matching the docs) |
| Reasoning defaults are high/max | Spark default `high`, Ember/Wonder default `max` ([docs](https://dev.meta.ai/docs/muse-ember)); CLI pilot at default burned 3,094 reasoning tokens vs 17 at `minimal` |
| `META_API_KEY` always overrides CLI login | `muse login --help` says so verbatim; `muse logout` does not touch it |
| Official pay-per-token rates | Wonder $4/$20, Spark $1.25/$4.25, Ember 1.1 $0.07/$0.35, cached input $0.20/$0.15/$0.002 ([pricing](https://dev.meta.ai/docs/pricing-rate-limits)); Ember 1.0 has long-context tiers past 200K input, 1.1 has none |
| Repeated `--image` keeps order | Two-image probe attributed Image 1/2 correctly (net-worth screenshot vs numbers graphic); `--contributor-mode off` accepted (exit 0) |
| All six have 1,048,576 context | Model pages; Ember max output 524,288 (Spark/Wonder max output unpublished — record `None`, per the catalog contract) |

**API verification: done.** Billing was set up on the Meta team on 2027-01-02 and the wire shape is now verified live: usage object carries `prompt_tokens`/`completion_tokens` plus `completion_tokens_details.reasoning_tokens` (OpenAI's shape exactly); unknown models fail with 404 `model_not_found` ("The requested model was not found…"); and `reasoning_effort: "minimal"` is accepted. The `minimal` default is load-bearing, not caution: at default effort a 120-token cap returned `finish_reason: length` with all 120 tokens burned on reasoning and no text; the same call at `minimal` returned a correct one-sentence description with 58 reasoning tokens.

---

## 3. Provider 1: `muse` (API key)

New module `idt_core/providers/muse.py`, modeled on `openai_provider.py` (~580 lines covers the whole shape: metadata, params, listing filter, fetcher, class).

**Model table.** `MUSE_MODELS` (offline fallback + metadata, best-first): `muse-ember-1.1` (default: cheapest vision model at $0.07/$0.35, explicitly built for high-volume repeated work), `muse-ember-1.0`, `muse-spark-1.3`, `muse-spark-1.2`, `muse-spark-1.1`, `muse-wonder-1.0` (preview). Context 1,048,576 for all; max output 524,288 for Ember, `None` for Spark/Wonder until Meta publishes figures. Cost buckets follow the existing rule ($ under $1 input, etc.).

**Wire.** `openai.OpenAI(api_key=…, base_url="https://api.meta.ai/v1")` — no new dependency. `chat.completions.create` with the same message shape as `OpenAIProvider.describe` (image part first, then prompt text). `max_completion_tokens`, never `max_tokens`. Reuse `send_with_fallback`/`with_extra_body` from `idt_core.generation`.

**Reasoning.** Every Muse model reasons and the defaults are high/max, so describe requests send an explicit low effort the way OpenAI's `lowest_effort` does: proposed `minimal` for all six (the least every version takes, per the model pages), `thinking off` also mapping to `minimal`. Temperature/top_p: try sending and let the fallback drop them if rejected (verify once billing clears; OpenAI's reasoning models reject non-defaults and Muse may too).

**Errors.** Map to the existing pair: content refusal/filter → `DeclinedError` (per-image, run continues), empty answer → `EmptyAnswerError` with the length/reasoning explanation. The exact refusal field (`refusal` vs `content_filter` finish reason) is a verify item. A `shut_down_hint` equivalent is overkill on day one; add only if a Muse model is actually retired.

**Image limits.** 50 MB inline per image, MIME `jpeg/png/gif/webp` — nothing IDT sends is near the cap, so no `fit_image` step. HEIC stays converted by the existing pipeline (`accepts_heic = False`; the API takes no HEIC).

**Live listing.** `list_models_live` via `client.models.list()` on the Meta base URL, returning the catalog's `{"id", "name", "created"}` records. Filter by whole-token match (never substrings), dropping `{"image", "video", "voice", "transcribe", "realtime", "sam"}` — verified against the real 12-model listing, which leaves exactly the six chat models. Curated and `keep` ids always survive, as in `filter_chat_model_ids`. Note `created` is 0 for every entry, so live-only models keep listing order; curated order carries the pickers. `idt models --all` bypasses the filter, as for OpenAI.

---

## 4. Provider 2: `muse-code` (CLI subscription)

New module `idt_core/providers/muse_code.py`, modeled on `codex.py` (subscription billing, `--image` attach, per-request sign-in check) with delta streaming in the style of `claude_code.py`.

**One run per picture.** Measured working command:

```
muse exec --model <id> --reasoning-effort minimal --contributor-mode off
  --image=<file> --prompt-file <file> --workspace <empty-scratch>
  --disable-web-tools --json
```

Prompt in a file (never argv), empty scratch workspace so no project or settings leak in, `--disable-web-tools` so a describing run cannot browse. `--contributor-mode off` is hardcoded on every run IDT spawns, with no setting to turn it on (decision §9.2): subscriptions default to Contributor, which lets Meta train on content — including the user's photos. Parse JSONL: join `run.output.delta` texts, take tokens from `run.usage`, require `run.terminal.completed`. Expose a `run_muse` generator yielding `("message", …)`/`("result", …)` like `run_codex`, so cancellation is `gen.close()` killing the `ProcessTree`, and chat can stream.

**Model list.** From `muse exec --list-models` (5 models, no metadata), cached by the catalog like Codex's: `listed` source, no curated table. Default: Ember 1.1.

**Sign-in check.** Needs a verified probe. Candidate: `muse usage` (shows tier + allowance; behavior when signed out is unverified — do not ship a parser for output nobody has seen). Check before every request like Codex if it answers in comparable time (~50 ms), else cache like Claude Code. Measure, then choose. Never read `auth.json` directly.

**Billing guard.** This is the load-bearing part, and the CLI states the rule itself: `META_API_KEY` always takes priority over the account login, and `muse logout` leaves it in place. So:

* Strip `META_API_KEY`, `MODEL_API_KEY`, and any other key-carrying variables from the child's environment (full list to be settled with app-kit; see §6).
* Refuse to run unless the sign-in probe confirms a subscription login, never an API key.
* A run whose events/output show API billing instead of the subscription stops the batch (`setup = True`, like `CodexSignInError`).

**Finding the binary.** `muse` resolves to a `muse.cmd` shim; cmd.exe re-reads arguments, so app-kit's finder must return the native binary beside it, as `find_claude`/`find_codex` do. Verify what the installer lays down (including a non-PATH GUI launch).

**Chat: ships in v1.** Deltas stream (unlike Codex exec), and the ordering probe (§2) shows repeated `--image` flags arrive in order with correct attribution. Each turn is one exec: the transcript serialized as text plus every transcript image re-attached in transcript order. Within-turn placement is an ordered image block after the text — exactly what IDT's OpenAI chat formatter already sends, so fidelity matches the API providers. The one behavior to confirm during implementation is a mid-transcript image reference ("the dog in the first picture") over two turns; if it fails, fall back to `chat=False` rather than shipping a subtly wrong chat.

**Overhead note.** Each exec carries ~45K input tokens of agent scaffolding (measured). Subscription-billed, so no dollar cost — but it is why each picture takes ~27 s, and why `--reasoning-effort minimal` is mandatory, not optional.

---

## 5. Shared wiring (both providers)

Every item is a small, named edit. Nothing here invents a pattern; each follows the provider that did it last.

| File | Change |
|---|---|
| `idt_core/providers/registry.py` | Two `ProviderCapabilities` entries. `muse`: API key, streaming, system prompt, image+text MIME types (no PDF — decision §9.4), 50 MB image cap. `muse-code`: no key (subscription), streaming, system prompt, image+text MIME types. Aliases: `meta`→`muse`; `muse code`/`muse_code`/`musecode`→`muse-code`. Picker entries: `Muse (API key)` and `Muse (Muse plan, via Muse CLI)`, grouped with each other per #578. Both join `COMMAND_LINE_PROVIDERS`. |
| `idt_core/providers/catalog.py` | `muse` curated table hookup + live merge; `muse-code` live-only (`listed`, like Codex). Both join `_LIVE_PROVIDERS`; `_fetch` dispatches to their fetchers. |
| `idt_core/keys.py` | `ENV_VARS["muse"] = "MODEL_API_KEY"` (Meta's documented API variable; the CLI's `META_API_KEY` is a different thing — see §9). Config aliases for `muse`. No legacy key files for a new provider (nothing old to be compatible with). `muse-code` needs no entry (no key). |
| `idt_core/pricing.py` | `_TABLE_PROVIDER["muse"]` → app-kit's Meta table (§6); `NO_PER_TOKEN_CHARGE["muse-code"] = "Muse plan"`. |
| `idt_core/key_check.py` | `TESTABLE` + `PROVIDER_LABELS` + `_CONSOLE`/`_BILLING` (`dev.meta.ai`) entries for `muse`; `_test_muse` on the cheapest priced model with `reasoning_effort minimal` and a 64-token cap. Verify `scrub` covers `LLM_…` keys (the 32+ token pattern should; add an explicit test). The existing 402 branch already words the billing failure correctly. |
| `cli/main.py` | `_PROVIDER_CHOICES` += `muse`, `muse-code`; `_make_provider` branches (up-front key check for `muse`, as for anthropic/openai); per-provider `idt models` results following `_codex_model_results`; help text lines. `idt chat` follows automatically via `COMMAND_LINE_PROVIDERS` + `can_chat`. |
| `cli/guide.py` | Provider menu lines, `_check_muse_code` (mirroring `_check_codex`), model labels, stale-refresh handling. |
| `idt_core/chat/providers.py` + new `idt_core/chat/muse_code.py` | `MuseChatProvider` with an OpenAI-shaped formatter that keeps images in user turns only (Muse rejects images in other roles); `MuseCodeChatProvider` if §4 chat verifies. `create_chat_provider` branches. |
| `imagedescriber/ai_providers.py` | Two thin adapters (`MuseProvider`, `MuseCodeProvider`) over the idt_core classes, following `CodexProvider`: `user_options` + `load_for_api` + `last_usage` + `ErrorKind` mapping (subscription failures are `UNAVAILABLE`, never `AUTH`). Not full implementations — the OpenAI/Claude GUI classes predate the thin-adapter pattern. |
| `imagedescriber/configure_dialog.py` | `PROVIDER_CHOICES` += `("Muse", "muse")`; `default_provider_choices` += both keys with descriptions; generation-settings table rows; key-purge alias map. |
| `chatapp/chat_app_wx.py`, `imagedescriber/dialogs_wx.py` | Derive from `PICKER_PROVIDERS` (verify no hardcoded list was missed); update `test_provider_picker_labels.EXPECTED`. |
| `idt/idt.spec`, `imagedescriber/imagedescriber_wx.spec`, `chatapp/chatapp.spec` | `hiddenimports` for `idt_core.providers.muse`, `.muse_code`, chat modules. |
| `pyproject.toml` | Coverage floors for the new modules, measured-then-set per repo practice. |

---

## 6. app-kit dependencies (phase 0, separate repo)

Precedent (`find_claude`, `codex_child_environment`, the price table) puts CLI handling and prices in app-kit, shared with The Chat Place. IDT-side tests fail until the pin moves — by design, as with prices today.

* **Prices.** New Meta table: the six chat models at the §2 rates, including Ember 1.0's long-context tier (the table already models tiers via `long_context`) and cached-input rates. The weekly Model prices workflow must cover Meta's pricing page.
* **`cli_agents`.** `find_muse` (native binary only, PATH-independent GUI launch), `muse_child_environment` (strip `META_API_KEY`, `MODEL_API_KEY`, plus whatever else is found), `check_muse_login` (shape TBD on the §4 probe verification). `ProcessTree` is reused as is.
* Pin bump in `requirements.txt`/`pyproject.toml` once both land.

---

## 7. Tests

CI carries no provider keys, so the suite stays hermetic; live checks are manual (as today: the codebase's "real-service check" comments are the precedent).

* **Unit (windowless, CI):** catalog merge with an all-`created: 0` listing; listing filters (whole-token, curated/`keep` survival, `--all` bypass); describe-param mapping incl. `minimal` effort and `max_completion_tokens`; `scrub` on `LLM_…` keys; `_test_muse` against a fake client (ok / 401 / 402 / 429 shapes); registry caps + picker labels; chat formatters (images in user turns only); PDF attach refusal for `muse` with the honest message; `build_command` test asserting `--contributor-mode off` is always present; muse-code JSONL parsing over **recorded real fixtures** under `pytest_tests/fixtures/muse_exec/` (success, sign-in failure, allowance-exhausted, timeout, two-image ordering), mirroring `codex_exec/`; sign-in probe parsing for every observed output.
* **Coverage floors** for new/changed modules in `pyproject.toml`.
* **GUI (VM):** pickers list both providers on all platforms; Configure API Keys add/replace/delete/test the Muse key; Test Key result box wording; batch smoke (`--limit 2`) per provider; chat smoke per chat-enabled provider; keyboard walk of every touched dialog (Tab order, no menu-bar stops).
* **Manual live matrix (needs §2 billing resolved):** describe incl. refusal, 404-model, 429, 402, timeout; chat incl. attachments; HEIC direct-send rejection (proves `accepts_heic = False`); CLI signed-out, mid-batch expiry, exhausted allowance, and `META_API_KEY`-exported guard (must refuse before billing API).

---

## 8. Docs and release

README provider lists + requirements; `USER_GUIDE.md` (providers, CLI reference, chat); `CONFIGURATION_GUIDE.md` (keys, Configure); `DEVELOPER_GUIDE.md` provider inventory; CHANGELOG + next release notes. Reviewer check: every user-facing provider name matches `picker_label`, and API-key vs subscription billing is stated everywhere both appear.

Sequencing: phase 0 app-kit → phase 1 `muse` API end to end → phase 2 `muse-code` CLI → code review → acceptance on a test build → PR/CI/merge. Accessibility review focuses on the touched dialogs; no key/focus/speech architecture changes, so no full screen-reader pass beyond the keyboard walk and result-box wording.

---

## 9. Decisions (recorded 2027-01-02)

1. **Env var: `MODEL_API_KEY` only.** Meta's documented API variable. The CLI's `META_API_KEY` selects a different billing path (subscription vs API), and accepting both reintroduces exactly the confusion the billing guard exists to prevent. Document the distinction in the Configuration Guide.
2. **Contributor mode: hardcoded off, no override.** Every IDT-spawned `muse` run passes `--contributor-mode off`; there is no setting to turn it on. Decided by Kelly: Meta must not train on users' images. Accepted cost: Standard-mode allowance burns faster than Contributor.
3. **muse-code chat: ships in v1.** The ordering probe (§2) settled it: repeated `--image` keeps order with correct attribution, matching API-chat fidelity. One confirmation run during implementation (mid-transcript reference over two turns); `chat=False` fallback if it fails.
4. **PDF: not supported.** Decided by Kelly. `muse` attachments are images + text only; PDFs are refused at attach time with an honest message. Revisit only if Meta documents the Chat Completions file-part shape and a user asks.
5. **Spark/Wonder `max_output`: `None` (unknown).** Per the catalog contract — never invent numbers. Callers use their documented fallbacks; fill in if Meta publishes figures.
6. **Picker labels: `Muse (API key)` / `Muse (Muse plan, via Muse CLI)`.** Wordy but consistent with the Codex pattern from #578, and each names what it bills.
7. **Wonder Full: out of scope.** No API; CLI selection undocumented.
8. ~~**402 billing blocked §3 verification**~~ — resolved 2027-01-02 (see §2).

---

## Appendix: measured evidence (2027-01-02)

* `GET /v1/models` (key redacted): 12 models — `muse-image-2.0`, `muse-video-2.0`, `muse-realtime-voice-1.0`, `muse-ember-1.1`, `muse-ember-1.0`, `muse-wonder-1.0`, `sam-3.1`, `muse-voice-transcribe-1.0`, `muse-spark-1.3`, `muse-image-1.0`, `muse-spark-1.2`, `muse-spark-1.1`; every `created` is 0. Single-model GET returns the same shape.
* `muse exec --list-models`: `muse-wonder-1.0`, `muse-ember-1.1`, `muse-ember-1.0`, `muse-spark-1.3`, `muse-spark-1.2`.
* Batch: 11/11 pictures described, exit 0 each, 21–30 s each; usage e.g. 45–47K input tokens (agent scaffolding, cached on repeats), 300–1,000 output tokens, 11–224 reasoning tokens at `minimal` (vs 3,094 at default `max`).
* Descriptions judged impressive: prompt-following (subject-first, left-to-right, foreground/middle/background), accurate small-text reading in screenshots, honest blur handling; one garbled sentence in eleven runs.
* Ordering probe: one exec with `--image net-worth.png --image numbers.jpeg` and `--contributor-mode off` returned "Image 1: A dark-mode net worth app screen…" / "Image 2: Large black text reading "10 - 25 - 60"…" — correct attribution in attach order, exit 0.
