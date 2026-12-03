"""Supervision checks never read this machine's process table, memory, GPU, disk, timers or display."""

import pytest


@pytest.fixture(autouse=True)
def _no_host_readings(monkeypatch):
    from api.chat_ops import display_care, machine_sweep, system_care

    monkeypatch.setattr(system_care, "_work_tree", lambda: {"owners": []})
    monkeypatch.setattr(system_care, "_memory", lambda: None)
    monkeypatch.setattr(display_care, "_display", lambda: None)
    monkeypatch.setattr(machine_sweep, "_nvidia_apps", lambda: (False, []))
    monkeypatch.setattr(machine_sweep, "_timers", lambda: [])
    monkeypatch.setattr(machine_sweep, "_disks", lambda paths: [])
    monkeypatch.setattr(machine_sweep, "_receipts", lambda chats: [])
    monkeypatch.setattr(machine_sweep, "_journal_last", lambda unit: None)
    monkeypatch.setattr(display_care, "_Hold", lambda: pytest.fail("took a real display inhibitor"))
