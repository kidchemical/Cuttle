# Cuttle architecture map (repository-wide)

Companion: [`docs/guides/WEB_CHAT_API.md`](../guides/WEB_CHAT_API.md) (Flask composition root only), [`docs/guides/MODULARITY.md`](../guides/MODULARITY.md).

This map describes **what exists and how it boots**, not a mandate to extract `web_chat_api.py`.

---

## Boot sequence

```
start_cuttle.sh | src/scripts/cuttle_daemon.py
  → move an older checkout's state into the Cuttle home (fail closed)
  → load <home>/.env
  → spawn Flask: python src/api/web_chat_api.py  (HTTPS :8080)
  → tray / cron / local worker loop (platform-dependent)
  → Flask restart: daemon reads the restart request file from the per-user instance state dir (not agent taskkill)
```

**Electron Host:** `.cuttle/scripts/launch-cuttle-host.sh` → `electron/main.js` `--mode=host` (Chromium sandbox via `electron-sandbox.sh`). Host talks to local Flask. A **packaged** Host runs its daemon on the bundled Python runtime (`resources/python`, built by `electron/bundle-python.js` from the pinned `electron/python-runtime.json` + `python-requirements.lock`); it never uses system Python or a repo `.venv`. Clean-environment check: `electron/tests/packaged-host-e2e.cjs` (CI `packaged-host.yml`).

**Electron Client:** LAN thin client; pairs as a **device worker** after host approval (`electron/device-worker/cuttle_device_worker.py` + `src/scripts/cuttle_device_worker.py`). Remote HTTPS trust is owned by `electron/tls-trust.js`: loopback keeps the self-signed exception, a remote Host is trusted only by its pinned public key (trust on first use; `python -m api.tls_cert fingerprint` on the Host). Desktop `app.asar` updates come only over that pinned identity; packaged Hosts report `updateSource: "release"` and build none (`api.desktop_electron`).

**Android:** `apps/mobile` Capacitor shell; `apps/android_companion` / `apps/android_bt_voice` are additional native surfaces.

**Flask-alone:** `python src/api/web_chat_api.py` from the repo root (same as the daemon child).

