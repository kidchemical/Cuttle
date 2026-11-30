"""History view options: the cog popover prefs and the Recent-first layout.

Runs the real modules under node: `CuttleChatHistoryDisplay.readPrefs`
(layout validation, legacy prefs carry over) and
`CuttleChatHistoryView.recentHistoryGroup` (unread first, then recency).
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CHAT = REPO_ROOT / "src" / "web" / "js" / "chat"
HTML = REPO_ROOT / "src" / "web" / "chat_page.html"

node_only = pytest.mark.skipif(shutil.which("node") is None, reason="node not available")

HARNESS = """
const D = require(process.env.MOD_DISPLAY);
require(process.env.MOD_VIEW);
const V = globalThis.CuttleChatHistoryView;
const store = (raw) => ({ getItem: () => raw });
const out = {};
out.defaults = D.readPrefs(store(null));
out.legacy = D.readPrefs(store(JSON.stringify({ project: true, agent: false })));
out.badLayout = D.readPrefs(store(JSON.stringify({ layout: 'grid' }))).layout;
out.recent = D.readPrefs(store(JSON.stringify({ layout: 'recent', dividers: true })));
const entries = [
  { sessionId: 1, updated: 100 },
  { sessionId: 2, updated: 300 },
  { sessionId: 3, updated: 200 },
  { sessionId: 4, updated: 50 },
];
const unread = new Set([4, 3]);
const g = V.recentHistoryGroup(entries, { hasUnread: (id) => unread.has(id) });
out.order = g.entries.map((e) => e.sessionId);
out.key = g.project.key;
out.plain = V.recentHistoryGroup(entries, {}).entries.map((e) => e.sessionId);
process.stdout.write(JSON.stringify(out));
"""


@node_only
def test_prefs_and_recent_order():
    env = dict(os.environ,
               MOD_DISPLAY=str(CHAT / "chat_history_display.js"),
               MOD_VIEW=str(CHAT / "chat_history_view.js"))
    res = subprocess.run(["node", "-e", HARNESS], capture_output=True, text=True, encoding="utf-8", env=env, check=True)
    out = json.loads(res.stdout)
    assert out["defaults"]["layout"] == "projects"
    assert out["defaults"]["dividers"] is False
    assert out["legacy"]["project"] is True and out["legacy"]["agent"] is False
    assert out["legacy"]["layout"] == "projects"
    assert out["badLayout"] == "projects"
    assert out["recent"]["layout"] == "recent" and out["recent"]["dividers"] is True
    # Unread first (newest first among them), then everything else by recency.
    assert out["order"] == [3, 4, 2, 1]
    assert out["plain"] == [2, 3, 1, 4]
    assert out["key"] == "__recent__"


def test_cog_replaces_funnel_and_offers_layouts():
    html = HTML.read_text(encoding="utf-8")
    assert 'id="chatHistoryViewButton"' in html
    assert "chatHistoryFilterButton" not in html
    assert 'data-history-display-pref="layout"' in html
    assert 'value="recent"' in html and 'value="projects"' in html
    assert 'data-history-display-pref="dividers"' in html
    assert html.index("/js/chat/chat_history_display.js") < html.index("/js/chat/chat_page.js?v=")
