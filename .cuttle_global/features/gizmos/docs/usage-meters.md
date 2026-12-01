# Gizmos (experimental)

**Widgets** render inside an agent's chat bubble (charts, forms). **Gizmos**
live outside the transcript, in the shell: docked on the Electron title bar or
the blade bar, floating over every Space, or popped out as an always-on-top
desktop window. They persist install-wide and stay put across chats.

Usage meters and install-wide docks are gated by the `gizmos` experimental
flag (default off). Tasks are established chat functionality and remain
available through their scoped Gizmos API/CLI when this flag is off.

The first type is **`usage_meter`**: plan budget left for one agent (Codex,
Claude Code, Cursor, Antigravity) plus when the tightest window resets, or when a
blocked account unblocks. **OpenRouter** is a prepaid dollar balance rather
than a plan window, so it shows a credit-balance **readout** (no reset). It is
the same data as `/usage`, normalized, for the plan agents.

## Placement

| Dock | Where | Fallback |
|---|---|---|
| `titlebar` | Electron title bar, right side | blade bar in a browser |
| `rail` | leftmost blade bar, above the footer | — |
| `float` | over the shell, every Space; `x`/`y` are 0..1 viewport fractions | — |
| `popout` | always-on-top desktop window (one per gizmo) | `float` in a browser |

`order` sorts gizmos within `titlebar`/`rail`. Users drag gizmos between
docks, or click/right-click one for details, agent, move, refresh, notify,
remove. Apps → **Gizmos** creates and edits them without an agent.

## Agent ops CLI

```bash
PYTHONPATH=src .venv/bin/python -m api.gizmos types
PYTHONPATH=src .venv/bin/python -m api.gizmos list
PYTHONPATH=src .venv/bin/python -m api.gizmos create usage_meter --agent claude --dock titlebar
PYTHONPATH=src .venv/bin/python -m api.gizmos create usage_meter --agent codex --id codex-meter --dock float --x 0.8 --y 0.05
PYTHONPATH=src .venv/bin/python -m api.gizmos update codex-meter --show used --window weekly --title "Codex weekly"
PYTHONPATH=src .venv/bin/python -m api.gizmos update codex-meter --size micro
PYTHONPATH=src .venv/bin/python -m api.gizmos move codex-meter --dock popout
PYTHONPATH=src .venv/bin/python -m api.gizmos data codex-meter --refresh
PYTHONPATH=src .venv/bin/python -m api.gizmos usage codex
PYTHONPATH=src .venv/bin/python -m api.gizmos remove codex-meter
```

JSON out; exit `0` ok, `1` flag off, `2` invalid/not found. Writes bump a
store revision the shell polls every few seconds, so open windows update with
no restart and no chat message. Check `list` before creating a meter; do not
create a second meter for an agent that already has one unless asked (two
Claude meters with different `billing` views are a normal setup).

`usage_meter` config: `agent` (`codex` | `claude` | `cursor` | `antigravity` | `openrouter`),
`window` (`tightest` or a window id from `usage <agent>`, e.g. `five_hour`, `weekly`),
`show` (`remaining` | `used`), `metric` (`auto` | `amount` | `percent` — how the
meter reads out; `amount` is only meaningful for a provider that reports
dollars, otherwise it falls back to `percent`), `size` (`regular` | `micro` |
`pico` — footprint on the blade bar and float/pop-out: `regular` is the ring or
card, `micro` a slim label · value over a thin horizontal bar, `pico` a
two-letter tag and the bar only; the title bar pill ignores it),
`notify_on_unblock` (bool, default off), and `billing` for agents with an API
side (`claude`, `cursor`; `usage_meter` options list it as `agents[].billing`):

| `billing` | Claude shows | Cursor shows |
|---|---|---|
| `subscription` (default) | the plan windows | Total + Auto (the plan pool) |
| `api` | the API-credit row only (blocked once the monthly budget is spent) | the API pool (named models) only |
| `both` | plan windows plus the API-credit row | all three windows |
| `current` | whichever side the default billing uses right now: API when billing is API first, or while the fallback covers an exhausted subscription | the pool the default Cursor model spends: Auto/Composer → plan, a named model → API |

Cursor has no billing order to set (no "Bill first" row): both pools belong to
the Cursor plan, and a spent API pool never marks the account blocked because
Cursor keeps serving from bonus usage. A new agent gets the same views by
registering its provider with `usage.BillingSides(api_windows=…, current=…)`.

`current` follows the install default, not a chat's own Billing pin. The old
`api_credit: true` flag reads as `both`.

