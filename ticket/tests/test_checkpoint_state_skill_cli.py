"""checkpoint_state 查進行中的票：經共用函式執行 ticket CLI。"""

from __future__ import annotations

import json
import subprocess

import pytest

from ticket_system.lib import checkpoint_state


def _path_without_ticket(returncode: int, stdout: str):
    """替身：裸名 ticket 找不到檔案，只有 uv 命令可執行。"""

    def fake_run(cmd, **_kwargs):
        if cmd[0] != "uv":
            raise FileNotFoundError(cmd[0])
        assert "ticket" in cmd
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr="fail")

    return fake_run


def test_query_works_without_ticket_on_path(monkeypatch, tmp_path):
    payload = json.dumps([{"id": "T1"}])
    monkeypatch.setattr(subprocess, "run", _path_without_ticket(0, payload))

    assert checkpoint_state._query_in_progress_tickets(tmp_path) == ["T1"]


def test_query_nonzero_exit_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "run", _path_without_ticket(1, ""))

    with pytest.raises(subprocess.CalledProcessError):
        checkpoint_state._query_in_progress_tickets(tmp_path)
