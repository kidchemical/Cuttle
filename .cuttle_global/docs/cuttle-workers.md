# Cuttle Workers (global — agent-agnostic)

LAN **device worker** mesh: host coordinates; machines claim allowlisted jobs.

Canonical design: `docs/guides/CUTTLE_WORKERS.md` (under the Cuttle install).
Install-local LAN / SSH / hostname notes: `<home>/personal/docs/cuttle-workers.md`.
Long or heavy work on another machine (Unity builds/tests, Blender renders or scripts, ComfyUI graphs,
ffmpeg, any program) → a **run** (`run-plan`, below): its card shows the exact command and each
machine's load, and the user picks where it runs. Programs need no registration: write a `command` job.
Do not start it over SSH instead. SSH (`remote-access.md`) only for interactive or quick look-around commands.

## When to use (intent)

Match this doc when the user (or a good batch candidate) involves:

- Multi-device / LAN workers / “use workers”
- File copy / staging across PCs
- Blender / render farm / frame sharding
- **Remote Client update** (checkout update + restart Cuttle on laptop from host)
- Shell recipes on a worker (`git_pull`, `git_status`, …)
- Mesh compute, capability ads, claim/lease jobs

**Not** this doc: same-machine supervision → `docs/guides/SUPERVISED_COORDINATOR.md` in the Cuttle install.
Running a chat's agent CLI on another machine → execution nodes (experimental `exec_nodes`; its runbook loads while the feature is on).

## Product rule

Teach **Cuttle**, not a sticky harness. Prefer platform verbs — not inventing per-CLI curl.

## Mesh self-serve (hard)

When device workers can do the work, **agents execute on the mesh** — do not hand the user
scripts, “open Documents and run X”, or Desktop scavenger hunts.

| Do on the mesh | Only ask the user when |
|---|---|
| `file_copy`, shell recipes, `workers.self-update`, blender jobs | No capable worker online |
| Place/repair Desktop `.lnk` (icon + target), fix shell folders | HITL modal only they can approve |
| Pull logs, git_pull, registry/desktop repairs via worker | Truly interactive UI (password prompt, etc.) |

Dumping `.cmd` / `.ps1` / `.vbs` onto the user’s Desktop as the primary deliverable is a
last resort. Prefer a real shortcut matching Host style (`python.exe` + args + `cuttle_logo.ico`).

## Client daemon (required for self-update)

Electron alone cannot safely pull+restart itself (same class of problem as killing Flask from inside Flask).

| Process | Role |
|---|---|
| **Host** `cuttle_daemon` | Flask + local worker; owns Flask restart |
| **Client** `cuttle_client_daemon` | Owns device-worker loop + **cuttle_self_update**; outlives Electron |
| Electron Client | UI only when client daemon is running (skips sidecar if daemon heartbeat is fresh) |

```powershell
# From the Cuttle repository root
.venv\Scripts\python.exe src\scripts\cuttle_client_daemon.py
```

Connect Electron Client to the host at least once first (writes `desktop-config.json`).
The daemon reads host, ports, endpoint and TLS pins from Electron's userData
(`%APPDATA%\cuttle-desktop`, `~/.config/cuttle-desktop[-client|-host]`) and keeps
its own worker credentials + `client-daemon-status.json` in
`%LOCALAPPDATA%\cuttle-desktop`. A daemon that cannot start records
`state: failed` and the reason in that status file — check it before
hand-starting a worker. Never start a worker from an SSH session: Windows
OpenSSH ends its processes when the session closes.

## Update channels (official vs host)

A source checkout with **Developer mode** on updates toward one of two channels
(`device_workers.update_source` sets the preferred one; Settings → 📦 Cuttle updates →
Preferred developer channel). Both are listed in the **Cuttle updates** modal that
Settings → Check for updates and the titlebar Update button open:

