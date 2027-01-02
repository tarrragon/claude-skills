"""`ticket track agent-usage` 唯讀命令測試。

逐字稿與中繼檔寫在 CLAUDE_CONFIG_DIR 指向的暫存目錄，不讀真實 session。
"""
import argparse
import json

import pytest

SESSION = "session-under-test"


@pytest.fixture
def subagents(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SESSION)
    directory = tmp_path / "projects" / "-repo" / SESSION / "subagents"
    directory.mkdir(parents=True)
    return directory


def _entry(total):
    """三個用量欄位合計為 total 的一筆逐字稿。"""
    part = total // 3
    return {"message": {"usage": {
        "input_tokens": part,
        "cache_creation_input_tokens": part,
        "cache_read_input_tokens": total - 2 * part,
        "output_tokens": 5,
    }}}


def _agent(directory, agent_id, totals=(), **meta):
    (directory / f"agent-{agent_id}.meta.json").write_text(
        json.dumps(meta), encoding="utf-8")
    lines = [json.dumps({"type": "user", "message": {"content": "hi"}})]
    lines += [json.dumps(_entry(total)) for total in totals]
    (directory / f"agent-{agent_id}.jsonl").write_text(
        "\n".join(lines) + "\n", encoding="utf-8")


def _run(capsys, *argv):
    from ticket_system.commands.track_agent_usage import register_agent_usage

    parser = argparse.ArgumentParser()
    register_agent_usage(parser.add_subparsers(dest="operation"))
    args = parser.parse_args(["agent-usage", *argv])

    from ticket_system.commands.track import _create_version_agnostic_handlers
    code = _create_version_agnostic_handlers()["agent-usage"](args)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _rows(out):
    """資料列：{代理人 ID: [名稱, 代理人, 用量, 最近寫入, 判定]}。"""
    cells = [line.split(" | ") for line in out.splitlines()[1:]]
    return {row[1]: row for row in cells if len(row) == 5}


@pytest.mark.parametrize("total, shown, verdict", [
    (399_999, "399,999", "可續用"),
    (400_000, "400,000", "改派新代理人"),
])
def test_threshold_boundary(subagents, capsys, total, shown, verdict):
    _agent(subagents, "a1", [total], name="worker")

    code, out, _ = _run(capsys)

    row = _rows(out)["a1"]
    assert code == 0
    assert (row[0], row[2], row[4]) == ("worker", shown, verdict)
    assert out.splitlines()[0] == "名稱 | 代理人 | 目前用量 | 最近寫入 | 判定"
    assert out.splitlines()[-1] == "合計 1；門檻 400,000"


def test_custom_threshold(subagents, capsys):
    _agent(subagents, "a1", [80_000], name="worker")

    _, out, _ = _run(capsys, "--threshold", "80000")

    assert _rows(out)["a1"][4] == "改派新代理人"
    assert out.splitlines()[-1] == "合計 1；門檻 80,000"


def test_zero_total_error_entry_is_skipped(subagents, capsys):
    _agent(subagents, "a1", [500_000, 968_142, 0])

    _, out, _ = _run(capsys)

    assert _rows(out)["a1"][2] == "968,142"


def test_last_entry_wins_after_compaction(subagents, capsys):
    _agent(subagents, "a1", [975_000, 126_000])

    _, out, _ = _run(capsys)

    assert _rows(out)["a1"][2] == "126,000"
    assert _rows(out)["a1"][4] == "可續用"


def test_no_usage_record_is_unknown_and_sorted_first(subagents, capsys):
    _agent(subagents, "small", [1_000])
    _agent(subagents, "big", [900_000])
    _agent(subagents, "none", [])

    _, out, _ = _run(capsys)

    rows = _rows(out)
    assert (rows["none"][2], rows["none"][4]) == ("未知", "未知")
    assert list(rows) == ["none", "big", "small"]


def test_finished_hidden_by_default(subagents, capsys):
    _agent(subagents, "done", [1_000], name="old", finished=True)
    _agent(subagents, "live", [2_000], name="new")

    _, out, _ = _run(capsys)

    assert list(_rows(out)) == ["live"]


@pytest.mark.parametrize("argv", [("--all",), ("--name", "old"), ("--name", "done")])
def test_finished_listed_on_request(subagents, capsys, argv):
    _agent(subagents, "done", [1_000], name="old", finished=True)

    code, out, _ = _run(capsys, *argv)

    assert code == 0
    assert list(_rows(out)) == ["done"]


def test_description_fallback_and_lookup_by_id(subagents, capsys):
    _agent(subagents, "a1", [1_000], description="實作某票")
    _agent(subagents, "a2", [1_000])

    _, out, _ = _run(capsys)
    assert _rows(out)["a1"][0] == "實作某票"
    assert _rows(out)["a2"][0] == "-"

    code, out, _ = _run(capsys, "--name", "a1")
    assert code == 0
    assert list(_rows(out)) == ["a1"]


def test_unknown_name_fails_but_prints_other_rows(subagents, capsys):
    _agent(subagents, "a1", [1_000], name="worker")

    code, out, err = _run(capsys, "--name", "worker", "--name", "typo")

    assert code == 1
    assert list(_rows(out)) == ["a1"]
    assert "[agent-usage] 找不到代理人：typo" in err


def test_broken_meta_is_reported_and_still_listed(subagents, capsys):
    _agent(subagents, "a1", [1_000])
    (subagents / "agent-a1.meta.json").write_text("{", encoding="utf-8")

    code, out, err = _run(capsys)

    assert code == 0
    assert _rows(out)["a1"][0] == "-"
    assert "[agent-usage] 中繼檔讀取失敗：agent-a1.meta.json：" in err


def test_no_session(subagents, capsys, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")

    code, _, err = _run(capsys)

    assert code == 1
    assert "[agent-usage] 沒有 session" in err


def test_missing_session_directory(subagents, capsys):
    code, _, err = _run(capsys, "--session", "nope")

    assert code == 1
    assert "[agent-usage] 找不到 nope 的 subagents 資料夾" in err
