#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""
Pre-Test Scan Hook - 在執行測試前掃描異步資源問題

這是一個 PreToolUse Hook，在 Claude Code 執行 flutter test 或 dart test 前觸發。
只掃命令指定的 .dart 檔；發現問題時以 additionalContext 提醒模型，不阻擋測試。
命令沒有指定檔案、指定的是目錄或檔案不存在時不掃。

為何需要: 測試含未釋放的非同步資源時整批卡住，執行前掃描比逾時後排查便宜。
來源: CHANGELOG 2.19.0
對應規則: .claude/skills/test-assertion-design/references/async-resource-cleanup.md〈判準〉

Hook 輸入格式（JSON）：
{
    "tool_name": "Bash",
    "tool_input": {
        "command": "flutter test test/unit/..."
    }
}
"""

import json
import sys
from pathlib import Path

_claude_dir = Path(__file__).resolve().parents[3]
if str(_claude_dir) not in sys.path:
    sys.path.insert(0, str(_claude_dir))

from lib import run_hook_safely  # noqa: E402
from lib.hook_io import emit_hook_output  # noqa: E402
from lib.test_command_parse import RUNNER_DART, RUNNER_FLUTTER, find_test_invocations  # noqa: E402

_SKILL_DIR = _claude_dir / "skills" / "test-assertion-design"
_MAX_LISTED = 10


def main() -> int:
    # 讀取 Hook 輸入
    try:
        input_data = sys.stdin.read()
        if not input_data:
            return 0

        data = json.loads(input_data)
    except json.JSONDecodeError:
        # 如果不是 JSON，直接通過
        return 0

    # 檢查是否為 Bash 工具
    tool_name = data.get('tool_name', '')
    if tool_name != 'Bash':
        return 0

    # 獲取命令
    command = data.get('tool_input', {}).get('command', '')
    if not command:
        return 0

    files = _specified_test_files(command)
    if not files:
        return 0

    sys.path.insert(0, str(_SKILL_DIR / "scripts"))
    from async_resource_scanner import scan_file

    issues = [issue for path in files for issue in scan_file(path).issues]
    if issues:
        emit_hook_output("PreToolUse", _reminder(issues))
    return 0


def _specified_test_files(command: str) -> list[Path]:
    """命令中 flutter／dart 測試明確指定、且存在的 .dart 檔；解析不到或只有目錄時回空清單。"""
    invocations = find_test_invocations(command) or []
    tokens = [token for inv in invocations if inv.runner in (RUNNER_FLUTTER, RUNNER_DART)
              for token in inv.statement]
    return [Path(token) for token in dict.fromkeys(tokens)
            if token.endswith(".dart") and Path(token).is_file()]


def _reminder(issues: list) -> str:
    """組提醒文字：前 _MAX_LISTED 筆逐筆列出，其餘只寫筆數。"""
    lines = ["[pre-test-scan] 這次要跑的測試檔有 {} 個非同步資源問題，可能讓測試卡住。"
             "這是提醒，測試照常執行。".format(len(issues))]
    lines += ["- {} 第 {} 行：{}".format(i.file_path, i.line_number, i.description)
              for i in issues[:_MAX_LISTED]]
    if len(issues) > _MAX_LISTED:
        lines.append("- 其餘 {} 個未列出".format(len(issues) - _MAX_LISTED))
    lines.append("清理寫法見 .claude/skills/test-assertion-design/references/dart.md")
    return "\n".join(lines)


if __name__ == '__main__':
    sys.exit(run_hook_safely(main, "pre-test-scan"))