| Channel | Source | Mechanism |
|---|---|---|
| **OFFICIAL** | upstream git remote / published release | `git fetch` + `--ff-only` the configured upstream; packaged Clients use the GitHub release / host asar |
| **HOST** (Scenario B) | the paired Cuttle PC's working tree | host serves a self-contained `git bundle` of its branch (`/api/desktop/git[/bundle]`, pinned HTTPS); Client fast-forwards from it — **no forge push needed** |

- **Pick, then confirm.** The modal lists every channel (published release, GitHub
  branch, Host, packaged desktop shell) with its state. One available channel is
  preselected; with several, nothing is until the user picks. A checkout update always
  shows a review step (repository path, branch, incoming commits) before it runs, then
  asks before restarting. `desktop_update_policy.updatePlan` owns the channel decision;
  `shell/shell_updates.js` owns the modal and the `/api/workers/self-update` call
  (`defer_restart: true`). Programmatic `workers.self-update` is unchanged.
- A source-checkout Client defaulting to HOST follows the Host's working tree, so a
  dev can edit the Host and push to LAN Clients without a GitHub round-trip. Release
  installs never offer HOST (there is no checkout to serve) — `updateSource: release`.
- **Branch must match.** The updater fast-forwards the *current* branch. A Client on
  `main` while the Host is on `dev` can never fast-forward — it used to no-op silently.
  The heartbeat carries `git_branch`/`git_upstream`; Devices/titlebar flag
  `wrong_branch`, and `--source host` refuses with `wrong branch: on 'main', host serves 'dev'`.
  Switch the Client to the Host's branch to follow it.
- Self-updates report `advanced` + a `no-op` note; the UI surfaces "nothing to update"
  instead of a false success.

## Shell on workers

| Type | What |
|---|---|
| `command` | Agent-written program + args (Unity, Blender, ffmpeg, …), run in a **run** after the user's pick (below) |
| `shell` | Cuttle's named housekeeping recipes (`git_pull`, `git_status`, …) |
| `cuttle_self_update` | Detached fetch/fast-forward + restart Electron/daemon; prefer for Client updates |

A `command` job never runs without its run card: the card shows the exact command, and only
machines whose owner turned on `device_workers.agent_exec.enabled` (the execution-node switch)
take it. Interactive commands on another machine go through the
user's own OpenSSH (or Tailscale/Teleport/MeshCentral) → `remote-access.md`; access
control and approval live in that tool. Do **not** use SSH for enroll/claim or as a
substitute for `cuttle_self_update`.

### LAN-only SSH keys (explicit pairing, per-install identities)

Cuttle distributes **no shared trusted key**. Each installation owns its
keypair and every target authorizes exactly the peer keys its operator
installs — possession of one install's private key never implies access to
unrelated installations.

1. On each machine, generate its own identity (safe to re-run; never
   overwrites an existing keypair):
   - Windows: `.cuttle_global/scripts/install-cuttle-mesh-lan-key.ps1 -Generate`
   - Linux/macOS: `.cuttle_global/scripts/install-cuttle-mesh-lan-key.sh --generate`
2. Pair explicitly — on the TARGET, authorize the SOURCE's `.pub`
   (elevated on Windows; LAN CIDR + loopback `from=` restriction applied):
   - Windows: `install-cuttle-mesh-lan-key.ps1 -PubKeyFile <peer.pub> -Alias <name>`
   - Linux/macOS: `install-cuttle-mesh-lan-key.sh --pubkey <peer.pub> --alias <name>`