**Startup listener audit** (one Flask `app`, three binds; full table in [`development-instance-safety.md`](development-instance-safety.md) §1): primary HTTPS **:8080** (`127.0.0.1` LAN-off, `0.0.0.0` LAN-on) owned by `web_chat_api.__main__`; companion HTTP **:8000** (same `app`, not a tombstone — CURRENT preferred Electron HTTP origin via `resolveUiBaseUrl` in `electron/main.js`, plus Android cleartext fallback) owned by `lan_access` constants + `__main__` socket setup; optional same-`app` phone TLS **:8888** only with a LAN IP. `lan_access` owns port constants and LAN bind/CORS/firewall; the daemon owns the Flask process and its :8080 health check, not socket setup — one app, multiple listener/server objects, no separate daemon-control listener. No per-listener routes/executors. Transport for the two HTTPS listeners is owned by two Werkzeug/stdlib-only modules passed in at the `start_listener_servers` seam: `api.tls_serving` (TLS handshake on the connection's own thread, so a stalled client cannot block the accept loop) and `api.keepalive_serving` (HTTP/1.1 connection reuse: a connection stays open only after a fully read request and a fully written response, never for upgrades; off with `CUTTLE_HTTP_KEEPALIVE=0`). Loopback HTTP **:8000** keeps Werkzeug's stock handler. Tests: `src/tests/runtime/test_tls_serving.py`, `test_keepalive_serving.py`.

**Dev-instance owner:** S1 shadow orchestration is `api.dev_instance` (parent side only — snapshots, allowlist env, owned child handle; never imports the Flask monolith) with the spawned child bootstrap in `src/scripts/cuttle_shadow_app.py` (dev-only composition, not an owned layer). Composition exception, narrow: alongside the `api.doctor` probe, the shadow bootstrap is the only other module permitted to import `web_chat_api`, and only inside the spawned child after deny guards — enforced by `REVERSE_IMPORT_ALLOWLIST` in `test_architecture_boundaries.py`. Runbook: [`development-instance-safety.md`](development-instance-safety.md). No generic `cuttle dev` command.

---

## Process and HTTP composition root

Mesh runs (Job Manager): `api.device_workers.admission` (pure resource fit, used inside the claim transaction), `isolation` (per-job memory scopes), `adapters/` (job types: `command`; app job types come from mesh packs), `runs` (plan → approved submit, decision form when nothing fits), `metrics` (per-machine, per-config performance history) and `run_watch` (run status on `api.job_watch` unit-watch records, one resume). Guide: [JOB_MANAGER.md](../guides/JOB_MANAGER.md).

Mesh packs: core mesh code names no application. `api.device_workers.packs`
loads optional app packs from `src/mesh_packs/<name>/` (`blender`, `comfyui`,
`unity`): programs, job types, interactive-app and service detection, routes and
CLI verbs. None is on by default; `device_workers.packs` in
`machine_settings.json` enables them, and the Host announces its list to workers
on register. Tests: `src/tests/mesh_packs/`.

Render completion media: `mesh_packs.blender.render_results` owns durable
batch-to-chat bindings and staging/reconciliation. Worker store completion and
batch-watch writes invoke it (Blender pack); `AuthDatabase.add_message_once` owns atomic chat
delivery receipts. Runbook: [render-result-attachments.md](../../.cuttle/docs/render-result-attachments.md).

`src/api/web_chat_api.py` owns the `Flask app`, HTML routes, chat-turn HTTP,
TLS bootstrap (certificate owner: `api.tls_cert`), and **registers**. Only the `try/except`
rows below are nonfatal (failure logged, boot continues); `auth_bp` and
`usage_live_bp` register unconditionally (a failure there is fatal):

| Blueprint / register | Package | Notes |
|---|---|---|
| `auth_bp` | `api.auth_api` | user identity, sessions, pairing, OAuth, guest |
| `usage_live_bp` | `api.usage_live` | live usage report API |
| `workers_bp` | `api.device_workers.routes` | mesh coordinator at `/api/workers` |
| `dashboards_bp` | `api.dashboards.routes` | dashboards catalog/service |
| `settings_bp` | `api.settings_routes` | `/api/settings/*`; validation/persistence/defaults/authorization owned there (video wallpaper prefs → `api.video_playlists`; wallpaper title/thumbnail proxy → `api.video_metadata`) |
| `projects_bp` | `api.project_routes` | transport; logic in `managers.project_manager` |
| `action_forms_bp` | `api.action_form_routes` | transport; logic in `api.action_forms` / `api.project_actions` |
| `git_bp` | `api.git_routes` | transport; behavior in `api.git_service` + git helpers |
| widgets, TTS, terminal, Electron, Android APK | `register_*_routes(app)` | `api.chat_widgets`, `api.chat_tts`, `api.web_terminal`, `api.desktop_electron`, `api.mobile_android_update` |

Zero `@app.route` entries for `/api/settings`, `/api/projects`,
`/api/git`, or `/api/action-form` remain on the root file —
their absence is completed extraction work to retain, not a gap.

**Reverse imports:** exactly one production module imports the entry module —
`api.doctor` (importability health probe: `try/except` import, no attribute
use, reports `chat_backend` ok/fail). The only other permitted importer is
`src/scripts/cuttle_shadow_app.py`: a dev-only spawned-child composition,
not an owned layer and never imported by one (`api.dev_instance` spawns it
as a subprocess; it imports the real app only after installing deny
guards). Both entries are enforced by
`src/tests/quality/test_architecture_boundaries.py` (`REVERSE_IMPORT_ALLOWLIST`,
AST scanner covering static and dynamic import forms; an allowlist entry
that stops resolving fails the test).
Plain comment/string mentions remain (e.g. `limiter.py`,
`chat_turn_persist.py`, `git_service.py` headers; process-guard regexes) —
those are not imports.

Daemon liveness is `GET /api/status`. `GET /api/health` is a heavier diagnostic (CLI probes) — do not confuse them.

---

## Chat turn (web)

```
User (web)
  → POST /api/chat (chat_endpoint)
  → normalize_chat_post (route-head validation), then auth
  → native /restart early-return (before sticky prefixing, pre-pass)
  → supervised control lane (terminal return on match)
  → starred/sticky prefix, then attachment vision pre-pass
  → api.chat_turn selection + context (TurnSelection / build_turn_context)
  → api.chat_coordinator.submit_agent_turn (sync) /
    submit_agent_stream_turn (SSE)
  → api.chat_turn_workflow lanes (harness, router-family, pipeline)
  → api.chat_turn_persist savers + api.chat_delivery tokens
  → SSE pump + action-form rewrite
```

**“Pipeline” today** names the active no-LLM fallback, not graphs:
`select_agent_turn` returns a `pipeline` selection for empty messages;
a nonempty unmatched message selects `plain_router`, whose abstain
(`None`) also falls back to the owned no-LLM outcome.
`pipeline_fallback_result()` (never `None`) is that fallback;
the sync pipeline lane runs `run_pipeline_sync_turn` itself while the stream
pipeline lane submits through the coordinator. Do not delete pipeline code by keyword.

**Unified saver policy (B1, integrated):** both pipeline savers route
through the shared `make_assistant_saver`, so cancellation/system rows
(`[CANCELLED]`, `ui == 'system'`) never become assistant history while
transport completion and user cancellation feedback are preserved
independently. Pinned by the updated
`test_oracle_pipeline_stream_cancelled_row_divergence` and
`test_chat_persistence_policy.py`. Do not reintroduce a lane-local persist-anything saver.

**Discord:** no inbound chat gateway; see [`extension-boundaries.md`](extension-boundaries.md).

**Discord channel read/post (keep; no gateway required):** `python -m api.discord_cli` (REST GET) and `discord.post` (REST POST via `api.discord_ops` / `project_actions`). Token from `<home>/.env` does not start a gateway. Per-project aliases: `{project}/.cuttle/actions/discord-post.yaml`. Arbitrary snowflakes cannot bypass the post allowlist.

**Live turn:** `api.chat_delivery` (turn tokens `current_turn` /
`is_stale_turn`, `try_begin`/`end`, `is_turn_cancelled`,
`cancel_current_turn`) + `api.chat_run_registry` (busy/cancel) +
`/api/chat-steer` / `/api/chat-cancel` (same turn machine, not generic
CRUD). A superseded run cannot persist, park, unlock, or re-route.

**Live status:** `api.chat_live_status` owns the process-lifetime
cross-device status store (get/set/clear/active ids, TTL eviction);
`web_chat_api` keeps thin wrappers that inject the delivery cancel
predicate at the composition root. Delivery, auth, run-registry, and
supervised orchestration import the service — never the Flask entry module.
Restart wipes the store (chats default idle until live-status confirms);
never move it into per-request objects.

**Status queues:** `api.chat_status` owns the legacy process-lifetime
session→transport-queue registry (`_QUEUES`) plus `emit_status`, which
fans one status line out to live publish + queue put and — inside
`turn_status_scope` — redirects legacy session-keyed emitters into the
producer's actual turn queue. Emit requires an explicit cancel predicate
and publish callback per call. Turn-scoped producer fanout is separate:
`chat_turn_workflow.run_agent_stream_turn` creates the `TurnStatusQueue`,
the worker publishes/finishes/finalizes and enqueues `("done", result)`
inside the scope, and the skeleton drains events into semantic yields;
the route only frames/adapts those yields into SSE. A subscriber that
detaches before done does not release the running worker (skeleton
`finally`). `api.chat_status_phases` is a leaf formatter taking an
injected `emit_fn`, never importing the entry module.

**Metadata shapers + chat cwd:** `api.chat_metadata` owns the
message/badge shaping service (`muse_model_label`,
`usage_meta_from_assistant_result`, `user_badge_metadata` — no module
state, no Flask routes, no persistence writes, no delivery
orchestration). It is not pure: per-agent session stores and starred
defaults are read through lazy leaf imports (module header).
`managers.project_manager` owns `default_chat_cwd(pm, root)` with
explicit inputs plus `REPO_ROOT`. `web_chat_api` keeps thin aliases.
`internal_http` is loopback-HTTP-only.

**Turn envelope + selection:** `api.chat_turn` owns the transport-neutral
turn seam — `TurnRequest`/`normalize_chat_post` (route-head validation),
`TurnSelection`/`classify_selection` (restart → harness → router with
injected matchers), `split_db_session_id`, `build_turn_context`. The
`/api/chat` route and `process_message_with_bot` delegate to it.
`process_message_with_bot` is the compat entry for `/api/sessions/send`.

**Turn workflow:** `api.chat_turn_workflow` owns lane orchestration —
`run_agent_sync_turn` (harness + router-family sync lanes),
`run_pipeline_sync_turn` (leftover-pipeline sync lane with stale/cancel
no-persist), `run_agent_stream_turn` (stream lane with live publish/clear),
`finalize_stream_result` (stream completion tail: save → notify → park →
release), `build_pipeline_body`, `busy_response_body`,
`is_turn_superseded`. Deps are narrow callables plus the `chat_delivery`
service; Flask serialize/SSE transport stays in the route.
`api.agent_harness.runners` owns all `run_*_web_command` entries.

**History:** `api.auth_db` SQLite (`<home>/db/`, gitignored). Pairing store for **users** is separate from **worker** enroll.
`api.chat_attention` owns persisted reply/read watermarks, manual unread and
latest-question attention in that database. AuthDatabase updates attention in
the message transaction and auth routes expose revisioned snapshots/read
acknowledgments. `api.chat_attention` reads awaiting-input from
`api.action_form_state` — the host-owned, one-row-per-`(session, form)` lifecycle
index (message-scoped status/kind/restart id/generation) synced from the message
in the same write. `api.action_forms.reconcile_restart_forms` (triggered by the
`/api/flask/restart/status` poll every client already makes) terminalizes restart
cards whose restart is superseded or finished, so history/dots/spinners agree
across devices without client-side generation inference; messages GET exposes the
snapshot as `action_forms`. `api.chat_followups` owns shared queue transactions/revisions
and retryable take receipts; AuthDatabase injects its private connection.
Activity SSE is a wake signal; snapshots and periodic recovery supply truth.


---

## Agent activity and storage

`api.agent_events` owns durable step capture, compressed payloads, private Git
snapshot refs and retention. `query_tracker` / `query_events` enqueue capture;
adapters own native tool and patch shapes. `api.edit_attribution` retains its
public interface and uses the same database for content-proven commit trailers.
`api.storage.service` owns the database policy registry and validated settings;
`settings_routes` transports owner-only reads and updates. The inspector pages
headers and lazily loads detail; `CuttleAgentFeed` owns pure row merging/filtering,
with its page as transport/DOM composition. Runbook:
[agent-events.md](../../.cuttle_global/docs/agent-events.md).

## Agent subsystem

| Piece | Location |
|---|---|
| Catalog / adapters | `src/api/agent_harness/agents/*` |
| Kernel | `src/api/agent_harness/kernel.py` |
| Router | `src/api/agent_router/` |
| CLI wrappers | `src/scripts/utilities/*_cli_tool.py` |
| Muse follow-up receipts | `src/api/agent_harness/steer_delivery.py` — turn-local acceptance/echo reconciliation; `muse_serve_turn.py` owns MSP transport, late-send rejection and receipt event recognition. Unconfirmed input gets a visible resend notice, never an automatic rerun. Tests: `test_muse_steer_delivery.py`. |
| Live work tree / agent-owned processes | `src/api/jobs/processes.py` attributes OS processes by the run marker in their environment (`CUTTLE_CHAT_SESSION_ID`, stamped by `core.agent_cli_env`), so re-parented `nohup`/`setsid` work stays owned (flagged detached); pure `build_forest` + identity-checked `end_process`. `src/api/jobs/work_tree.py` is a read model over the live owners (agent_events runs, background waits, chat-bound watch jobs, chat_ops schedules, mesh, sub-agent links) — it stores and kills nothing. `src/api/jobs/unwatched.py` (Flask's chat-ops pump, every 15 s) adopts a detached root left with no watch once its chat's turn is over: one pid `job_watch` watch covering the root and its descendants (`also_pids`, extended while it runs), so the chat gets a card and one resume when the whole tree has exited (skips hand-offs, sub-agent runs, already-watched pids, and processes inside a systemd unit with a `watch-unit` watch, read from `/proc/<pid>/cgroup`). Consumers: Agent Feed Running now (`js/agent_events/feed_work*.js`), live-status `background` via `api.chat_live_extras` → `chat_background_work.js`, sessions list `background`. Tests: `src/tests/jobs/test_processes.py`, `test_work_tree.py`, `test_unwatched.py`, `agent_events/test_feed_work_js.py`, `e2e/test_chat_background_work.py`. |
| Detached background waits | `src/api/agent_harness/background_wait.py` — a Claude Code turn whose CLI still lists background tasks ends with its reply + a `job_watch` card while the run continues detached; later answers persist as new bubbles through the first bubble's saver (`chat_turn_persist` binds it), and `chat_coordinator` steers harness sends into the live run. Two phases: *waiting* (idle chat, card) and *working* (the adapter's activity lines flow through `status_sink()` into `chat_live_status` flagged `followup`; `working()`/`waiting()` switch), so the typing bubble shows a steer answer or task follow-up being produced even though the last turn already has a reply (`CuttleChatActivity.liveStatusIsFollowup`). The idle-wait budget (one per turn; shorter cap for sub-agent child turns, which never detach) is `background_budget.py`. A turn that neither detaches nor is capped does not wait at all: it ends at its reply and hands the work to `background_handoff.py`, so a finished reply is never held. Tests: `test_claude_background_detach.py`, `test_agent_steer.py`. |
| Codex thread writer ownership | `src/api/agent_harness/codex_thread_ownership.py` — process-local leases shared by app-server turns, exec/resume, context probes, and compaction; `test_codex_thread_ownership.py` + `test_codex_ownership_handoff.py`; process teardown stays in `scripts.utilities.agent_process` |
| Project commands/actions | `{project}/.cuttle/` + global `.cuttle_global/` |
| Brain / context compile | `src/api/cuttle_brain/` |

Execution is `api.agent_harness.runners` → `kernel.run_agent_web_command`; turn orchestration is `api.chat_turn_workflow`, persistence `api.chat_turn_persist`.

**Turn persistence:** `api.chat_turn_persist` owns `make_assistant_saver` (skip guards: supervised-owned rows, empty failures, `[CANCELLED]`, `ui == 'system'`, cancelled turns), `persist_user_turn` (badge/history/project merge), and `persist_auth_user_message`. All take explicit `db` + `request_data` (captured once at ingress) — no Flask reads inside. The entry wrappers only inject project/metadata/titler shapers. Stream-thread saves merge the captured body instead of an empty re-read.

**Chat agent identity:** user badges snapshot the sent selection; working badges
use the selected harness's `query_started.slash_command` (also retained by
`chat_live_status` for single/batch polling), with the latest real user's frozen
badge as the pre-query fallback. `CuttleChatAgentModel.turnSlashFromMessages`
owns that choice. Working badges never read composer controls. Next-send agent
selection is session-owned (`AuthDatabase.composer_selection` + monotonic
revision; `chat_composer_selection` validates; `auth_api` exposes PUT
`/api/auth/sessions/<id>/composer` and includes the snapshot in GET messages).
User sends update it atomically with their row; steers, parent injections and
assistant fallbacks do not. The page serializes explicit selection writes,
rejects older/pending-write poll snapshots, and reconciles saved draft chips
through `CuttleChatComposer.draftWithSharedAgent`. Text drafts stay device-local.
Regression: `test_working_bubble_badge_chat_switch.py`,
`auth/test_chat_composer_selection.py`, and CI's isolated browser
`e2e/test_chat_badge_identity.py`.