Claude's API row is the cost of API-billed Claude Code turns recorded by this
Cuttle installation in the local calendar month, not the organization's credit
balance or total Anthropic spend. With no monthly budget it shows dollars spent
without a percentage bar. With one (Settings → Agents → Billing) it shows a bar
and "$X left of $B" (or "over the budget"); the budget is whatever the user
configures, e.g. their Console balance, and only stops API turns when "Stop at
budget" is on. The detail panel links to the Claude Console billing
page for the actual balance and shows the last observed API credit signal:
unknown until an API turn succeeds or reports a low credit balance, then OK or
out of credit with a timestamp. This is a past observation, not a live balance;
the next successful API turn clears an out-of-credit signal. An unrelated API
error does not change it. Anthropic documents [usage and cost reports](https://platform.claude.com/docs/en/manage-claude/usage-cost-api),
but does not document a remaining prepaid balance endpoint.

```bash
PYTHONPATH=src .venv/bin/python -m api.gizmos create usage_meter --agent claude --billing api --id claude-api
```

Changing the agent keeps a default title in step; a custom title sticks.

Antigravity quota is per **model group** (Gemini, Claude and GPT, Argon), each
with its own weekly and 5-hour window (`gemini_models_5h`,
`claude_and_gpt_models_weekly`, … — list them with `usage antigravity`). The
account reads as blocked only when every group is spent; pin `--window` to the
group you actually run, since `tightest` picks the lowest across all groups.

### Notify when unblocked

The click panel has a **Notify when unblocked** button. Arming it queues a
tray + UI-toast notification the next time the shell sees that account go
from blocked to open, then disarms (one-shot). Agents use the same flag:

```bash
PYTHONPATH=src .venv/bin/python -m api.gizmos update codex-meter --notify-on-unblock
PYTHONPATH=src .venv/bin/python -m api.gizmos update codex-meter --no-notify-on-unblock
```

The shell must be open to observe the transition (same caveat as
completion notifications); the toast drains into every open Cuttle window,
phone browser included. Raw verbs: `python -m api.ui_notify send "…"`.
The panel is clamped inside the viewport (20 px bottom clearance for the
phone gesture bar) and scrolls when taller than the screen.

## REST (owner session)

- `GET /api/gizmos` → `{revision, gizmos, types}`
- `POST /api/gizmos` `{type, config, placement, title?, id?}`
- `GET|PATCH|DELETE /api/gizmos/<id>` (`PATCH` takes partial `title`/`config`/`placement`)
- `GET /api/gizmos/<id>/data[?refresh=1]` — live data (usage cached 60 s; forced refresh at most every 15 s)

## Extending

- New usage agent: `api.gizmos.usage.register_provider(agent, label, fetch)`
  where `fetch()` returns `{windows, blocked, plan, extras, error}` (see the
  module docstring). It shows up in every agent picker automatically.
  A provider whose headline is not a percent window (e.g. a dollar balance)
  may also return `readout: {label, value, value_label, used_value?,
  used_label?, pct?, tone?, note?}`: `value` is the shown headline (and
  `used_value` is that headline when config `show: used`), and the bar/ring
  appears only when `pct` is present. `windows` may be empty. See
  `normalize_openrouter`.
- New gizmo type: `register_type(GizmoType(...))` in `api/gizmos/catalog.py`
  plus a renderer branch in `src/web/js/gizmos/gizmos_model.js`.

## Interaction attribution

Every Tasks or usage-gizmo create/update/move/archive/delete writes a durable
log alongside the state change in the same SQLite transaction. Logs include
operation, timestamp, user, chat, agent, model, run/query id and before/after
state. Historical changes before this feature have no retroactive attribution.
Explicit agent inspection is logged too; background UI polling is excluded.

The harness supplies `CUTTLE_CHAT_SESSION_ID`, `CUTTLE_AGENT_ID`,
`CUTTLE_AGENT_MODEL`, `CUTTLE_AGENT_RUN_ID`, and `CUTTLE_AGENT_PROJECT_PATH` in
its child environment, isolated per turn (never process-global mutations).
Standalone invocations record the identity they have; missing identity remains
empty rather than guessing a chat or agent. Browser edits record the authenticated
user and originating chat. The Tasks History button shows recent attribution. Authenticated Tasks API agents may declare
`actor: {agent_id, model, run_id}` (or `X-Cuttle-Agent`, `X-Cuttle-Model`,
`X-Cuttle-Run` headers for authenticated agent reads); this is caller-reported
provenance, and cannot
override the authenticated user or validated `session_id`.

Inspect Tasks logs with `tasks history <id>`, and usage-gizmo logs with
`python -m api.gizmos history <id>` or `GET /api/gizmos/<id>/history` (owner only).
Usage-gizmo history survives removal. Tasks logs live in the auth database with
the scoped lists; usage logs live in `gizmos.db`, both under the Cuttle home.


## Shell environment

Examples run from the Cuttle repository root with the project venv. POSIX
examples set `PYTHONPATH=src` per invocation. For Windows PowerShell:

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m api.gizmos list
```
