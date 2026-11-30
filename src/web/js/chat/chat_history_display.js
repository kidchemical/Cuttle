/* History panel view options: the cog popover beside the history search.

   Owner: the persisted view prefs (layout, row dividers, which chips a row
   shows), the popover open/close and the body classes the CSS keys off.
   `chat_history_panel.js` asks `layout()` when it paints; a layout change
   calls `host.onLayoutChange()` so the page repaints the list. */
(function (root) {
    'use strict';

    // Key predates the layout/divider options; kept so existing prefs carry over.
    const STORAGE_KEY = 'chatHistoryDisplayFilters';
    const LAYOUTS = ['projects', 'recent'];
    const DEFAULTS = Object.freeze({
        layout: 'projects',
        dividers: false,
        project: false,
        worktree: true,
        branch: true,
        agent: true,
        allAgents: false,
        commands: false,
    });

    function readPrefs(storage) {
        let stored = {};
        try { stored = JSON.parse((storage && storage.getItem(STORAGE_KEY)) || '{}') || {}; } catch (_) {}
        const prefs = Object.assign({}, DEFAULTS, stored);
        if (!LAYOUTS.includes(prefs.layout)) prefs.layout = DEFAULTS.layout;
        return prefs;
    }

    /** host: { doc, storage, onLayoutChange } */
    function create(host) {
        const doc = host.doc;
        const storage = host.storage;
        let prefs = readPrefs(storage);
        let popover = null;
        let button = null;

        function applyClasses() {
            const body = doc.body;
            body.classList.toggle('history-hide-project', !prefs.project);
            body.classList.toggle('history-hide-worktree', !prefs.worktree);
            body.classList.toggle('history-hide-branch', !prefs.branch);
            body.classList.toggle('history-hide-agents', !prefs.agent);
            body.classList.toggle('history-last-agent-only', prefs.agent && !prefs.allAgents);
            body.classList.toggle('history-hide-commands', !prefs.commands);
            body.classList.toggle('history-row-dividers', !!prefs.dividers);
            body.classList.toggle('history-layout-recent', prefs.layout === 'recent');
        }

        function syncInputs() {
            if (!popover) return;
            popover.querySelectorAll('[data-history-display-pref]').forEach((input) => {
                const key = input.dataset.historyDisplayPref;
                input.checked = input.type === 'radio' ? prefs[key] === input.value : !!prefs[key];
            });
        }

        function setOpen(open) {
            if (!popover || !button) return;
            popover.hidden = !open;
            button.setAttribute('aria-expanded', open ? 'true' : 'false');
        }

        function onChange(event) {
            const input = event.target.closest('[data-history-display-pref]');
            if (!input) return;
            const key = input.dataset.historyDisplayPref;
            const before = prefs.layout;
            prefs[key] = input.type === 'radio' ? input.value : input.checked;
            try { storage.setItem(STORAGE_KEY, JSON.stringify(prefs)); } catch (_) {}
            applyClasses();
            if (prefs.layout !== before && typeof host.onLayoutChange === 'function') host.onLayoutChange();
        }

        function setup() {
            button = doc.getElementById('chatHistoryViewButton');
            popover = doc.getElementById('chatHistoryViewOptions');
            applyClasses();
            if (!button || !popover) return;
            syncInputs();
            button.addEventListener('click', (event) => {
                event.stopPropagation();
                setOpen(popover.hidden);
            });
            popover.addEventListener('click', (event) => event.stopPropagation());
            popover.addEventListener('change', onChange);
            doc.addEventListener('click', (event) => {
                if (popover.hidden || popover.contains(event.target) || button.contains(event.target)) return;
                setOpen(false);
            });
            // Capture phase: Escape closes only the popover, not the whole panel
            // (the page's Escape shortcut would otherwise close it too).
            doc.addEventListener('keydown', (event) => {
                if (event.key !== 'Escape' || popover.hidden) return;
                event.stopPropagation();
                event.preventDefault();
                setOpen(false);
                button.focus();
            }, true);
        }

        return {
            setup,
            layout: () => prefs.layout,
        };
    }

    root.CuttleChatHistoryDisplay = { STORAGE_KEY, DEFAULTS, readPrefs, create };
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = root.CuttleChatHistoryDisplay;
    }
})(globalThis);