**Application coordinator:** `api.chat_coordinator` is the
transport-neutral turn entry — `PreparedAgentTurn` (frozen plain data),
`AgentSelection` (`router_family` | `plain_router` | `harness` |
`mode_blocked` | `harness_empty_prompt` | `pipeline`),
`select_agent_turn` (one decision tree), `AgentTurnIO` (sync surface arms,
all required) / `StreamTurnIO` (stream surface arms),
`submit_agent_turn` / `submit_agent_stream_turn` (shared
claimed/unclaimed execution; pipeline fallback never `None`). Route agent
lanes submit claimed with precomputed selections; `process_message_with_bot`
(local prompts, `/api/sessions/send`) submits unclaimed with plain bodies
and a naked fallback. No-LLM control lanes, session resolve, SSE pump, and
`jsonify` stay ingress-side. Owners never read the Flask request;
`request_data` is captured once at the boundary and never mutated
(pinned by test).

**BYO-CLI boundary:** `api.agent_harness.installer`
(executable machinery: npm installs, remote-script download+execute,
PATH refresh) is deleted; the kernel missing-CLI path answers with
manifest guidance and never shells out. The 4 auto-install manifests
(antigravity, deepseek, opencode, claude) are guidance-only: install
recipes and auto flags removed, hints reworded to self-install.
Discovery, availability/version validation, invocation, capability
normalization, and `install_hint`/`missing_cli_hint` rendering
(frontend palette reads hints only) are unchanged.
**Project-adapter trust:** project drop-ins stay
opt-in (`CUTTLE_ALLOW_PROJECT_ADAPTERS`); manifest id/slash validated
before import (folder name canonical, hijack slashes rejected); each
external adapter loads once (mtime-keyed) as a uniquely-namespaced
package with no `sys.path` mutation; only relative sibling imports
resolve, on demand; bare absolute imports fail loudly; purge lifetime pinned.
Trust posture: opted-in project code is trusted unsandboxed, no sandbox claims.

---

## Workers mesh

Coordinator HTTP: `/api/workers/*` (`device_workers`). Store: gitignored SQLite via `CUTTLE_DEVICE_WORKERS_DB` / default path. First enrollment is **host-approved pairing** (`device_workers.enroll_approval`): an eligible peer (loopback, or LAN with `discovery.lan_access_enabled`) gets HTTP 202 with a code, the owner approves in Jobs → Devices, and the worker collects its token once with its pairing secret. Requests and tokens awaiting pickup persist in the same worker database across Flask restarts; approval and its staged token commit in one transaction. The working credential stays valid until secret-authenticated pickup atomically activates the replacement and consumes the handoff. Removal/revocation cancels outstanding pairings; explicit credential rotation or successful pickup invalidates other approved handoffs for the worker. Pending requests and uncollected approvals each retain their ten-minute TTL. LAN IP alone never mints a credential, and re-enroll never echoes an existing one. Runtime routes require a token bound to the server-side worker id — there is no loopback exemption; the daemon's local loop gets its own token in-process (`ensure_local_worker_token`). Shared worker secrets are unsupported; every runtime credential is device-bound.

---

## AuthZ

`api.http_authz` (owner / session / UI operator). `api.auth_api` sessions, OAuth, guest. Worker tokens in `device_workers.auth`. Action forms HMAC in `project_actions`.

---

## Settings

HTTP is extracted: `settings_bp` (`api.settings_routes`, url prefix
`/api`) owns validation/persistence/defaults/authorization; app defaults
live in `src/managers/settings_manager.py`; `managers.settings_storage` owns
locked atomic persistence. `<home>/config/settings.json` owns server preferences,
`<home>/config/machine_settings.json` owns `device_workers`/`discovery`, and
`<home>/config/ui_state.json` owns `ui_layout`/`shell_workspaces`.
`schema_version: 1` marks the storage schema, independently of the release SemVer.
No `/api/settings` routes live on the Flask root.

`api.chat_preferences` owns shared/per-agent chat prompt preferences and
final-response processor configuration. The harness kernel applies prompts to
each normal execution (including resumes). `api.response_postprocessing` runs
the opt-in `response_postprocessing` experimental pass via restricted
`background_helpers` before claimed sync/stream persistence and delivery;
`chat_coordinator` also applies it to unclaimed compatibility turns; the supervised orchestrator applies it to the terminal answer it persists.
Its executor chain is stored in `response_postprocessing.chain`, independently
of Background helpers preferences; the shared helper engine and picker provide
API/CLI capabilities. `api.agent_harness.reasoning_reply` (kernel) puts each chat turn's reasoning (all adapters' `TextActivityLog` thinking, nested sub-agents excluded) in the reply as one leading `<think>` block, and serves the running turn's reasoning so far as live-status `thinking` (`live_thinking`, merged by `api.chat_live_extras`). `chat_live_thinking.js` owns the collapsed "Thinking" disclosure in the live bubble, above the activity animation (guard: `src/tests/e2e/test_chat_live_thinking.py`; do not fold it into the status line). `chat_messages.js` owns the append layout (original
reply in a collapsed disclosure with its reasoning nested inside, labelled processed text after) and copy text. `settings_chat_preferences.js` owns the General/Agents editors. Behavior and
settings contracts: [Chat prompts](../../.cuttle/docs/chat-prompts.md).

**Direct model APIs:** `api.model_providers` owns validated provider manifests,
account-scoped discovery, shared raw models.dev metadata, capability provenance,
and operation-specific adapters under `<provider>/`. It executes typed
text/vision, speech, image generation, transcription, and structured Jev decisions.
`api.media_generate` is the agent CLI for speech and image files and owns
artifact storage and sharing. `api.background_helpers` owns global/task executor preferences, explicit fallback
chains, deadlines and CLI concurrency. It selects API adapters or restricted
agent helper contracts, never the chat dispatcher. `api.completion_providers`
preserves legacy API preferences/resolution; `api.llm_complete` owns cleaned
text and delegates configured background tasks to the shared execution owner. Discovery runs through owner-only settings routes; completion
calls never refresh remote catalogs. `api.model_pricing` derives pricing/context
indexes from the shared metadata feed. The model picker controller is
`web/js/settings/settings_background_helpers.js`; Voice orchestration is
`settings_voice_providers.js`, sharing `settings_model_picker.js`. Background and
narrator effort preferences are stored per provider/model. `tts_providers` is a
settings compatibility/cost facade, with no vendor transport. Contract:
`src/api/model_providers/ADDING_A_PROVIDER.md`; agent CLI:
`.cuttle/docs/model-providers.md`.

**Realtime voice (experimental):** `api.voice_realtime` owns OpenAI Realtime
session configuration and owner-only ephemeral credential issuance, mounted
under the existing voice API as `/api/voice-stt/realtime/session`.
`chat_voice_realtime.js` owns the WebRTC/audio/data-channel lifetime;
`chat_voice.js` composes its overlay callbacks and selected-agent handoff using
the existing chat submit/steer/queue capabilities. `voice_realtime` defaults
off. No alternative chat execution route is introduced. Runbook:
`.cuttle/docs/experimental-features.md`.

