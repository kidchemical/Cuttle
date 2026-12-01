"""Gizmos client: pure model (node), shell wiring, and real-browser docking.

* node harness — formatting, window choice, tones, dock fallbacks, ordering,
  and markup escaping in ``src/web/js/gizmos/gizmos_model.js``
* static wiring — load order after app_shell.js, stashed App entry, rail
  migration, Electron pop-out bridge stays id-only
* browser (skipped without Playwright) — the shell controller renders into
  the title bar / blade bar / float layer, drag re-docks with a PATCH, the
  popover moves and removes, and a disabled flag clears everything
"""

from __future__ import annotations

import os
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests.browser_guard import launch_chromium
from tests.e2e.control_helpers import choose

REPO = Path(__file__).resolve().parents[3]
WEB = REPO / "src" / "web"
MODEL = WEB / "js" / "gizmos" / "gizmos_model.js"

HARNESS = r"""
const M = require(process.env.MODEL);
const now = 1_800_000_000_000;
const data = {label: 'Codex', plan: 'plus', blocked: false, updated_at: 1_800_000_000,
  windows: [
    {id: 'five_hour', label: '5-hour', used_percent: 82, remaining_percent: 18, reset_at: 1_800_000_000 + 3 * 3600 + 720},
    {id: 'weekly', label: 'Weekly', used_percent: 40, remaining_percent: 60, reset_at: 1_800_000_000 + 4 * 86400},
  ]};
const g = {id: 'm1', type: 'usage_meter', title: 'Codex <usage>', config: {agent: 'codex', window: 'tightest', show: 'remaining'},
  placement: {dock: 'titlebar', order: 0}};
const out = {};
out.durations = [M.formatDuration(0), M.formatDuration(30), M.formatDuration(14 * 60), M.formatDuration(3 * 3600 + 720),
  M.formatDuration(2 * 86400 + 4 * 3600)];
out.tightest = M.pickWindow(data, {window: 'tightest'}).id;
out.pinned = M.pickWindow(data, {window: 'weekly'}).id;
out.missingFallsBack = M.pickWindow(data, {window: 'nope'}).id;
const model = M.meterModel(g, data, now);
out.model = {pct: model.pct, value: model.value, tone: model.tone, resetText: model.resetText, rows: model.rows.length};
out.used = M.meterModel({...g, config: {...g.config, show: 'used'}}, data, now).value;
out.loading = M.meterModel(g, null, now).state;
out.error = M.meterModel(g, {windows: [], error: 'login'}, now).state;
const blocked = {...data, blocked: true, unblock_at: 1_800_000_000 + 7200,
  windows: [{...data.windows[0], used_percent: 100, remaining_percent: 0}, data.windows[1]]};
out.blocked = M.meterModel(g, blocked, now);
out.blocked = {tone: out.blocked.tone, resetText: out.blocked.resetText};
out.tones = [M.toneFor(50, false), M.toneFor(20, false), M.toneFor(5, false), M.toneFor(null, false), M.toneFor(50, true)];
out.docks = [M.effectiveDock({dock: 'titlebar'}, {titlebar: false}), M.effectiveDock({dock: 'popout'}, {popout: false}),
  M.effectiveDock({dock: 'popout'}, {popout: true}), M.effectiveDock({dock: 'bogus'}, {titlebar: true})];
out.order = [M.orderBetween(null, null), M.orderBetween(null, 2), M.orderBetween(3, null), M.orderBetween(1, 2)];
out.sorted = M.sortForDock([
  {id: 'b', placement: {dock: 'rail', order: 2}}, {id: 'a', placement: {dock: 'rail', order: 1}},
  {id: 'c', placement: {dock: 'titlebar', order: 0}}], 'rail', {titlebar: true}).map(x => x.id);
out.sortedFallback = M.sortForDock([{id: 'c', placement: {dock: 'titlebar', order: 0}}], 'rail', {titlebar: false}).map(x => x.id);
out.keys = [M.dataKey(g), M.dataKey({...g, id: 'm2'}), M.dataKey({id: 'z', type: 'other'})];
const html = ['titlebar', 'rail', 'float', 'popout', 'card'].map(v => M.renderGizmoHtml(g, data, v, now));
out.escaped = html.every(h => !h.includes('<usage>'));
out.variants = html.map(h => /gizmo--(\w+)/.exec(h)[1]);
out.cardRows = (html[4].match(/gizmo-row /g) || []).length;
out.detail = M.renderDetailHtml(g, data, now).includes('Plan: plus');
const sized = z => ({...g, config: {...g.config, size: z}});
out.sizes = [M.sizeOf(g), M.sizeOf(sized('micro')), M.sizeOf(sized('pico')), M.sizeOf(sized('huge'))];
const microRail = M.renderGizmoHtml(sized('micro'), data, 'rail', now);
const picoRail = M.renderGizmoHtml(sized('pico'), data, 'rail', now);
out.slim = {
  microRail: microRail.includes('gizmo--micro') && microRail.includes('gizmo-bar--slim') && !microRail.includes('gizmo-ring')
    && microRail.includes('>18<'),
  picoRail: picoRail.includes('gizmo--pico') && picoRail.includes('>Co<') && !picoRail.includes('gizmo-ring'),
  microFloat: /gizmo--float gizmo--micro/.test(M.renderGizmoHtml(sized('micro'), data, 'float', now))
    && !M.renderGizmoHtml(sized('micro'), data, 'float', now).includes('gizmo-head'),
  titlebarIgnores: !M.renderGizmoHtml(sized('pico'), data, 'titlebar', now).includes('gizmo--pico'),
  cardIgnores: M.renderGizmoHtml(sized('pico'), data, 'card', now).includes('gizmo-rows'),
};
const orG = {id: 'or', type: 'usage_meter', title: 'OpenRouter', config: {agent: 'openrouter', window: 'tightest', show: 'remaining'},
  placement: {dock: 'float', order: 0}};
const orData = {label: 'OpenRouter', plan: 'Credits', blocked: false, updated_at: 1_800_000_000,
  windows: [], readout: {label: 'Credit balance', value: '$74.25', value_label: 'left', used_value: '$25.75', used_label: 'used', pct: 74.25}};
const orModel = M.meterModel(orG, orData, now);
out.readout = {pct: orModel.pct, value: orModel.value, valueLabel: orModel.valueLabel, hasBar: orModel.hasBar,
  tone: orModel.tone, state: orModel.state, caption: orModel.caption, metric: orModel.metric};
const orUsed = M.meterModel({...orG, config: {...orG.config, show: 'used'}}, orData, now);
out.readoutUsed = {pct: orUsed.pct, value: orUsed.value, valueLabel: orUsed.valueLabel};
const orPct = M.meterModel({...orG, config: {...orG.config, metric: 'percent'}}, orData, now);
out.readoutPercent = {hasBar: orPct.hasBar, pct: orPct.pct, value: orPct.value, valueLabel: orPct.valueLabel,
  caption: orPct.caption, metric: orPct.metric};
const orPctUsed = M.meterModel({...orG, config: {...orG.config, metric: 'percent', show: 'used'}}, orData, now);
out.readoutPercentUsed = {pct: orPctUsed.pct, value: orPctUsed.value};
out.railPercent = M.renderGizmoHtml({...orG, config: {...orG.config, metric: 'percent'}}, orData, 'rail', now).includes('gizmo-ring');
const codexAmount = M.meterModel({...g, config: {...g.config, metric: 'amount'}}, data, now);
out.amountFallback = {metric: codexAmount.metric, hasBar: codexAmount.hasBar, value: codexAmount.value};
const noPct = {...orData, readout: {label: 'Credit balance', value: '$74.25', value_label: 'left'}};
const noPctModel = M.meterModel(orG, noPct, now);
out.readoutNoPct = {hasBar: noPctModel.hasBar, pct: noPctModel.pct, value: noPctModel.value,
  tone: noPctModel.tone, state: noPctModel.state};
out.readoutNoBar = ['titlebar', 'rail', 'float', 'card'].map(v => M.renderGizmoHtml(orG, noPct, v, now))
  .every(h => !h.includes('gizmo-bar'));
out.railText = M.renderGizmoHtml(orG, noPct, 'rail', now).includes('gizmo-ring-value--text');
out.readoutDetail = M.renderDetailHtml(orG, noPct, now).includes('$74.25');
out.readoutDetailNoBar = !M.renderDetailHtml(orG, noPct, now).includes('gizmo-bar');
const orDetail = M.renderDetailHtml(orG, orData, now);
out.readoutDetailBar = orDetail.includes('gizmo-bar-fill" style="width:74.3%') && orDetail.includes('$74.25 left');
out.orBlocked = M.meterModel(orG, {...orData, blocked: true, unblock_at: null,
  readout: {...orData.readout, value: '$0.00', pct: 0}}, now).state;
const clG = {id: 'cl', type: 'usage_meter', title: 'Claude', config: {agent: 'claude', window: 'tightest', show: 'remaining', api_credit: true},
  placement: {dock: 'rail', order: 0}};
const clData = {label: 'Claude Code', plan: 'Pro', blocked: false, primary_window: 'api_credit', updated_at: 1_800_000_000,
  extras: {api_credit: '$12.00 of $200 this month'},
  windows: [{id: 'weekly', label: 'Weekly', used_percent: 100, remaining_percent: 0, reset_at: 1_800_000_000 + 3600},
            {id: 'api_credit', label: 'API credit', used_percent: 6, remaining_percent: 94, reset_at: 1_800_000_000 + 86400, value_text: '$188.00 left'}]};
out.apiCredit = {key: M.dataKey(clG), plainKey: M.dataKey({...clG, config: {agent: 'claude'}}),
  picked: M.pickWindow(clData, clG.config).id,
  pinned: M.pickWindow(clData, {...clG.config, window: 'weekly'}).id,
  rowText: M.renderGizmoHtml(clG, clData, 'card', now).includes('$188.00 left'),
  detail: M.renderDetailHtml(clG, clData, now).includes('API credit: $12.00 of $200'),
  apiKey: M.dataKey({...clG, config: {agent: 'claude', billing: 'api'}}),
  currentKey: M.dataKey({...clG, config: {agent: 'claude', billing: 'current', api_credit: true}}),
  cursorKey: M.dataKey({...clG, config: {agent: 'cursor', billing: 'api'}}),
  cursorApiLabel: M.billingLabel('api', {api_label: 'API'}),
  hasBilling: [M.agentHasBilling([{agent: 'cursor', billing: true}, {agent: 'codex', billing: false}], 'cursor'),
    M.agentHasBilling([{agent: 'codex', billing: false}], 'codex')],
  currentTip: M.renderDetailHtml(clG, {...clData, billing: {view: 'current', shown: 'api'}}, now)
    .includes('Current mode: showing API credit')};
const uncapped = {...clData, windows: [{id: 'api_credit', label: 'Cuttle API spend', used_percent: null,
  remaining_percent: null, value_text: '$202.00 spent by Cuttle this month'}],
  extras: {claude_credit_warning: 'Claude API credit ran out (seen yesterday).'}};
const ucModel = M.meterModel(clG, uncapped, now);
const ucDetail = M.renderDetailHtml(clG, uncapped, now);
out.uncapped = {value: ucModel.value, noBar: !ucModel.hasBar && !ucDetail.includes('gizmo-bar'),
  warn: ucDetail.includes('class="gizmo-warn"') && ucDetail.includes('credit ran out'),
  link: ucDetail.includes('https://platform.claude.com/settings/billing'),
  quiet: !M.renderDetailHtml(clG, {...uncapped, extras: {}}, now).includes('gizmo-warn')
    && !M.renderDetailHtml(clG, {...uncapped, extras: {}}, now).includes('Claude Console')};
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def harness():
    if not shutil.which("node"):
        pytest.skip("node not available")
    proc = subprocess.run(["node", "-e", HARNESS], env={**os.environ, "MODEL": str(MODEL)},
                          capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(proc.stdout)


def test_durations(harness):
    assert harness["durations"] == ["now", "<1m", "14m", "3h 12m", "2d 4h"]


def test_window_choice(harness):
    assert harness["tightest"] == "five_hour"
    assert harness["pinned"] == "weekly"
    assert harness["missingFallsBack"] == "five_hour"


def test_meter_model(harness):
    assert harness["model"] == {"pct": 18, "value": "18%", "tone": "low",
                                "resetText": "5-hour resets in 3h 12m", "rows": 2}
    assert harness["used"] == "82%"
    assert harness["loading"] == "loading"
    assert harness["error"] == "error"
    assert harness["blocked"] == {"tone": "blocked", "resetText": "Unblocks in 2h"}
    assert harness["tones"] == ["ok", "low", "critical", "unknown", "blocked"]


def test_dock_fallbacks_and_ordering(harness):
    assert harness["docks"] == ["rail", "float", "popout", "titlebar"]
    assert harness["order"] == [0, 1, 4, 1.5]
    assert harness["sorted"] == ["a", "b"]
    assert harness["sortedFallback"] == ["c"]
    assert harness["keys"] == ["usage:codex", "usage:codex", "gizmo:z"]


def test_markup(harness):
    assert harness["escaped"] is True
    assert harness["variants"] == ["titlebar", "rail", "float", "popout", "card"]
    assert harness["cardRows"] == 2
    assert harness["detail"] is True


def test_micro_and_pico_sizes_swap_the_ring_for_a_bar(harness):
    assert harness["sizes"] == ["regular", "micro", "pico", "regular"]
    assert harness["slim"] == {"microRail": True, "picoRail": True, "microFloat": True,
                               "titlebarIgnores": True, "cardIgnores": True}


def test_readout_headline_drives_meter(harness):
    # auto => a dollar readout provider reads out amount, not a ratio.
    assert harness["readout"] == {"pct": 74.25, "value": "$74.25", "valueLabel": "left",
                                  "hasBar": False, "tone": "ok", "state": "ok",
                                  "caption": "Credit balance", "metric": "amount"}
    assert harness["readoutUsed"] == {"pct": 25.75, "value": "$25.75", "valueLabel": "used"}
    # explicit percent restores the bar/ring and a % headline.
    assert harness["readoutPercent"] == {"hasBar": True, "pct": 74.25, "value": "74%",
                                         "valueLabel": "left", "caption": "Credit balance",
                                         "metric": "percent"}
    assert harness["readoutPercentUsed"] == {"pct": 25.75, "value": "26%"}
    assert harness["railPercent"] is True
    # amount is meaningless without dollars; a window provider stays percent.
    assert harness["amountFallback"] == {"metric": "percent", "hasBar": True, "value": "18%"}
    assert harness["readoutNoPct"] == {"hasBar": False, "pct": 0, "value": "$74.25",
                                       "tone": "ok", "state": "ok"}
    assert harness["readoutNoBar"] is True
    assert harness["railText"] is True
    assert harness["readoutDetail"] is True
    # A credit readout with a percent gets a bar row in the detail panel too.
    assert harness["readoutDetailBar"] is True
    assert harness["readoutDetailNoBar"] is True
    assert harness["orBlocked"] == "blocked"


# ---------------------------------------------------------------------------
# static wiring
# ---------------------------------------------------------------------------
def test_meter_dropdowns_bind_native_color_scheme():
    """Native <option> lists follow color-scheme; the dark popover/page would
    otherwise render light text on a light list (unreadable)."""
    popover = (WEB / "css" / "gizmos.css").read_text(encoding="utf-8")
    page = (WEB / "css" / "gizmos_page.css").read_text(encoding="utf-8")
    assert ".shell-gizmo-popover-field select { color-scheme: dark; }" in popover
    assert "body.light-mode .shell-gizmo-popover-field select { color-scheme: light; }" in popover
    assert ".gizmos-page select { color-scheme: dark; }" in page
    assert "body.light-mode .gizmos-page select { color-scheme: light; }" in page


def test_shell_loads_gizmos_after_app_shell():
    html = (WEB / "app_shell.html").read_text(encoding="utf-8")
    shell = html.index("/js/shell/app_shell.js")
    model = html.index("/js/gizmos/gizmos_model.js")
    controller = html.index("/js/gizmos/gizmos_shell.js")
    assert shell < model < controller
    assert "/css/gizmos.css" in html
    assert 'id="nav-gizmos"' in html and 'data-page="/gizmos_page.html"' in html


def test_gizmos_app_starts_stashed_and_migrates_once():
    source = (WEB / "js" / "shell" / "shell_rail.js").read_text(encoding="utf-8")
    assert "'nav-gizmos'" in source.split("const CANONICAL_RAIL_ITEM_ORDER")[1].split("];")[0]
    assert "'nav-gizmos'" in source.split("const DEFAULT_RAIL_HIDDEN =")[1].split(";")[0]
    assert "const RAIL_LAYOUT_VERSION = 16;" in source
    start = source.index("function migrateUILayout(saved)")
    end = source.index("\n        }\n", start) + len("\n        }\n")
    script = """const assert = require('assert');
