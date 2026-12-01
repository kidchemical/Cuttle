/* ================================================================
   Cuttle Chat — supervision view-model (chat_supervision_model.js).
   Owner: how a chat's supervision state reads in the UI. Turns the
   /api/chat-ops/sessions/<id> overview into chip, badge, history and
   queued-message display rows, and builds the "Supervise this chat…"
   request. Pure: no document, no window, no fetch, no clock reads
   (callers pass `now` in seconds). Server owner: api.chat_ops.
   Experimental: `chat_supervision`. Loaded before chat_supervision.js.
   ================================================================ */
(function (root) {
    'use strict';

    const SCHEMA_VERSION = 1;
    const INTERVALS = [300, 600, 900, 1800, 3600];
    // Pausing asks how long. A timed pause auto-resumes on the host, so a
    // forgotten pause cannot stop supervision for days (incident 2026-11-03);
    // "Until I resume" stays available but is never the default.
    const PAUSE_CHOICES = [
        { id: '1h', label: '1 hour', hours: 1, primary: true },
        { id: '4h', label: '4 hours', hours: 4 },
        { id: 'tomorrow', label: 'Until tomorrow', tomorrow: true },
        { id: 'indefinite', label: 'Until I resume', indefinite: true },
    ];
    const DEFAULT_FORBIDDEN = ['main', 'master'];
    // The supervisor's job and settings come from the host (api.chat_ops.brief);
    // Focus is optional free text for job-specific notes, under Advanced.
    const INVOLVE_CHOICES = [
        { id: 'blocked', label: 'Only when blocked' },
        { id: 'never', label: 'Never' },
        { id: 'questions', label: 'For questions it cannot answer' },
    ];
    const NUDGE_CHOICES = [
        { id: 'agent', label: 'Supervisor writes the next step' },
        { id: 'template', label: 'Send the next Tasks item (no supervisor turn)' },
    ];
    // Tasks lists shown before searching; the rest are one query away.
    const TASKS_SHOWN = 3;

    function fmtInterval(seconds) {
        const s = Math.max(0, Math.round(Number(seconds) || 0));
        if (s % 3600 === 0 && s >= 3600) return (s / 3600) + 'h';
        if (s >= 60) return Math.round(s / 60) + 'm';
        return s + 's';
    }

    function fmtClock(epochSeconds, opts) {
        const n = Number(epochSeconds);
        if (!Number.isFinite(n) || n <= 0) return '';
        const d = new Date(n * 1000);
        try {
            return d.toLocaleTimeString((opts && opts.locale) || undefined, { hour: 'numeric', minute: '2-digit' });
        } catch (_) {
            return d.toISOString().slice(11, 16);
        }
    }

    /** Clock for today, date + clock for anything older. */
    function fmtWhen(epochSeconds, now, opts) {
        const n = Number(epochSeconds);
        if (!Number.isFinite(n) || n <= 0) return '';
        const clock = fmtClock(n, opts);
        if (Math.abs(Number(now) - n) < 43200) return clock;
        const d = new Date(n * 1000);
        try {
            return d.toLocaleDateString((opts && opts.locale) || undefined,
                { month: 'short', day: 'numeric' }) + ' ' + clock;
        } catch (_) {
            return d.toISOString().slice(5, 10) + ' ' + clock;
        }
    }

    /** "Paused since Nov 3 09:33 · resumes 13:33" / "" when the schedule runs. */
    function pausedText(schedule, now, opts) {
        if (!schedule || schedule.state !== 'paused') return '';
        const since = fmtWhen(schedule.paused_at, now, opts);
        const until = fmtWhen(schedule.paused_until, now, opts);
        return 'Paused' + (since ? ' since ' + since : '')
            + (until ? ' · resumes ' + until : ' · no auto-resume');
    }

    /** "next 2:28", "checking…" when due, "paused". */
    function nextLabel(schedule, now, opts) {
        if (!schedule) return '';
        if (schedule.state === 'paused') return 'paused';
        if (schedule.state === 'dispatching') return 'checking…';
        const due = Number(schedule.next_check);
        if (Number.isFinite(due) && due <= now) return 'checking…';
        const clock = fmtClock(due, opts);
        return clock ? 'next ' + clock : '';
    }

    // Header chips stay short; the popover carries the detail (who, since when, rules).
    function shortState(schedule, now, opts) {
        if (schedule.state === 'paused') return 'Paused';
        return nextLabel(schedule, now, opts) || 'Active';
    }

    function chipText(schedule, now, opts) {
        return 'Supervising · ' + shortState(schedule, now, opts);
    }

    function badgeText(schedule, now, opts) {
        return 'Supervised · ' + shortState(schedule, now, opts);
    }

    // Target states as people read them (api.chat_ops.service.status).
    const STATE_TEXT = {
        busy: 'working', idle: 'idle', idle_with_work: 'idle with open tasks',
        waiting_background: 'waiting on background work', awaiting_input: 'waiting for input',
        error: 'stopped on an error', cancelled: 'stopped',
    };
    function stateText(state) {
        const k = String(state || '');
        return STATE_TEXT[k] || k.replace(/_/g, ' ');
    }

    /** "Tasks milestones, repeated failures (3×)" from a schedule's checkpoints. */
    function wakesText(checkpoints) {
        const c = checkpoints || {};
        const bits = [];
        if (c.milestone) bits.push('Tasks milestones');
        if (c.tests) bits.push(c.tests.when === 'fail' ? 'failed test runs' : c.tests.when === 'any' ? 'test runs' : 'passing test runs');
        if (c.repeat_failures) bits.push('repeated failures (' + (c.repeat_failures.n || 3) + '×)');
        if (c.watched_paths) bits.push('watched files');
        if (c.job_finished) bits.push('finished jobs');
        if (c.log_stalled) bits.push('quiet output (' + (c.log_stalled.minutes || 20) + ' min)');
        if (c.gpu_overlap) bits.push('GPU/Editor overlap');
        return bits.join(', ');
    }

    function pinText(s) {
        if (!s.agent) return 'this chat’s agent';
        return ['/' + s.agent, s.model, s.effort].filter(Boolean).join(' · ');
    }

    /**
     * The popover's status line and facts, without repeating each other:
     * the header says who, the status line says when, the facts say how.
     */
    function details(s, now, opts, side) {
        const paused = s.state === 'paused';
        const since = fmtWhen(s.paused_at, now, opts);
        const until = fmtWhen(s.paused_until, now, opts);
        const next = nextLabel(s, now, opts);
        const status = paused
            ? (since ? 'Since ' + since : 'Paused') + (until ? ' · resumes ' + until : ' · until you resume it')
            : (next === 'checking…' ? 'Checking now' : (next ? 'Next check ' + next.replace(/^next /, '') : 'Active'))
                + ' · every ' + fmtInterval(s.every);
        const hint = paused
            ? (side === 'badge' ? 'Nothing checks this chat or wakes its supervisor until then.'
                : 'No check-ins or wake-ups until then.')
            : '';
        const facts = [];
        const wakes = wakesText(s.checkpoints);
        if (wakes) facts.push({ label: 'Also wakes on', value: wakes });
        const rules = rulesText(s);
        if (rules) facts.push({ label: 'Branch rules', value: rules });
        const seen = s.last_seen || {};
        if (side === 'chip' && seen.state) {
            const tasks = tasksSummary(seen);
            facts.push({ label: 'Last seen', value: stateText(seen.state) + (tasks ? ' · ' + tasks : '') });
        }
        return { status, hint, facts };
    }

    const OUTCOME_TEXT = {
        woke: 'woke supervisor',
        violation: 'rule broken, woke supervisor',
        error: 'check failed',
        resumed: 'timed pause expired, resumed',
        nudged: 'sent the next Tasks item (no supervisor turn)',
        paused_alert: 'paused too long, user notified',
        undelivered: 'messages not delivered, woke supervisor',
    };

    /** One history line: "2:28 skipped, busy" / "2:43 woke supervisor (idle_with_work)". */
    function historyRow(check, opts) {
        const d = (check && check.detail) || {};
        let text;
        if (check.outcome === 'skipped') {
            text = 'skipped, ' + (d.reason === 'busy' ? 'busy'
                : d.reason === 'waiting_background' ? 'waiting on background work' : 'no change');
        } else if (check.outcome === 'stalled') {
            text = 'no progress' + (d.stalled_min ? ' for ' + d.stalled_min + ' min' : '') + ', woke supervisor';
            if (d.state) text += ' (' + stateText(d.state) + ')';
        } else {
            text = OUTCOME_TEXT[check.outcome] || String(check.outcome || 'checked');
            if (check.outcome !== 'error' && d.state) text += ' (' + stateText(d.state) + ')';
            if (d.already_waiting) text += ', previous check-in still pending';
        }
        return {
            time: fmtClock(check.at, opts),
            text: text,
            tone: check.outcome === 'violation' || check.outcome === 'error' ? 'warn'
                : check.outcome === 'undelivered' ? 'warn'
                : check.outcome === 'woke' || check.outcome === 'stalled' ? 'active' : 'muted',
            violations: Array.isArray(d.violations) ? d.violations : [],
        };
    }

    function tasksSummary(seen) {
        const tasks = (seen && seen.tasks) || [];
        if (!tasks.length) return '';
        let done = 0;
        let total = 0;
        tasks.forEach((t) => { done += Number(t.done) || 0; total += Number(t.total) || 0; });
        return total ? done + '/' + total + ' tasks done' : '';
    }

    /**
     * Everything the page shows for one chat.
     * Returns { chips: [...], badges: [...], queued: [...], warn: bool, empty: bool }.
     */
    function view(overview, now, opts) {
        const data = overview || {};
        const chips = (data.supervising || []).map((s) => ({
            id: s.id,
            paused: s.state === 'paused',
            text: chipText(s, now, opts),
            pausedText: pausedText(s, now, opts),
            target: s.target,
            agent: s.agent || '',
            rules: rulesText(s),
            lastSeen: (s.last_seen && s.last_seen.state) || '',
            tasks: tasksSummary(s.last_seen),
            violations: s.violations || [],
            history: (s.history || []).map((c) => historyRow(c, opts)),
            title: 'Supervising ' + s.target,
            details: details(s, now, opts, 'chip'),
        }));
        const badges = (data.supervised_by || []).map((s) => ({
            id: s.id,
            paused: s.state === 'paused',
            text: badgeText(s, now, opts),
            pausedText: pausedText(s, now, opts),
            supervisor: s.supervisor,
            next: nextLabel(s, now, opts),
            violations: s.violations || [],
            title: 'Supervised by ' + s.supervisor,
            details: details(s, now, opts, 'badge'),
        }));
        const queued = (data.queued || []).map((q) => ({
            id: q.id,
            from: q.from,
            text: String(q.text || ''),
            preview: String(q.text || '').replace(/\s+/g, ' ').slice(0, 140),
        }));
        const warn = chips.some((c) => c.violations.length) || badges.some((b) => b.violations.length);
        return { chips, badges, queued, warn, empty: !chips.length && !badges.length && !queued.length };
    }

    /** True when another chat supervises this one (paused schedules count). */
    function isSupervised(overview) {
        return !!(overview && Array.isArray(overview.supervised_by) && overview.supervised_by.length);
    }

    /** The chat driving this one ("CH-…") from the first supervised_by schedule, or ''. */
    function supervisorOf(overview) {
        const first = isSupervised(overview) ? overview.supervised_by[0] : null;
        return String((first && first.supervisor) || '');
    }

    function rulesText(s) {
        const bits = [];
        if (s.required_branch) bits.push('stay on ' + s.required_branch);
        if ((s.forbidden_branches || []).length) bits.push('never ' + s.forbidden_branches.join(', '));
        return bits.join(' · ');
    }

    function splitList(raw) {
        const parts = Array.isArray(raw) ? raw : String(raw || '').split(',');
        return parts.map((s) => String(s).trim()).filter((s, i, all) => s && all.indexOf(s) === i);
    }

    /**
     * Which Tasks lists the picker shows: with no query, the first ``limit``
     * (the chat's own come first); with a query, every title match. Hidden
     * rows stay in the form, so ``hiddenSelected`` lists are still followed.
     */
    function taskPickerView(tasks, query, limit) {
        const all = Array.isArray(tasks) ? tasks : [];
        const q = String(query || '').trim().toLowerCase();
        const n = Number(limit) > 0 ? Number(limit) : TASKS_SHOWN;
        const shown = q
            ? all.filter((t) => String(t.title || t.id).toLowerCase().indexOf(q) >= 0)
            : all.slice(0, n);
        const hiddenRows = all.filter((t) => shown.indexOf(t) < 0);
        return { ids: shown.map((t) => t.id), hidden: hiddenRows.length,
            hiddenSelected: hiddenRows.filter((t) => t.selected).length, searchable: all.length > n };
    }

    /** Branch picker options: the repo's branches, plus stored names it no longer has. */
    function branchOptions(branches, keep) {
        return splitList([].concat(Array.isArray(branches) ? branches : [], splitList(keep)));
    }

    /** Dialog prefill from /api/chat-ops/sessions/<id>/defaults. */
    // Event wakes ("checkpoints", api.chat_ops.checkpoints). New schedules start
    // from these presets (server twin: checkpoints.DEFAULT_CHECKPOINTS); edits show
    // what the schedule has.
    const CHECKPOINTS = [
        { id: 'milestone', label: 'A followed Tasks item or list is completed' },
        { id: 'tests', label: 'A test run finishes' },
        { id: 'repeat_failures', label: 'The same command keeps failing' },
        { id: 'watched_paths', label: 'Watched files change (schemas, API contracts…)' },
        { id: 'job_finished', label: 'A background job of this chat finishes and the chat stays idle' },
        { id: 'log_stalled', label: 'A running job’s output stops moving' },
        { id: 'gpu_overlap', label: 'Two GPU or Unity Editor jobs from agents run at once' },
    ];
    const CHECKPOINT_PRESETS = {
        milestone: { on: true, do: 'wake' },
        tests: { on: false, do: 'wake', when: 'pass' },
        repeat_failures: { on: true, do: 'wake', n: 3 },
        watched_paths: { on: false, do: 'stop,wake', regex: '' },
        job_finished: { on: true, do: 'wake' },
        log_stalled: { on: true, do: 'wake', minutes: 20 },
        gpu_overlap: { on: true, do: 'wake' },
    };

    // System care: what the host measures about the machine for the supervisor.
    const SYSTEM_CARE = [
        { id: 'processes', label: 'Clean up leftover processes',
          hint: 'Job hygiene: processes this chat or its sub-agents left running, stuck or runaway jobs (a log that stopped moving, a script waiting on itself), timers and scheduled tasks left behind (other machines too), and chats still waiting on work that already finished. The supervisor ends or disables what nothing needs.' },
        { id: 'memory', label: 'Watch machine memory',
          hint: 'Machine resources: RAM, VRAM and disk in every check-in. Low memory or disk, or a process killed for memory, wakes the supervisor even mid-turn.' },
        { id: 'display', label: 'Keep the display awake',
          hint: 'Stops the screen from idling off or auto-locking while this chat works, and tells the supervisor when it is off anyway. For work that needs a visible window: games, GPU captures, UI tests.' },
    ];
    const SYSTEM_DEFAULTS = { processes: true, memory: false, display: false };

    function systemFields(stored) {
        const s = stored && typeof stored === 'object' ? stored : null;
        const out = {};
        SYSTEM_CARE.forEach((c) => { out[c.id] = s ? !!s[c.id] : SYSTEM_DEFAULTS[c.id]; });
        return out;
    }

    function checkpointFields(stored) {
        const out = {};
        CHECKPOINTS.forEach((c) => {
            const preset = CHECKPOINT_PRESETS[c.id];
            if (!stored) { out[c.id] = Object.assign({}, preset); return; }
            const cfg = stored[c.id];
            out[c.id] = cfg ? Object.assign({}, preset, cfg, { on: true, do: (cfg.do || ['wake']).join(',') })
                : Object.assign({}, preset, { on: false });
        });
        return out;
    }

    /** Checkpoints body for the API from dialog fields; errors for bad params. */
    function checkpointsBody(fields) {
        const body = {};
        const errors = [];
        CHECKPOINTS.forEach((c) => {
            const f = (fields || {})[c.id];
            if (!f || !f.on) return;
            const entry = { do: String(f.do || 'wake').split(',').map((x) => x.trim()).filter(Boolean) };
            if (c.id === 'tests') entry.when = f.when || 'pass';
            if (c.id === 'log_stalled') {
                const m = Number(f.minutes);
                if (!(m >= 5 && m <= 240)) errors.push('Output stops moving: pick 5–240 minutes.');
                entry.minutes = m;
            }
            if (c.id === 'repeat_failures') {
                const n = Number(f.n);
                if (!(n >= 2 && n <= 20)) errors.push('Repeated failures: pick 2–20 attempts.');
                entry.n = n;
            }
            if (c.id === 'watched_paths') {
                const rx = String(f.regex || '').trim();
                if (!rx) errors.push('Watched files: give a path pattern.');
                else {
                    try { new RegExp(rx); } catch (_) { errors.push('Watched files: the pattern is not a valid regex.'); }
                }
                entry.regex = rx;
            }
            body[c.id] = entry;
        });
        return { body, errors };
    }

    /**
     * Dialog fields. ``schedule`` (an overview schedule row) switches it to
     * editing that schedule: its stored settings win over the chat's defaults.
     */
    function dialogDefaults(defaults, schedule) {
        const d = defaults || {};
        // Install-wide starting values (Apps → Supervision); a playbook or a stored schedule wins below.
        const app = d.defaults || {};
        const base = {
            target: d.handle || '',
            agent: String(app.agent || ''),
            every: INTERVALS.indexOf(Number(app.every)) >= 0 ? Number(app.every) : 900,
            instructions: '',
            involveUser: app.involve_user || 'blocked',
            nudge: app.nudge || 'agent',
            system: systemFields(app.system || null),
            branches: splitList(d.branches),
            requiredBranch: d.branch || '',
            requiredPath: d.worktree ? (d.execution_path || '') : '',
            // Defaults name only branches the repo has (all of them off git).
            forbidden: DEFAULT_FORBIDDEN.filter((b) => !(d.branches || []).length || d.branches.indexOf(b) >= 0),
            worker: '',
            expert: '',
            // Tasks lists the supervisor follows: the chat's own preselected, project lists optional.
            tasks: (Array.isArray(d.tasks) ? d.tasks : []).filter((t) => t && t.id).map((t) => ({
                id: String(t.id), title: String(t.title || t.id), done: Number(t.done) || 0,
                total: Number(t.total) || 0, scope: t.scope || 'session', selected: !!t.selected,
            })),
            checkpoints: checkpointFields(null),
        };
        const pb = d.playbook;
        if (!schedule && pb) {
            // An orchestrating chat starts from its playbook's supervisor defaults.
            const tiers = pb.model_tiers || {};
            return Object.assign(base, {
                playbookName: String(pb.name || pb.id || ''),
                agent: String(pb.agent || base.agent),
                every: Number(pb.every) || base.every,
                instructions: pb.instructions || base.instructions,
                involveUser: pb.involve_user || base.involveUser,
                nudge: pb.nudge || base.nudge,
                requiredBranch: pb.required_branch || base.requiredBranch,
                requiredPath: pb.required_path || base.requiredPath,
                forbidden: (pb.forbidden_branches || []).length ? splitList(pb.forbidden_branches) : base.forbidden,
                worker: (tiers.worker || []).join(', '),
                expert: (tiers.expert || []).join(', '),
                checkpoints: checkpointFields(pb.checkpoints || {}),
            });
        }
        if (!schedule) return base;
        const s = schedule;
        const tiers = s.model_tiers || {};
        const picked = Array.isArray(s.task_ids) ? s.task_ids.map(String) : null;
        return Object.assign(base, {
            editId: s.id,
            agent: String(s.agent || ''),
            model: String(s.model || ''),
            effort: String(s.effort || ''),
            every: Number(s.every) || base.every,
            instructions: s.instructions || '',
            involveUser: s.involve_user || base.involveUser,
            nudge: s.nudge || base.nudge,
            system: systemFields(s.system),
            requiredBranch: s.required_branch || '',
            requiredPath: s.required_path || '',
            forbidden: splitList(s.forbidden_branches),
            worker: (tiers.worker || []).join(', '),
            expert: (tiers.expert || []).join(', '),
            tasks: base.tasks.map((t) => Object.assign({}, t, { selected: picked ? picked.indexOf(t.id) >= 0 : t.selected })),
            checkpoints: checkpointFields(s.checkpoints || {}),
        });
    }

    /** Raw schedule row (supervising or supervised_by) for an id, from an overview. */
    function scheduleById(overview, id) {
        const o = overview || {};
        return [].concat(o.supervising || [], o.supervised_by || []).find((s) => s && s.id === id) || null;
    }

    /**
     * Model + effort choices for one /api/agents catalog row (same rule as the
     * composer and agent profiles): [] when the harness takes no such pin.
     */
    function pinChoices(row, model) {
        if (!row) return { models: [], efforts: [] };
        const models = row.supports_model_pin === false ? [] : (row.models || []).map((m) => {
            if (m == null) return null;
            if (typeof m !== 'object') return { id: String(m), label: String((row.model_labels || {})[m] || m) };
            const id = m.id || m.modelId || m.value;
            return id ? { id: String(id), label: String(m.label || id) } : null;
        }).filter(Boolean);
        let efforts = [];
        if (row.supports_effort !== false) {
            const perModel = row.model_efforts || {};
            efforts = (model && Object.prototype.hasOwnProperty.call(perModel, model) ? perModel[model] : row.efforts) || [];
        }
        return { models, efforts: efforts.map(String) };
    }

    /** Validate dialog fields and build the POST /api/chat-ops/supervise body. */
    function supervisePayload(fields) {
        const f = fields || {};
        const every = Number(f.every);
        const errors = [];
        if (!f.target) errors.push('No chat to supervise.');
        if (INTERVALS.indexOf(every) < 0) errors.push('Pick a check interval.');
        if (String(f.instructions || '').trim().length > 2000) errors.push('Focus is limited to 2000 characters.');
        const forbidden = splitList(f.forbidden);
        if (f.requiredBranch && forbidden.indexOf(f.requiredBranch) >= 0) {
            errors.push('The required branch is also in the forbidden list.');
        }
        const points = f.checkpoints ? checkpointsBody(f.checkpoints) : null;
        if (points) errors.push(...points.errors);
        const tiers = {};
        if (splitList(f.worker).length) tiers.worker = splitList(f.worker);
        if (splitList(f.expert).length) tiers.expert = splitList(f.expert);
        return {
            ok: !errors.length,
            errors,
            body: {
                schema_version: SCHEMA_VERSION,
                target: f.target,
                every,
                instructions: String(f.instructions || '').trim(),
                involve_user: f.involveUser || 'blocked',
                nudge: f.nudge || 'agent',
                system: systemFields(f.system),
                required_branch: String(f.requiredBranch || '').trim(),
                required_path: String(f.requiredPath || '').trim(),
                forbidden_branches: forbidden,
                model_tiers: tiers,
                ...(points ? { checkpoints: points.body } : {}),
                // Only an offered list makes this an explicit pick; none offered = follow whatever appears.
                ...(Array.isArray(f.tasks) && f.tasks.length
                    ? { task_ids: (f.taskIds || []).map(String).filter((id) => f.tasks.some((t) => t.id === id)) }
                    : {}),
            },
        };
    }

    /** POST body for one pause choice; unknown ids fall back to the timed default. */
    function pauseBody(choiceId, nowMs) {
        const c = PAUSE_CHOICES.filter((x) => x.id === choiceId)[0] || PAUSE_CHOICES[0];
        if (c.indefinite) return { indefinite: true };
        if (c.tomorrow) {
            const d = new Date(Number(nowMs) || Date.now());
            d.setDate(d.getDate() + 1);
            d.setHours(9, 0, 0, 0);
            return { until: Math.round(d.getTime() / 1000) };
        }
        return { hours: c.hours };
    }

    // A row Cuttle sent into this chat (chat_ops outbox), not something the
    // user typed: a supervision check-in, a relayed send, or a Cuttle notice.
    const CHAT_OP_KINDS = {
        checkin: { label: 'Supervision check-in', title: 'Sent by Cuttle on the supervision schedule, not typed by you' },
        send: { label: '', title: 'Sent into this chat by another chat, not typed by you' },
        notice: { label: '', title: 'Sent by Cuttle when background work finished, not typed by you' },
    };

    /** {kind, label, title} for a chat_ops row's header badge, or null. */
    function chatOpBadge(opts) {
        if (!opts || String(opts.origin || '') !== 'chat_ops') return null;
        const text = String(opts.parent_label || '').trim();
        let kind = String(opts.chat_op_kind || '');
        if (!Object.prototype.hasOwnProperty.call(CHAT_OP_KINDS, kind)) {
            kind = /^Supervision check-in/i.test(text) ? 'checkin' : (/^Sent by /i.test(text) ? 'send' : 'notice');
        }
        const spec = CHAT_OP_KINDS[kind];
        return { kind, label: spec.label || text || 'Cuttle', title: spec.title };
    }

    /**
     * A supervision check-in row split for display: `head` (its first line, the
     * one-line status) stays visible; `body` (the briefing written for the
     * supervisor agent) folds away collapsed. The stored text is untouched — the
     * agent always gets all of it. Returns null when there is nothing to fold.
     */
    function checkinParts(text) {
        const raw = String(text || '').replace(/\r\n/g, '\n');
        const nl = raw.indexOf('\n');
        if (nl < 0) return null;
        const head = raw.slice(0, nl).trim();
        const body = raw.slice(nl + 1).replace(/^\s+/, '').replace(/\s+$/, '');
        if (!head || !body) return null;
        return { head, body };
    }

    function esc(value) {
        return String(value == null ? '' : value).replace(/[&<>"']/g, (c) => (
            { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    }

    // The check-in's opening sentence (api.chat_ops.worker._STATE_TEXT) in a
    // word or two, with the tone its chip takes.
    const CHECKIN_STATES = [
        [/^working/i, 'working', 'live'],
        [/^waiting on its own background/i, 'waiting on a job', 'live'],
        [/^idle with open/i, 'idle, tasks open', 'warn'],
        [/^idle/i, 'idle', 'muted'],
        [/^waiting on a question/i, 'needs input', 'warn'],
        [/^stopped on an error/i, 'error', 'bad'],
        [/^stopped/i, 'stopped', 'muted'],
    ];

    /**
     * What a check-in says, as facts a card can draw: the supervised chat, its
     * state, Tasks progress and what needs attention. Read from the check-in's
     * own markdown (api.chat_ops.worker.checkin_text); null when it is not one.
     */
    function checkinFacts(text) {
        const raw = String(text || '').replace(/\r\n/g, '\n');
        const m = /Supervision check-in for (CH-\d+)\*{0,2}:\s*([^\n]*)/.exec(raw);
        if (!m) return null;
        const said = m[2].replace(/\.\s*$/, '').trim();
        const known = CHECKIN_STATES.filter((row) => row[0].test(said))[0];
        const section = (title) => {
            const at = raw.indexOf('**' + title);
            if (at < 0) return [];
            const lines = raw.slice(at).split('\n').slice(1);
            const out = [];
            for (const line of lines) {
                if (!/^- /.test(line)) break;
                out.push(line.slice(2));
            }
            return out;
        };
        let done = 0;
        let total = 0;
        section('Tasks:').forEach((line) => {
            const t = /: (\d+)\/(\d+) done\s*$/.exec(line);
            if (t) { done += Number(t[1]); total += Number(t[2]); }
        });
        const stalled = /\*\*No progress for (\d+) min/.exec(raw);
        const undelivered = /\*\*Not delivered \((\d+)\)/.exec(raw);
        const context = /\*\*Context (\d+)% full/.exec(raw);
        const alerts = [];
        const violations = section('Rule violations:').length;
        if (violations) alerts.push({ tone: 'bad', text: violations + (violations === 1 ? ' rule broken' : ' rules broken') });
        if (stalled) alerts.push({ tone: 'warn', text: 'no progress ' + stalled[1] + 'm' });
        if (undelivered) alerts.push({ tone: 'warn', text: undelivered[1] + ' not delivered' });
        if (context) alerts.push({ tone: 'warn', text: 'context ' + context[1] + '%' });
        return {
            handle: m[1], state: known ? known[1] : said, tone: known ? known[2] : 'muted',
            tasks: total ? { done, total, percent: Math.round((done / total) * 100) } : null,
            alerts,
        };
    }

    const EYE_ICON = '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" '
        + 'stroke-linejoin="round" aria-hidden="true"><path d="M2.5 10s2.8-5 7.5-5 7.5 5 7.5 5-2.8 5-7.5 5-7.5-5-7.5-5z"/>'
        + '<circle cx="10" cy="10" r="2.2"/></svg>';
    const CARET_ICON = '<svg class="chat-op-caret" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" '
        + 'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 6l4 4-4 4"/></svg>';

    /**
     * Bubble HTML for a check-in: one line of facts (chat, state, alerts, a Tasks
     * bar); the briefing written for the supervisor agent opens from it. `fmtHead`
     * / `fmtBody` are the page's own user/markdown formatters (injected, so this
     * stays pure). null → render the row as usual.
     */
    function checkinHtml(text, fmtHead, fmtBody) {
        const parts = checkinParts(text);
        if (!parts) return null;
        const facts = checkinFacts(text);
        if (!facts) {
            return fmtHead(parts.head)
                + '<details class="chat-checkin-details"><summary>Supervisor briefing</summary>'
                + '<div class="chat-checkin-body">' + fmtBody(parts.body) + '</div></details>';
        }
        const tasks = facts.tasks
            ? '<span class="chat-checkin-tasks" title="Tasks: ' + facts.tasks.done + ' of ' + facts.tasks.total + ' done">'
                + '<span class="chat-checkin-bar"><span style="width:' + facts.tasks.percent + '%"></span></span>'
                + facts.tasks.done + '/' + facts.tasks.total + '</span>'
            : '';
        return '<details class="chat-checkin-details chat-checkin-card">'
            + '<summary class="chat-checkin-row" title="Supervision check-in. Click for the briefing the supervisor got">'
            + '<span class="chat-checkin-ico">' + EYE_ICON + '</span>'
            + '<span class="chat-checkin-target">' + esc(facts.handle) + '</span>'
            + '<span class="chat-checkin-state is-' + facts.tone + '">' + esc(facts.state) + '</span>'
            + facts.alerts.map((a) => '<span class="chat-checkin-alert is-' + a.tone + '">' + esc(a.text) + '</span>').join('')
            + tasks + CARET_ICON + '</summary>'
            + '<div class="chat-checkin-body">' + fmtBody(parts.body) + '</div></details>';
    }

    // The text a sub-agent hand-back notice carries (api.subagents.handback.notice_text).
    const NOTICE_HEAD = /Sub-agent batch (\w+) \(`subagents (\w+) --wait`\) (finished|hit its --timeout) after your turn stopped listening/;
    const NOTICE_CHILD = /^- (CH-\d+) (.*?)(?: \(([^)]*)\))?: (\w+)\s*$/;
    const CHILD_TONE = { done: 'ok', failed: 'bad', lost: 'bad', cancelled: 'muted', running: 'live', queued: 'live' };

    /** The leading `/agent ` a Cuttle-sent turn carries for routing; the header chip already names the agent. */
    function stripRoutePrefix(text) {
        return String(text || '').replace(/^\s*\/[a-z][\w-]*\s+(?=\S)/i, '');
    }

    /**
     * A sub-agent hand-back notice as facts: each child's handle, name and
     * status, and whether the batch timed out. null when the text is not one.
     */
    function noticeFacts(text) {
        const raw = stripRoutePrefix(text).replace(/\r\n/g, '\n');
        const head = NOTICE_HEAD.exec(raw);
        if (!head) return null;
        const children = [];
        raw.split('\n').forEach((line) => {
            const m = NOTICE_CHILD.exec(line);
            if (m) children.push({ handle: m[1], label: m[2].trim(), agent: (m[3] || '').trim(), status: m[4],
                tone: CHILD_TONE[m[4]] || 'muted' });
        });
        return { batch: head[1], timedOut: head[3] !== 'finished', children };
    }

    const NOTICE_ICON = '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" '
        + 'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 10.5l3.2 3.2L15 7"/></svg>';
    const NOTICE_MAX_CHILDREN = 3;

    /**
     * Bubble HTML for a sub-agent hand-back: one line (each child's handle and
     * status, and why it arrived as its own turn); the full text the agent got
     * opens from it. null → not a hand-back.
     */
    function noticeHtml(text, fmtBody) {
        const facts = noticeFacts(text);
        if (!facts) return null;
        const shown = facts.children.slice(0, NOTICE_MAX_CHILDREN);
        const more = facts.children.length - shown.length;
        const why = facts.timedOut ? 'timed out after the turn ended' : 'arrived after the turn ended';
        return '<details class="chat-checkin-details chat-checkin-card chat-notice-card">'
            + '<summary class="chat-checkin-row" title="These sub-agents finished after the turn that started them had ended, '
            + 'so Cuttle delivered their results as a new turn. Click for what the agent got">'
            + '<span class="chat-checkin-ico chat-notice-ico' + (facts.timedOut ? ' is-warn' : '') + '">' + NOTICE_ICON + '</span>'
            + shown.map((c) => '<span class="chat-notice-child" title="' + esc(c.label + (c.agent ? ' · ' + c.agent : '')) + '">'
                + '<span class="chat-checkin-target">' + esc(c.handle) + '</span>'
                + '<span class="chat-checkin-state is-' + c.tone + '">' + esc(c.status) + '</span></span>').join('')
            + (more > 0 ? '<span class="chat-notice-more">+' + more + '</span>' : '')
            + '<span class="chat-notice-why">' + esc(why) + '</span>'
            + CARET_ICON + '</summary>'
            + '<div class="chat-checkin-body">' + fmtBody(stripRoutePrefix(text)) + '</div></details>';
    }

    // A relayed message longer than this folds to a preview.
    const FOLD_CHARS = 280;
    const FOLD_LINES = 4;

    /** The first words of a long relayed message, on one line; null when it is short enough to show whole. */
    function foldPreview(text) {
        const raw = stripRoutePrefix(text).replace(/\r\n/g, '\n').trim();
        if (raw.length <= FOLD_CHARS && raw.split('\n').length <= FOLD_LINES) return null;
        const flat = raw.split(/\n\s*\n/)[0].replace(/\s+/g, ' ').trim();
        return flat.length > 200 ? flat.slice(0, 200).replace(/\s+\S*$/, '') + '…' : flat;
    }

    /** A long send/notice row: a preview line that opens the whole message. */
    function foldHtml(text, fmt) {
        const preview = foldPreview(text);
        if (preview == null) return null;
        return '<details class="chat-op-fold"><summary>'
            + '<span class="chat-op-fold-preview">' + esc(preview) + '</span>'
            + '<span class="chat-op-fold-more">Show all' + CARET_ICON + '</span></summary>'
            + '<div class="chat-op-fold-body">' + fmt(text) + '</div></details>';
    }

    /** A user-row bubble: check-ins show as a fact line, long relayed messages fold, the rest renders as usual. */
    function userBubbleHtml(badge, text, fmtHead, fmtBody) {
        if (badge && badge.kind === 'checkin') return checkinHtml(text, fmtHead, fmtBody) || fmtHead(text);
        if (badge && badge.kind === 'notice') return noticeHtml(text, fmtBody) || foldHtml(text, fmtHead) || fmtHead(text);
        if (badge && badge.kind === 'send') return foldHtml(text, fmtHead) || fmtHead(text);
        return fmtHead(text);
    }

    // ---- Studio panel (lane L5): timeline rows and the panel header. Pure. ----

    // Timeline kind → icon key and tone. Kinds the projection adds later fall back to neutral.
    const TIMELINE_KINDS = {
        stalled: { icon: 'stalled', tone: 'warn' },
        nudged: { icon: 'nudged', tone: 'accent' },
        guard: { icon: 'guard', tone: 'bad' },
        care: { icon: 'care', tone: 'info' },
        milestone: { icon: 'milestone', tone: 'ok' },
        paused: { icon: 'paused', tone: 'muted' },
        resumed: { icon: 'resumed', tone: 'ok' },
        error: { icon: 'error', tone: 'bad' },
        skipped: { icon: 'quiet', tone: 'muted' },
        unchanged: { icon: 'quiet', tone: 'muted' },
    };
    const NEUTRAL_ICON = { icon: 'neutral', tone: 'muted' };
    const ICON_GLYPH = { stalled: '!', nudged: '→', guard: '✕', care: '✓', milestone: '✓', paused: '‖',
        resumed: '▶', error: '!', quiet: '·', neutral: '•' };

    function ownKey(map, key) {
        return Object.prototype.hasOwnProperty.call(map, key) ? map[key] : null;
    }

    function pad2(n) { return (n < 10 ? '0' : '') + n; }

    /** Local 24-hour clock, plus the day ("Nov 3") only when the row is not from today. */
    function timeLabel(at, now, opts) {
        const n = Number(at);
        if (!Number.isFinite(n) || n <= 0) return { clock: '', day: '' };
        const d = new Date(n * 1000);
        const clock = pad2(d.getHours()) + ':' + pad2(d.getMinutes());
        const today = new Date(Number(now) * 1000);
        if (Number.isFinite(today.getTime()) && d.toDateString() === today.toDateString()) return { clock, day: '' };
        let day;
        try {
            day = d.toLocaleDateString((opts && opts.locale) || undefined, { month: 'short', day: 'numeric' });
        } catch (_) {
            day = d.toISOString().slice(5, 10);
        }
        return { clock, day };
    }

    /** Timeline items (api.chat_ops.timeline) → display rows. Headline and detail are server text; they stay raw here and are escaped in timelineHtml. */
    function timelineRows(items, now, opts) {
        return (Array.isArray(items) ? items : []).filter((it) => it && typeof it === 'object').map((it) => {
            const kind = String(it.kind || '');
            const spec = ownKey(TIMELINE_KINDS, kind) || NEUTRAL_ICON;
            const when = timeLabel(it.at, now, opts);
            return {
                id: String(it.id || ''),
                at: Number(it.at) || 0,
                kind,
                time: when.clock,
                day: when.day,
                icon: spec.icon,
                tone: spec.tone,
                headline: String(it.headline || '') || 'Supervision activity',
                detail: String(it.detail || ''),
                chat: String(it.chat || ''),
            };
        });
    }

    /** One worker's rows out of a supervisor's timeline (the server returns every chat it runs). */
    function filterChat(items, chat) {
        const want = String(chat || '');
        return (Array.isArray(items) ? items : []).filter((it) => it && String(it.chat || '') === want);
    }

    function newestFirst(a, b) {
        const d = Number(b.at) - Number(a.at);
        if (d) return d;
        const x = String(a.id);
        const y = String(b.id);
        return x < y ? 1 : x > y ? -1 : 0;
    }

    /** Pages merged newest first, one row per id (a refresh can overlap pages already loaded). */
    function mergeItems(...lists) {
        const seen = new Set();
        const out = [];
        lists.forEach((list) => (Array.isArray(list) ? list : []).forEach((it) => {
            if (!it || typeof it !== 'object' || seen.has(String(it.id))) return;
            seen.add(String(it.id));
            out.push(it);
        }));
        return out.sort(newestFirst);
    }

    /** "15 min", "1 h", "90 s": one check-in interval in words. */
    function cadencePart(seconds) {
        const s = Math.max(0, Math.round(Number(seconds) || 0));
        if (s >= 3600 && s % 3600 === 0) return (s / 3600) + ' h';
        if (s >= 60) return Math.round(s / 60) + ' min';
        return s + ' s';
    }

    /**
     * Panel header from the schedules a panel covers. The goal is the supervisor's
     * Tasks list title when the server names one (schedule.goal); otherwise the chats
     * they check: "CH-001548" or "CH-001548 and 2 more".
     * opts.title replaces the title (the worker badge says who supervises it).
     */
    function panelHeader(schedules, opts) {
        const list = (Array.isArray(schedules) ? schedules : []).filter((s) => s && typeof s === 'object');
        const targets = [...new Set(list.map((s) => String(s.target || '')).filter(Boolean))];
        const named = list.map((s) => String(s.goal || '').trim()).find(Boolean) || '';
        const everies = [...new Set(list.map((s) => Math.round(Number(s.every) || 0)).filter((n) => n > 0))]
            .sort((a, b) => a - b);
        let cadenceLabel = '';
        if (everies.length === 1) cadenceLabel = 'check-in every ' + cadencePart(everies[0]);
        else if (everies.length > 1) {
            cadenceLabel = 'check-ins every ' + cadencePart(everies[0]) + ' to ' + cadencePart(everies[everies.length - 1]);
        }
        const chatCount = targets.length;
        const chatsGoal = targets.length <= 2 ? targets.join(' and ') : targets[0] + ' and ' + (targets.length - 1) + ' more';
        const goal = named || chatsGoal;
        const bits = [];
        if (chatCount) bits.push(chatCount + (chatCount === 1 ? ' chat' : ' chats'));
        if (cadenceLabel) bits.push(cadenceLabel);
        const paused = list.length > 0 && list.every((s) => s.state === 'paused');
        return {
            title: String((opts && opts.title) || (goal ? 'Supervising ' + goal : 'Supervision')),
            goal,
            chatCount,
            cadenceLabel,
            subline: bits.join(' · '),
            status: paused ? 'paused' : 'active',
        };
    }

    function panelHeaderHtml(h) {
        const title = esc(h.title).replace(/(CH-\d+)/g, '<span class="sup-handle">$1</span>');
        return '<div class="sup-studio-head"><span class="sup-studio-eye" aria-hidden="true"><i></i></span>'
            + '<div class="sup-studio-titles"><div class="sup-studio-title">' + title + '</div>'
            + (h.subline ? '<div class="sup-studio-sub">' + esc(h.subline) + '</div>' : '') + '</div>'
            + '<span class="sup-studio-status is-' + esc(h.status) + '">' + esc(h.status) + '</span></div>';
    }

    /** Server text with `code` spans: escaped first, so the text never injects markup. */
    function inlineHtml(value) {
        return esc(value).replace(/`([^`\n]+)`/g, '<code class="sup-tl-code">$1</code>');
    }

    function timelineRowHtml(r, showChat) {
        const when = r.day ? r.day + ' ' + r.time : r.time;
        return '<li class="sup-tl-row tone-' + esc(r.tone) + '" data-kind="' + esc(r.kind) + '">'
            + '<time class="sup-tl-time">' + esc(when) + '</time>'
            + '<span class="sup-tl-icon" aria-hidden="true">' + esc(ICON_GLYPH[r.icon] || ICON_GLYPH.neutral) + '</span>'
            + '<div class="sup-tl-text"><div class="sup-tl-headline">' + inlineHtml(r.headline)
            + (showChat && r.chat ? ' <span class="sup-tl-chat">' + esc(r.chat) + '</span>' : '') + '</div>'
            + (r.detail ? '<div class="sup-tl-detail">' + inlineHtml(r.detail) + '</div>' : '') + '</div></li>';
    }

    /**
     * The timeline body: rows (newest first), or the loading / empty / error copy,
     * then "Show older" while the server has more. state: {loading, error, more, showChat}.
     */
    function timelineHtml(rows, state) {
        const st = state || {};
        const list = Array.isArray(rows) ? rows : [];
        const errLine = st.error ? '<div class="sup-tl-state is-error">Couldn’t load the timeline. ' + esc(st.error) + '</div>' : '';
        let body;
        if (list.length) body = '<ol class="sup-tl">' + list.map((r) => timelineRowHtml(r, st.showChat)).join('') + '</ol>' + errLine;
        else if (st.error) body = errLine;
        else if (st.loading) body = '<div class="sup-tl-state">Loading timeline…</div>';
        else body = '<div class="sup-tl-state">No supervision events yet.</div>';
        const more = st.more
            ? '<button type="button" class="sup-tl-more" data-sup-more' + (st.loading ? ' disabled' : '') + '>'
                + (st.loading ? 'Loading…' : 'Show older') + '</button>'
            : '';
        return '<div class="sup-tl-body">' + body + more + '</div>';
    }

    const api = {
        chatOpBadge, checkinParts, checkinFacts, checkinHtml, noticeFacts, noticeHtml, foldPreview, foldHtml, userBubbleHtml, stateText, wakesText,
        timelineRows, filterChat, mergeItems, panelHeader, panelHeaderHtml, timelineHtml, timeLabel, cadencePart, TIMELINE_KINDS,
        SCHEMA_VERSION, INTERVALS, PAUSE_CHOICES, fmtInterval, fmtClock, fmtWhen, nextLabel,
        chipText, badgeText, pausedText, pauseBody,
        historyRow, view, isSupervised, supervisorOf, dialogDefaults, supervisePayload, pinChoices, scheduleById,
        CHECKPOINTS, checkpointFields, checkpointsBody, SYSTEM_CARE, systemFields,
        INVOLVE_CHOICES, NUDGE_CHOICES, TASKS_SHOWN, taskPickerView, branchOptions,
    };
    if (typeof module === 'object' && module.exports) module.exports = api;
    root.CuttleChatSupervisionModel = api;
})(typeof window !== 'undefined' ? window : globalThis);
