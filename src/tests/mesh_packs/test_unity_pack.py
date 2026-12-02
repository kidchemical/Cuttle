"""Unity mesh pack: editors found for ``command`` jobs, an open Editor seen as a session."""

from __future__ import annotations

import pytest

from api.device_workers import packs, programs
from api.device_workers.adapters import command
import mesh_packs.unity as unity


@pytest.fixture(autouse=True)
def unity_pack(monkeypatch):
    monkeypatch.setenv("CUTTLE_MESH_PACKS", "unity")


def _fake_hub(tmp_path, monkeypatch, versions):
    root = tmp_path / "Editor"
    for v in versions:
        exe = unity._editor_exe(root / v)
        exe.parent.mkdir(parents=True)
        exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(unity, "_editor_roots", lambda: [root])
    monkeypatch.delenv("UNITY_PATH", raising=False)
    return root


def test_unity_is_found_without_setup_and_matches_the_projects_version(tmp_path, monkeypatch):
    root = _fake_hub(tmp_path, monkeypatch, ["2022.3.9f1", "6000.0.3f1", "6000.0.10f1"])
    assert programs.find("unity") == str(unity._editor_exe(root / "6000.0.10f1"))  # newest
    project = tmp_path / "Game" / "ProjectSettings"
    project.mkdir(parents=True)
    (project / "ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.9f1\nm_EditorVersionWithRevision: x\n", encoding="utf-8")
    assert programs.find("unity", args=["-projectPath", str(tmp_path / "Game")]).endswith(
        str(unity._editor_exe(root / "2022.3.9f1"))[-40:])
    with pytest.raises(LookupError, match="Unity 2021.1.0f1 is not installed here"):
        programs.find("unity", params={"unity_version": "2021.1.0f1"})
    programs._cache.update(value=None)
    assert programs.installed()["unity"] == ["2022.3.9f1", "6000.0.3f1", "6000.0.10f1"]
    programs._cache.update(value=None)


def test_unity_logs_stream_into_the_job_output(tmp_path, monkeypatch):
    _fake_hub(tmp_path, monkeypatch, ["6000.0.3f1"])
    argv, _ = command.resolve({"program": "unity", "args": ["-batchmode", "-quit"]})
    assert argv[-2:] == ["-logFile", "-"]
    argv, _ = command.resolve({"program": "unity", "args": ["-logFile", "/tmp/u.log"]})
    assert argv.count("-logFile") == 1


def test_placement_asks_for_unity_only_while_the_pack_is_on(monkeypatch):
    from api.device_workers.admission import with_service

    assert with_service("command", {"program": "Unity"}, None) == {"agent_commands": True, "program_unity": True}
    monkeypatch.setenv("CUTTLE_MESH_PACKS", "")
    assert with_service("command", {"program": "Unity"}, None) == {"agent_commands": True}


def test_an_open_editor_is_a_session_and_a_batch_run_is_a_job():
    assert packs.classify_process("unity.exe", "unity main thre", ["unity.exe", "-projectpath", "d:/game"]) == (
        "Unity Editor", False)
    assert packs.classify_process("unity", "unity", ["unity", "-batchmode", "-projectpath", "/g"]) == (
        "Unity Editor", True)
    # Unity Hub's `unity serve` helper is not the Editor.
    assert packs.classify_process("unity", "unity", ["unity", "serve"]) is None
    assert packs.interactive_burst()["Unity Editor"] == (3072, 2048)
