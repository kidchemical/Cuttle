"""History panel cog: switch to the Recent-first layout and toggle row dividers."""
from __future__ import annotations

import os
import time

from .test_chat_action_card_render import _open_card_chat
from .test_chat_history_scroll import HistoryWorld
from .test_shared_diff_modal import browser, static_server  # noqa: F401


class TwoProjectWorld(HistoryWorld):
    def __init__(self):
        super().__init__()
        now = time.time() * 1000
        # Interleave two projects so grouped and flat order differ.
        self.sessions = [
            dict(id=2000 + i, session_name=f'Chat {i}', message_count=2,
                 last_message_time=now - i * 1000,
                 **(dict(project_id=1, project_name='Cuttle', project_path='/repo/Cuttle') if i % 2 == 0
                    else dict(project_id=2, project_name='Other', project_path='/repo/Other')))
            for i in range(12)
        ]


def _rows(frame):
    return frame.locator('#chatHistory').evaluate('''el => ({
        ids: Array.from(el.querySelectorAll('.chat-history-item')).map(r => r.dataset.sessionId),
        headers: el.querySelectorAll('.history-section-title').length,
        more: el.querySelectorAll('.history-show-all-btn').length,
    })''')


def test_recent_layout_and_dividers(browser, static_server):
    page, frame, errors = _open_card_chat(browser, static_server, TwoProjectWorld())
    try:
        frame.locator('html').evaluate('() => window.openChatHistoryPanel()')
        # Project groups start collapsed, so wait on headers, not rows.
        frame.locator('#chatHistory .history-section-title').first.wait_for()
        assert _rows(frame)['headers'] >= 2

        frame.locator('#chatHistoryViewButton').click()
        frame.locator('#chatHistoryViewOptions').wait_for()
        frame.locator('#chatHistoryViewOptions input[value="recent"]').check()
        flat = _rows(frame)
        assert flat['headers'] == 0
        assert flat['ids'] == [str(2000 + i) for i in range(5)], flat
        assert flat['more'] == 1

        frame.locator('#chatHistoryViewOptions input[data-history-display-pref="dividers"]').check()
        border = frame.locator('#chatHistory .chat-history-item').first.evaluate(
            'r => getComputedStyle(r).borderBottomStyle')
        assert border == 'solid'
        shot = os.environ.get('CUTTLE_E2E_SHOT')
        if shot:
            page.screenshot(path=shot)

        frame.locator('html').press('Escape')
        assert frame.locator('#chatHistoryViewOptions').is_hidden()
        # Escape closes only the popover, never the history panel behind it.
        assert frame.locator('.chat-history-panel').evaluate("p => p.classList.contains('open')")
        frame.locator('#chatHistory .history-show-all-btn').click()
        assert len(_rows(frame)['ids']) == 10

        frame.locator('#chatHistoryViewButton').click()
        frame.locator('#chatHistoryViewOptions input[value="projects"]').check()
        assert _rows(frame)['headers'] >= 2
        assert not errors
    finally:
        page.close()
