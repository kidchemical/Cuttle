"""Notices a chat has waiting reach it as one wake turn (``api.chat_ops.notice_batch``)."""

from __future__ import annotations

import json
import threading
import time

import pytest

from api.auth_db import AuthDatabase
from api.chat_ops import notice_batch, service, store, worker


@pytest.fixture(autouse=True)
def isolated_home(monkeypatch, tmp_path):
    monkeypatch.setenv("CUTTLE_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CUTTLE_CHAT_SESSION_ID", raising=False)


@pytest.fixture
def chat(tmp_path, monkeypatch):
    db = AuthDatabase(tmp_path / "cuttle_auth.db")
    sid = db.create_chat_session(db.create_user("owner@local", "Owner", "local", password="x"), "worker")
    original = service.context
    monkeypatch.setattr(service, "context", lambda target, actor=None, **kw: original(target, actor, db=db))
    return sid


class Host:
    """Loopback chat routes: records each turn sent and accepts it."""

    def __init__(self, *, generating=False):
        self.generating, self.sent = generating, []

    def __call__(self, uid, sid, method, path, data=None, *, stream=False):
        if path == "/api/chat-live-status":
            return {"success": True, "generating": self.generating}
        assert path == "/api/chat"
        self.sent.append(data)
        return _Accepted(f"q{len(self.sent)}")


class _Accepted:
    status_code = 200

    def __init__(self, query_id):
        self._line = b"data: " + json.dumps({"type": "query_started", "query_id": query_id}).encode()

    def iter_lines(self):
        yield self._line

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _notice(sid, text, label="Detached job finished", **payload):
    return store.create("notice", sid, sid, {"text": text, "label": label, **payload})


def test_six_notices_for_an_idle_chat_are_one_turn(chat):
    ops = [_notice(chat, f"Process {n} has ended.", job_id=f"bg-{n}") for n in range(6)]
    host = Host()
    # The pump starts one thread per due operation: all six race for the same idle chat.
    threads = [threading.Thread(target=worker.dispatch, args=(op,), kwargs={"request": host}) for op in ops]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(host.sent) == 1, "one wake turn, not six"
    message = host.sent[0]["message"]
    assert all(f"Process {n} has ended." in message for n in range(6))
    assert message.startswith("6 background notices") and "--- 6 of 6: Detached job finished ---" in message
    states = sorted(store.find(op["id"])["state"] for op in ops)
    assert states == ["delivered"] + ["merged"] * 5
    lead = next(o for o in map(lambda op: store.find(op["id"]), ops) if o["state"] == "delivered")
    assert host.sent[0]["chat_op_id"] == lead["id"] and lead["payload"]["label"] == "Detached job finished ×6"
    # Every job's receipt follows the turn that carried it.
    for n in range(6):
        receipt = store.job_notice(chat, f"bg-{n}")
        assert receipt["state"] == "delivered" and receipt["result"]["query_id"] == "q1"


def test_notices_queued_behind_a_running_turn_arrive_together_afterwards(chat):
    first = _notice(chat, "timer one done", "Background work finished")
    busy = Host(generating=True)
    worker.dispatch(first, request=busy)
    assert busy.sent == [] and store.find(first["id"])["state"] == "pending"
    second = _notice(chat, "sub-agents done", "Sub-agents finished")
    host = Host()
    worker.dispatch(store.find(second["id"]), request=host)
    assert len(host.sent) == 1
    message = host.sent[0]["message"]
    assert message.index("timer one done") < message.index("sub-agents done"), "oldest first"
    assert store.find(second["id"])["payload"]["label"] == "2 background notices"
    assert store.find(first["id"])["result"]["merged_into"] == second["id"]
    worker.dispatch(store.find(first["id"]), request=host)
    assert len(host.sent) == 1, "a folded notice is never sent again"


def test_a_lone_fresh_notice_is_sent_as_written(chat):
    op = _notice(chat, "Process 7 has ended.")
    host = Host()
    worker.dispatch(op, request=host)
    assert host.sent[0]["message"] == "Process 7 has ended."
    assert store.find(op["id"])["payload"]["label"] == "Detached job finished"


def test_a_resend_carries_the_same_folded_notices(chat):
    a, b = _notice(chat, "job a ended"), _notice(chat, "job b ended")
    claimed = store.claim_notices(a["id"])
    assert [p["text"] for p in notice_batch.parts(claimed)] == ["job a ended", "job b ended"]
    store.finish(a["id"], "pending", {"resend": True})  # the send was lost: the worker retries it
    c = _notice(chat, "job c ended")
    host = Host()
    worker.dispatch(store.find(a["id"]), request=host)
    assert [t in host.sent[0]["message"] for t in ("job a ended", "job b ended", "job c ended")] == [True] * 3
    assert store.find(c["id"])["state"] == "merged" and store.find(b["id"])["state"] == "merged"


def test_notices_too_large_for_one_message_take_another_turn(chat):
    big = [_notice(chat, "x" * 9000 + str(n)) for n in range(3)]
    host = Host()
    worker.dispatch(big[0], request=host)
    assert len(host.sent[0]["message"]) <= 20000
    assert sorted(store.find(o["id"])["state"] for o in big) == ["delivered", "merged", "pending"]


def test_other_kinds_and_other_chats_are_left_alone(chat, tmp_path):
    send = store.create("send", chat, chat, {"text": "a message"})
    elsewhere = _notice(chat + 1000, "another chat's job")
    assert store.claim_notices(_notice(chat, "mine")["id"])["payload"].get("parts") is None
    assert store.find(send["id"])["state"] == "pending" and store.find(elsewhere["id"])["state"] == "pending"
    assert store.claim_notices(send["id"]) is None


def test_text_says_how_long_a_notice_waited_and_reads_tasks_at_delivery(chat, monkeypatch):
    from api.agent_harness import background_handoff

    now = time.time()
    monkeypatch.setattr(background_handoff, "tasks_continue_line", lambda sid: "Continue with the next one: **Bake**.")
    old = {"label": "Background work finished", "text": "sleep finished", "queued_at": now - 480, "continue_tasks": True}
    fresh = {"label": "Detached job finished", "text": "build ended", "queued_at": now - 5}
    alone = notice_batch.text([old], now=now, tasks_line=notice_batch.tasks_line(chat, [old]))
    assert alone.startswith("sleep finished") and "waited 8 min" in alone and "do not redo the work" in alone
    assert alone.endswith("Continue with the next one: **Bake**.")
    both = notice_batch.text([old, fresh], now=now)
    assert "--- 1 of 2: Background work finished (queued 8 min ago) ---" in both
    assert "--- 2 of 2: Detached job finished ---" in both
    assert notice_batch.tasks_line(chat, [fresh]) == "", "only notices that asked for it"
    assert notice_batch.text([fresh], now=now) == "build ended"
