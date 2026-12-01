"""Chat supervision UI: pure view-model (node) and the chat page in a browser.

* node — chip/badge/history/queued rows and the "Supervise this chat…"
  payload validation in ``src/web/js/chat/chat_supervision_model.js``
* browser — header pills stay hidden while ``chat_supervision`` is off or the
  flag lookup fails, appear when it turns on in-page, the chip popover shows
  skipped checks and pauses, a queued message cancels, and the chat menu
  opens the dialog that POSTs a supervise request
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest

from .test_chat_action_card_render import CardWorld, _open_card_chat
from .test_shared_diff_modal import browser, static_server  # noqa: F401

MODEL = Path(__file__).resolve().parents[2] / "web" / "js" / "chat" / "chat_supervision_model.js"

HARNESS = r"""
const M = require(process.env.MODEL);
const now = 1_800_000_000;
const sched = {id: 's1', state: 'pending', supervisor: 'CH-000001', target: 'CH-000002', every: 900,
  next_check: now + 600, agent: 'cursor', required_branch: 'dev/x', forbidden_branches: ['main'],
  violations: ['on forbidden branch main'], last_seen: {state: 'busy', tasks: [{done: 2, total: 5}]},
  history: [
    {at: now - 60, outcome: 'skipped', detail: {reason: 'busy'}},
    {at: now - 960, outcome: 'skipped', detail: {reason: 'unchanged'}},
    {at: now - 1860, outcome: 'woke', detail: {state: 'idle_with_work', already_waiting: true}},
    {at: now - 2760, outcome: 'violation', detail: {state: 'busy', violations: ['on forbidden branch main']}},
  ]};
const paused = Object.assign({}, sched, {state: 'paused', paused_at: now - 3 * 86400});
const v = M.view({supervising: [sched], supervised_by: [paused],
  queued: [{id: 'q1', from: 'CH-000001', text: 'next\n  step'}]}, now, {locale: 'en-US'});
const timed = M.view({supervising: [Object.assign({}, paused, {paused_until: now + 3600})]},
  now, {locale: 'en-US'});
const bad = M.supervisePayload({target: 'CH-000002', agent: '', every: 7, instructions: ' ',
  requiredBranch: 'main', forbidden: 'main, master'});
const good = M.supervisePayload(Object.assign(M.dialogDefaults({handle: 'CH-000002', branch: 'dev/x'}),
  {agent: 'codex', worker: 'cursor auto, codex terra', forbidden: ' main ,, master '}));
