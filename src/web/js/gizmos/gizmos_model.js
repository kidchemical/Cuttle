/* Gizmos — pure model + markup (experimental flag `gizmos`, owner api.gizmos).
 * No DOM, no fetch, no timers: the shell controller, the Gizmos App page and
 * the desktop pop-out all render through these functions. */
(function (root) {
    'use strict';
    const DOCKS = ['titlebar', 'rail', 'float', 'popout'];
    const DOCK_LABELS = {
        titlebar: 'Title bar',
        rail: 'Blade bar',
        float: 'Floating (every Space)',
        popout: 'Desktop window (always on top)',
    };
    const escape = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));

    function clampPct(v) {
        const n = Number(v);
        return Number.isFinite(n) ? Math.max(0, Math.min(100, n)) : 0;
    }

    /** 3h 12m · 2d 4h · 14m · <1m */
    function formatDuration(seconds) {
        const s = Math.floor(Number(seconds) || 0);
        if (s <= 0) return 'now';
        const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
        if (d) return d + 'd' + (h ? ' ' + h + 'h' : '');
        if (h) return h + 'h' + (m ? ' ' + m + 'm' : '');
        return m ? m + 'm' : '<1m';
    }

    function relative(at, nowMs) {
        if (!at) return '';
        const secs = Number(at) - (Number(nowMs) || Date.now()) / 1000;
        return secs <= 0 ? 'now' : 'in ' + formatDuration(secs);
    }

    function absolute(at) {
        if (!at) return '';
        try {
            return new Date(Number(at) * 1000).toLocaleString([], {
                weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
            });
        } catch (_) { return ''; }
    }

    function toneFor(remaining, blocked) {
        if (blocked) return 'blocked';
        if (remaining == null) return 'unknown';
        if (remaining <= 10) return 'critical';
        if (remaining <= 25) return 'low';
        return 'ok';
    }

    /** The window a meter shows: a configured id, else the tightest (most used). */
    function pickWindow(data, config) {
        const windows = (data && Array.isArray(data.windows) ? data.windows : []).filter(Boolean);
        if (!windows.length) return null;
        const want = config && config.window && config.window !== 'tightest' ? config.window
            : String((data && data.primary_window) || '');
        if (want) {
            const hit = windows.find(w => w.id === want);
            if (hit) return hit;
        }
        return windows.reduce((a, b) => (Number(b.used_percent) > Number(a.used_percent) ? b : a));
    }

    /** Shared fetch key: gizmos showing the same source share one request. */
    function dataKey(gizmo) {
        if (!gizmo) return '';
        if (gizmo.type === 'usage_meter') {
            const cfg = gizmo.config || {};
            const view = claudeBilling(cfg);
            return 'usage:' + String(cfg.agent || '') + (view === 'subscription' ? '' : '+' + view);
        }
        return 'gizmo:' + gizmo.id;
    }

    /** What a meter with an API side (Claude, Cursor) shows; stored Claude
     *  configs may carry the old api_credit flag. */
    const BILLING_VIEWS = ['subscription', 'api', 'both', 'current'];
    const BILLING_LABELS = { subscription: 'Subscription', api: 'API credit', both: 'Both', current: 'Current mode' };
    /** True when this agent's meter can pick a billing view (usage_meter options.agents[].billing). */
    function agentHasBilling(agents, agent) {
        const row = (agents || []).find(a => a && a.agent === agent);
        return row ? !!row.billing : agent === 'claude';
    }
    /** The agent's own name for its API side (Claude: "API credit", Cursor: "API"). */
    function billingLabel(view, billing) {
        if (view === 'api' && billing && billing.api_label) return billing.api_label;
        return BILLING_LABELS[view] || view;
    }
    function claudeBilling(cfg) {
        const v = String((cfg && cfg.billing) || '');
        if (BILLING_VIEWS.includes(v)) return v;
        return cfg && cfg.api_credit ? 'both' : 'subscription';
    }

    function meterModel(gizmo, data, nowMs) {
        const cfg = (gizmo && gizmo.config) || {};
        const show = cfg.show === 'used' ? 'used' : 'remaining';
        const title = (gizmo && gizmo.title) || 'Usage';
        const agentLabel = (data && data.label) || String(cfg.agent || 'Agent');
        const base = {
            title, agentLabel, show, pct: 0, value: '…', valueLabel: show === 'used' ? 'used' : 'left',
            caption: '', resetText: '', rows: [], tone: 'unknown', state: 'loading',
            error: '', stale: false, plan: '', updatedAt: null, unblockAt: null, extras: {},
            hasBar: false, pctKnown: false, metric: 'percent', notifyArmed: !!cfg.notify_on_unblock, billing: null,
        };
        if (!data) return base;
        base.billing = (data.billing && typeof data.billing === 'object') ? data.billing : null;
        const windows = Array.isArray(data.windows) ? data.windows : [];
        const readout = (data.readout && typeof data.readout === 'object') ? data.readout : null;
        if (!windows.length && !readout) {
            return { ...base, state: 'error', value: '—', error: data.error || 'No usage windows reported',
                resetText: data.error || 'No usage windows reported', plan: data.plan || '',
                updatedAt: data.updated_at || null };
        }
        const win = pickWindow(data, cfg);
        const rows = windows.map(w => {
            const left = w.remaining_percent == null ? null : clampPct(w.remaining_percent);
            return {
                id: w.id, label: w.label, remaining: left, used: left == null ? null : 100 - left,
                valueText: w.value_text ? String(w.value_text) : '',
                pct: left == null ? null : (show === 'used' ? 100 - left : left),
                resetText: w.reset_at ? relative(w.reset_at, nowMs) : '',
                resetAbs: absolute(w.reset_at),
                tone: toneFor(left, left != null && left <= 0 && !!data.blocked),
                active: !!win && w.id === win.id,
            };
        });
        // Percent source: a readout pct, else the picked window's remaining.
        let remainingPct = null;
        if (readout && Number.isFinite(Number(readout.pct))) remainingPct = clampPct(readout.pct);
        else if (win && win.remaining_percent != null) remainingPct = clampPct(win.remaining_percent);
        if (win && win.value_text && remainingPct == null) {
            return { ...base, hasBar: false, pctKnown: false, metric: 'amount',
                value: String(win.value_text), valueLabel: '', caption: win.label,
                resetText: '', rows, tone: 'unknown', state: data.blocked ? 'blocked' : 'ok',
                error: data.error || '', stale: !!data.stale, plan: data.plan || '',
                updatedAt: data.updated_at || null, unblockAt: data.unblock_at || null,
                extras: data.extras || {} };
        }
        // Effective readout unit. `auto` = the provider's natural headline
        // (amount for a dollar readout, percent for plan windows); `amount`
        // falls back to percent when the provider reports no dollars.
        const wantMetric = ['amount', 'percent'].includes(cfg.metric) ? cfg.metric : 'auto';
        let metric = wantMetric === 'auto' ? (readout ? 'amount' : 'percent') : wantMetric;
        if (metric === 'amount' && !readout) metric = 'percent';
        if (metric === 'percent' && remainingPct == null && readout && readout.value) metric = 'amount';
        const wantUsed = show === 'used';
        const state = data.blocked ? 'blocked' : 'ok';
        let resetText = '';
        if (data.blocked) {
            resetText = data.unblock_at ? 'Unblocks ' + relative(data.unblock_at, nowMs) : 'Limit reached';
        } else if (readout && readout.note) {
            resetText = readout.note;
        } else if (win && win.reset_at) {
            resetText = win.label + ' resets ' + relative(win.reset_at, nowMs);
        }
        if (data.stale) {
            const now = (nowMs == null ? Date.now() : nowMs) / 1000;
            if (windows.some(w => w.reset_at && w.reset_at <= now))
                resetText = 'Scheduled reset passed; awaiting verification';
            else if (resetText) resetText = 'Expected: ' + resetText;
        }

        if (metric === 'amount') {
            const amount = wantUsed ? (readout.used_value != null ? readout.used_value : readout.value) : readout.value;
            const valueLabel = wantUsed ? (readout.used_label || 'used') : (readout.value_label || '');
            const tone = state === 'blocked' ? 'blocked'
                : (['ok', 'low', 'critical', 'unknown'].includes(readout.tone)
                    ? readout.tone : (remainingPct != null ? toneFor(remainingPct, false) : 'ok'));
            return {
                ...base, hasBar: false, pctKnown: remainingPct != null, metric,
                pct: wantUsed ? 100 - (remainingPct == null ? 0 : remainingPct) : (remainingPct == null ? 0 : remainingPct),
                value: String(amount == null ? '—' : amount), valueLabel: String(valueLabel),
                caption: String(readout.label || ''), resetText, rows, tone, state,
                error: data.error || '', stale: !!data.stale, plan: data.plan || '',
                updatedAt: data.updated_at || null, unblockAt: data.unblock_at || null,
                extras: data.extras || {},
            };
        }
        const rem = remainingPct == null ? 0 : remainingPct;
        const pct = wantUsed ? 100 - rem : rem;
        return {
            ...base, hasBar: true, pctKnown: remainingPct != null, metric, pct, value: Math.round(pct) + '%',
            caption: win ? win.label : String((readout && readout.label) || ''), resetText, rows,
            tone: toneFor(rem, !!data.blocked), state,
            error: data.error || '', stale: !!data.stale, plan: data.plan || '',
            updatedAt: data.updated_at || null, unblockAt: data.unblock_at || null,
            extras: data.extras || {},
        };
    }

    function tooltipText(model) {
        const lines = [model.title];
        if (model.plan) lines.push('Plan: ' + model.plan);
        if (!model.hasBar && model.value && model.value !== '…') {
            lines.push(model.value + (model.valueLabel ? ' ' + model.valueLabel : ''));
        }
        model.rows.forEach(r => lines.push(r.label + ': ' + (r.valueText || (Math.round(r.remaining) + '% left'))
            + (r.resetText ? ' · resets ' + r.resetText : '')));
        if (model.resetText && model.state === 'blocked') lines.push(model.resetText);
        if (model.error) lines.push('⚠ ' + model.error);
        return lines.join('\n');
    }

    function ringSvg(pct, size) {
        const r = (size / 2) - 3, c = 2 * Math.PI * r, dash = (clampPct(pct) / 100) * c;
        return '<svg class="gizmo-ring" viewBox="0 0 ' + size + ' ' + size + '" width="' + size + '" height="' + size
            + '" aria-hidden="true"><circle class="gizmo-ring-track" cx="' + size / 2 + '" cy="' + size / 2 + '" r="' + r
            + '"/><circle class="gizmo-ring-fill" cx="' + size / 2 + '" cy="' + size / 2 + '" r="' + r
            + '" stroke-dasharray="' + dash.toFixed(2) + ' ' + c.toFixed(2) + '" transform="rotate(-90 '
            + size / 2 + ' ' + size / 2 + ')"/></svg>';
    }

    function bar(pct, cls) {
        return '<span class="gizmo-bar ' + (cls || '') + '"><span class="gizmo-bar-fill" style="width:'
            + clampPct(pct).toFixed(1) + '%"></span></span>';
    }

    function shortLabel(label) {
        const s = String(label || '').replace(/\s+code$/i, '').trim();
        return s.length > 7 ? s.slice(0, 6) + '…' : s;
    }

    function compactValue(value) {
        const s = String(value == null ? '' : value);
        return s.length > 8 ? s.slice(0, 7) + '…' : s;
    }

    /** Rows stack label · reset · value over a full-width bar, so every
     * meter's bars span the same width whatever its labels or values say. */
    function renderRows(model) {
        return '<div class="gizmo-rows">' + model.rows.map(r =>
            '<div class="gizmo-row tone-' + r.tone + (r.active ? ' is-active' : '') + '">'
            + '<div class="gizmo-row-line">'
            + '<span class="gizmo-row-label">' + escape(r.label) + '</span>'
            + (r.resetText ? '<span class="gizmo-row-reset" title="' + escape('Resets ' + r.resetAbs) + '">'
                + escape(r.resetText.replace(/^in /, '')) + '</span>' : '')
            + '<span class="gizmo-row-value">' + (r.valueText ? escape(r.valueText) : Math.round(r.pct) + '%') + '</span>'
            + '</div>'
            + (r.pct == null ? '' : bar(r.pct, 'gizmo-bar--row')) + '</div>').join('') + '</div>';
    }

    /** Per-meter footprint: the ring/card, a slim label + bar, or the bar alone. */
    const SIZES = ['regular', 'micro', 'pico'];
    const SIZE_LABELS = { regular: 'Regular', micro: 'Micro', pico: 'Pico' };
    function sizeOf(gizmo) {
        const v = String((gizmo && gizmo.config && gizmo.config.size) || '');
        return SIZES.includes(v) ? v : 'regular';
    }

    /** Two-letter tag for a pico meter (Codex/Claude/Cursor all start with C). */
    function tagLabel(label) {
        const s = String(label || '').replace(/\s+code$/i, '').trim();
        return s.slice(0, 2);
    }

    /** Micro / pico on the blade bar: one short line over a thin bar. */
    function renderRailSlim(model, size, cls, attrs) {
        const loading = model.state === 'loading';
        const pct = loading ? '…' : Math.round(model.pct);
        if (size === 'pico') {
            const tail = model.hasBar ? bar(model.pct, 'gizmo-bar--slim')
                : '<span class="gizmo-value">' + escape(loading ? '…' : compactValue(model.value)) + '</span>';
            return '<div class="' + cls + '"' + attrs + '>'
                + '<span class="gizmo-agent">' + escape(tagLabel(model.agentLabel)) + '</span>' + tail + '</div>';
        }
        const line = '<span class="gizmo-slim-line"><span class="gizmo-agent">' + escape(shortLabel(model.agentLabel)) + '</span>'
            + (model.hasBar ? '<span class="gizmo-value">' + escape(pct) + '</span>' : '') + '</span>';
        const tail = model.hasBar ? bar(model.pct, 'gizmo-bar--slim')
            : '<span class="gizmo-value">' + escape(loading ? '…' : compactValue(model.value)) + '</span>';
        return '<div class="' + cls + '"' + attrs + '>' + line + tail + '</div>';
    }

    /** Title-bar style pill; also the micro / pico float and pop-out. */
    function renderPill(model, cls, attrs, label) {
        return '<div class="' + cls + '"' + attrs + '>'
            + '<span class="gizmo-agent">' + escape(label) + '</span>'
            + (model.hasBar ? bar(model.pct) : '')
            + '<span class="gizmo-value">' + escape(model.value) + '</span>'
            + (model.state === 'blocked' && model.unblockAt
                ? '<span class="gizmo-reset">' + escape(relative(model.unblockAt).replace(/^in /, '')) + '</span>' : '')
            + '</div>';
    }

    /** variant: titlebar | rail | float | popout | card */
    function renderUsageMeter(gizmo, model, variant) {
        // The title bar is already a pill and the App card is the editor
        // preview: size only changes the blade bar and float / pop-out.
        const size = variant === 'titlebar' || variant === 'card' ? 'regular' : sizeOf(gizmo);
        const cls = 'gizmo gizmo-usage gizmo--' + variant + (size === 'regular' ? '' : ' gizmo--' + size)
            + ' tone-' + model.tone + (model.stale ? ' is-stale' : '') + ' state-' + model.state;
        const attrs = ' data-gizmo-id="' + escape(gizmo.id) + '" data-gizmo-type="usage_meter" title="'
            + escape(tooltipText(model)) + '"';
        if (variant === 'rail' && size !== 'regular') return renderRailSlim(model, size, cls, attrs);
        if ((variant === 'float' || variant === 'popout') && size !== 'regular') {
            return renderPill(model, cls, attrs, size === 'pico' ? tagLabel(model.agentLabel) : shortLabel(model.agentLabel));
        }
        if (variant === 'titlebar') return renderPill(model, cls, attrs, shortLabel(model.agentLabel));
        if (variant === 'rail') {
            const visual = model.hasBar
                ? ringSvg(model.pct, 36)
                    + '<span class="gizmo-ring-value">' + escape(model.state === 'loading' ? '…' : Math.round(model.pct)) + '</span>'
                : '<span class="gizmo-ring-value gizmo-ring-value--text">'
                    + escape(model.state === 'loading' ? '…' : compactValue(model.value)) + '</span>';
            return '<div class="' + cls + '"' + attrs + '>'
                + '<span class="gizmo-ring-wrap">' + visual + '</span>'
                + '<span class="gizmo-agent">' + escape(shortLabel(model.agentLabel)) + '</span>'
                + '</div>';
        }
        const head = '<div class="gizmo-head"><span class="gizmo-title">' + escape(model.title) + '</span>'
            + '<span class="gizmo-value">' + escape(model.value)
            + (model.state === 'ok' || model.state === 'blocked' ? ' <small>' + escape(model.valueLabel) + '</small>' : '')
            + '</span></div>';
        const foot = '<div class="gizmo-foot">'
            + '<span class="gizmo-reset">' + escape(model.resetText || model.caption) + '</span>'
            + (model.stale ? '<span class="gizmo-stale" title="' + escape(model.error) + '">stale</span>' : '')
            + '</div>';
        const rows = variant === 'card' && model.rows.length ? renderRows(model) : '';
        return '<div class="' + cls + '"' + attrs + '>' + head
            + (model.hasBar ? bar(model.pct, 'gizmo-bar--main') : '') + foot + rows + '</div>';
    }

    function renderGizmoHtml(gizmo, data, variant, nowMs) {
        if (gizmo && gizmo.type === 'usage_meter') {
            return renderUsageMeter(gizmo, meterModel(gizmo, data, nowMs), variant || 'float');
        }
        return '<div class="gizmo gizmo--' + escape(variant) + ' tone-unknown" data-gizmo-id="'
            + escape(gizmo && gizmo.id) + '"><span class="gizmo-title">Unknown gizmo</span></div>';
    }

    /** Secondary facts for the detail panel's info tooltip (one per line). */
    function detailInfoLines(model) {
        const extras = model.extras || {};
        const lines = [];
        if (model.plan) lines.push('Plan: ' + model.plan);
        if (extras.resets_available) lines.push(extras.resets_available + ' saved reset' + (extras.resets_available === 1 ? '' : 's'));
        if (extras.credits) lines.push('Credits: ' + extras.credits);
        if (extras.note) lines.push(extras.note);
        if (extras.api_credit) lines.push('API credit: ' + extras.api_credit);
        const b = model.billing;
        if (b && b.view === 'current') lines.push('Current mode: showing ' + (b.shown === 'api' ? billingLabel('api', b) : 'the subscription'));
        if (model.notifyArmed) lines.push('Will notify when this account unblocks.');
        if (model.updatedAt) {
            lines.push('Updated ' + new Date(model.updatedAt * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }));
        }
        if (model.error && model.rows.length) lines.push('⚠ ' + model.error);
        return lines;
    }

    /** Detail popover body (shell click / right-click). */
    function renderDetailHtml(gizmo, data, nowMs) {
        if (!gizmo || gizmo.type !== 'usage_meter') return '<div class="gizmo-detail">Unknown gizmo</div>';
        const model = meterModel(gizmo, data, nowMs);
        const info = detailInfoLines(model);
        const warning = model.extras && model.extras.claude_credit_warning;
        const head = '<div class="gizmo-detail-head">'
            + '<span class="gizmo-detail-title">' + escape(model.title) + '</span>'
            + (model.plan ? '<span class="gizmo-detail-plan">' + escape(model.plan) + '</span>' : '')
            + (model.stale ? '<span class="gizmo-stale">stale</span>' : '')
            + (warning ? '<a class="gizmo-warn" href="https://platform.claude.com/settings/billing" target="_blank"'
                + ' rel="noopener noreferrer" aria-label="' + escape(warning) + '" data-tooltip="' + escape(warning) + '">⚠</a>' : '')
            + (info.length ? '<button type="button" class="cuttle-info" aria-label="About this meter" data-tooltip="'
                + escape(info.join('\n')) + '">i</button>' : '')
            + '</div>';
        const status = model.state === 'blocked'
            ? '<div class="gizmo-detail-status tone-blocked">Blocked' + (model.unblockAt
                ? ' · unblocks ' + escape(relative(model.unblockAt, nowMs)) : '') + '</div>'
            : '';
        let body;
        if (model.rows.length) {
            body = renderRows(model);
        } else if (model.state === 'error') {
            body = '<div class="gizmo-detail-empty">' + escape(model.error || 'Loading…') + '</div>';
        } else {
            const readout = (model.value && model.value !== '…' ? model.value : '')
                + (model.valueLabel ? ' ' + model.valueLabel : '');
            // A window-less readout (e.g. a credit balance) with a percent
            // still gets the same labelled bar row every other meter shows.
            body = model.pctKnown
                ? renderRows({ rows: [{ label: model.caption || model.agentLabel, valueText: readout,
                    pct: model.pct, tone: model.tone, active: true }] })
                : '<div class="gizmo-detail-empty">' + escape(readout || 'Loading…') + '</div>';
        }
        return '<div class="gizmo-detail">' + head + status + body + '</div>';
    }

    /** Where a gizmo actually renders on this surface. */
    function effectiveDock(placement, env) {
        const dock = DOCKS.includes(placement && placement.dock) ? placement.dock : 'titlebar';
        const e = env || {};
        if (dock === 'titlebar' && !e.titlebar) return 'rail';
        if (dock === 'popout' && !e.popout) return 'float';
        return dock;
    }

    function sortForDock(gizmos, dock, env) {
        return (gizmos || []).filter(g => effectiveDock(g.placement, env) === dock)
            .slice().sort((a, b) => (Number(a.placement.order) || 0) - (Number(b.placement.order) || 0)
                || String(a.id).localeCompare(String(b.id)));
    }

    /** Order value that lands between two neighbours (null = open end). */
    function orderBetween(prev, next) {
        const p = prev == null ? null : Number(prev), n = next == null ? null : Number(next);
        if (p == null && n == null) return 0;
        if (p == null) return n - 1;
        if (n == null) return p + 1;
        return (p + n) / 2;
    }

    const api = {
        DOCKS, DOCK_LABELS, SIZES, SIZE_LABELS, sizeOf, BILLING_VIEWS, BILLING_LABELS, billingLabel, agentHasBilling, claudeBilling, escape, clampPct, formatDuration, relative, absolute, toneFor,
        pickWindow, dataKey, meterModel, tooltipText, renderGizmoHtml, renderDetailHtml, detailInfoLines,
        effectiveDock, sortForDock, orderBetween, compactValue,
    };
    root.CuttleGizmos = api;
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(globalThis);
