"""History panel: a parent row's sub-agent toggle collapses and expands its children."""
from __future__ import annotations

import re
import time
from urllib.parse import urlparse

from .test_chat_action_card_render import _open_card_chat
from .test_chat_history_scroll import HistoryWorld
from .test_shared_diff_modal import browser, static_server  # noqa: F401


class SubagentWorld(HistoryWorld):
    def __init__(self):
        super().__init__()
        now = time.time() * 1000
        base = dict(message_count=2, project_id=1, project_name='Cuttle', project_path='/repo/Cuttle')
        parent = dict(base, id=3000, session_name='Parent chat', last_message_time=now + 5000)
        kids = [dict(base, id=3001 + i, session_name=f'Kid {i}', origin='subagent',
                     parent_session_id=3000, last_message_time=now + 4000 - i)
                for i in range(2)]
        # The fixture opens chat 42. Its project is the one expanded by default.
        current = dict(base, id=42, session_name='Cards', last_message_time=now)
        self.sessions = [parent, *kids, current, *self.sessions]


def _group_collapsed(frame):
    return frame.locator('#chatHistory').evaluate('''el => {
        const g = el.querySelector('.history-subagent-group[data-parent-session-id="3000"]');
        return g ? g.classList.contains('is-collapsed') : null;
    }''')


def test_subagent_toggle_collapses_and_expands(browser, static_server):
    world = SubagentWorld()
    page, frame, errors = _open_card_chat(browser, static_server, world)
    try:
        frame.locator('html').evaluate('() => window.openChatHistoryPanel()')
        toggle = frame.locator(
            '#chatHistory .chat-history-item[data-session-id="3000"] .history-subagent-toggle')
        toggle.wait_for()
        assert _group_collapsed(frame) is True
        toggle.click()
        assert _group_collapsed(frame) is False
        toggle = frame.locator(
            '#chatHistory .chat-history-item[data-session-id="3000"] .history-subagent-toggle')
        toggle.click()
        assert _group_collapsed(frame) is True
        assert not errors
    finally:
        page.close()


def _toggle(frame):
    return frame.locator(
        '#chatHistory .chat-history-item[data-session-id="3000"] .history-subagent-toggle')


def _ensure_panel_open(frame):
    frame.locator('html').evaluate('''() => {
        const p = document.querySelector('.chat-history-panel');
        if (!p.classList.contains('open')) window.openChatHistoryPanel();
    }''')


def test_history_opens_with_groups_collapsed_even_for_the_current_child(browser, static_server):
    world = SubagentWorld()
    page, frame, errors = _open_card_chat(browser, static_server, world)
    try:
        frame.locator('html').evaluate("""() => {
            localStorage.setItem('cuttle.historySubagentExpand', '{"3000":"expanded"}');
        }""")
        frame.locator('html').evaluate('() => window.openChatHistoryPanel()')
        _toggle(frame).wait_for()
        assert _group_collapsed(frame) is True
        _toggle(frame).click()
        frame.locator('#chatHistory .chat-history-item[data-session-id="3001"]').click()
        frame.locator('#chatHistory .chat-history-item.active[data-session-id="3001"]').wait_for(state='attached')
        _ensure_panel_open(frame)
        assert _group_collapsed(frame) is True
        _toggle(frame).click()
        assert _group_collapsed(frame) is False
        frame.locator('html').evaluate('() => window.closeChatHistoryPanel()')
        _ensure_panel_open(frame)
        assert _group_collapsed(frame) is True
        assert not errors
    finally:
        page.close()


def test_repaint_during_a_press_does_not_eat_the_toggle_click(browser, static_server):
    world = SubagentWorld()
    page, frame, errors = _open_card_chat(browser, static_server, world)
    try:
        frame.locator('html').evaluate('() => window.openChatHistoryPanel()')
        _toggle(frame).wait_for()
        _toggle(frame).click()
        assert _group_collapsed(frame) is False
        # Let the panel's slide-in finish so the button sits at its final spot.
        frame.locator('.chat-history-panel').evaluate(
            "p => new Promise((ok) => { const t = () => p.classList.contains('hist-slide') ? setTimeout(t, 20) : ok(); t(); })")
        box = _toggle(frame).bounding_box()
        assert box and box['x'] >= 0, box
        page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        page.mouse.down()
        # Queue a repaint during the press, then paint again from the click.
        frame.locator('html').evaluate('''() => {
            const el = document.getElementById('chatHistory');
            CuttleChatHistoryView.paint(el, el.innerHTML + '<!-- older -->');
            const toggle = el.querySelector('[data-session-id="3000"] .history-subagent-toggle');
            toggle.addEventListener('click', () => {
                CuttleChatHistoryView.paint(el, el.innerHTML + '<!-- latest -->');
            }, {once: true});
        }''')
        page.mouse.up()
        assert frame.locator('#chatHistory').evaluate("""el => new Promise(resolve => {
            setTimeout(() => resolve(el.innerHTML.includes('<!-- latest -->')
                && !el.innerHTML.includes('<!-- older -->')), 0);
        })""")
        assert _group_collapsed(frame) is True
        assert not errors
    finally:
        page.close()


