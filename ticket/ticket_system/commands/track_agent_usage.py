"""Ticket track agent-usage 命令（唯讀）

列出本 session 子代理人目前的 context 用量，供續用（SendMessage 交付工作）
之前判定可否續用。資料來源是平台寫在
``<CLAUDE_CONFIG_DIR>/projects/*/<session>/subagents/`` 的逐字稿
``agent-<ID>.jsonl`` 與中繼檔 ``agent-<ID>.meta.json``。
"""
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import List, NamedTuple, Optional

from ticket_system.lib.commit_attribution import _claude_home

DEFAULT_THRESHOLD = 400_000
UNKNOWN = "未知"
NO_NAME = "-"
_USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
_HEADER = "名稱 | 代理人 | 目前用量 | 最近寫入 | 判定"


class AgentUsage(NamedTuple):
    agent_id: str
    name: str
    finished: bool
    usage: Optional[int]
    written_at: Optional[float]


def _warn(message: str) -> None:
    sys.stderr.write(f"[agent-usage] {message}\n")


def _entry_total(line: str) -> int:
    """單行逐字稿的用量合計；沒有用量或該行不是完整 JSON 時回 0。"""
    try:
        usage = json.loads(line)["message"]["usage"]
        return sum(usage.get(key) or 0 for key in _USAGE_KEYS)
    except (ValueError, KeyError, TypeError, AttributeError):
        # 靜默原因：多數行本來就沒有用量，執行中代理人的末行可能尚未寫完
        return 0


def _last_usage(transcript: Path) -> Optional[int]:
    """最後一筆合計大於 0 的用量；合計 0 是平台合成的錯誤訊息，略過。"""
    last = None
    try:
        with open(transcript, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                total = _entry_total(line)
                if total > 0:
                    last = total
    except OSError as error:
        _warn(f"逐字稿讀取失敗：{transcript.name}：{error}")
        return None
    return last


def _read_meta(path: Path) -> dict:
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            raise ValueError("內容不是 JSON 物件")
        return meta
    except (OSError, ValueError) as error:
        _warn(f"中繼檔讀取失敗：{path.name}：{error}")
        return {}


def _modified_at(path: Path) -> Optional[float]:
    try:
        return path.stat().st_mtime
    except OSError as error:
        _warn(f"逐字稿讀取失敗：{path.name}：{error}")
        return None


def _load_agent(directory: Path, stem: str) -> AgentUsage:
    meta = _read_meta(directory / f"{stem}.meta.json")
    transcript = directory / f"{stem}.jsonl"
    has_transcript = transcript.is_file()
    return AgentUsage(
        agent_id=stem[len("agent-"):],
        name=meta.get("name") or meta.get("description") or NO_NAME,
        finished=bool(meta.get("finished")),
        usage=_last_usage(transcript) if has_transcript else None,
        written_at=_modified_at(transcript) if has_transcript else None,
    )


def _load_agents(directories: List[Path]) -> List[AgentUsage]:
    agents = []
    for directory in directories:
        files = [*directory.glob("agent-*.jsonl"), *directory.glob("agent-*.meta.json")]
        stems = sorted({path.name.split(".", 1)[0] for path in files})
        agents += [_load_agent(directory, stem) for stem in stems]
    return agents


def _select(agents: List[AgentUsage], names: List[str], show_all: bool) -> List[AgentUsage]:
    if names:
        return [a for a in agents if a.name in names or a.agent_id in names]
    return [a for a in agents if show_all or not a.finished]


def _missing_names(agents: List[AgentUsage], names: List[str]) -> List[str]:
    known = {a.name for a in agents} | {a.agent_id for a in agents}
    return [name for name in names if name not in known]


def _sort_key(agent: AgentUsage):
    """未知排最前，其餘依用量由大到小。"""
    return (agent.usage is not None, -(agent.usage or 0))


def _format_row(agent: AgentUsage, threshold: int) -> str:
    if agent.usage is None:
        usage, verdict = UNKNOWN, UNKNOWN
    else:
        usage = f"{agent.usage:,}"
        verdict = "可續用" if agent.usage < threshold else "改派新代理人"
    written = (UNKNOWN if agent.written_at is None else
               datetime.fromtimestamp(agent.written_at).strftime("%Y-%m-%d %H:%M"))
    return " | ".join((agent.name, agent.agent_id, usage, written, verdict))


def _print_table(agents: List[AgentUsage], threshold: int) -> None:
    print(_HEADER)
    for agent in sorted(agents, key=_sort_key):
        print(_format_row(agent, threshold))
    print(f"合計 {len(agents)}；門檻 {threshold:,}")


def execute_agent_usage(args: argparse.Namespace) -> int:
    """列出子代理人用量；沒有 session、找不到資料夾或 --name 查無時回 1。"""
    session = args.session or os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not session:
        _warn("沒有 session")
        return 1
    directories = sorted(_claude_home().glob(f"projects/*/{session}/subagents"))
    if not directories:
        _warn(f"找不到 {session} 的 subagents 資料夾")
        return 1
    agents = _load_agents(directories)
    names = args.name or []
    _print_table(_select(agents, names, args.all), args.threshold)
    missing = _missing_names(agents, names)
    for name in missing:
        _warn(f"找不到代理人：{name}")
    return 1 if missing else 0


def register_agent_usage(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    """註冊 agent-usage 子命令 parser。"""
    parser = subparsers.add_parser(
        "agent-usage",
        help="列出本 session 子代理人目前的 context 用量與可否續用（唯讀）",
    )
    parser.add_argument("--session", metavar="ID",
                        help="session id（預設取 CLAUDE_CODE_SESSION_ID）")
    parser.add_argument("--name", action="append", metavar="NAME",
                        help="只列指定的代理人（名稱或代理人 ID）；可重複給")
    parser.add_argument("--all", action="store_true", help="含已結束的代理人")
    parser.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD, metavar="N",
                        help=f"改派門檻 token 數（預設 {DEFAULT_THRESHOLD}）")
    return parser