3. Add a `Host` entry for the target in this machine's `~/.ssh/config`
   (`IdentityFile` = this install's private key) and run plain `ssh <alias>`.

Document your LAN CIDR, key paths, and host aliases under
`<home>/personal/docs/cuttle-workers.md` — do not commit them to the tracked global doc.

Legacy note: early installs trusted one shared provisioned key. Cuttle no
longer ships or installs it, and pairing never purges existing
`authorized_keys` entries — removing a legacy entry is a deliberate manual
rotation on that machine, not a side effect of pairing.

**Queue TTL:** jobs get `expires_at` (defaults vary by type). Override with `ttl_seconds` / `expires_at` on submit.
**Requeue:** lease death requeues until `max_attempts`, except types listed in `device_workers.no_requeue_types`.

## Platform verbs

| Action | Purpose |
|---|---|
| `workers.list` / `plan` / `submit` / `status` / `wait` / `cancel` | Core mesh |
| `workers.shell` | Submit `type=shell` + `recipe` |
| `workers.self-update` | `cuttle_self_update` on `target` worker_id |
| `workers.blender-shard` | Frame shards — default **work_steal** chunks; `distribution=pinned` for equal pinned ranges; optional `chunk_size` / `batch_id` |
| `gap-fill` (CLI) | Scan batch output for missing durable frames → enqueue stealable jobs |
| `batch-watch` (CLI) | Write job_watch status with **overall + per-worker `bars`**; auto gap-fills when idle+incomplete |
| `run-plan` (CLI) / `workers.run` / `run-status` | Runs: approval form → queued batch with a host-owned live card and one resume (below) |
| `pause-submissions` / `resume-submissions` (CLI) | Refuse new mesh jobs while queued ones drain (agent turns unaffected); before a host upgrade or rollback |
| `drain-check` (CLI) | Fails unless submissions are paused and no mesh job is queued, running or still holds a reservation |

CLI: `.cuttle_global\scripts\workers-cli.ps1 <verb>` or `python -m api.device_workers.cli <verb>`.

### Long-job reliability (generic)

Mesh jobs no longer use a single wall-clock `subprocess.run(timeout=)`. Every long
type runs under **soft idle + hard absolute** timeouts:

| | Soft (idle) | Hard (absolute) | Progress mode |
|---|---|---|---|
| `blender_render` | 45m without a new durable frame | 24h safety net | `units` (frames on disk) |
| `shell` | off (0) | 4h | `alive` (process still running) |
| Override | `params.idle_timeout_seconds` | `params.hard_timeout_seconds` or raise via `timeout_seconds` | `params.progress_mode` |

Heartbeats may carry `progress` (`units_done` / `last_unit_id`). Lease renew still
happens on a timer so Cycles/Unity builds outlive the 10m claim lease.

**Partial durable progress:** if Blender is killed mid-chunk after some `frame_*`
files exist, the worker **shrinks** `frame_start`/`frame_end` to the first missing
contiguous span and **requeues** (attempt budget applies). `fail(retry=True)` now
honors `max_attempts` (same as lease reclaim) — no infinite loops.

**Gap-fill:** `python -m api.device_workers.cli gap-fill --batch-id …` (and
`batch-watch` when a batch finishes failed/incomplete) inventories missing frames
and enqueues stealable size-1 chunks. Idempotent `frame_NNNN` outputs make overlap safe.

**Chunk defaults:** `auto_chunk_size` targets ~8 chunks/worker, clamp **1–8** (not 4–24).
Explicit `--chunk-size` never silently re-expands. Soft max_chunks raised so long
ranges stay stealable.

Do **not** hardcode Cycles vs Eevee SPF tables — optional generic
`params.secs_per_unit_hint` can raise the hard cap when known. EWMA
`render_profile` remains observational until a later weighted planner.

**Devices list order:** host is always slot `#1`; peers get stable `#2+` by
`registered_at` (not `last_seen`). Heartbeats must not reshuffle the table.

**Stale process (version matches, code does not):** each worker advertises
`boot_git_rev` (rev loaded into the live claim loop) alongside disk
`cuttle_git_rev`. If they differ → `stale_process` + `needs_update` (⚠ / Update)
even when package version matches. The claim loop hot-reloads
`device_workers` modules when it detects disk moved ahead — do not ask the user
to restart; if reload is not enough, `workers.self-update` yourself.

### Work distribution (agent best practice)

**What the mesh already does (native):**

| Capability | Today |
|---|---|
| Default `distribution=work_steal` | Untargeted chunk queue; idle workers claim next |
| `distribution=pinned` | Equal frame ranges pinned per worker (legacy) |
| `auto_chunk_size(total, workers)` | ~8 chunks/worker, clamp **1–8** — not SPF-/engine-aware (pass `chunk_size` / `secs_per_unit_hint` when known) |
| Soft idle + hard timeout | Progress/alive based; see Long-job reliability |
| Partial shrink + gap-fill | Timeout/fail keeps durable frames; requeues missing / `gap-fill` |
| Worker pick order | Prefer remote + non-interactive + lower GPU load |
| EWMA `render_profile` | Recorded on success (sec/frame by engine) — **not yet** used to size chunks |
| `workers.plan` | Intent classification / advice — does **not** pick chunk size |
| Smart mid-job rebalance / throttle | **Not** implemented — claimed work stays sticky until done/fail/lease reclaim |

Version/git mismatch does **not** mark a worker offline (online = recent heartbeat only).

**Generic rule (any mesh job type):** size the stealable unit so a slow or sleeping worker cannot strand a large fraction of remaining work. Prefer many small queue items over few large ones when:

- peers differ a lot in throughput, or
- machines may lid-close / Modern Standby / drop heartbeat, or
- you may want to adapt who does what without canceling in-flight claims

Large sticky units are fine when units are short, peers are matched, and reclaim cost is high.

**Do not** try to “reshape” asymmetrical in-flight chunks mid-batch — cancel + requeue (or finish) is the only clean path. Design the initial unit size so steal handles imbalance.

**Blender / Cycles specifically:**

- Prefer `work_steal` over `pinned` for multi-GPU farms.
- Auto chunks are already steal-friendly (≤8). For very heavy frames, `--chunk-size 1` is still best.
- Fast Eevee / Workbench: auto 1–8 is usually fine.
- Pass `--chunk-size` / `secs_per_unit_hint` when unit cost is known; do not assume SPF profiles yet.
- Idempotent `frame_NNNN` outputs make small chunks + occasional overlap safe.
- Use `batch-watch` (auto gap-fill) or `gap-fill` after shard failures — do not babysit missing frames by hand.

```bash
# Cycles farm — steal-friendly
PYTHONPATH=src .venv/bin/python -m api.device_workers.cli blender-shard ... --distribution work_steal --chunk-size 1

# Fast preview — auto chunk OK
PYTHONPATH=src .venv/bin/python -m api.device_workers.cli blender-shard ... --distribution work_steal
```

### Runs (Job Manager)

Long GPU/CPU work an agent starts for a chat (ComfyUI graphs, Blender bakes, Unity build recipes, batches of
them) goes through a **run**, not a hand-written runner, poll loop or `watch-unit` glue. Design + status:
`docs/guides/JOB_MANAGER.md`.

1. Write a spec: `{"title", "resume_message", "ask_after_s", "jobs": [{"type", "label", "template", "params",
   "requirements": {"resources": {"ram_mb", "vram_mb", "service"}}}]}`. ComfyUI: `type: comfyui_prompt`,
   `params.prompt` = API-format graph. Declare what you know; Cuttle raises a reservation to the peak it
   measured on past runs of the same workload and says so in the form. A ComfyUI job only goes to a worker
   where ComfyUI is running, unless `params.start_recipe` can start it.
   Any program: `type: command`, `params: {"program": "unity", "args": ["-batchmode", "-quit", "-projectPath",
   "<path on that machine>", "-executeMethod", "Build.All"], "cwd": "<optional>"}`. `program` is a name
   (`unity`, `blender`, `ffmpeg`, `git`, `python`, `node`, `godot`, `dotnet`, `magick`, anything on PATH) or an
   absolute path; the worker finds it (Unity: the editor the project was saved with, `-logFile -` added).
   A build or project the worker lacks: `"inputs": [{"from_host": "<absolute path here>", "to": "<path there>"}]`
   copies it from this Host first and **replaces** `to` whole (one build at a time; never name a parent
   folder). A job with only `inputs` just stages. Never scp/SSH builds over. Which
   machines have what: `workers list` → `capabilities.programs`. Unity lanes (Play Mode, an Editor already on the
   project) are yours to judge from the tiles; Cuttle does not lock them.
2. `PYTHONPATH=src .venv/bin/python -m api.device_workers.cli run-plan --spec run.json` → paste its `card`
   verbatim (one tile per machine: status, RAM/VRAM, time to finish there; folded details) and end the turn.
   Never submit without the user's pick.
3. The pick runs `workers.run` and resumes you with `[action-result]` (a sentence + `run_id`). Post the
   run's live card: `run-status --run-id <id>` prints it under `card`; paste it verbatim. The host refreshes the card from
   heartbeats and resumes the chat **once** when every job has ended. Do not poll, sleep or re-check.
4. If nothing can place the run for `ask_after_s` (default 10 min), the chat is resumed with a form Cuttle
   built (move to a worker that fits, keep waiting, cancel): post it exactly as given and end the turn; its
   `workers.run-decide` pick is applied by Cuttle. Do not retarget, resubmit or cancel jobs yourself.
5. Results: `run-status --run-id <id>` (per-job errors, `oom`, outputs) or `workers.status` per job.

### Mesh progress bars (hard)

When emitting a watch card for a multi-worker mesh bake:

1. Use one overall `kind:primary` bar and one `kind:worker` bar per worker (distinct styling).
2. Prefer `batch-watch` so status JSON always carries `bars` (do not write overall-only):

```bash
PYTHONPATH=src .venv/bin/python -m api.device_workers.cli batch-watch --batch-id v16-cycles-1080p24 --id v16-cycles-1080p24
# optional loop: --loop --interval 60
```

3. Card `watch.url` must point at that status file (`/output/<id>-status.json`).
Details / schema → `action-forms.md` (Multi-bar progress).

### Benchmark: update a Client from host

1. Client: client daemon + Electron Client → online in `workers.list`.
2. Host (after push to git remote): `workers.self-update` `target=<client_worker_id>`.
3. Detached updater: `git fetch` + `git merge --ff-only --no-overwrite-ignore @{u}` → stop Electron → restart client daemon + Client.
4. Confirm with `workers.list` / `shell`+`git_rev_parse`.

Log: `%LOCALAPPDATA%\cuttle-desktop\client-self-update.log`

## Do not

- Make SSH the enroll/claim control plane
- Add a free-form shell job type to the mesh; use the user's SSH (`remote-access.md`)
- Expect Electron-only sidecar to self-update (use **client daemon**)
- Treat Capacitor mobile as a PC mesh worker (no Python claim loop / Blender / shell on phone). **Someday / low priority:** thin sensor+HITL edge only — see `CUTTLE_WORKERS.md` § W5.

## Shell environment

Examples run from the Cuttle repository root with the project venv. POSIX
examples set `PYTHONPATH=src` per invocation. For Windows PowerShell, set
the path and use the Windows interpreter; for example:

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m api.device_workers.cli list
```

Use PowerShell backticks for multiline continuation and single-quoted JSON
arguments; POSIX examples use backslashes for continuation.

## Update checkout and version contract

Self-update scripts require a clean tracking branch, fetch the remote, and merge
the configured upstream with `--ff-only` before stopping Client processes. They
refuse tracked edits, untracked files, detached HEAD, missing upstream, and local
commits/divergence. They recheck cleanliness after fetching. No automatic stash
or hard reset preserves work: the update stops and the operator must save or
reconcile it. Older updater revisions used a destructive reset; update those
scripts before relying on the refusal contract. Consult the Cuttle install's
`.cuttle/docs/cuttle-release.md` for the release procedure. SemVer bumps happen
only at release time; git revision mismatch and stale boot revision also cause
update badges without a bump.

Self-update refuses a dirty/untracked checkout, detached HEAD, missing upstream,
and local/diverged commits before stopping processes. Ignored personal files stay
in place; incoming tracked-file collisions are refused. Save/reconcile local work
explicitly before retrying. It does not stash, hard-reset or clean your checkout.