console.log(JSON.stringify({
  intervals: [300, 3600, 5400, 45].map(M.fmtInterval),
  chip: v.chips[0], badge: v.badges[0], queued: v.queued[0], warn: v.warn, empty: v.empty,
  emptyView: M.view({}, now), due: M.nextLabel(Object.assign({}, sched, {next_check: now - 1}), now),
  pausedChip: timed.chips[0], pauseChoices: M.PAUSE_CHOICES.map((c) => c.id),
  pauseBodies: ['1h', '4h', 'indefinite', 'nonsense'].map((id) => M.pauseBody(id, now * 1000)),
  tomorrow: M.pauseBody('tomorrow', now * 1000),
  bad, good,
  pins: M.pinChoices({models: ['a', {id: 'b', label: 'B'}], efforts: ['low'], model_efforts: {b: ['x', 'y']}}, 'b'),
  noPins: M.pinChoices({supports_model_pin: false, supports_effort: false, models: ['a'], efforts: ['low']}, ''),
  picked: M.supervisePayload(Object.assign(M.dialogDefaults({handle: 'CH-000002',
    tasks: [{id: 'own', title: 'Own', selected: true}, {id: 'proj', scope: 'project'}]}),
    {agent: 'codex', model: 'b', effort: 'x', taskIds: ['proj', 'ghost']})).body,
  edit: M.dialogDefaults({handle: 'CH-000002', tasks: [{id: 'own', selected: true}, {id: 'proj'}]},
    {id: 's9', agent: 'codex', model: 'b', effort: 'x', every: 600, instructions: 'mine',
     forbidden_branches: ['main', 'prod'], model_tiers: {worker: ['cursor auto']}, task_ids: ['proj']}),
  pbDefaults: M.dialogDefaults({handle: 'CH-000002', playbook: {id: 'pb', name: 'Strict', every: 600, agent: 'codex',
    instructions: 'Be strict', forbidden_branches: ['main'], model_tiers: {worker: ['cursor auto']},
    checkpoints: {tests: {when: 'fail', do: ['supervisor:rev']}}}}),
  policy: M.dialogDefaults({handle: 'CH-000002', branches: ['dev/x', 'main', 'feature']}),
  policyEdit: M.dialogDefaults({handle: 'CH-000002'}, {id: 's1', involve_user: 'never', nudge: 'template'}),
  picker: [
    M.taskPickerView([{id: 'a'}, {id: 'b'}, {id: 'c'}, {id: 'd'}, {id: 'e', selected: true}], ''),
    M.taskPickerView([{id: 'a', title: 'Rig'}, {id: 'b', title: 'Blend'}, {id: 'c', title: 'rigging'}], 'RIG'),
    M.taskPickerView([{id: 'a'}, {id: 'b'}], ''),
  ],
  branchOpts: M.branchOptions(['dev', 'main'], ['gone', 'main']),
  noFocus: M.supervisePayload(Object.assign(M.dialogDefaults({handle: 'CH-000002'}), {agent: 'codex'})),
  found: M.scheduleById({supervising: [{id: 'a'}], supervised_by: [{id: 'b', target: 'CH-000002'}]}, 'b'),
  wakes: M.wakesText({milestone: {do: ['wake']}, repeat_failures: {n: 4}}),
  opBadges: [
    {origin: 'chat_ops', chat_op_kind: 'checkin', parent_label: 'Supervision check-in'},
    {origin: 'chat_ops', parent_label: 'Supervision check-in'},
    {origin: 'chat_ops', chat_op_kind: 'send', parent_label: 'Sent by CH-000007'},
    {origin: 'chat_ops', parent_label: 'Background work finished'},
    {origin: 'subagent', parent_label: 'Parent chat'}, null,
  ].map((o) => M.chatOpBadge(o)),
  checkin: M.checkinHtml('/claude **Check-in for CH-000002**: idle.\n\n**Your job:** keep it moving.',
    (t) => '[H:' + t + ']', (t) => '[B:' + t + ']'),
  checkinOneLine: M.checkinHtml('just one line', (t) => t, (t) => t),
  bubbleCheckin: M.userBubbleHtml({kind: 'checkin'}, 'a\nb', (t) => 'H' + t, (t) => 'B' + t),
  bubblePlain: M.userBubbleHtml({kind: 'send'}, 'a\nb', (t) => 'H' + t, (t) => 'B' + t),
  bubbleNone: M.userBubbleHtml(null, 'a\nb', (t) => 'H' + t, (t) => 'B' + t),
}));
"""


def _model():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    out = subprocess.run([node, "-e", HARNESS], capture_output=True, text=True, timeout=30,
                         env={**os.environ, "MODEL": str(MODEL)}, encoding="utf-8")
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_model_view_rows_and_payload():
    r = _model()
    assert r["intervals"] == ["5m", "1h", "90m", "45s"]
    # Rows Cuttle sent (not the user) name their kind; older rows read it from the label.
    assert [b and (b["kind"], b["label"]) for b in r["opBadges"]] == [
        ("checkin", "Supervision check-in"), ("checkin", "Supervision check-in"),
        ("send", "Sent by CH-000007"), ("notice", "Background work finished"), None, None]
    chip = r["chip"]
    # Header chips stay short; who / since when / rules live in the popover, each said once.
    assert chip["text"].startswith("Supervising · next ")
    assert chip["title"] == "Supervising CH-000002"
    d = chip["details"]
    assert d["status"].startswith("Next check ") and d["status"].endswith(" · every 15m") and d["hint"] == ""
    assert d["facts"] == [{"label": "Branch rules", "value": "stay on dev/x · never main"},
                          {"label": "Last seen", "value": "working · 2/5 tasks done"}]
    assert chip["rules"] == "stay on dev/x · never main" and chip["tasks"] == "2/5 tasks done"
    assert [h["text"] for h in chip["history"]] == [
        "skipped, busy", "skipped, no change",
        "woke supervisor (idle with open tasks), previous check-in still pending",
        "rule broken, woke supervisor (working)"]
    assert [h["tone"] for h in chip["history"]] == ["muted", "muted", "active", "warn"]
    assert r["badge"]["paused"] is True
    assert r["badge"]["text"] == "Supervised · Paused" and r["badge"]["title"] == "Supervised by CH-000001"
    b = r["badge"]["details"]
    assert b["status"].startswith("Since ") and b["status"].endswith(" · until you resume it")
    assert b["hint"].startswith("Nothing checks this chat")
    assert r["badge"]["next"] == "paused"
    assert r["pausedChip"]["text"] == "Supervising · Paused"
    assert " · resumes " in r["pausedChip"]["details"]["status"]
    assert r["wakes"] == "Tasks milestones, repeated failures (4×)"
    # Pausing offers timed options first and an indefinite one last.
    assert r["pauseChoices"] == ["1h", "4h", "tomorrow", "indefinite"]
    assert r["pins"] == {"models": [{"id": "a", "label": "a"}, {"id": "b", "label": "B"}], "efforts": ["x", "y"]}
    assert r["noPins"] == {"models": [], "efforts": []}
    assert "model" not in r["picked"] and "effort" not in r["picked"] and "agent" not in r["picked"]
    assert r["picked"]["task_ids"] == ["proj"]  # unknown ids dropped
    assert "task_ids" not in r["good"]["body"]  # no lists offered: follow whatever appears
    e = r["edit"]
    assert e["editId"] == "s9" and e["agent"] == "codex" and e["model"] == "b" and e["every"] == 600
    assert e["forbidden"] == ["main", "prod"] and e["worker"] == "cursor auto" and e["instructions"] == "mine"
    assert [(t["id"], t["selected"]) for t in e["tasks"]] == [("own", False), ("proj", True)]
    assert r["found"]["target"] == "CH-000002"
    pb = r["pbDefaults"]
    assert pb["playbookName"] == "Strict" and pb["every"] == 600 and pb["agent"] == "codex"
    assert pb["forbidden"] == ["main"] and pb["worker"] == "cursor auto" and pb["instructions"] == "Be strict"
    assert {k: v["on"] for k, v in pb["checkpoints"].items()} == {
        "milestone": False, "tests": True, "repeat_failures": False, "watched_paths": False,
        "job_finished": False, "log_stalled": False, "gpu_overlap": False}
    assert pb["checkpoints"]["tests"]["do"] == "supervisor:rev" and pb["checkpoints"]["tests"]["when"] == "fail"
    assert r["pauseBodies"] == [{"hours": 1}, {"hours": 4}, {"indefinite": True}, {"hours": 1}]
    assert r["tomorrow"]["until"] > 1_800_000_000
    assert r["queued"]["preview"] == "next step"
    assert r["warn"] is True and r["empty"] is False and r["emptyView"]["empty"] is True
    assert r["due"] == "checking…"
    assert r["bad"]["ok"] is False and len(r["bad"]["errors"]) == 2  # Focus and agent are optional
    # Settings, not prose: policy fields default, round-trip, and reach the body.
    pol = r["policy"]
    assert pol["instructions"] == "" and pol["involveUser"] == "blocked" and pol["nudge"] == "agent"
    assert pol["forbidden"] == ["main"]  # default names only branches the repo has
    assert r["policyEdit"]["involveUser"] == "never" and r["policyEdit"]["nudge"] == "template"
    nf = r["noFocus"]
    assert nf["ok"] and nf["body"]["instructions"] == "" and nf["body"]["involve_user"] == "blocked"
    assert nf["body"]["nudge"] == "agent"
    # Tasks picker: three up front plus anything checked; search finds the rest.
    assert r["picker"][0] == {"ids": ["a", "b", "c"], "hidden": 2, "hiddenSelected": 1, "searchable": True}
    assert r["picker"][1]["ids"] == ["a", "c"] and r["picker"][1]["hidden"] == 1
    assert r["picker"][2]["searchable"] is False
    assert r["branchOpts"] == ["dev", "main", "gone"]
    body = r["good"]["body"]
    assert r["good"]["ok"] and "agent" not in body and body["every"] == 900
    assert body["required_branch"] == "dev/x" and body["forbidden_branches"] == ["main", "master"]
    assert body["model_tiers"] == {"worker": ["cursor auto", "codex terra"]}


def _overview(now):
    sched = {"id": "sup1", "state": "pending", "supervisor": "CH-000042", "target": "CH-001548",
             "every": 900, "next_check": now + 600, "agent": "cursor", "required_branch": "dev/x",
             "forbidden_branches": ["main"], "violations": [], "last_seen": {"state": "busy"},
             "history": [{"at": now - 60, "outcome": "skipped", "detail": {"reason": "busy"}},
                         {"at": now - 960, "outcome": "woke", "detail": {"state": "idle_with_work"}}]}
    watched = dict(sched, id="sup2", supervisor="CH-001581", target="CH-000042",
                   violations=["on forbidden branch main"])
    return {"success": True, "schema_version": 1, "ok": True, "handle": "CH-000042",
            "supervising": [sched], "supervised_by": [watched],
            "queued": [{"id": "q1", "from": "CH-001581", "text": "Run the tests next"}]}


class SupervisionWorld(CardWorld):
    def __init__(self, flag=False):
        super().__init__([])
        self.flag = flag
        self.flags_ok = True
        self.posts = []
        self.overview = _overview(time.time())

    def handle(self, route):
        req = route.request
        path = urlparse(req.url).path
        reply = lambda body, status=200: route.fulfill(  # noqa: E731
            status=status, content_type="application/json", body=json.dumps(body))
        if path == "/api/experimental/flags":
            if not self.flags_ok:
                return reply({"success": False}, 500)
            return reply({"success": True, "flags": [{"id": "chat_supervision", "enabled": self.flag}]})
        if path.startswith("/api/chat-ops/"):
            if not self.flag:
                return reply({"success": False, "disabled": True})
            if req.method == "POST":
                self.posts.append((path, json.loads(req.post_data or "{}")))
                if path.endswith("/pause"):
                    self.overview["supervising"][0]["state"] = "paused"
                    self.overview["supervising"][0]["paused_at"] = time.time() - 120
                    body = json.loads(req.post_data or "{}")
                    if body.get("hours"):
                        self.overview["supervising"][0]["paused_until"] = (
                            time.time() + float(body["hours"]) * 3600)
                if path.endswith("/q1/cancel"):
                    self.overview["queued"] = []
                if path == "/api/chat-ops/supervise":
                    return reply({"success": True, "operation": {"id": "new", "actor": 77}})
                return reply({"success": True, "operation": {"id": path.split("/")[-2]}})
            if path.endswith("/defaults"):
                return reply({"success": True, "handle": "CH-000042", "branch": "dev/x",
                              "execution_path": "/repo", "worktree": False,
                              "branches": ["dev/x", "main", "master", "feature"],
                              "tasks": [{"id": f"t{i}", "title": f"List {i}", "done": 0, "total": 2,
                                         "selected": i == 0} for i in range(5)]})
            return reply(self.overview)
        if path == "/api/agents":
            return reply({"success": True, "agents": [{"id": "cursor", "label": "Cursor"},
                                                      {"id": "codex", "label": "Codex"}]})
        return super().handle(route)


def _toggle_flag(frame, world, on):
    world.flag = on
    frame.locator("html").evaluate(
        "() => window.postMessage({type: 'cuttle-experimental-flags-changed'}, location.origin)")


def test_pills_hidden_until_flag_then_popover_pause_and_queue_cancel(browser, static_server):
    from playwright.sync_api import expect
    world = SupervisionWorld(flag=False)
    page, frame, errors = _open_card_chat(browser, static_server, world)
    page.on("dialog", lambda d: d.accept())
    try:
        slot = frame.locator("#chatSupervisionSlot")
        page.wait_for_timeout(500)
        expect(slot).to_be_hidden()
        frame.locator("#chatChromeMenuBtn").click()
        expect(frame.locator("#chatChromeMenuDropdown")).to_be_visible()
        expect(frame.locator("[data-sup-start]")).to_have_count(0)
        frame.locator("#chatChromeMenuBtn").click()

        _toggle_flag(frame, world, True)
        chip = slot.locator("[data-sup-open=chip]")
        expect(chip).to_contain_text("Supervising · next ")
        assert "is-active" in chip.get_attribute("class")
        badge = slot.locator("[data-sup-open=badge]")
        expect(badge).to_contain_text("Supervised · ")
        assert "is-warn" in badge.get_attribute("class")
        expect(slot.locator("[data-sup-open=queued]")).to_contain_text("1 queued")

        chip.click()
        pop = frame.locator(".chat-supervision-popover")
        expect(pop.locator(".chat-supervision-history li")).to_have_count(2)
        expect(pop.locator(".chat-supervision-history li").first).to_contain_text("skipped, busy")
        expect(pop.locator(".chat-supervision-head")).to_contain_text("Supervising CH-001548")
        expect(pop.locator(".chat-supervision-state")).to_have_text("Active")
        expect(pop.locator(".chat-supervision-status")).to_contain_text("every 15m")
        expect(pop.locator(".chat-supervision-head .cuttle-info[data-tooltip]")).to_have_count(1)
        page.screenshot(path=os.environ.get("SUPERVISION_SHOT", "/tmp/supervision_popover.png"))
        # A short viewport makes the popover scroll; the controls stay docked at its bottom edge.
        pop.evaluate("e => { e.style.maxHeight = '120px'; e.scrollTop = 0; }")
        assert pop.evaluate("e => e.scrollHeight > e.clientHeight")
        pop_box, dock_box = pop.bounding_box(), pop.locator(".chat-supervision-dock").bounding_box()
        assert abs((dock_box["y"] + dock_box["height"]) - (pop_box["y"] + pop_box["height"] - 1)) < 2
        pop.evaluate("e => { e.style.maxHeight = ''; }")
        pop.locator("[data-sup-act=pause-menu]").click()
        expect(pop.locator(".chat-supervision-pause-menu")).to_contain_text("Pause for how long?")
        pop.locator("[data-sup-pause='1h']").click()
        frame.locator("[data-sup-open=chip].is-paused").wait_for()
        assert world.posts[-1] == ("/api/chat-ops/operations/sup1/pause", {"hours": 1})
        expect(frame.locator("[data-sup-open=chip]")).to_have_text("Supervising · Paused")
        paused = frame.locator(".chat-supervision-popover")  # still open: the pause re-rendered it
        expect(paused.locator(".chat-supervision-state")).to_have_text("Paused")
        expect(paused.locator(".chat-supervision-status")).to_contain_text("No check-ins or wake-ups until then.")
        page.screenshot(path=os.environ.get("SUPERVISION_PAUSED_SHOT", "/tmp/supervision_paused.png"))

        badge.click()
        expect(frame.locator(".chat-supervision-popover")).to_contain_text("on forbidden branch main")
        slot.locator("[data-sup-open=queued]").click()
        frame.locator(".chat-supervision-popover [data-sup-act=cancel]").click()
        expect(slot.locator("[data-sup-open=queued]")).to_have_count(0)
        assert world.posts[-1][0] == "/api/chat-ops/operations/q1/cancel"

        _toggle_flag(frame, world, False)
        expect(slot).to_be_hidden()
        assert not errors
    finally:
        page.close()


def test_phone_header_groups_supervisors_and_edits_each_schedule(browser, static_server):
    from playwright.sync_api import expect
    world = SupervisionWorld(flag=True)
    world.overview["supervised_by"].append(dict(
        world.overview["supervised_by"][0], id="sup4", supervisor="CH-001582",
        state="paused", violations=[], instructions="Second supervisor focus",
    ))
    page, frame, errors = _open_card_chat(browser, static_server, world)
    try:
        page.set_viewport_size({"width": 360, "height": 780})
        badge = frame.locator("#chatSupervisionSlot [data-sup-open=badge]")
        expect(badge).to_have_count(1)
        expect(badge).to_have_accessible_name("⚠ 2 supervisors")
        assert badge.evaluate("el => getComputedStyle(el, '::before').content") == '"↓2!"'
        title = frame.locator("#chatSessionTitleText")
        title.evaluate("el => { el.textContent = 'Discuss how to improve the chat header on a phone'; }")
        assert title.evaluate("""el => {
            const title = el.getBoundingClientRect();
            const header = el.parentElement.getBoundingClientRect();
            const slot = document.getElementById('chatSupervisionSlot').getBoundingClientRect();
            return title.width >= 70 && title.height > 20 && title.right <= slot.left && slot.right < header.right;
        }""")

        badge.click()
        panel = frame.get_by_role("dialog", name="Supervision", exact=True)
        picker = panel.get_by_label("Supervisor", exact=True)
        expect(picker.locator("option")).to_have_text(["CH-001581", "CH-001582 · Paused"])
        expect(picker).to_be_focused()
        picker.press("Escape")
        expect(panel).to_have_count(0)
        expect(badge).to_be_focused()

        for op_id, handle, state in [
            ("sup4", "CH-001582", "Paused"),
            ("sup2", "CH-001581", "Active"),
        ]:
            badge.click()
            picker.select_option(op_id)
            expect(panel.locator(".chat-supervision-title")).to_have_text("Supervised by " + handle)
            expect(panel.locator(".chat-supervision-state")).to_have_text(state)
            panel.get_by_role("button", name="Edit…").click()
            form = frame.locator(".chat-supervision-dialog")
            expect(form).to_be_visible()
            form.locator("[type=submit]").click()
            expect(form).to_have_count(0)
            assert world.posts[-1][0] == f"/api/chat-ops/operations/{op_id}/edit"
        assert not errors
    finally:
        page.close()


def test_flag_lookup_failure_keeps_ui_hidden(browser, static_server):
    from playwright.sync_api import expect
    world = SupervisionWorld(flag=True)
    world.flags_ok = False
    page, frame, errors = _open_card_chat(browser, static_server, world)
    try:
        page.wait_for_timeout(500)
        expect(frame.locator("#chatSupervisionSlot")).to_be_hidden()
        assert not [p for p in world.posts]
        assert not errors
    finally:
        page.close()


def test_menu_opens_dialog_and_posts_supervise(browser, static_server):
    from playwright.sync_api import expect
    world = SupervisionWorld(flag=True)
    page, frame, errors = _open_card_chat(browser, static_server, world)
    try:
        frame.locator("#chatSupervisionSlot [data-sup-open=chip]").wait_for()
        frame.locator("#chatChromeMenuBtn").click()
        frame.locator("[data-sup-start]").click()
        form = frame.locator(".chat-supervision-dialog")
        expect(form).to_be_visible()
        expect(frame.locator("#chatChromeMenuDropdown")).to_be_hidden()
        # Branch rules are pickers over the repo's branches, never free text.
        expect(form.locator("[name=requiredBranch]")).to_have_value("dev/x")
        expect(form.locator(".chat-supervision-branch-chip")).to_have_text(["main×", "master×"])
        form.get_by_role('button', name='Must stay on branch', exact=True).click()
        frame.get_by_role('option', name='main', exact=True).click()
        form.locator("[type=submit]").click()
        expect(form.locator(".chat-supervision-errors")).to_contain_text("also in the forbidden list")
        form.get_by_role('button', name='Must stay on branch', exact=True).click()
        frame.get_by_role('option', name='dev/x', exact=True).click()
        form.get_by_role('button', name='Never touch branches', exact=True).click()
        frame.get_by_role('option', name='feature', exact=True).click()
        form.get_by_role('button', name='Allow master').click()
        expect(form.locator(".chat-supervision-branch-chip")).to_have_text(["main×", "feature×"])
        # Tasks: three lists shown, the rest found by search; a checked list stays submitted.
        rows = form.locator("[data-task-id]")
        expect(rows.locator("visible=true")).to_have_count(3)
        form.locator(".chat-supervision-task-search").fill("List 4")
        expect(rows.locator("visible=true")).to_have_count(1)
        form.locator("[data-task-id=t4] input").check()
        form.locator(".chat-supervision-task-search").fill("")
        expect(rows.locator("visible=true")).to_have_count(3)
        expect(form.locator(".chat-supervision-task-more")).to_have_text("2 more (1 followed) · search to find them")
        # System care: job hygiene (leftover processes) on by default, machine memory opt-in.
        expect(form.locator("[name=sys_processes]")).to_be_checked()
        expect(form.locator("[name=sys_memory]")).not_to_be_checked()
        form.locator("[name=sys_memory]").check()
        # Focus sits under Advanced, read-only until the pencil.
        form.locator('.chat-supervision-advanced summary').click()
        focus = form.locator("[name=instructions]")
        expect(focus).to_have_value("")
        expect(focus).not_to_be_editable()
        form.locator("[data-sup-focus-edit]").click()
        focus.fill("Animation first.")
        assert form.locator("[name=agent]").count() == 0
        form.get_by_role('button', name='Check every', exact=True).click()
        frame.get_by_role('option', name='10m', exact=True).click()
        form.locator("[type=submit]").click()
        expect(form).to_have_count(0)
        path, body = world.posts[-1]
        assert path == "/api/chat-ops/supervise"
        assert body["target"] == "CH-000042" and "agent" not in body and body["every"] == 600
        assert body["forbidden_branches"] == ["main", "feature"] and body["required_branch"] == "dev/x"
        assert body["task_ids"] == ["t0", "t4"] and body["instructions"] == "Animation first."
        assert body["involve_user"] == "blocked" and body["nudge"] == "agent"
        assert body["system"] == {"processes": True, "memory": True, "display": False}
        # New schedules wake on milestones, repeated failures and the machine triggers by default.
        assert body["checkpoints"] == {"milestone": {"do": ["wake"]}, "repeat_failures": {"do": ["wake"], "n": 3},
                                       "job_finished": {"do": ["wake"]}, "log_stalled": {"do": ["wake"], "minutes": 20},
                                       "gpu_overlap": {"do": ["wake"]}}
        assert not errors
    finally:
        page.close()


def test_dialog_checkpoint_rows_post_their_settings(browser, static_server):
    from playwright.sync_api import expect
    world = SupervisionWorld(flag=True)
    page, frame, errors = _open_card_chat(browser, static_server, world)
    try:
        frame.locator("#chatChromeMenuBtn").click()
        frame.locator("[data-sup-start]").click()
        form = frame.locator(".chat-supervision-dialog")
        expect(form).to_be_visible()
        watched = form.locator("[name=cp_on_watched_paths]")
        watched.scroll_into_view_if_needed()
        expect(form.locator("[name=cp_regex_watched_paths]")).to_be_hidden()  # options show once switched on
        watched.click()
        form.locator("[name=cp_regex_watched_paths]").fill("^api/")
        form.locator("[name=cp_on_milestone]").click()  # off
        form.locator("[name=cp_on_job_finished]").click()  # off
        form.locator("[name=cp_on_gpu_overlap]").click()  # off
        form.locator("[name=cp_min_log_stalled]").fill("45")
        page.screenshot(path=os.environ.get("SUPERVISION_DIALOG_SHOT", "/tmp/supervision_dialog.png"))
        form.locator("[type=submit]").click()
        expect(form).to_have_count(0)
        body = world.posts[-1][1]
        assert body["checkpoints"] == {"repeat_failures": {"do": ["wake"], "n": 3},
                                       "watched_paths": {"do": ["stop", "wake"], "regex": "^api/"},
                                       "log_stalled": {"do": ["wake"], "minutes": 45}}
        assert not errors
    finally:
        page.close()


def test_host_started_checkin_paints_promptly_as_cuttle(browser, static_server):
    """A check-in turn the browser didn't start shows its Cuttle-speaker bubble
    and the working indicator as soon as the shell reports the chat active."""
    from playwright.sync_api import expect
    world = SupervisionWorld(flag=False)
    world._append("assistant", "Earlier supervisor reply")
    page, frame, errors = _open_card_chat(browser, static_server, world)
    try:
        expect(frame.locator("#chatMessages .message.assistant")).to_have_count(1)
        page.wait_for_timeout(300)
        world._append("user", "/cursor Scheduled supervision check-in for CH-001548 (state: idle).")
        world.history[-1]["metadata"] = {
            "chat_op_id": "a" * 32, "speaker": "Cuttle", "speaker_kind": "parent", "avatar": "cuttle",
            "origin": "chat_ops", "parent_handle": "CH-000042", "parent_label": "Supervision check-in"}
        status = {"active": True, "generating": True, "status": "Agent is working",
                  "updated_at": time.time() + 1}
        world.live = dict(status)
        page.evaluate("s => document.querySelector('iframe').contentWindow.postMessage("
                      "{type: 'cuttle-live-status', sessionId: 42, status: s, focused: false}, '*')", status)
        bubble = frame.locator("#chatMessages .message.user.is-parent-speaker")
        expect(bubble).to_have_count(1, timeout=3000)
        expect(bubble).to_contain_text("Cuttle")
        expect(bubble).to_contain_text("Scheduled supervision check-in")
        # Distinct from a typed message: kind attribute, header badge, no accent fill.
        expect(bubble).to_have_attribute("data-chat-op", "checkin")
        expect(bubble.locator(".message-header-row")).to_contain_text("Supervision check-in")
        fill = bubble.locator(".message-content").evaluate("e => getComputedStyle(e).borderTopStyle")
        assert fill == "dashed"
        image = bubble.locator(".message-content").evaluate("e => getComputedStyle(e).backgroundImage")
        assert image == "none"  # not the user's accent gradient
        # Its parent is this same chat, so no launcher pill repeats the label.
        expect(bubble.locator(".subagent-launchers, .subagent-launcher")).to_have_count(0)
        page.wait_for_timeout(800)
        expect(frame.locator("#typing-indicator-remote")).to_be_visible(timeout=3000)
        page.screenshot(path=os.environ.get("SUPERVISION_CHECKIN_SHOT", "/tmp/supervision_checkin.png"))
        assert not errors
    finally:
        page.close()


def test_dialog_closes_on_escape_right_after_it_opens(browser, static_server):
    from playwright.sync_api import expect
    world = SupervisionWorld(flag=True)
    page, frame, errors = _open_card_chat(browser, static_server, world)
    try:
        frame.locator("#chatChromeMenuBtn").click()
        frame.locator("[data-sup-start]").click()
        form = frame.locator(".chat-supervision-dialog")
        expect(form).to_be_visible()
        page.keyboard.press("Escape")  # focus starts on a dropdown trigger, which must not swallow it
        expect(form).to_have_count(0)
        assert world.posts == []
        assert not errors
    finally:
        page.close()


def test_checkin_briefing_folds_behind_its_status_line():
    """The user reads the one-line status; the briefing is for the supervisor agent."""
    out = _model()
    html = out["checkin"]
    assert html.startswith("[H:/claude **Check-in for CH-000002**: idle.]")
    assert '<details class="chat-checkin-details"><summary>Supervisor briefing</summary>' in html
    assert "<details class=\"chat-checkin-details\" open" not in html
    assert "[B:**Your job:** keep it moving.]" in html
    assert out["checkinOneLine"] is None
    assert out["bubbleCheckin"].startswith("Ha<details") and "Bb" in out["bubbleCheckin"]
    assert out["bubblePlain"] == out["bubbleNone"] == "Ha\nb"


def _node_model(expr, **env):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    script = ("const M = require(process.env.MODEL);\n"
              "const input = JSON.parse(process.env.INPUT);\n"
              f"console.log(JSON.stringify({expr}));")
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30,
                         env={**os.environ, "MODEL": str(MODEL), "INPUT": json.dumps(env)}, encoding="utf-8")
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_checkin_card_draws_the_facts_the_host_wrote():
    """The card reads the check-in the outbox actually generates (not a copy of
    its wording): chat, state, alerts and Tasks progress on one line."""
    from api.chat_ops import worker

    snap = {"handle": "CH-002006", "state": "busy", "branch": "dev/core", "execution_path": "/wt", "warnings": [],
            "live": {"status": "working"}, "latest_reply": {"id": 1, "text": "Lane 10 is running."},
            "tasks": [{"id": "a", "title": "FP animation", "done": 51, "total": 65},
                      {"id": "b", "title": "Bugs", "done": 1, "total": 5}],
            "undelivered": [{"id": "op1", "from": "CH-002006", "to": "CH-002365", "waiting_on": "target_turn",
                             "waiting_sec": worker.STUCK_SEND_SEC + 4 * 3600, "text": "Recheck please"}]}
    text = worker.checkin_text({"agent": "claude", "every": 1800}, snap, ["Wrong branch: on dev/x"], stalled_min=95)
    out = _node_model("({facts: M.checkinFacts(input.text), html: M.userBubbleHtml({kind: 'checkin'}, input.text,"
                      " (t) => '[H:' + t + ']', (t) => '[B]'), idle: M.checkinFacts(input.idle)})",
                      text=text, idle=worker.checkin_text({"every": 900}, {**snap, "state": "idle_with_work",
                                                                           "undelivered": [], "tasks": []}, []))
    facts = out["facts"]
    assert (facts["handle"], facts["state"], facts["tone"]) == ("CH-002006", "working", "live")
    assert facts["tasks"] == {"done": 52, "total": 70, "percent": 74}
    assert [a["text"] for a in facts["alerts"]] == ["1 rule broken", "no progress 95m", "1 not delivered"]
    html = out["html"]
    assert html.startswith('<details class="chat-checkin-details chat-checkin-card">') and " open" not in html[:80]
    assert "[H:" not in html and html.count("[B]") == 1  # the briefing is folded, never the headline
    assert 'style="width:74%"' in html and ">52/70<" in html
    assert (out["idle"]["state"], out["idle"]["tone"], out["idle"]["tasks"], out["idle"]["alerts"]) == (
        "idle, tasks open", "warn", None, [])


def test_long_relayed_message_folds_to_a_preview():
    long = ("Supervisor CH-002369: the redo has stalled <b>now</b>.\n\nPlease do the following:\n"
            + "\n".join(f"{i}. step {i}" for i in range(1, 9)))
    out = _node_model("({short: M.foldPreview('Keep going.'), preview: M.foldPreview(input.long),"
                      " html: M.userBubbleHtml({kind: 'send'}, input.long, (t) => '[F]', (t) => '[B]'),"
                      " typed: M.userBubbleHtml(null, input.long, (t) => '[F]', (t) => '[B]')})", long=long)
    assert out["short"] is None
    assert out["preview"] == "Supervisor CH-002369: the redo has stalled <b>now</b>."
    assert out["html"].startswith('<details class="chat-op-fold">') and "&lt;b&gt;now&lt;/b&gt;" in out["html"]
    assert out["html"].count("[F]") == 1  # the whole message, once, inside
    assert out["typed"] == "[F]"  # what the user typed is never folded


def test_subagent_handback_notice_is_one_fact_line():
    """CH-002006-447: the notice api.subagents.handback writes shows each child's
    handle and status plus why it is its own turn, not `/claude Sub-agent batch
    <32 hex>…`; what the agent got opens from it."""
    from api.subagents import handback

    batch = {"id": "366fcd72f8774359a6cd1a37c448363d", "status": "done", "children": [
        {"handle": "CH-002457", "label": "B4 Lane 4F: reload hand fix P3 (bolt keys)", "agent": "claude",
         "model": "haiku", "status": "done", "result": "Lane 4F is done."},
        {"handle": "CH-002458", "label": "Reviewer", "agent": "codex", "status": "failed", "error": "boom"}]}
    text = "/claude " + handback.notice_text(batch)
    timed = "/claude " + handback.notice_text({**batch, "status": "cancelled"}, timed_out=True)
    out = _node_model("({facts: M.noticeFacts(input.text), html: M.userBubbleHtml({kind: 'notice'}, input.text,"
                      " (t) => '[H]', (t) => '[B:' + t.slice(0, 7) + ']'), timed: M.noticeFacts(input.timed),"
                      " other: M.userBubbleHtml({kind: 'notice'}, input.other, (t) => '[H:' + t.slice(0, 9) + ']', (t) => '[B]'),"
                      " preview: M.foldPreview(input.other)})",
                      text=text, timed=timed, other="/claude " + "Detached job ch7-tests finished. " * 20)
    facts = out["facts"]
    assert facts["timedOut"] is False and out["timed"]["timedOut"] is True
    assert [(c["handle"], c["status"], c["tone"]) for c in facts["children"]] == [
        ("CH-002457", "done", "ok"), ("CH-002458", "failed", "bad")]
    assert facts["children"][0]["label"] == "B4 Lane 4F: reload hand fix P3 (bolt keys)"
    html = out["html"]
    assert html.startswith('<details class="chat-checkin-details chat-checkin-card chat-notice-card">')
    assert "366fcd72" not in html.split("</summary>")[0] and "/claude" not in html.split("</summary>")[0]
    assert ">CH-002457<" in html and 'class="chat-checkin-state is-ok">done<' in html
    assert "arrived after the turn ended" in html
    assert html.count("[B:Sub-age]") == 1  # the full text, without the routing prefix, folded
    # Any other long notice still folds, and its preview drops the routing prefix too.
    assert out["preview"].startswith("Detached job ch7-tests finished.")
    assert out["other"].startswith('<details class="chat-op-fold">')


def test_cuttle_notice_has_no_launcher_back_to_its_own_chat():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    js = MODEL.parent / "chat_subagent_launchers.js"
    script = ("require(process.env.JS);\n"
              "const L = globalThis.CuttleChatSubagentLaunchers.create({ win: { document: {} },"
              " escapeHtmlInline: (s) => s, parseChatHandleToken: () => null, avatarHtml: () => '', chipCategoryClass: () => '' });\n"
              "const base = { origin: 'chat_ops', parent_session_id: 2006, parent_handle: 'CH-002006', parent_label: 'Sub-agents finished' };\n"
              "console.log(JSON.stringify({ notice: L.parentRefs({ ...base, chat_op_kind: 'notice' }).length,"
              " send: L.parentRefs({ ...base, chat_op_kind: 'send', parent_label: 'Sent by CH-002369' }).length }));")
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30,
                         env={**os.environ, "JS": str(js)}, encoding="utf-8")
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {"notice": 0, "send": 1}
