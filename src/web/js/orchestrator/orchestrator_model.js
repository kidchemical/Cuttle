/**
 * CuttleOrchestrator — pure model/markup for the Orchestrator and Agents Apps
 * (no DOM, no fetch). Page controllers own transport and events. The server
 * (api.orchestrator / api.subagents.profiles) is authoritative; checks here
 * are for immediate form feedback only.
 */
(function (root) {
    'use strict';

    const ID_RE = /^[a-z][a-z0-9_-]{0,39}$/;
    const ROLES = ['worker', 'escalation', 'expert'];
    const ROLE_LABELS = { worker: 'Worker', escalation: 'Escalation', expert: 'Expert' };
    const LIMIT_FIELDS = [
        ['solo_attempts', 'Failed attempts before escalation', 1, 20],
        ['solo_minutes', 'Minutes without progress before escalation', 5, 600],
        ['child_retries', 'Same-tier retries before escalating', 0, 5],
        ['setup_retries', 'Setup failures before reporting', 1, 5],
    ];

    function esc(value) {
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    function slug(value) {
        return String(value == null ? '' : value).trim().toLowerCase().replace(/\s+/g, '-');
    }

    function validId(value) {
        return ID_RE.test(String(value || ''));
    }

    function clone(value) {
        return JSON.parse(JSON.stringify(value == null ? null : value));
    }

    // ── Agent catalog / profile pins ──────────────────────────────────────

    function catalogRow(catalog, agentId) {
        return (catalog || []).find((row) => row && row.id === agentId) || null;
    }

    function modelIds(row) {
        return ((row && row.models) || []).map((m) => (m && typeof m === 'object' ? m.id : m))
            .filter(Boolean).map(String);
    }

    /** Models + effort levels the pickers offer for a harness/model pair. */
    function pinOptions(row, model) {
        if (!row) return { models: [], efforts: [], supportsModel: false, supportsEffort: false };
        const models = modelIds(row);
        const supportsModel = row.supports_model_pin !== false;
        const perModel = row.model_efforts || {};
        let efforts = [];
        if (row.supports_effort !== false) {
            if (model && Object.prototype.hasOwnProperty.call(perModel, model)) efforts = perModel[model] || [];
            else efforts = row.efforts || [];
        }
        return { models, efforts: efforts.slice(), supportsModel, supportsEffort: efforts.length > 0 };
    }

    /** Client-side pin check mirroring the server rule; '' when it looks fine. */
    function pinProblem(row, agent, model, effort) {
        if (!agent || agent === 'none') return (model || effort) ? 'Choose a harness to pin a model or effort.' : '';
        if (!row) return `Unknown agent ${agent}.`;
        const opts = pinOptions(row, model);
        if (model && !opts.supportsModel) return `${row.label || agent} does not take a model pin.`;
        if (effort && !opts.supportsEffort) return `${row.label || agent} has no effort levels for this model.`;
        if (effort && opts.efforts.indexOf(effort) < 0) return `Effort ${effort} is not offered for this model.`;
        return '';
    }

    function profileSummary(profile) {
        if (!profile) return 'missing profile';
        const agent = profile.agent && profile.agent !== 'none' ? profile.agent : 'any harness';
        const parts = [agent];
        if (profile.model) parts.push(profile.model);
        if (profile.effort) parts.push(profile.effort);
        return parts.join(' · ');
    }

    /** profile id → [playbook names] that reference it. */
    function profileUsage(playbooks) {
        const usage = {};
        (playbooks || []).forEach((pb) => {
            (pb.tiers || []).forEach((tier) => {
                tierMembers(tier).filter((m) => !isTemporary(m)).map((m) => m.profile).forEach((pid) => {
                    usage[pid] = usage[pid] || [];
                    const label = pb.name || pb.id;
                    if (usage[pid].indexOf(label) < 0) usage[pid].push(label);
                });
            });
        });
        return usage;
    }

    function emptyProfile() {
        return { id: '', name: '', avatar: '', agent: 'none', model: '', effort: '' };
    }

    // ── Avatars ───────────────────────────────────────────────────────────

    const EMOJI_GROUPS = [
        ['Roles', ['🤖', '🧠', '🦉', '🐜', '🐝', '🦊', '🐙', '🦑', '🐺', '🦅', '🐢', '🐇', '🦄', '🐉', '🦁', '🐻', '🐼', '🐧', '🦖', '🐳']],
        ['Work', ['🛠️', '🔧', '🔨', '⚙️', '🧰', '🧪', '🔬', '🔭', '📐', '🧭', '🗺️', '📦', '🚀', '🛰️', '⚡', '🔥', '💡', '🧩', '🎯', '🏗️']],
        ['People', ['🧑‍💻', '👩‍💻', '👨‍💻', '🧑‍🔬', '🧑‍🏫', '🧑‍⚖️', '🕵️', '🧙', '🥷', '🦸', '👷', '🧑‍🚀', '🧑‍🎨', '🧑‍🍳', '💂', '🤠', '😎', '🤓', '🧐', '🫡']],
        ['Symbols', ['⭐', '🌟', '✨', '💎', '🔮', '🪄', '🎲', '♟️', '🏆', '🥇', '🛡️', '⚔️', '🗝️', '🔒', '📜', '📚', '🧾', '🔍', '⚖️', '🧬']],
        ['Nature', ['🌊', '🌋', '🌙', '☀️', '🌈', '❄️', '🍀', '🌵', '🌲', '🍄', '🌸', '🌻', '🪐', '☄️', '🌪️', '🍋', '🍉', '🍒', '🌶️', '🥑']],
    ];

    /** 'mascot' | 'image' | 'emoji' — mirrors the chat bubble renderer. */
    function avatarKind(avatar) {
        const a = String(avatar || '').trim();
        if (!a || a.toLowerCase() === 'cuttle') return 'mascot';
        if (/^https?:\/\//i.test(a) || (a.charAt(0) === '/' && a.charAt(1) !== '/')) return 'image';
        return 'emoji';
    }

    /** Same sources the chat bubble accepts: http(s) or Cuttle's /output/. */
    function safeImageSrc(src) {
        const u = String(src || '').trim();
        if (/^(javascript|data|vbscript):/i.test(u)) return false;
        return /^https?:\/\//i.test(u) || u.startsWith('/output/');
    }

    function avatarHtml(avatar, className) {
        const cls = className ? ' ' + className : '';
        const kind = avatarKind(avatar);
        if (kind === 'image' && safeImageSrc(avatar)) {
            return `<img class="orch-av-img${cls}" src="${esc(String(avatar).trim())}" alt="" referrerpolicy="no-referrer">`;
        }
        if (kind === 'emoji') return `<span class="orch-av-emoji${cls}" aria-hidden="true">${esc(String(avatar).trim())}</span>`;
        return `<img class="orch-av-img is-mascot${cls}" src="/img/cuttle-mascot.png" alt="">`;
    }

    // ── Agent pins (harness · model · effort) ─────────────────────────────

    const DEFAULT_PIN = '__cli_default__';

    function settingItems(list, labels) {
        const named = labels || {};
        return (list || []).map((item) => {
            if (item == null) return null;
            if (typeof item === 'string' || typeof item === 'number') {
                return { modelId: String(item), label: String(named[item] || item) };
            }
            const v = item.id || item.modelId || item.value;
            return v == null || v === '' ? null : { modelId: String(v), label: String(item.label || named[v] || v) };
        }).filter(Boolean);
    }

    /** Effort levels offered for a harness row + model ([] when it has no effort flag). */
    function effortLevels(row, model) {
        return pinOptions(row, model).efforts;
    }

    /** "Claude Code · claude-opus-5-5 · high" (or "Any harness"). */
    function pinLabel(catalog, profile) {
        const p = profile || {};
        if (!p.agent || p.agent === 'none') return 'Any harness';
        const row = catalogRow(catalog, p.agent);
        return [row ? (row.label || p.agent) : p.agent, p.model || 'default model', p.effort].filter(Boolean).join(' · ');
    }

    function agentIcon(catalog, agentId) {
        const row = catalogRow(catalog, agentId);
        return (row && row.icon) || (agentId && agentId !== 'none' ? '◆' : '✦');
    }

    const ROLE_META = {
        worker: { icon: '⚒', hint: 'Every task starts here. Cheap and fast.' },
        escalation: { icon: '⤴', hint: 'Takes over when a worker task fails after a retry.' },
        expert: { icon: '◈', hint: 'Plans and reviews. Never grinds.' },
    };

    // ── Tier members (saved profile or temporary agent, each on/off) ───────

    const MAX_MEMBERS = 6;

    function isTemporary(member) { return !!member && !member.profile; }

    function isOn(member) { return !!member && member.on !== false; }

    /** A tier's members; schema-1 `profiles: [id]` tiers read as members. */
    function tierMembers(tier) {
        if (tier && Array.isArray(tier.members)) return tier.members;
        return ((tier && tier.profiles) || []).map((pid) => ({ profile: pid, on: true }));
    }

    function memberKey(member) {
        return isTemporary(member)
            ? ['agent', member.agent, member.model || '', member.effort || ''].join('|')
            : 'profile|' + member.profile;
    }

    /** Temporary agent from a picker pin; named after its pin unless given a name. */
    function temporaryMember(catalog, pin, name) {
        const p = pin || {};
        return {
            name: String(name || '').trim() || pinLabel(catalog, p),
            agent: p.agent || 'none', model: p.model || '', effort: p.effort || '', on: true,
        };
    }

    function withMembers(tier, members) {
        const out = clone(tier);
        delete out.profiles;
        out.members = members;
        return out;
    }

    /** Adds a profile id or a member object; duplicates and a full tier are no-ops. */
    function addMember(tier, member) {
        const list = clone(tierMembers(tier));
        const m = typeof member === 'string' ? { profile: member, on: true } : clone(member);
        if (!m || (!m.profile && !m.agent) || list.length >= MAX_MEMBERS) return withMembers(tier, list);
        if (!list.some((x) => memberKey(x) === memberKey(m))) list.push(m);
        return withMembers(tier, list);
    }

    function removeMember(tier, index) {
        return withMembers(tier, clone(tierMembers(tier)).filter((_, i) => i !== index));
    }

    function replaceMember(tier, index, member) {
        const list = clone(tierMembers(tier));
        if (index >= 0 && index < list.length) list[index] = Object.assign({}, member, { on: isOn(list[index]) });
        return withMembers(tier, list);
    }

    function toggleMember(tier, index) {
        const list = clone(tierMembers(tier));
        if (list[index]) list[index].on = !isOn(list[index]);
        return withMembers(tier, list);
    }

    /** Moves a member to the front: the first switched-on member is the tier's default. */
    function promoteMember(tier, index) {
        const list = clone(tierMembers(tier));
        if (index <= 0 || index >= list.length) return withMembers(tier, list);
        const [m] = list.splice(index, 1);
        m.on = true;
        list.unshift(m);
        return withMembers(tier, list);
    }

    // ── Playbooks ─────────────────────────────────────────────────────────

    function newTier(existing) {
        const ids = new Set((existing || []).map((t) => t.id));
        let n = (existing || []).length + 1;
        while (ids.has(`tier-${n}`)) n += 1;
        return { id: `tier-${n}`, label: `Tier ${n}`, role: 'worker', members: [], use_for: '' };
    }

    function newPlaybook(id) {
        return {
            schema: 2, id: slug(id) || 'new-playbook', name: 'New playbook', description: '',
            tiers: [{ id: 'worker', label: 'Worker', role: 'worker', members: [], use_for: '' }],
            limits: { solo_attempts: 2, solo_minutes: 40, child_retries: 1, setup_retries: 2 },
            supervisor: { every_sec: 900, agent: '', instructions: '', involve_user: 'blocked', nudge: 'agent', require_branch: '', require_path: '', forbid_branches: [] },
            notes: '',
        };
    }

    function moveItem(list, index, delta) {
        const out = (list || []).slice();
        const to = index + delta;
        if (index < 0 || index >= out.length || to < 0 || to >= out.length) return out;
        const [item] = out.splice(index, 1);
        out.splice(to, 0, item);
        return out;
    }

    /** Moves list[from] so it lands before the item now at `before` (0..length; length = end). */
    function moveItemTo(list, from, before) {
        const out = (list || []).slice();
        if (from < 0 || from >= out.length || before < 0 || before > out.length) return out;
        const [item] = out.splice(from, 1);
        out.splice(before > from ? before - 1 : before, 0, item);
        return out;
    }

    /**
     * Moves a member, within its tier or into another one, landing before the
     * member now at `to.index` (length = end). Order is meaningful: the first
     * switched-on member is the tier's default, the rest are tried in order.
     * Returns the new tiers, or null when another tier can't take it (full, or
     * already holds that agent).
     */
    function moveMember(tiers, from, to) {
        const src = tiers && tiers[from.tier];
        const dst = tiers && tiers[to.tier];
        if (!src || !dst) return null;
        const out = tiers.slice();
        const srcList = clone(tierMembers(src));
        if (from.index < 0 || from.index >= srcList.length) return null;
        if (from.tier === to.tier) {
            out[from.tier] = withMembers(src, moveItemTo(srcList, from.index, to.index));
            return out;
        }
        const dstList = clone(tierMembers(dst));
        const [m] = srcList.splice(from.index, 1);
        if (dstList.length >= MAX_MEMBERS || dstList.some((x) => memberKey(x) === memberKey(m))) return null;
        dstList.splice(Math.max(0, Math.min(to.index, dstList.length)), 0, m);
        out[from.tier] = withMembers(src, srcList);
        out[to.tier] = withMembers(dst, dstList);
        return out;
    }

    /** Why `member` can't move into `tier` ('' when it can). */
    function memberDropProblem(tier, member) {
        const list = tierMembers(tier);
        if (list.some((x) => memberKey(x) === memberKey(member))) return 'That agent is already in this tier';
        if (list.length >= MAX_MEMBERS) return `That tier is full (${MAX_MEMBERS})`;
        return '';
    }

    function uniqueId(base, taken) {
        const ids = new Set(taken || []);
        const stem = slug(base).replace(/-copy(-\d+)?$/, '').slice(0, 30) || 'playbook';
        let id = `${stem}-copy`;
        for (let n = 2; ids.has(id); n += 1) id = `${stem}-copy-${n}`;
        return id;
    }

    /** Unsaved copy of a playbook under a fresh id ("Name (copy)"). */
    function duplicatePlaybook(pb, takenIds) {
        const out = clone(pb);
        ['seed', 'missing_profiles', 'updated_at', 'is_default'].forEach((k) => { delete out[k]; });
        out.id = uniqueId(pb.id, takenIds);
        out.name = `${String(pb.name || pb.id).replace(/ \(copy\)$/, '')} (copy)`.slice(0, 80);
        out.tiers = (out.tiers || []).map((t) => withMembers(t, clone(tierMembers(t))));
        return out;
    }

    function parseBranches(text) {
        return String(text || '').split(/[\s,]+/).map((s) => s.trim()).filter(Boolean);
    }

    /** Problems the server would reject; empty array when saveable. */
    function playbookProblems(pb, knownProfileIds) {
        const problems = [];
        const known = new Set(knownProfileIds || []);
        if (!validId(pb && pb.id)) problems.push('Playbook id must start with a letter and use a-z 0-9 _ - (max 40).');
        const tiers = (pb && pb.tiers) || [];
        if (!tiers.length) problems.push('Add at least one tier.');
        if (!tiers.some((t) => t.role === 'worker')) problems.push('Add a worker tier — every task starts there.');
        else if (!tiers.some((t) => t.role === 'worker' && tierMembers(t).some(isOn))) {
            problems.push('Switch on at least one agent in a worker tier.');
        }
        const seen = new Set();
        tiers.forEach((tier, i) => {
            const name = tier.label || tier.id || `Tier ${i + 1}`;
            const members = tierMembers(tier);
            if (!validId(tier.id) || seen.has(tier.id)) problems.push(`${name}: tier id is invalid or duplicated.`);
            seen.add(tier.id);
            if (ROLES.indexOf(tier.role) < 0) problems.push(`${name}: choose a role.`);
            if (!members.length) problems.push(`${name}: add at least one agent.`);
            members.forEach((m) => {
                if (isTemporary(m)) {
                    if (!m.agent || m.agent === 'none') problems.push(`${name}: a temporary agent needs a harness.`);
                } else if (known.size && !known.has(m.profile)) {
                    problems.push(`${name}: profile "${m.profile}" does not exist.`);
                }
            });
        });
        LIMIT_FIELDS.forEach(([key, label, low, high]) => {
            const v = Number(((pb && pb.limits) || {})[key]);
            if (!Number.isInteger(v) || v < low || v > high) problems.push(`${label} must be ${low}–${high}.`);
        });
        const every = Number(((pb && pb.supervisor) || {}).every_sec);
        if (!Number.isInteger(every) || every < 60 || every > 86400) problems.push('Supervisor interval must be 60–86400 seconds.');
        return problems;
    }

    function formatTime(ts) {
        const n = Number(ts);
        if (!ts || !Number.isFinite(n)) return '—';
        return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })
            .format(new Date(n * 1000));
    }

    // ── Studio org chart (read-only view of a playbook's tiers) ───────────

    function intOrNull(v) {
        if (typeof v !== 'number' && typeof v !== 'string') return null;
        const n = Number(v);
        return v !== '' && Number.isInteger(n) ? n : null;
    }

    function plural(n, one, many) {
        return `${n} ${n === 1 ? one : many}`;
    }

    /**
     * Tiers in escalation order (the stored array order: a task climbs it top
     * to bottom). Each member is resolved to display fields from the saved
     * profile or the temporary pin. A profile that no longer exists is shown as
     * missing, not dropped. `agent` is a harness id ('' = any harness); the page
     * hands it to CuttleAgentIdentity. Pure: profiles are passed in.
     */
    function chartTiers(pb, profiles) {
        const byId = new Map((profiles || []).filter((p) => p && p.id).map((p) => [p.id, p]));
        const tiers = (pb && pb.tiers) || [];
        return tiers.map((tier, index) => {
            const members = tierMembers(tier);
            const defaultIndex = members.findIndex(isOn);
            const rows = members.map((m, i) => {
                const temp = isTemporary(m);
                const p = temp ? null : byId.get(m.profile) || null;
                const pin = temp ? m : p;
                const agent = pin && pin.agent && pin.agent !== 'none' ? String(pin.agent) : '';
                const detail = pin ? [pin.model, pin.effort].filter(Boolean).join(' · ') : '';
                return {
                    key: memberKey(m),
                    name: temp ? (m.name || pinLabel(null, m)) : (p ? p.name : String(m.profile || '')),
                    agent,
                    anyHarness: !!pin && !agent,
                    detail,
                    on: isOn(m),
                    isDefault: i === defaultIndex,
                    temporary: temp,
                    missing: !temp && !p,
                };
            });
            return {
                id: String(tier.id || `tier-${index + 1}`),
                index,
                label: String(tier.label || ROLE_LABELS[tier.role] || `Tier ${index + 1}`),
                role: ROLES.indexOf(tier.role) >= 0 ? tier.role : 'worker',
                roleLabel: ROLE_LABELS[tier.role] || '',
                hint: String(tier.use_for || ''),
                skipped: rows.length > 0 && defaultIndex < 0,
                members: rows,
            };
        });
    }

    /**
     * Rule chips for the org chart, one per stored playbook field that is
     * present. A field that is absent or not a whole number gets no chip, so the
     * chart never states a rule the playbook does not set. Pause / Stop / Resume
     * are live controls, not playbook fields, and are not listed here.
     */
    function ruleChips(pb) {
        const limits = (pb && pb.limits) || {};
        const sup = (pb && pb.supervisor) || {};
        const chips = [];
        const tries = intOrNull(limits.solo_attempts);
        if (tries != null) chips.push({ id: 'grind', text: `Grind limit · ${plural(tries, 'try', 'tries')}` });
        const minutes = intOrNull(limits.solo_minutes);
        if (minutes != null) chips.push({ id: 'stall', text: `No progress · ${minutes} min` });
        const retries = intOrNull(limits.child_retries);
        if (retries != null) {
            chips.push({ id: 'escalate', text: retries === 0
                ? 'Escalate on first failure'
                : `Escalate after ${plural(retries, 'same-tier retry', 'same-tier retries')}` });
        }
        const every = intOrNull(sup.every_sec);
        if (every != null && every > 0) chips.push({ id: 'supervisor', text: `Supervisor · every ${Math.round(every / 60)} min` });
        return chips;
    }

    const api = {
        ROLES, ROLE_LABELS, LIMIT_FIELDS,
        esc, slug, validId, clone,
        catalogRow, modelIds, pinOptions, pinProblem, profileSummary, profileUsage, emptyProfile,
        EMOJI_GROUPS, avatarKind, safeImageSrc, avatarHtml,
        DEFAULT_PIN, settingItems, effortLevels, pinLabel, agentIcon, ROLE_META,
        MAX_MEMBERS, isTemporary, isOn, tierMembers, memberKey, temporaryMember,
        addMember, removeMember, replaceMember, toggleMember, promoteMember,
        newTier, newPlaybook, duplicatePlaybook, moveItem, moveItemTo, moveMember, memberDropProblem, parseBranches,
        playbookProblems, formatTime, chartTiers, ruleChips,
    };
    root.CuttleOrchestrator = api;
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