**GPT-Live voice (experimental):** `api.voice_live` owns durable session,
transcript and delegation receipts; `model_providers.openai.live` owns the SDK
transport. Delegation uses the existing authenticated chat submission surface,
steering and follow-up owners. `shell_voice.js` owns voice across disposable
Space/chat iframes; `chat_voice_live.js` owns Live protocol and `chat_voice.js`
its presenter. `chat_session_usage.js` merges persisted agent metadata and
voice ledger records for all chat usage displays. `FlagSpec` compatibility
metadata gates conflicting experiments atomically. Android's `LiveVoiceAudio`
streams duplex PCM through the same session owner for LAN HTTP WebViews.

**Local model preference:** retired with the old `RuntimeConfig`
(`bot_config.json` / `runtime_config.json`). `core.local_llm.resolve_local_model`
reads `OLLAMA_MODEL`, then Settings `completion_models.local` (owned by
`api.completion_providers`), then a default. Leftover `runtime_config.json` /
`src/bot_config.json` files on old installs are ignored.

GitHub App credentials and verified commit identity belong to `api.github_app`.
`settings_routes` owns the Account settings HTTP surface; Cuttle Git commits
consume the shared identity through `git_service.stage_and_commit` and
`scripts.utilities.git_pending_changes`. See `.cuttle/docs/github-app.md`.
Runtime/model preferences remain separate from SettingsManager's scoped stores;
these stores are not merged. Browser `localStorage` is still device-specific;
saved server UI state is still install-wide, not newly account-scoped.

---

## Persistence

All runtime state lives in the per-user Cuttle home, owned by
`core.runtime_paths.cuttle_home()` (`CUTTLE_HOME` overrides): `db/`, `config/`,
`sessions/`, `brain/`, `agent_events/`, `supervised_tasks/`, `cache/`, `output/`,
`logs/`, `secrets/`, `personal/`, and `.env`. The install tree is code only and is
never written, so a read-only `Program Files` or AppImage install works. The
daemon moves an older checkout's state there on cold start (`core.runtime_data`)
and refuses to start if it cannot; Flask refuses to boot beside unmigrated state.
Install-local harness packs belong in `<home>/personal/agents/`. Details:
[`cuttle-home.md`](cuttle-home.md).

---

## Frontend

Vanilla JS: `src/web/js/shell/app_shell.js` (shell), `src/web/js/chat/chat_page.js` (chat). No bundler. Electron loads the same app, preferred HTTP `:8000` with HTTPS `:8080` fallback (`resolveUiBaseUrl` in `electron/main.js`).

**Chat frontend ownership:** `chat_page.js` is the page orchestrator — it
owns DOM, transport URLs, timer handles, and persistence effects.
Decisions/state and bounded transport/controller effects have explicit owners (loaded before the page;
owners never touch page globals — capabilities arrive as explicit
arguments or injected host interfaces):