const DEFAULT_LAYOUT={}; const DEFAULT_RAIL_HIDDEN=['nav-achievements','nav-gizmos','nav-test-lab','nav-ide','nav-secrets','nav-projects','nav-agent-feed','nav-mesh'];
const RAIL_LAYOUT_VERSION=16;
const HIDEABLE_FOOTER_IDS=new Set(['nav-workspace']);
const CANONICAL_RAIL_ITEM_ORDER=['nav-chat','nav-achievements','nav-gizmos','nav-test-lab','nav-ide','nav-secrets','nav-projects','nav-agent-feed','nav-mesh','nav-media','nav-apps'];
""" + source[start:end] + """
let r = migrateUILayout({layout_version:6, rail_items:['nav-chat','nav-achievements','nav-apps'], rail_hidden:['nav-projects']});
assert.deepEqual(r.layout.rail_hidden.sort(), ['nav-agent-feed','nav-gizmos','nav-ide','nav-media','nav-projects','nav-secrets','nav-test-lab']);
assert(r.layout.rail_items.includes('nav-achievements'));
r = migrateUILayout({layout_version:7, rail_items:['nav-chat','nav-gizmos'], rail_hidden:[]});
assert.equal(r.changed, true); assert(r.layout.rail_items.includes('nav-gizmos'));
assert.deepEqual(r.layout.rail_hidden.sort(), ['nav-agent-feed','nav-ide','nav-media','nav-secrets','nav-test-lab']);
r = migrateUILayout({layout_version:8, rail_items:['nav-chat','nav-gizmos'], rail_hidden:[]});
assert.equal(r.changed, true); assert(r.layout.rail_hidden.includes('nav-mesh'));
r = migrateUILayout({layout_version:9, rail_items:['nav-chat','nav-gizmos'], rail_hidden:[]});
assert.equal(r.changed, true); assert(r.layout.rail_hidden.includes('nav-test-lab'));
r = migrateUILayout({layout_version:10, rail_items:['nav-chat','nav-gizmos'], rail_hidden:[]});
assert.equal(r.changed, true); assert(r.layout.rail_hidden.includes('nav-ide')); assert(!r.layout.rail_items.includes('nav-ide'));
r = migrateUILayout({layout_version:11, rail_items:['nav-chat','nav-gizmos','nav-ide'], rail_hidden:[]});
assert.equal(r.changed, true); assert(r.layout.rail_items.includes('nav-ide'));
assert.deepEqual(r.layout.rail_hidden.sort(), ['nav-media','nav-secrets']); assert(!r.layout.rail_items.includes('nav-secrets'));
r = migrateUILayout({layout_version:12, rail_items:['nav-chat','nav-secrets'], rail_hidden:[]});
assert.equal(r.changed, true); assert(r.layout.rail_items.includes('nav-secrets'));
r = migrateUILayout({layout_version:13, rail_items:['nav-chat','nav-secrets'], rail_hidden:[]});
assert.equal(r.changed, true); assert(r.layout.rail_items.includes('nav-secrets'));
r = migrateUILayout({layout_version:14, rail_items:['nav-chat','nav-secrets'], rail_hidden:[]});
assert.equal(r.changed, true); assert(r.layout.rail_items.includes('nav-secrets'));
assert.deepEqual(r.layout.rail_hidden, ['nav-media']);
r = migrateUILayout({layout_version:15, rail_items:['nav-chat','nav-media'], rail_hidden:[]});
assert.equal(r.changed, true); assert(r.layout.rail_items.includes('nav-media'));
r = migrateUILayout({layout_version:16, rail_items:['nav-chat','nav-secrets'], rail_hidden:[]});
assert.equal(r.changed, false); assert(r.layout.rail_items.includes('nav-secrets'));
"""
    if not shutil.which("node"):
        pytest.skip("node not available")
    subprocess.run(["node", "-e", script], check=True)


def test_electron_popout_bridge_is_id_only():
    main = (REPO / "electron" / "main.js").read_text(encoding="utf-8")
    preload = (REPO / "electron" / "preload.js").read_text(encoding="utf-8")
    assert "ipcMain.handle('gizmo-popouts-sync'" in main
    assert "GIZMO_ID_RE.test(id)" in main
    assert "event.sender !== mainWindow.webContents" in main
    assert "new URL('/gizmo_popout.html', base)" in main
    assert "gizmo-popouts-sync" in preload and "gizmo-popout-closed" in preload


def test_settings_toggle_notifies_shell():
    assert "cuttle-experimental-flags-changed" in (WEB / "settings_page.html").read_text(encoding="utf-8")
    assert "cuttle-experimental-flags-changed" in (WEB / "js" / "gizmos" / "gizmos_shell.js").read_text(encoding="utf-8")


def test_popover_closes_when_focus_leaves_shell_document():
    # Clicks into a chat pane land in the content iframe and never reach the
    # shell document's pointerdown closer — window blur closes the panel.
    src = (WEB / "js" / "gizmos" / "gizmos_shell.js").read_text(encoding="utf-8")
    assert "root.addEventListener('blur', () => { if (state.popoverId) closePopover(); });" in src


NOTIFY_HARNESS = r"""
const M = require(process.env.MODEL);
const now = 1_800_000_000_000;
const data = {label: 'Codex', plan: 'plus', blocked: true, unblock_at: 1_800_000_000 + 7200,
  updated_at: 1_800_000_000,
  windows: [{id: 'five_hour', label: '5-hour', used_percent: 100, remaining_percent: 0,
    reset_at: 1_800_000_000 + 7200}]};
