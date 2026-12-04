# Agent ops CLIs (global)

Chat handles in the examples are fictional. Substitute handles from the current installation.

Cuttle’s product UI is the daemon + web/Electron chat. Separately, agents
need **stable shell verbs** for local ops (transcripts, workers, brain, Discord REST, …).

## Pattern

1. **Library first** — Python helpers in `src/api/` own semantics (share indices, auth DB).
2. **`python -m api.<module>`** — thin argparse front for agents (JSON out, clear exit codes).
3. **Runbook** — `.cuttle_global/docs/<topic>.md` teaches the CLI, not raw SQL / ad-hoc curl.
4. **Optional** — `.cuttle_global/actions/*.yaml` clickable forms (same verbs). Do **not** add a Cuttle-hosted MCP tool server for agents.

This is **not** a user-facing `cuttle.exe` product shell (still deferred). It is the
agent toolkit.

## Existing modules

| Domain | Module | Doc |
|---|---|---|
| Agent activity / database policies / host storage location | `python -m api.agent_events` / `python -m api.storage` (including `location`) | `agent-events.md`, [Cuttle home](../../docs/architecture/cuttle-home.md) |
| Agent review (Keep / Undo agent hunks) | `python -m api.agent_review` (list, show, keep, undo) | Cuttle `.cuttle/docs/experimental-features.md` |
| Chat handles / transcripts | `python -m api.chat_cli` | `chat-history.md` |
| Message / inspect / supervise an existing chat | `python -m api.chat_cli` (status, snapshot, send, stop, supervise, operations) | `chat-history.md` |
| Chat visual effects | `python -m api.chat_vfx` | `chat-vfx.md` |
| Model API provider catalogs | `python -m api.model_providers` (list, models, inspect) | Cuttle `.cuttle/docs/model-providers.md` |
| Generate speech or images | `python -m api.media_generate` (speech, image) | [Media generation](media-generation.md) |
| Background helper execution catalogs | `python -m api.background_helpers` (list, models, inspect; no inference) | Cuttle `.cuttle/docs/model-providers.md` |
| Experimental flags | `python -m api.experimental` (list, get, set, reset) | Cuttle `.cuttle/docs/experimental-features.md` |
| Execution nodes (experimental `exec_nodes`; which machine runs a chat's agent) | `python -m api.exec_nodes` (list, show, set, node) | `feature/exec_nodes/docs/execution-nodes.md` (loaded while enabled) |
| Secret vault (experimental `secret_vault`; use secrets without reading them) | `python -m api.secret_vault` (status, list, request, run) | `feature/secret_vault/docs/secret-vault.md` (loaded while enabled) |
| Tasks gizmos | `python -m api.gizmos tasks` | `gizmos.md` |
| Stage chat media (image / video / audio → `/output/shared/`) | `python -m api.shared_media` (stage, meta, purge) | `chat-media.md` |
| Media shared in chats | `python -m api.media_library list [--chat CH-…] [--kind image\|video\|audio] [--available] [--json]` | `chat-media.md` |
| Cuttle QA / promo accounts | `python -m api.fixture_accounts` | Cuttle project `.cuttle/docs/fixture-accounts.md` |
| Discord reads | `python -m api.discord_cli` | `discord.md` (posts stay on `discord.post`) |
| External service ops (action types) | `python -m api.service_ops list` | `commands-and-actions.md` |
| Live split panes | `python -m api.panes_cli` | `chat-history.md` |
| Device mesh / workers | `python -m api.device_workers.cli` | `cuttle-workers.md` |
| Context Compiler | `python -m api.cuttle_brain` | Brain / ADDING_AN_AGENT |
| Per-project knowledge graphs | `python -m api.knowledge_graph` (providers, status, where, index, update, query, explain, notes, note, enrich, export, sync) | `knowledge-graph.md` |
| Sub-agent child chats | `python -m api.subagents` | `subagents.md` |
| Git worktrees + a chat's active worktree (chip) | `python -m api.worktrees` (list, create, adopt, bind, show, move, root, remove, orphans, reconcile) | [Worktrees](#worktrees) below |
| Job watch bars | `python -m api.job_watch` | `action-forms.md` |
| Skip the wake for background work that keeps running | `python -m api.job_watch release --pid N \| --id ID \| --unit U \| --task T` | `headless-turns.md` |
| Unified Jobs ledger | `python -m api.jobs` (list, inflight, view, cancel, rerun, stats) | Jobs |
| Live work tree (chats, waits, schedules, the OS processes their agents own — detached included) | `python -m api.jobs work-tree` / `end-process PID --create-time T` | `agent-events.md` (Running now) |
| One chat's live processes (pid, command, age, detached; default this chat) | `python -m api.jobs processes [--chat CH-…]` | `agent-events.md` (Running now) |
| Dashboards / Model Benchmarks | `python -m api.dashboards` | `dashboards.md` |
| Jev judgments | `python -m api.jev` | `jev.md` |
| Shadow dev instance (implemented, Linux verified) | `PYTHONPATH=src .venv/bin/python -m api.dev_instance prepare --candidate .` then `PYTHONPATH=src .venv/bin/python -m api.dev_instance up --candidate . --port 0` (foreground; Ctrl+C stops only its owned child and deletes its snapshot; `prune` clears stale ones) | Cuttle project `docs/architecture/development-instance-safety.md` |
| Agent context fill / compact | `GET/POST /api/agent-context` | `agent-context.md` |

Cuttle-as-MCP-server (`run_cuttle_mcp.py`, Tools-page pack toggles, pipeline MCP toolsets for Ollama) is **retired**. Do not spawn it from Flask or Discord. New agent-facing capabilities go through this table.

## When adding a new agent-facing capability

- Ship or reuse a library API.
- Add `python -m` verbs (prefer `--json`).
- Point the matching `.cuttle_global/docs/` runbook + a short `.cuttle_global/rules/` line at the CLI.
- Do **not** make hand-rolled SQL or one-off `_tmp_*.py` the documented primary path.

## Invocation

From the Cuttle repo root with the **project venv** (not bare `python`):

```bash
PYTHONPATH=src .venv/bin/python -m api.chat_cli get CH-900003-99 --json
```

Put flags after the verb. `PYTHONPATH=src` resolves the package under `src/api`;
pytest configuration does not set the path for ordinary CLI invocations.

## Local planning and execution

For local coding use a configured llama.cpp backend or a guest CLI (`/hermes`,
`/cursor`, …). Cuttle-owned operations use `python -m api.*`, not a hosted MCP
server. Ollama remains an optional `/api/llm-request` backend; requests are
serialized per model. Do not rebuild retired pipeline-node tool loops around it.

## Shell environment

Examples run from the Cuttle repository root with the project venv. POSIX
examples set `PYTHONPATH=src` per invocation. For Windows PowerShell, set
the path and use the Windows interpreter; for example:

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m api.chat_cli get CH-900003-99 --json
```

Use PowerShell backticks for multiline continuation and single-quoted JSON
arguments; POSIX examples use backslashes for continuation.


## Worktrees

A chat's worktree chip is its `checkout_uid`, and the chat's turns run in that
checkout. A plain `git worktree add` is unregistered, so Cuttle cannot bind it
and the chip never moves. When the user asks to "create/use a worktree", use
the CLI. `--bind` and `--chat` default to your own chat
(`CUTTLE_CHAT_SESSION_ID`):

```bash
PYTHONPATH=src .venv/bin/python -m api.worktrees create --project-id N --branch dev/feature --bind
PYTHONPATH=src .venv/bin/python -m api.worktrees adopt /path/from/git-worktree-add --project-id N --bind
PYTHONPATH=src .venv/bin/python -m api.worktrees bind CHECKOUT_UID [--chat CH-…]
PYTHONPATH=src .venv/bin/python -m api.worktrees bind --local          # back to the primary checkout
PYTHONPATH=src .venv/bin/python -m api.worktrees show [--chat CH-…]
```

- The project id is on the chat (`show`). A checkout from another project is
  refused.
- The binding applies from the chat's **next** turn. In the current turn, keep
  working in the worktree path from the JSON output (`cd` / `git -C`).
- If you bind a chat that is neither yours nor one of your sub-agent chats, the
  bind still succeeds but returns a `warning` (also printed on stderr). Tell
  the user which chat you changed.
- The open chat's chip updates on its next message sync. A persisted
  `🌿 Worktree:` note records the change in that chat.

**Where worktrees go.** New worktrees land in `<root>/<repo-id>/<worktree-id>`.
The root is the project's own folder if one is set, else the global folder, else
`<home>/worktrees` (the system drive on most machines). A full checkout of a
large repository can take tens of GB, so the user picks the drive, not the agent:

```bash
PYTHONPATH=src .venv/bin/python -m api.worktrees root [--project-id N]              # show the active folder
PYTHONPATH=src .venv/bin/python -m api.worktrees root --project-id N --set /big/drive/worktrees
PYTHONPATH=src .venv/bin/python -m api.worktrees root --set /big/drive/worktrees    # global
PYTHONPATH=src .venv/bin/python -m api.worktrees root --project-id N --clear
PYTHONPATH=src .venv/bin/python -m api.worktrees move CHECKOUT_UID [--to DIR]       # default: to the active folder
```

- Set a folder only when the user named it. It is stored per machine in
  `settings.json` (`worktrees.project_roots`), never in a tracked `.cuttle/`.
  Users edit the same value in Projects → Locations (per project; empty = Cuttle
  default) and Settings → Agents → Worktrees (the Cuttle default).
- `move` keeps the checkout id, branch and uncommitted files (`git worktree
  move`), so bound chats follow. Stop agents working in the worktree first. A
  folder that is unusable on this machine is refused; nothing falls back to
  another drive.
- Changing a folder does not move existing worktrees; run `move` for each.
- **Free-space check.** `create` (and a `move` to another drive) is refused when
  the target drive would be left with less than the reserve (`worktrees.min_free_gb`,
  default 10 GB; 0 = off). The size is the tracked files of the base branch, an
  estimate. When refused, tell the user; do not pick another drive or lower the
  reserve yourself. The user sets the folders and the reserve in Settings →
  Agents → Worktrees.

## Projects registry

Use `PYTHONPATH=src .venv/bin/python -m api.projects_cli` from the Cuttle root:
`list`, `get <id>`, `check <absolute-path> …`, `register --name … --path …`,
`update <id> --json '{"paths":["/host/project","D:/project"]}'`, and
`remove <id> --confirm-name …`. Locations resolve in order on the Host, never the
viewing client. Removal preserves worktree files and chats. Details:
[Projects App](../../.cuttle/docs/projects-app.md).