| Owner | Owns | Page keeps (effects) |
|---|---|---|
| `chat_turn_guard.js` (`CuttleTurnGuard`) | turn/staleness generation tokens plus the paint gate (`canPaintHere`) and the SSE session-adopt gate (`shouldAdoptStreamSession`) (pure) | bump/capture call sites, session/paint snapshots |
| `chat_stop_state.js` (`CuttleStopState`) | stop/cancel flags + abort classification (pure) | notices, transport abort, dispatch |
| `chat_followup_queue.js` (`CuttleFollowupQueue`) | per-session queue state, revision/edit generation, take/reconcile and conflict rebase (pure); `createController(host)` owns the follow-up execution + steering lifecycle (queue-state registry, edit state machine, enqueue/pause/resume/take/drain/steer transitions) — every effect injected by the page | drain timer handle, revisioned transport (PUT/take/steer fetch), durable outbox prefs, queue render + edit UI, session identity/turn gates |
| `chat_mutations.js` (`CuttleChatMutations`) | captured session/resource/navigation lifetimes and serialized mutation chains | model/effort/project requests and guarded paint |
| `chat_attention.js` (`CuttleChatAttention`) | revisioned server attention snapshots, optimistic reads/manual unread, durable retry intent (injected prefs/transport) | history/title/Spaces paint and read acknowledgments |
| `shared/session_prefs.js` (`CuttleSessionPrefs`) | atomic per-session/per-field device preferences, read-only legacy fallback and tombstones (injected storage) | storage events, drafts and optimistic mutation records |
| `shared/activity_broker.js` (`CuttleActivityBroker`) | coalesced full-session reads, SSE wake/reconnect and snapshot publication (injected transport/timers) | one shell instance, frame fan-out and existing heartbeat recovery |
| `chat_subagent_fleet.js` (`CuttleChatSubagentFleet`) | experimental fleet-card markup for child chats and for chats a turn messaged through chat-ops (pure; outcome/summary from `api.subagents.fleet` / `api.chat_ops.cards`); `ChildStatusSink` persists coalesced, turn-guarded live status in the child SQLite row | mounting, click → open chat, live polling and history hydration |
| `chat_subagent_launchers.js` (`CuttleChatSubagentLaunchers`) | launcher rows on bubbles (child chats under a reply, the parent on a child's user bubble): list normalization, launcher markup (fleet cards via the pure `CuttleChatSubagentFleet`), the shared fleet agent chip, in-place mounting that keeps unchanged cards and focus across polls, and the live list placed once each (`placeLive`: the owning saved bubble, else the in-progress typing bubble of the card's own turn; the rest is shown as fleet rows by the pinned background card, `chat_background_work.js`); `create({win, escapeHtmlInline, parseChatHandleToken, avatarHtml, chipCategoryClass})` | chat-handle parsing, avatars, slash chip styling, click → open chat |
| `chat_pending_result.js` (`CuttleChatPendingResult`) | SSE event classification, the SSE per-event effect plan (paint gating + final-event selection, `planStreamEvent`) and final-result shaping (`shapeStreamFinalResult`), turn finalize disposition (which branch a finished turn takes: not-here / cancelled / system-notice / busy-queue / wait-sync / assistant / error), pending-result waiter, history-recovery match, exactly-once sync classification, stale-heal, send-failure recovery (pure decisions; async flows take transport/paint/clock as `deps`); 4C recovery controller (`createRecoveryController(host)`, one per chat root) owning the detached-completion watch + cancel registry, the parked-result / history-recovery adapters, and post-restart recovery guard state — every effect (transport/paint/clock/chirp) injected by the page | fetch/paint/clock, session-adopt guards, timers, busy lock |
| `chat_stream.js` (`CuttleChatStream`) | SSE byte transport: `readEvents(body, {holdMs, readTimeoutMs, signal?, onEvents})` owns the native reader, one retained read promise across timeout observations, read timers, TextDecoder + LF-double-newline framing + JSON decode, reader cancel on hold detach/abort, and lock release on terminal/eof/error | fetch request, HTTP status/content-type/JSON fallback, DOM paint, sawProgress accumulation, turn/Stop/busy ownership, pending recovery, debug messages (event classification + per-event effect plan → `chat_pending_result`, session-adopt gate → `chat_turn_guard`) |
| `chat_stream_transport.js` (`CuttleChatStreamTransport`) | stream/status transport decisions: the status-poll pre-fetch gate + post-fetch tick plan (`planStatusPollStart`/`planStatusPollLive`) with `{lastStatus, stagnantTicks}` bookkeeping and cadences, the connecting-watchdog decisions (`watchdogWantsLive`, `planWatchdogAfterLive`, `planWatchdogProbe`, stall messages), pool-stall target resolution (`poolStallHttpTarget`, never guesses an unrelated port), and the typing-status update decision (`planTypingStatusUpdate`) — pure (no DOM/fetch/timers) | status-poll/watchdog timers, live-status fetch, DOM paint/scroll, navigation, recovery effects, voice hook; chat_stream stays the only SSE decoder |
| `pending_changes_panel.js` (`CuttlePendingChangesPanel`) | standalone periodic scans and explicit panel refresh/actions; embedded panes use existing shell per-project polling hub | `app_shell.js` owns periodic shared scans; page project reconciliation reports path through `reportProjectToShell`; no duplicate embedded interval |
| `chat_generation.js` (`CuttleChatGeneration`) | busy-lock `{loading, localSessionId, seq}` + token-scoped release, sync cadence, detached-poll classes, session-open flags, the send PREPARE decision (`prepareSend`: control-lane classification + sticky/slash meta + pending typing badge as one pure record), the send SUBMIT decision (`planSubmit`: outbound request body + origin binding + SSE-vs-JSON / control-lane-JSON-only transport policy; `classifySubmitFailure`: abort / control-recover / retry-JSON fallback); one sync-claim state `{inFlight, startedAt, seq}` through `createSyncState`, `claimSync`, `isSyncCurrent`, `finishSync` | timers, transport, voice, running-flag paint |
| `chat_voice.js` (`CuttleChatVoice`) + `chat_voice_segments.js` (pure phrase bubbles) + `chat_voice_stars.js` (overlay canvas) + `chat_voice_narrator.js` (narration pacing + `/api/voice-narrator` transport) + `chat_voice_recorder.js` (pure pause detector + phrase upload to `/api/voice-stt`; audio from the Android app's `NativeMic` bridge when present, else browser MediaRecorder on secure origins) | voice-mode state, overlay DOM, Web Speech recognition (pauses restart listening; only a mic tap or hold-release sends), removable phrase bubbles kept across screen lock, talking while the agent works (sends steer the live turn, else queue; a reply that lands mid-speech waits), mic permission, spoken-reply sequencing incl. replies pending after the overlay closes; experimental `voice_narrator` acknowledgment + progress/heartbeat lines (server owner `api.voice_narrator`; narration never speaks over the user or the final reply); experimental `voice_server_stt` chime-free recording engine (server owner `api.voice_stt`) | `create(host)` capabilities: compose/send/steer/queue, last assistant bubble, TTS speech/playback from `CuttleChatTts` (shared with bubble speaker buttons); generation start/end + status hooks; voice `submit` is a thin caller of the shared `processMessage` turn interface (chat_generation busy-lock) — same lifecycle as text chat, no second execution path |
| `chat_messages.js` (`CuttleChatMessages`) | records/windowing, display dispatch as pure functions; server message reordering over explicit transcript/live nodes (`reorderMessageNode`) preserves control exchanges after live activity | transcript DOM paint, sync/poll, session restore, streaming orchestration, leaf renderers |
| `chat_action_forms.js` (`CuttleChatActionForms`) | pure card model/watch interpretation (`isExplicitActionFormCancelOption`, `actionFormHasSideEffect`, `isWatchFormAction`, `cardWatchBind`, `normalizeWatchBars` formatting transforms, restart-link helpers) plus card HTML/render planning (`renderActionFormCardHtml`, `renderWatchBarsHtml`, job-agnostic `renderWatchGridHtml` — no render target, no DOM) | card DOM/button/watch wiring moved to `chat_action_cards` (`CuttleChatActionCards`, plan C2 done), never into this pure module |
| `chat_markdown.js` | markdown/block composition (pure) | page render orchestration |
| `chat_media.js` (`CuttleChatMedia`) | media thumb HTML + poster fallback + audio play chips, the shared lightbox (gallery, fit/actual/zoom/pan/pinch, audio player, sidecar captions via `/api/shared-media/meta`, download) and the image Copy/Save menu, with all their state; pure helpers (`mediaKindFromUrl`, `isSafeMediaSrc`, `mediaDownloadUrl`, …) on the namespace, `create({win, escapeHtmlInline, clamp, hostTeardownSignal})` → per-frame controller. The lightbox mounts on the host (shell) document; host listeners ride `hostTeardownSignal` | one `create` + `bind()` in init, `window.CuttleMediaThumbFallback` export, `formatMessage` calls `buildMediaThumbHtml` |
| `chat_tts.js` (`CuttleChatTts`) | chat TTS prefs (`/api/settings/chat-tts`), the bubble speaker button (`/api/chat/tts`, per-bubble cache, play/stop), the spoken Transcript layout, and the one shared audio channel for bubble speakers, voice replies and narration clips (plus its playback level); `create({win, fetch, toast, speakTextFor, normalizeUsage})` | `loadPrefs()` at boot, `window.chatPageSpeakMessage` export, message text extraction; voice mode receives `speechForMessage`/`playSpeech`/`playAudio`/`stop`/`playbackLevel` as host capabilities |
| `chat_transcript_nav.js` (`CuttleChatTranscriptNav`) | where the reader is in the transcript: follow-latest scrolling (sticky pin measured on user scroll, programmatic-scroll holds, deep-link autoscroll suppression), the numbered message-nav rail with per-session pins (`chat_message_pins_v1`), jump-to-bottom and its unseen/error glow, jump-to-message, `?msg=N` deep links that page older history in, and message refs (`CH-…-N` ⇄ index, share URLs); `create({win, storage, …})` with getters for session/history/attention state | session identity, the history window (`loadOlderChatMessages`), attention state, message copy/speak text; `window.chatPageJumpTo*` and `window._e2eChat` map onto the controller |
| `chat_slash.js` (`CuttleChatSlash.SLASH_COMMANDS`) | client slash registry incl. control commands | palette UI, dispatch |
| `chat_activate.js` (`CuttleChatActivate`) | four container-scoped activation helpers with injected `deps`: `activateVegaEmbeds`, `attachCodeCopyButtons`, `highlightCodeBlocks`, `wireTerminalInputs` — **not** an action-card mount controller | page `activateEnhancements` orchestration (non-card helpers), re-arm timers; card effects moved to `chat_action_cards` |
| `chat_action_cards.js` (`CuttleChatActionCards`) | card-effects controller: `mountCards(root, host)` validates an explicit chat root plus required host capabilities (throws otherwise) and composes one instance per root; card mount/submission/dismissal, lock/progress DOM effects, watch/restart loops, choice storage, adoption and linked-restart recovery; one explicit lifetime record per mount (signal-bound listeners, abortable fetches, cancellable waits, token-guarded continuations), one root-scoped observer plus dispose/destroy lifecycle (moves within root preserved, removal equals explicit disposal, re-mount installs a fresh lifetime); restart scans scoped to the owning root, discord followup coalesced through one controller-owned in-flight write per logical followup with the storage ack recorded only after confirmed server persistence (coalescing holds within the controller lifetime only; cross-reload delivery stays ambiguous — no durable pre-request claim, server-side idempotency separately owned) | send lanes, history panel, composer, message transport, session/project/auth context (all arrive as explicit host capabilities incl. deferred storage triple; never page scope) |
| `supervised_control.js` (`CuttleSupervised`) | supervised activity-card presentation model (pure phase/jump labels, activity state, disclosure/live-indicator/copy-strip markup, control-lane classification) plus `createController(host)`, one per chat root: canonical-bubble upsert + content decision, disclosure/typed-control wiring, control-lane dispatch, jump notification + ack store, off-screen task indicator and canonical-bubble observer — all state (jump ack, observer, last task, in-flight control/dispatch keys) owned here | thin delegating call sites, DOM/transport/session effects injected via host (`win`, `formatMessage`, `stripLegacyAgentChrome`, `activateEnhancements`, `currentSession`/`sessionIdsEqual`/`toAuthDbSessionId`, `fetch`, `toast`, `copyTextToClipboard`, `addUserMessage`, `autoScroll`, `processMessage`) |
| `chat_usage_live.js` (`CuttleUsageLive`) | `render(text, format)` is pure; `createBroker(host)` owns coalesced fetch + refresh timers via `host`, but `start(format)` reads `root.document`/`window` directly (`MutationObserver`, scroll/visibility/resize listeners, `innerHTML` paint) and caches the broker on `host.__cuttleUsageLiveBroker` — the page does not own its scheduler | `usage_live_bp` API (`api.usage_live`) |
| `chat_session.js` (`CuttleChatSession`) | the **only writer** of session identity (`open`/`adopt`/`create`; readers use `current()`/`navSeq()`), plus `createLifecycle`/`createLoader`/`createSessionBoot` (loadChatSession, createNewChat, bootRestoreSession, adoptChatSessionId, saveChatSession) — pure state machine + injected `host` | session-identity call sites, transport/paint, `_loadSessionSeq` navigation semantics via the owner |
| `chat_history_panel.js` (`CuttleChatHistoryPanel`) over pure `chat_history_view.js` / `chat_history_archive.js`, view options in `chat_history_display.js` (`CuttleChatHistoryDisplay`) | persisted project collapse prefs, parent groups collapsed on each panel open, per-open toggles and reveal counts, grouped or Recent-first repaint, row/menu/rename/delete modals; pure grouping/nesting/search-rank algorithms and markup live in the view/archive modules; the cog popover owns layout, row dividers and row-chip prefs | history DOM host, project grouping call sites, search/filter state |
| `chat_agent_controls.js` (`CuttleChatAgentControls`) over pure `chat_agent_model.js` | model/effort palette loaders + builders, persistence/seed/gate decisions, label/repaint/badge enrichment, send-identity, capability and starred-default families for all six providers (Cursor, Muse, Hermes, OpenCode, Codex, Claude); pure decisions in `chat_agent_model` | palette integration call sites, composer chip rendering; `/api/<id>/{models,model,effort}` contract unchanged |
| `chat_slash_palette.js` (`CuttleChatSlashPalette`) over pure `chat_slash.js` | slash-menu DOM, keyboard, filtering effects and lifecycle (applySlashSelectionInner, renderSlashMenu/Chips, dismiss state) | composer dispatch, sticky/slash chip send path |
| `chat_context_gauge.js` (`CuttleChatContextGauge`) | context-gauge token counting, thresholds and bar paint, popover, Compact (busy orbit on the ring; running → saved `context-compact` timeline notice) | gauge mount call site, `_agentContextStatus` reads, `notice` capability |
| `chat_thread_model.js` (`CuttleChatThreadModel`) + `chat_threads.js` (`CuttleChatThreads`) | **reply threads** — steers, a turn's later follow-up bubbles and finished sub-agent children fold under the turn's bubble (keyed by `turn_id`; steered user rows carry it since `api.agent_harness.steer` / `background_wait.steer_detached`): pure grouping/counts/preview in the model; the controller tags rows (never moves them — `CH-…-N` stays DOM order), mounts the "N replies" bar + sub-agent replies inside the root bubble, keeps open threads open, unread dot + preview, `cuttle:reveal` for nav/find; flag `chat_reply_threads` (default on). `create({doc, win, container, sessionId, storage, escapeHtml, renderHandleLink, avatarHtml, isFollowingLatest, revealTop})` | `addMessageToUI` stamps `data-turn-id`; one `create` + `start` + `syncFlag` call site |
| `chat_timeline_notice.js` (`CuttleChatTimelineNotice`) | **timeline notices** — every one-line "something happened" row (project / worktree / checkout, Stopped, model change, context compacted): typed spec `{type,label,detail,state}`, markup, in-place update, running → done/error, durable persist (`metadata.timeline_notice`, row pinned to the chat it was shown in), legacy-text parse for older rows. Vocabulary: [`chat-inline-surfaces.md`](chat-inline-surfaces.md) | `addSystemMessage(spec, opts)` thin wrapper + history `role=system` call site |
| `chat_project.js` (`CuttleChatProject`) + `chat_worktrees.js` (`CuttleChatWorktrees`) + `chat_chip_config.js` (`CuttleChipConfig`) | chat project binding (cwd, pending changes, git push menu via `CuttleGitPushReport`), worktree badge, project/branch chip config | page project reconciliation + shell report; git push transport |
| `chat_composer.js` / `chat_attachments.js` / `chat_prompt_history.js` | composer drafts + shared-agent selection, pending attachments, prompt history/enhance | composer DOM, send path, upload transport |
| `chat_voice_clip.js` (`CuttleChatVoiceClip`) | composer mic button (flag `composer_voice_clip`): one recording at a time through `CuttleChatVoiceRecorder.openSource()` (pause/resume), the recording bar (live waveform, timer, pause / discard / stop, Retry after a failed upload), the finished file (length cap from `/api/voice-stt/status` → `clip.max_clip_ms`), and the voice-clip look of a staged chip (play + duration); pure phase machine + formatting exported for node tests; `create({win, recorder, text, config, fetch, upload, toast, composers})` | pending-attachment list, `/api/upload` transport, chip removal (reported to `attachmentRemoved()`), send (`finishForSend()` is asked first so Send stops and sends a clip being recorded); live words (`chat_voice_clip_text.js`); a clip not marked `transcribed` is transcribed by the server in the attachment pre-pass (`vision_prepass.transcribe_audio` → `api.voice_stt`) |
| `chat_quote_clips.js` (`CuttleChatQuoteClips`) | **quote clips** (flag `chat_quote_clips`): the toolbar above selected transcript text (Agree / Disagree / Explain / Investigate / Do this / Reply), the Reply panel, and the removable clip cards above the composer text (click one to edit its reply in the same panel), kept per chat (`cuttle.quoteClips.<sid>`) until sent; pure clip model (canned replies, quote cap, `composeBody`: each clip is a Markdown blockquote + its reply ahead of the typed text, typed slash commands stay first, `placeToolbar`) exported for node tests; `create({doc, win, container, composers, sessionId, storage, onChange})` | the send path (asks `source(input)` for the composed text, `clear()` with the composer), session switch (`render()`), composer resize; clips are plain message text — no server contract |
| `chat_voice_clip_text.js` (`CuttleChatVoiceClipText`) | the words of a voice clip in the composer: one editable text block per clip (pure `write` / `applyEdit` / `remove` over `{start,end,tail}` ranges, `createDraft(textarea)` binds them to a text box), and the live-text session of a recording — `server` engine (pause-cut phrases through `CuttleChatVoiceRecorder.createTextQueue` → `/api/voice-stt/transcribe` with `purpose=clip`) or `browser` engine (Web Speech recognizer, interim words) | recording and the bar (`chat_voice_clip.js`); provider choice (`api.voice_stt.settings`, Settings → Voice → Speech to text, client `CuttleSettingsVoiceStt`) |
| `chat_composer_lock.js` (`CuttleChatComposerLock`) | default composer lock for sub-agent child chats (`parent_session_id` / `origin: subagent`) and supervised chats (`supervised_by`, handed over by `chat_supervision` from its existing poll): pure reason/lock decisions, per-chat device-local unlock list (`localStorage`, synced across panes), `inert` input parts (text, agent + project chips, attach/enhance/send; Stop and the context gauge stay live), centered lock badge, chat-menu Unlock/Lock item, send guard for composer-sourced sends (form resumes with explicit text still send) | identity/session hand-offs, menu call site, `sendMessage` guard call |
| `chat_session_menu.js` (`CuttleChatSessionMenu`) | per-chat overflow menu shared by the header ☰ dropdown and history-row menus: pure `itemsHtml` (item order, labels, archive/sub-agent/terminal rules), the header dropdown open/close/outside-click/Escape lifecycle, the Terminal item's `/api/terminal/status` probe; other owners add items via `extraItems` (git push, supervise, composer lock) | fact snapshot (`facts(sid)`), `window.chatPage*` item handlers, history panel row menu mounting |
| `chat_export.js` (`CuttleChatExport`) | "Export" action: signed-in chats download the server Markdown (`/api/auth/sessions/<id>/export`); local chats render pure `transcriptMarkdown` (authors, timestamps, filename) from the `chatSessions` store | message decoding (`format`: opts, legacy chrome strip, slash chips, assistant name), session title/display id |
| `chat_stream_transport.js` (`CuttleChatStreamTransport`) | pure status-poll pre/post gate, connecting-watchdog decisions, pool-stall target resolution, typing-status update (no DOM/fetch/timers); `chat_stream` stays the only SSE decoder | status-poll/watchdog timers, live-status fetch, DOM paint |

`chat_usage.js` (`CuttleChatUsage`) owns pure per-turn usage normalization,
cache convention interpretation and footer markup. The page delegates rendering;
`chat_messages` passes saved harness metadata for legacy usage conventions.

Pure today: `chat_action_forms` model/watch interpretation + card HTML planning,
`chat_messages`/`chat_markdown` planning, turn/stop/queue/generation
decisions. Effects live in `chat_activate` helpers, the
`chat_action_cards` controller, `chat_usage_live.start`, the generation owner's
per-send `createSendActivity` (injected activity effects and reply placement),
the messages owner's explicit-node ordering helper, and the page —
do not describe all frontend modules as pure.

**Experimental feature UI:** `api.experimental` owns rollout flags, and Settings
→ Experimental renders only generic flag controls. Feature workflows own their
surfaces: Achievements uses `/achievements_page.html` (page blueprint in
`api.achievements.routes`, `achievements_page.js` presentation), registered as a
stashed App in the shell. New features generally start experimental; surface
selection and exceptions are documented in `.cuttle/docs/experimental-features.md`.

**Agent review (experimental):** `api.agent_review` owns per-hunk Keep / Undo
of agent edits for every surface. `hunks` is pure (no Cuttle imports);
`service` owns the persistent review state (`<home>/agent_review/`), folding
user edits into baselines, and the Undo file writes; `routes` / `__main__` are
transport. Inputs are hooks, not polling: `agent_harness.kernel` (turn
start/finish over the `agent_events` snapshot trees) and
`agent_harness.activity` (native edits, step snapshots). Surfaces (IDE,
Pending Changes, diff modal, chat) read `/api/agent-review/*` and never keep
their own copy. In the IDE, `CuttleIdeReview` (controller) over
`CuttleIdeReviewModel` (pure) owns the stream, Keep/Undo and review bar;
`ide_editor.js` `setReview` renders hunks; `ide_page.js` only wires it. The
Git surfaces share `CuttleAgentReview` (`js/git/agent_review_client.js`):
the Pending Changes strip and diff modal call it for badges, Keep/Undo and the
commit guard (policy setting via `settings_routes` → `agent_review.service`). Runbook: `.cuttle/docs/experimental-features.md` (Agent review).

**IDE (experimental):** `api.ide.service` owns workspace resolution (registered
projects/checkouts via the Git allowlist), path confinement, atomic etag-checked
writes, search/replace and committed content; `api.ide.routes` is owner-only
transport. The page `ide_page.js` composes `src/web/js/ide/` owners (pure
`ide_model`, Monaco/textarea `ide_editor`, explorer, search, quick input,
terminal over `api.web_terminal` with a project `cwd`, and `ide_chat`, which hosts
the real chat page — AI edits go through that chat's send path, never a new
execution lane). Source Control reuses `CuttlePendingChangesPanel`; the shared
`CuttleDiffModal` offers **Editor** for text files while the flag is on.
Runbook: `.cuttle/docs/experimental-features.md` (IDE App).

**Secret vault (experimental):** `api.secret_vault` owns secret metadata,
approvals and delivery. `core/` is host-independent (backends: keyring and
command presets; delivery: env, file, stdin and askpass; redaction), and
`service` is the Cuttle adapter (`<home>/secret_vault/`, values never stored
there). Chat `secret` / `secret_approval` form fields render through
`chat_secret_fields.js` and write straight to `/api/secret-vault/*`, never
into form answers. Apps → Secrets is `secrets_page.js` over the pure
`secrets_model.js`. Agent verbs: `python -m api.secret_vault`. Runbook:
`.cuttle/docs/experimental-features.md` (Secrets App).

**Orchestrator (experimental):** `api.orchestrator` owns playbooks (an ordered
org chart of tiers over agent-profile ids, grind/retry limits, supervisor
defaults) and chat bindings. `model` is pure and Cuttle-free; `service` adapts
it (profiles from `api.subagents.profiles`, `<home>/db/orchestrator.db`).
A bound chat's brief is appended to the Context Compiler's runtime block
(`service.brief_block`), so a harness switch keeps it. Profile and spawn pins
share `agent_harness.agent_models.check_agent_pin` (also used by Settings →
sub-agent defaults). Apps → Orchestrator / Agents are `orchestrator_page.js` /
`agent_profiles_page.js` over the pure `orchestrator_model.js`. Agent verbs:
`python -m api.orchestrator`; `/orchestrate` ships in
`.cuttle_global/features/orchestrator/`. Runbook:
`.cuttle/docs/experimental-features.md` (Orchestrator and Agents Apps).

**Execution nodes (experimental):** `api.exec_nodes` runs a chat's agent CLI on
a paired machine. The kernel's one seam is `service.adapter_for_turn`; the turn
rides a targeted `agent_turn` job on the `api.device_workers` mesh (pairing,
bearer and liveness stay there) and comes back through relay routes nested in
the workers blueprint. Host-owned state in `<home>/db/exec_nodes.db`; the node
keeps none. Guide: [`EXECUTION_NODES.md`](../guides/EXECUTION_NODES.md).

**Gizmos (experimental):** live UI objects outside chat bubbles (widgets stay
inside bubbles). `api.gizmos` owns types (`catalog`), normalized vendor plan
usage (`usage`, reused from `api.agent_usage` fetchers), validation/placement
(`service`), and an install-wide SQLite store with a revision counter
(`store`); scoped composer Tasks use `gizmos.tasks` + `tasks_model`, with
auth-owned existing task rows and transactional attribution logs; `gizmos.routes` is owner-only transport and `python -m api.gizmos`
the agent verbs. `gizmos_model.js` (`CuttleGizmos`) is pure model/markup shared
by the shell, the Gizmos App, and the pop-out page; `gizmos_shell.js` owns dock
containers (title bar, leftmost blade bar, float layer), drag-to-redock, the
detail popover, and polling. Electron main owns pop-out windows; the shell
sends the wanted id set through `gizmo-popouts-sync`. Runbook:
`.cuttle_global/docs/gizmos.md`.

**Tasks App (not flag-gated):** Apps → Tasks manages every Tasks list a user
owns. Writes stay in `api.gizmos.tasks` (links via `linked_sessions` on the
same auth-owned row, delete, `expected_revision` guard); `api.gizmos.tasks_manager`
is the read model (all lists + chat names, orchestration-family suggestions via
deferred `api.subagents.store` / `api.chat_ops.store` reads). Client:
`js/tasks/tasks_model.js` (`CuttleTasksModel`, pure tree/list/history logic) +
`tasks_page.js` (controller) on the shared Orchestrator page skin. Tests:
`tests/gizmos/test_tasks_app*.py`, `e2e/test_tasks_app.py`. Notes:
`.cuttle/docs/tasks-app.md`.

**Supervision App (flag `chat_supervision`):** Apps → Supervision lists every
supervision in force and edits the install-wide defaults a new one starts from.
Owner stays `api.chat_ops`: `defaults` (pure `normalize`; `settings.json` →
`supervision_defaults`), `service.supervisions`, `display_care` (System care →
display). Precedence: per-supervision value → playbook → defaults → built-in.
Client: `js/supervision/supervision_model.js` (`CuttleSupervisionApp`, pure,
on `CuttleChatSupervisionModel`'s option lists) + `supervision_page.js` on the
shared Orchestrator page skin. Tests: `tests/chat_ops/test_supervision_*.py`,
`test_display_care.py`, `e2e/test_supervision_app.py`. Notes:
`.cuttle/docs/supervision-app.md`.

**Media App (not flag-gated):** Apps → Media browses every image/video/audio shared in
the user's chats (uploads and agent replies), newest first, with type / source /
chat / project / date filters, sort, grouping and tile sizes; clicking opens the
chat lightbox over the whole shown list. Read-only index over chat history in
`api.media_library` (no store of its own; expired `/output/shared` copies stay
listed as expired). Client `js/media_library/` (pure model + controller) reuses
`CuttleChatMedia` thumbs/lightbox through its `galleryFor` dep. Shipped without an
experimental flag: a read-only view over existing data with no new effects.

**Error pages:** `src/web/error_page.html` is one self-contained page (inline
CSS/JS and logo) for every client. Flask (`api.error_pages`, installed beside
`http_compression`) renders it for document/iframe loads only; API, fetch and
asset callers keep Flask's normal error responses. When Cuttle cannot be reached,
Electron (`did-fail-load` → `errorPageUrl`) and Android (`MainActivity.showErrorPage`;
the vite build copies the page into the APK) load it locally with query params.
Tests: `tests/runtime/test_error_pages.py`, `e2e/test_error_page.py`.

**Chat VFX:** `api.chat_vfx` owns validated transient confetti/toast events and
session-scoped SQLite delivery (`python -m api.chat_vfx`); `chat_vfx.routes`
owns authenticated HTTP transport. `chat_vfx.js` owns the renderer and a
polling controller with injected session/transport/timer capabilities;
`chat_page.js` composes its page lifetime. The achievement presenter delegates
confetti to this renderer, while keeping durable unlock/ack delivery separate.
VFX is independent of experimental flags. Runbook: `.cuttle_global/docs/chat-vfx.md`.

**Completion notifications (experimental):** `completion_notifications.js` owns
the browser-local completion broker, permission/privacy controls, and delivery
deduplication. The shell shares one broker with its panes; `chat_page.js` reports
turn lifecycle events and `chat_action_cards.js` reports newly observed watch
terminal transitions through an injected callback. General settings owns the
permission workflow; Experimental owns only the rollout flag. No background
push service is added. Runbook: `.cuttle/docs/completion-notifications.md`.

**Spaces:** `src/web/js/spaces/` (`CuttleSpaces.*`: state, groups, order,
activity, drop); the shell UI controller is `shell/shell_spaces.js`
(`CuttleShellSpaces`) — tab strip, drag/drop, group menus; the shell owns the
singleton, DOM, frames, and persistence effects.

**Shell frontend ownership (Phase 5):** `app_shell.js` composes these owners
(loaded before it):

| Owner | Owns | Shell keeps |
|---|---|---|
| `shell/shell_panes.js` (`CuttleShellPanes`) | pane lifecycle: frame creation, navigation/back-stack, history, teardown, cross-pane hubs (5B) | pane maps (`columnState`, `paneSessionByColumn`), layout persistence |
| `shell/shell_spaces.js` (`CuttleShellSpaces`) over `spaces/*` | Spaces tab-strip UI, drag/drop, group menus (5C) | singleton, frame fan-out, persistence |
| `shell/shell_rail.js` (`CuttleShellRail`) | rail customization, apps list, edit mode, jobs/mesh chip split (5E), per-viewport collapse controls and restoration | `getAppsList` global delegate, pane-mount re-apply; layout leaves serialize `railCollapsed` for independent Space/workspace restore |
| `shell/shell_electron.js` (`CuttleShellElectron`) | Electron titlebar chrome, zoom HUD + per-frame zoom binder (5F) | zoom postMessage forwarding, space-menu hide scheduling |
| `shell/shell_updates.js` (`CuttleShellUpdates`) over `shell/desktop_update_policy.js` (`updatePlan`, pure) and `api.updates` | the Cuttle updates modal: channel snapshot (`/api/settings/updates`), titlebar Update button, pick → confirm → apply (release download, checkout fast-forward via `/api/workers/self-update`, packaged shell), restart prompt; opened by `cuttle-open-updates` postMessage | nothing (`shell_electron` reports desktop config / mesh rev / asar offer) |
| `shell/shell_mobile.js` | mobile-client detection, LAN APK update rail/modal, SSH approval modal (5F) | shared click handler, account-panel sync, frame-retry spine |

**Pane tree (not yet separated):** `snapshotLayoutTree` serializes the
layout from the live DOM while reading shell maps (`columnState`,
`lastChatByColumn`, `pageWithPaneSession`); `flattenLayoutLeaves` is
nearby in `app_shell.js`. There is no standalone pure pane-tree module —
E1 kept this boundary after task-local review and real layout fences; E2 was skipped without a demonstrated extraction benefit. Pane *lifecycle*
(5B) is owned by `shell/shell_panes.js`; the layout tree (5A) stays with the
shell as recorded above.

Streaming lifecycle fixes belong in the lifecycle/state owners plus
page adapters/tests — not in unrelated page regions. Deferred, still
page-side by design: message-sync/history timer mechanics, the
session-adopt call site (decision owned by
`chat_turn_guard.shouldAdoptStreamSession`), running-flag store/paint.
Byte framing/reader cleanup belongs to `chat_stream`; sync
claim/replacement/release belongs to `chat_generation`; status-poll /
watchdog / pool-stall / typing-status decisions belong to
`chat_stream_transport`.

---

## Navigability baseline (current regions, state, gates)

Recorded pre-move at the A1 baseline (`4845233c`) and maintained
since, so later slices can compare working context against that commit.
Identifiers below are current guidance, not an untouched snapshot —
card render/effects, config path, and stream fixes have since moved to
their owners, while pane layout and page-side sync/transport effects
remain where they were. Nothing here is a proposed interface.

The monolith refactor that follows records its own measured starting point
in [`monolith-baseline.md`](monolith-baseline.md). Its per-slice destinations
and gates are in [`monolith-refactor-plan.md`](monolith-refactor-plan.md).

| Task | Regions / symbols | Mutable state + interfaces touched | Tests |
|---|---|---|---|
| Action-card render | page `formatMessage` + `actionFormBlocks` placeholder array + narrow `renderActionFormCard` adapter (pre-rendered preview, explicit session/esc in; all in `chat_page.js`); card HTML/render planning `CuttleChatActionForms.renderActionFormCardHtml` (`chat_action_forms.js`, pure no-DOM); page `activateEnhancements` (non-card helpers only) + narrow adapters (`dismissOpenInteractiveCards`, `runningWatchJobIds`, `formAwaitingSessionIdFromCard`, cross-pane listener) delegating to the card-effects controller; card mount/submission/dismissal, lock/progress DOM, watch/restart loops, choice storage, adoption and linked-restart recovery in `CuttleChatActionCards.mountCards` (`chat_action_cards.js`, one instance per chat root, explicit host capabilities); backend `rewrite_action_forms`, `merge_qa_resume_specs` (`action_forms.py`), `prepare_assistant_text_for_actions` (`project_actions.py`) | card lock/selection attrs, watch timers, HMAC-signed persisted specs, one-writer answer bubble (`sendMessage` only) | `test_chat_action_forms.py`, `test_action_forms.py`, `test_action_form_routes.py`, `test_chat_action_card_render.py` (Node render battery, 16), `test_chat_action_cards.py` (Node controller contract, 3), `e2e/test_chat_action_card_render.py` (isolated browser, 3), `e2e/test_chat_action_cards_controller.py` (isolated browser, 7), `e2e/test_chat_action_card_effects.py` (23 lifecycle/submission/delivery cases) |
| History sync / recovery | page timers `messageSyncTimer`, `startMessageSync`, `stopMessageSync`, `scheduleNextMessageSync`, `syncSessionMessagesFromServer` (all in `chat_page.js`); `recoverChatResult`, `recoverChatResultWithRetries`, per-message sync classification (`chat_pending_result.js`); generation tokens `createGenerationState`/`beginGeneration`/`endGeneration` and sync claim transitions `createSyncState`/`claimSync`/`isSyncCurrent`/`finishSync` (`chat_generation.js`); byte reads `CuttleChatStream.readEvents` (`chat_stream.js`); backend `finalize_stream_result` (`chat_turn_workflow.py`), `make_assistant_saver` skip guards (`chat_turn_persist.py`), `current_turn`/`is_stale_turn`/`is_turn_cancelled` (`chat_delivery.py`) | busy lock, one sync-claim state (replacement invalidates old finishers), existing page navigation sequence (A→B→A fence), sync cursor/timers, turn tokens, pending-result store, assistant-row skip guards; saver takes explicit `db` + captured `request_data` | `test_chat_turn_persist.py`, `test_chat_turn_workflow.py`, `test_chat_coordinator_acceptance.py`, P5-E/P5-F oracles, `test_stop_refresh_live_status.py`, `test_chat_stream.py`, `test_chat_generation.py`, `e2e/test_chat_stream_reader.py`, `e2e/test_chat_sync_lifetime.py`, `e2e/test_shadow_chat_stop_resend.py` |
| Pane layout | `snapshotLayoutTree`, `flattenLayoutLeaves`, `pageWithPaneSession`; shell maps `columnState`, `lastChatByColumn`; `CuttleSpaces.*` (`src/web/js/spaces/`); backend `_shell_panes_snapshot`, `GET/POST /api/shell/panes`, `.../panes/<n>/messages` (all in `web_chat_api.py`); agent read `python -m api.panes_cli` | `columnState`, `lastChatByColumn`, saved-layout shape (restore-compatible); leaf/group normalization mixed with DOM reads | `test_shell_panes.py`, `test_shell_workspaces.py`, `test_pane_space_drag.py`, `test_panes_cli.py`; isolated `e2e/test_app_shell_layout.py` (6: nested restore/flex, real close, pointer focus, Spaces/reload and v1 compatibility; shell layout restoration remains covered by that suite) |
| Pending-change polling | `reconcileChatProject` → `reportProjectToShell` (`chat_page.js`); `CuttlePendingChangesPanel.create` (`pending_changes_panel.js`); existing `pollPendingChangesHub` / `refreshPendingChangesPath` (`app_shell.js`) | shell column→project map, per-path in-flight coalescing; standalone-only panel interval; explicit refresh messages retained | `e2e/test_pending_changes_polling.py`, `e2e/test_shared_diff_modal.py`; opt-in `e2e/test_chat_cost_profile.py` |
| Config | HTTP `settings_routes.py` (`settings_bp`); defaults and persistence `get_settings_manager()` (`settings_manager.py`); path conventions `core/runtime_paths.py` | one settings store (the old `RuntimeConfig` model-preference file is retired) | `test_settings_routes.py`, `test_runtime_paths.py` |

---

## CLI / automation

Shared tray and in-app toast delivery lives in `api.ui_notify`; `web_chat_api`
composes the toast routes and the daemon consumes the tray queue. It has no
forge-worker dependency.

Git push diagnostics: `.cuttle/scripts/git-hooks/pre-push` owns project policy;
`core.git_push_diagnostics` owns per-commit/SQLite inspection and redacted reports;
`core.prepush_tests` owns the test gate the hook runs after the secret scan
(branch tier, release-check stamps; failure themes in `ci-failure-patterns.md`);
`api.git_routes` composes HTTP responses; `CuttleGitPushReport` owns the shared
report popup and delegates explicit commit-file views to `CuttleDiffModal`.


Canonical: `python -m api.*` (`.cuttle_global/docs/agent-ops-cli.md`). Global actions: `.cuttle_global/actions/*.yaml`. POSIX launchers: `.cuttle/scripts/*.sh` + `.cuttle_global/scripts/*.sh` (headless systemd Host: `.cuttle/scripts/cuttle-service.sh`, guide `docs/guides/HEADLESS_SERVER.md`). Windows `.bat`/`.ps1` still present for mixed hosts.

---

## Naming notes

“Pipeline” still names the active no-LLM fallback: do not delete it by keyword.
Discord REST read/post does **not** use a gateway process. Extension map:
[`extension-boundaries.md`](extension-boundaries.md).

---

### Cuttle Development

Before making non-trivial changes, read:
- `docs/architecture/ARCHITECTURE_PRINCIPLES.md`
- `docs/architecture/repository-map.md`

For harnesses, integrations, surfaces, or agent operations, also read:
- `docs/architecture/extension-boundaries.md`

---

## Important invariants

- Never kill Flask from an agent it hosts; use daemon `/restart`.
- Action-form recovery: HMAC on persisted specs (`action_forms` / `project_actions`).
- Electron sandbox: no automatic `--no-sandbox`.

Linux CLI resource limits are owned by `api.agent_harness.resource_scope`,
attached through `scripts.utilities.agent_process.attach_to_chat_run`.
This optional machine-local policy is disabled by default. Configuration and
platform support: [Agent resource limits](../../.cuttle/docs/agent-resource-limits.md).

### Pending Changes batch commits

`js/git/pending_changes_panel.js` owns Shift-hover **Batch Commits** in both
collapsed and expanded strips. `/api/git/suggest-commit-message` with `batch: true`
uses `api.commit_batch` to resolve selections and validate a version-1
`{commits: [{message, files}]}` partition from the configured `commits` helper.
Every selected whole file must occur exactly once. The panel submits groups
sequentially to the existing `/api/git/commit` owner and stops on failure,
reporting partial success; it never pushes. Tests: `git/test_commit_batch.py`
and `e2e/test_pending_changes_narrow.py`. Removing the batch branch/controller
leaves ordinary commit naming, Git execution and saved settings intact.