const base = {id: 'm1', type: 'usage_meter', title: 'Codex usage',
  config: {agent: 'codex', window: 'tightest', show: 'remaining'},
  placement: {dock: 'titlebar', order: 0}};
const out = {};
out.off = M.meterModel(base, data, now).notifyArmed;
const armed = {...base, config: {...base.config, notify_on_unblock: true}};
out.on = M.meterModel(armed, data, now).notifyArmed;
out.detailOff = M.renderDetailHtml(base, data, now).includes('Will notify');
out.detailOn = M.renderDetailHtml(armed, data, now).includes('Will notify');
console.log(JSON.stringify(out));
"""


def test_notify_armed_state_reaches_detail_markup():
    if not shutil.which("node"):
        pytest.skip("node not available")
    proc = subprocess.run(["node", "-e", NOTIFY_HARNESS], env={**os.environ, "MODEL": str(MODEL)},
                          capture_output=True, text=True, encoding="utf-8", check=True)
    out = json.loads(proc.stdout)
    assert out == {"off": False, "on": True, "detailOff": False, "detailOn": True}


def test_shell_popover_has_notify_action_and_viewport_clamp():
    src = (WEB / "js" / "gizmos" / "gizmos_shell.js").read_text(encoding="utf-8")
    # Toggle button wired to config, one-shot blocked→open watcher.
    assert 'data-gizmo-action="notify"' in src
    assert "config: { notify_on_unblock:" in src
    assert "watchUnblock(key, res.body.data)" in src
    assert "notify_on_unblock: false" in src
    # Viewport clamp honors the repo safe-area vars, not a hardcoded margin.
    assert "function safeInsets()" in src
    assert "--cuttle-safe-" in src
    assert "visualViewport" in src
    assert "H - PAD - safe.bottom - ph" in src
    # ...and clears an active voice call strip at the bottom edge, in JS and CSS.
    assert "getPropertyValue('--shell-voice-strip-h')" in src
    css = (REPO / "src" / "web" / "css" / "gizmos.css").read_text(encoding="utf-8")
    assert ("max-height: calc(100dvh - 24px - var(--cuttle-safe-top, 0px) - var(--cuttle-safe-bottom, 0px)"
            " - var(--shell-voice-strip-h, 0px));") in css


# ---------------------------------------------------------------------------
# browser: shell controller
# ---------------------------------------------------------------------------
SHELL_FIXTURE = """<!DOCTYPE html><html><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<link rel="stylesheet" href="/css/app_shell.css"><link rel="stylesheet" href="/css/gizmos.css"></head>
<body class="is-electron">
<div class="shell-titlebar" id="shellTitlebar"><div class="shell-titlebar-drag" id="shellTitlebarDrag">
<span class="shell-titlebar-label">Cuttle</span></div></div>
<div class="app-shell"><div class="split-container split-horizontal">
<div class="split-column" data-column="0" style="height:600px">
<nav class="icon-rail"><div class="rail-items" style="flex:1"></div><div class="rail-footer"></div></nav>
<main class="shell-main"><iframe srcdoc="<p>pane</p>"></iframe></main></div></div></div>
<script>window.navigate = (col, page) => { window.__navigated = page; };</script>
<script src="/js/gizmos/gizmos_model.js"></script><script src="/js/gizmos/gizmos_shell.js"></script>
</body></html>"""


def test_shell_controller_docks_drags_and_removes(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    now = int(time.time())
    state = {
        "enabled": True, "revision": 1, "patches": [], "deletes": [],
        "gizmos": [
            {"id": "codex-m", "type": "usage_meter", "title": "Codex usage",
             "config": {"agent": "codex", "window": "tightest", "show": "remaining"},
             "placement": {"dock": "titlebar", "order": 0}, "created_by": "ui"},
            {"id": "claude-m", "type": "usage_meter", "title": "Claude Code usage",
             "config": {"agent": "claude", "window": "tightest", "show": "remaining"},
             "placement": {"dock": "float", "order": 0, "x": 0.5, "y": 0.5}, "created_by": "agent"},
        ],
    }
    usage = {"label": "Codex", "plan": "plus", "blocked": False, "updated_at": now, "windows": [
        {"id": "five_hour", "label": "5-hour", "used_percent": 70, "remaining_percent": 30, "reset_at": now + 3600}]}
    types = [{"id": "usage_meter", "label": "Usage meter", "options": {
        "agents": [{"agent": "codex", "label": "Codex"}, {"agent": "claude", "label": "Claude Code"}]}}]

    with playwright.sync_playwright() as driver:
        browser = launch_chromium(driver)
        page = browser.new_page(viewport={"width": 1200, "height": 700})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())

        def route(route):
            from urllib.parse import urlparse
            req = route.request
            path = urlparse(req.url).path
            if path == "/fixture.html":
                return route.fulfill(body=SHELL_FIXTURE, content_type="text/html")
            if path == "/api/gizmos":
                if not state["enabled"]:
                    return route.fulfill(json={"success": False, "disabled": True})
                return route.fulfill(json={"success": True, "revision": state["revision"],
                                           "gizmos": state["gizmos"], "types": types})
            if path.startswith("/api/gizmos/") and path.endswith("/data"):
                return route.fulfill(json={"success": True, "data": usage})
            if path.startswith("/api/gizmos/"):
                gid = path.rsplit("/", 1)[1]
                gizmo = next((g for g in state["gizmos"] if g["id"] == gid), None)
                if req.method == "PATCH":
                    body = json.loads(req.post_data or "{}")
                    state["patches"].append((gid, body))
                    gizmo["placement"] = {**gizmo["placement"], **body.get("placement", {})}
                    gizmo["config"] = {**gizmo["config"], **body.get("config", {})}
                    state["revision"] += 1
                    return route.fulfill(json={"success": True, "gizmo": gizmo})
                if req.method == "DELETE":
                    state["deletes"].append(gid)
                    state["gizmos"] = [g for g in state["gizmos"] if g["id"] != gid]
                    state["revision"] += 1
                    return route.fulfill(json={"success": True})
                return route.fulfill(json={"success": True, "gizmo": gizmo})
            file = WEB / path.lstrip("/")
            if file.is_file():
                ctype = {".js": "application/javascript", ".css": "text/css"}.get(file.suffix, "text/plain")
                return route.fulfill(body=file.read_bytes(), content_type=ctype)
            return route.fulfill(status=404, body="missing")

        page.route("**/*", route)
        page.goto("http://cuttle.test/fixture.html")

        titlebar = page.locator("#shellGizmoDockTitlebar .gizmo--titlebar")
        titlebar.wait_for()
        page.wait_for_function("document.querySelector('#shellGizmoDockTitlebar .gizmo-value').textContent === '30%'")
        assert page.locator("#shellGizmoFloatLayer .gizmo--float").count() == 1
        assert page.locator("#shellGizmoDockRail .shell-gizmo").count() == 0

        # Clicking a control inside the popover must leave it open.
        page.locator("#shellGizmoFloatLayer .shell-gizmo").click()
        popover = page.locator("#shellGizmoPopover")
        popover.wait_for(state="visible")
        popover.locator('select[data-gizmo-field="show"]').focus()
        assert popover.is_visible()

        # A pane may already own focus when the gizmo opens (for example after
        # an editor click). In that case clicking the same pane does not cause
        # a shell window blur; the iframe-document listener must close it.
        page.frame_locator('iframe').locator('p').click(position={"x": 10, "y": 5})
        page.locator("#shellGizmoFloatLayer .shell-gizmo").dispatch_event(
            "pointerdown", {"button": 0, "pointerId": 41, "clientX": 0, "clientY": 0}
        )
        page.locator("#shellGizmoFloatLayer .shell-gizmo").dispatch_event(
            "pointerup", {"button": 0, "pointerId": 41, "clientX": 0, "clientY": 0}
        )
        popover.wait_for(state="visible")
        page.frame_locator('iframe').locator('p').click(position={"x": 10, "y": 5})
        popover.wait_for(state="hidden")
        page.locator("#shellGizmoFloatLayer .shell-gizmo").click()
        popover.wait_for(state="visible")
        page.locator('.shell-titlebar-label').click()
        popover.wait_for(state="hidden")

        # Drag the title-bar meter onto the blade bar.
        box = titlebar.bounding_box()
        rail = page.locator(".icon-rail").bounding_box()
        page.mouse.move(box["x"] + 10, box["y"] + 10)
        page.mouse.down()
        page.mouse.move(box["x"] - 40, box["y"] + 120, steps=6)
        page.mouse.move(rail["x"] + 20, rail["y"] + 200, steps=6)
        page.mouse.up()
        page.locator("#shellGizmoDockRail .gizmo--rail").wait_for()
        assert state["patches"][-1][0] == "codex-m"
        assert state["patches"][-1][1]["placement"]["dock"] == "rail"
        assert page.locator("#shellGizmoDockTitlebar .shell-gizmo").count() == 0

        # Click opens the popover; move the floating meter to the title bar from it.
        page.locator("#shellGizmoFloatLayer .shell-gizmo").click()
        page.locator("#shellGizmoPopover:not([hidden])").wait_for()
        assert "5-hour" in page.locator("#shellGizmoPopover").inner_text()
        page.locator('#shellGizmoPopover [data-dock="titlebar"]').click()
        page.locator("#shellGizmoDockTitlebar .gizmo--titlebar").wait_for()
        assert state["patches"][-1] == ("claude-m", {"placement": {"dock": "titlebar"}})

        # Right-click → change agent → remove.
        page.locator("#shellGizmoDockRail .shell-gizmo").click(button="right")
        page.locator('#shellGizmoPopover select[data-gizmo-field="show"]').select_option("used")
        page.wait_for_function("document.querySelector('#shellGizmoDockRail .gizmo-ring-value').textContent === '70'")
        page.locator("#shellGizmoDockRail .shell-gizmo").click(button="right")
        page.locator('#shellGizmoPopover [data-gizmo-action="remove"]').click()
        page.wait_for_function("!document.querySelector('#shellGizmoDockRail .shell-gizmo')")
        assert state["deletes"] == ["codex-m"]

        page.screenshot(path=str(tmp_path / "gizmos-shell.png"))

        # Turning the flag off clears every dock on the next list refresh.
        state["enabled"] = False
        page.evaluate("window.postMessage({type: 'cuttle-experimental-flags-changed'}, '*')")
        page.wait_for_function("!document.querySelector('.shell-gizmo')")
        assert not errors
        browser.close()


def test_popover_stays_inside_phone_safe_area(tmp_path):
    """Phone regression: a meter near the bottom opens its panel fully
    inside the usable viewport (OS insets + finger padding), never under
    the gesture bar."""
    playwright = pytest.importorskip("playwright.sync_api")
    now = int(time.time())
    state = {
        "enabled": True, "revision": 1,
        "gizmos": [
            {"id": "codex-m", "type": "usage_meter", "title": "Codex usage",
             "config": {"agent": "codex", "window": "tightest", "show": "remaining"},
             "placement": {"dock": "float", "order": 0, "x": 0.5, "y": 0.85}, "created_by": "ui"},
        ],
    }
    usage = {"label": "Codex", "plan": "plus", "blocked": True, "unblock_at": now + 7200,
             "updated_at": now, "windows": [
                 {"id": "five_hour", "label": "5-hour", "used_percent": 100,
                  "remaining_percent": 0, "reset_at": now + 7200},
                 {"id": "weekly", "label": "Weekly", "used_percent": 40,
                  "remaining_percent": 60, "reset_at": now + 86400}]}
    types = [{"id": "usage_meter", "label": "Usage meter", "options": {
        "agents": [{"agent": "codex", "label": "Codex"}]}}]

    with playwright.sync_playwright() as driver:
        browser = launch_chromium(driver)
        page = browser.new_page(viewport={"width": 390, "height": 844},
                                has_touch=True, is_mobile=True, device_scale_factor=2)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route(route):
            from urllib.parse import urlparse
            req = route.request
            path = urlparse(req.url).path
            if path == "/fixture.html":
                return route.fulfill(body=SHELL_FIXTURE, content_type="text/html")
            if path == "/api/gizmos":
                return route.fulfill(json={"success": True, "revision": state["revision"],
                                           "gizmos": state["gizmos"], "types": types})
            if path.startswith("/api/gizmos/") and path.endswith("/data"):
                return route.fulfill(json={"success": True, "data": usage})
            if path.startswith("/api/gizmos/"):
                return route.fulfill(json={"success": True,
                                           "gizmo": state["gizmos"][0]})
            file = WEB / path.lstrip("/")
            if file.is_file():
                ctype = {".js": "application/javascript", ".css": "text/css"}.get(file.suffix, "text/plain")
                return route.fulfill(body=file.read_bytes(), content_type=ctype)
            return route.fulfill(status=404, body="missing")

        page.route("**/*", route)
        page.goto("http://cuttle.test/fixture.html")
        page.locator("#shellGizmoFloatLayer .shell-gizmo").wait_for()
        # Simulate the OS insets ui_boot publishes on a phone with a
        # gesture bar (fixture has no safe_area.css, so the shell reads
        # the --safe-area-inset-* fallback, like production does).
        page.evaluate("document.documentElement.style.setProperty('--safe-area-inset-top', '20px')")
        page.evaluate("document.documentElement.style.setProperty('--safe-area-inset-bottom', '34px')")
        page.locator("#shellGizmoFloatLayer .shell-gizmo").click()
        popover = page.locator("#shellGizmoPopover")
        popover.wait_for(state="visible")
        box = popover.bounding_box()
        assert box is not None
        assert box["y"] >= 20 + 8 - 1, box
        assert box["y"] + box["height"] <= 844 - 34 - 8 + 1, box
        assert box["x"] >= 8 - 1, box
        assert box["x"] + box["width"] <= 390 - 8 + 1, box
        page.screenshot(path=str(tmp_path / "gizmos-popover-safe-area.png"))
        assert not errors
        browser.close()


def test_gizmos_app_creates_without_an_agent(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    state = {"enabled": False, "gizmos": [], "revision": 0, "created": []}
    types = [{"id": "usage_meter", "label": "Usage meter", "options": {
        "agents": [{"agent": "codex", "label": "Codex"}, {"agent": "claude", "label": "Claude Code"}]}}]
    with playwright.sync_playwright() as driver:
        browser = launch_chromium(driver)
        page = browser.new_page(viewport={"width": 1000, "height": 760})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route(route):
            from urllib.parse import urlparse
            req = route.request
            path = urlparse(req.url).path
            if path == "/api/gizmos" and req.method == "POST":
                body = json.loads(req.post_data or "{}")
                state["created"].append(body)
                gizmo = {"id": "usage-meter-1", "type": body["type"], "title": "Claude Code usage",
                         "config": {"agent": body["config"]["agent"], "window": "tightest", "show": "remaining"},
                         "placement": {"dock": body["placement"]["dock"], "order": 0}, "created_by": "ui"}
                state["gizmos"].append(gizmo)
                state["revision"] += 1
                return route.fulfill(status=201, json={"success": True, "gizmo": gizmo})
            if path == "/api/gizmos":
                if not state["enabled"]:
                    return route.fulfill(json={"success": False, "disabled": True})
                return route.fulfill(json={"success": True, "revision": state["revision"],
                                           "gizmos": state["gizmos"], "types": types})
            if path.endswith("/data"):
                return route.fulfill(json={"success": True, "data": {"label": "Claude Code", "windows": []}})
            if path.startswith("/api/"):
                return route.fulfill(json={})
            file = WEB / path.lstrip("/")
            if file.is_file():
                ctype = {".js": "application/javascript", ".css": "text/css", ".html": "text/html"}.get(file.suffix, "text/plain")
                return route.fulfill(body=file.read_bytes(), content_type=ctype)
            return route.fulfill(status=404, body="missing")

        page.route("**/*", route)
        page.goto("http://cuttle.test/gizmos_page.html")
        page.get_by_text("Gizmos is disabled.", exact=False).wait_for()
        assert page.locator("#gizmosCreate").is_hidden()
        state["enabled"] = True
        page.locator("#refreshGizmos").click()
        page.locator("#gizmosCreate").wait_for(state="visible")
        choose(page, page.locator("#gizmoCreateAgent"), "claude")
        choose(page, page.locator("#gizmoCreateDock"), "float")
        page.locator("#gizmosCreateForm button[type=submit]").click()
        page.locator('[data-gizmo-item="usage-meter-1"]').wait_for()
        assert state["created"] == [{"type": "usage_meter", "placement": {"dock": "float"},
                                     "config": {"agent": "claude"}}]
        page.screenshot(path=str(tmp_path / "gizmos-app.png"))
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
        browser.close()


def test_claude_meter_api_credit_row(harness):
    a = harness["apiCredit"]
    # Legacy api_credit=true reads as the "both" billing view.
    assert a["key"] == "usage:claude+both" and a["plainKey"] == "usage:claude"
    assert a["apiKey"] == "usage:claude+api" and a["currentKey"] == "usage:claude+current"
    # Any agent with an API side keys its view (the server strips billing from the rest).
    assert a["cursorKey"] == "usage:cursor+api" and a["currentTip"]
    assert a["cursorApiLabel"] == "API" and a["hasBilling"] == [True, False]
    assert a["picked"] == "api_credit" and a["pinned"] == "weekly"
    assert a["rowText"] and a["detail"]
    assert harness["uncapped"] == {"value": "$202.00 spent by Cuttle this month", "noBar": True,
                                    "warn": True, "link": True, "quiet": True}


def test_popover_and_popout_grow_with_interface_text_size():
    # Interface text size scales font sizes only: a px popover width stayed put
    # while the text grew, and the Remove button scrolled out sideways.
    css = (WEB / "css" / "gizmos.css").read_text(encoding="utf-8")
    assert "width: 25em;" in css and "width: 300px;" not in css
    assert ".shell-gizmo-popover-actions { display: flex; flex-wrap: wrap;" in css
    # The pop-out window clips overflow, so the page asks the host to grow it.
    main = (REPO / "electron" / "main.js").read_text(encoding="utf-8")
    preload = (REPO / "electron" / "preload.js").read_text(encoding="utf-8")
    page = (WEB / "js" / "gizmos" / "gizmo_popout.js").read_text(encoding="utf-8")
    assert "ipcMain.handle('gizmo-popout-fit'" in main and "w.webContents === event.sender" in main
    assert "gizmo-popout-fit" in preload and "bridge.fitPopout(w, h)" in page