def test_search_group_collapses_and_stays_collapsed_after_late_matches(browser, static_server):
    from playwright.sync_api import expect

    world = SubagentWorld()
    for row in world.sessions[:3]:
        row['session_name'] += ' Family match'
    page, frame, errors = _open_card_chat(browser, static_server, world)
    try:
        _ensure_panel_open(frame)
        with page.expect_request('**/api/auth/sessions/search?*'):
            frame.locator('#searchInput').fill('Family match')
            expect(_toggle(frame)).to_have_attribute('aria-expanded', 'true')
            _toggle(frame).click()
            expect(_toggle(frame)).to_have_attribute('aria-expanded', 'false')

        # A delayed content match repaints the same parent and children.
        page.wait_for_function('true')
        world.searches.pop().fulfill(json={'success': True, 'sessions': [
            dict(row, match='title', snippet='Found in messages') for row in world.sessions[:3]
        ]})
        parent = frame.locator('#chatHistory .chat-history-item[data-session-id="3000"]')
        expect(parent.locator('.history-search-snippet')).to_have_text('Found in messages')
        expect(_toggle(frame)).to_have_attribute('aria-expanded', 'false')
        _toggle(frame).click()
        expect(_toggle(frame)).to_have_attribute('aria-expanded', 'true')
        frame.locator('html').evaluate('() => window.closeChatHistoryPanel()')
        _ensure_panel_open(frame)
        expect(frame.locator('#searchInput')).to_have_value('Family match')
        expect(_toggle(frame)).to_have_attribute('aria-expanded', 'false')
        assert not errors
    finally:
        page.close()


def test_parent_menu_marks_all_descendants_through_search_and_paging(browser, static_server):
    from playwright.sync_api import expect

    class AttentionWorld(SubagentWorld):
        def __init__(self):
            super().__init__()
            parent, kid, *_ = self.sessions
            self.sessions += [
                dict(kid, id=sid, session_name=f'Kid {sid}', last_message_time=kid['last_message_time'] - sid)
                for sid in range(3003, 3007)
            ]
            self.sessions += [
                dict(kid, id=3007, session_name='Grandchild', parent_session_id=3006),
                dict(kid, id=3008, session_name='Supervised chat', supervisor_session_id=parent['id'],
                     parent_session_id=None, origin='web', project_id=None, project_path='', project_name=''),
            ]
            self.family = {row['id']: row for row in self.sessions if 3000 <= row['id'] <= 3008}
            self.attention_writes = []
            for sid, row in self.family.items():
                row['attention'] = dict(reply_id=sid * 2, read_id=sid * 2, hasUnread=False,
                                        unreadIsError=False, awaitingInput=False, revision=1)

        def handle(self, route):
            path = urlparse(route.request.url).path
            if route.request.method == 'PUT' and path.endswith('/attention'):
                sid = int(path.split('/')[-2])
                data = route.request.post_data_json
                if sid == 42 and 'through_id' in data:
                    return super().handle(route)  # The fixture opens chat 42 and acknowledges its history.
                data.pop('id')  # Transport id for the client's durable outbox.
                self.attention_writes.append((sid, data))
                row = self.family[sid]
                attention = dict(row['attention'], revision=row['attention']['revision'] + 1)
                if 'through_id' in data:
                    attention['read_id'] = data['through_id']
                attention['hasUnread'] = bool(data.get('unread') or attention['reply_id'] > attention['read_id'])
                row['attention'] = attention
                return route.fulfill(json={'success': True, 'attention': attention})
            return super().handle(route)

    world = AttentionWorld()
    page, frame, errors = _open_card_chat(browser, static_server, world)
    try:
        page.evaluate("""() => {
            window.historyTestToasts = [];
            window.addEventListener('message', ({data}) => {
                if (data?.type === 'cuttle-toast') window.historyTestToasts.push(data.message);
            });
        }""")
        _ensure_panel_open(frame)
        menu = frame.locator('#historyItemOverflowMenu')
        parent = frame.locator('#chatHistory .chat-history-item[data-session-id="3000"]')
        search = frame.locator('#searchInput')
        search.fill('Parent chat')
        expect(frame.locator('#chatHistory .chat-history-item')).to_have_count(1)
        parent.locator('.chat-menu-btn').click()
        menu.get_by_role('menuitem', name='Mark all as unread', exact=True).click()
        unread_class = re.compile(r'\bhas-unread\b')
        expect(parent).to_have_class(unread_class)
        page.wait_for_function("window.historyTestToasts.includes('Marked all as unread')", timeout=5000)

        frame.locator('#historySearchClear').click()
        expect(frame.locator('#chatHistory .chat-history-item[data-session-id="3006"]')).to_have_count(0)
        _toggle(frame).click()
        leaf = frame.locator('#chatHistory .chat-history-item[data-session-id="3001"]')
        leaf.locator('.chat-menu-btn').click()
        expect(menu.get_by_role('menuitem', name='Mark as unread', exact=True)).to_be_visible()
        expect(menu.locator('[data-history-group-attention]')).to_have_count(0)
        _toggle(frame).click()
        assert _group_collapsed(frame) is True
        expect(parent.locator('.history-subagent-count-badge')).to_have_class(unread_class)

        parent.locator('.chat-menu-btn').click()
        menu.get_by_role('menuitem', name='Mark all as read', exact=True).click()
        expect(parent.locator('.history-subagent-count-badge')).not_to_have_class(unread_class)
        page.wait_for_function("window.historyTestToasts.includes('Marked all as read')", timeout=5000)
        assert sorted(world.attention_writes, key=lambda write: write[0]) == [
            (sid, data)
            for sid in sorted(world.family)
            for data in ({'unread': True}, {'through_id': sid * 2})
        ]
        assert all(not row['attention']['hasUnread'] for row in world.family.values())
        assert not errors
    finally:
        page.close()
