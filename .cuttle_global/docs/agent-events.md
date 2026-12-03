# Agent events and database settings

New harness activity lives in `api.agent_events`: SQLite headers plus compressed,
content-addressed full payloads under `<home>/agent_events/`. Harness adapters
own vendor shapes; the event owner owns persistence, snapshots and retention.

- Query inspector: paged steps, lazy full payloads, Changes tab and unified / side
  by side patches. Existing query links still work; pre-store turns read their
  legacy JSON files in `<home>/logs/queries/`. Old truncation cannot be recovered from those files.
- Interrupted chat turns: Stop preserves captured public writing and the query
  link as an `interrupted-agent-turn` transcript row. Authenticated history reads
  repair missing rows for cancelled, failed and process-interrupted web runs.
  `api.chat_turn_recovery` owns this projection; the event store remains the
  source of full activity. Delivery tokens still reject late replies. Recovered
  snapshots cannot finish a newer turn, and draft action cards are removed.
  Historical repairs append an explicitly dated recovery record; they do not
  renumber old messages or revive deleted chats.
- Apps → Agent Feed: enable **Agent Feed** in Settings → Experimental for live
  SSE. Shows this server's agents; remote-worker aggregation is deferred.
  Capture records carry a PID and process creation time. The writer replays
  pending finishes, then marks runs owned by exited processes **interrupted**
  (outcome unknown). On upgrade, unfinished legacy web runs from before the
  current process boot are recovered the same way. Recovery never uses an age
  limit or kills an agent process.
- Agent Feed → **Running now** is the task/process manager: one row per chat
  with live work — a turn, a detached Claude wait, watch jobs bound to it,
  supervision schedules it runs — expanding to the OS processes its agents own,
  parents above children, sub-agent chats nested under their parent. Ownership
  is the run marker every harness CLI gets in its environment
  (`CUTTLE_CHAT_SESSION_ID` / `CUTTLE_AGENT_RUN_ID`); children inherit it, so a
  `nohup`/`setsid` build re-parented to init stays attributed and is flagged
  **detached**. **End** terminates one process tree (identity-checked by creation
  time; refuses Flask, the daemon, their ancestors and unmarked processes);
  **End all** stops the chat (`/api/chat-cancel`) and ends every process it
  owns. A launcher that clears the environment (`env -i`, a service manager,
  containers) produces work this cannot attribute. Owner: `api.jobs.work_tree` +
  `api.jobs.processes` (`GET /api/jobs/work-tree`,
  `POST /api/jobs/processes/<pid>/end`, `POST /api/jobs/chats/<id>/end-processes`;
  `python -m api.jobs work-tree`). The same read feeds live-status `background`
  (the chat's pinned background-work bubble) and the sessions list `background`
  flag (history badge, space/pane activity dot "Working in background").
  Supervision System care also reports detached roots older than one hour that
  are separate from a watched PID when no turn is running; review their purpose
  before ending them. Watches without an identifiable PID are excluded from
  this extra check to avoid treating a watched unit as an orphan.
- Settings → Data → Databases: sizes for known stores, plus agent-events policy,
  prune, vacuum and typed-confirm reset. Other stores currently expose sizes;
  their owning subsystems retain their existing maintenance interfaces.

Defaults are editable: 90 days full detail, 14 days full CLI-exposed thinking
then a short excerpt, 5 GB (5,000 decimal MB). Starred-chat days `-1` follows the
ordinary retention policy; positive values set a different window; `0` exempts
starred activity from age expiry. Quota still applies. Summary-only thinking is
also supported. Increasing retention cannot restore deleted payloads.

Maintenance runs five minutes after the first capture, then daily. It reconciles
commits by content, compacts old completed activity, removes unreferenced blobs
and private Git refs, and reclaims SQLite pages. Active runs are protected. Under
quota pressure older completed detail may expire early, with a visible reason.
Commit attribution metadata survives compaction. Reset removes pending attribution
as well as events, requires typing `agent_events`, and refuses active runs.

Git snapshots use a temporary index inside the project `temp/` and private
`refs/cuttle/turns/` tree refs. Text up to 2 MB gets exact net-turn patches; skipped
binary/oversize files are labelled. Overlapping turns are ambiguous and cannot
receive inferred commit credit. Native patches provide edit-step history;
edit-class completion snapshots supplement vendors without native patches.
Non-Git workspaces currently have tool activity but no line snapshot.

Commit attribution uses the same SQLite store through `api.edit_attribution`.
The old journal was imported once; its file remains in `<home>/edit_attribution/`
as a rollback copy and is never read again. Imported rows that were unsettled and
older than seven days are stale and cannot receive credit. Terminal commits can be settled
by content later; existing terminal commits cannot gain trailers retroactively.

Run from the Cuttle root with the project venv:

```bash
PYTHONPATH=src .venv/bin/python -m api.agent_events stats --json
PYTHONPATH=src .venv/bin/python -m api.agent_events tail --agent codex --kind tool,edit --json
PYTHONPATH=src .venv/bin/python -m api.agent_events get QUERY_ID --limit 100 --after 0 --json
PYTHONPATH=src .venv/bin/python -m api.agent_events diff QUERY_ID --json
PYTHONPATH=src .venv/bin/python -m api.agent_events search 'example' --json
PYTHONPATH=src .venv/bin/python -m api.storage list --json
PYTHONPATH=src .venv/bin/python -m api.storage set agent_events --policy '{"retention_days":180,"quota_mb":6000}' --json
PYTHONPATH=src .venv/bin/python -m api.storage prune agent_events --json
PYTHONPATH=src .venv/bin/python -m api.storage vacuum agent_events --json
```

`reset agent_events --confirm agent_events` is destructive: agents must use a
confirmation form before invoking it. Library/API validation also rejects wrong
confirmations and resets of protected stores. No CLI verb invokes an agent or
spends model budget. Thinking summaries are labelled excerpts, not model calls.

Tests must set `CUTTLE_AGENT_EVENTS_DIR` to an isolated directory. The shared
pytest fixture does this and drains/closes the writer at teardown. UI checks
mock all APIs; they do not start or restart the hosting Flask process.
