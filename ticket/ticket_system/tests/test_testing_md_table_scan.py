"""agent-dispatch-testing.md 的 skill 表與檔案系統的掃描核對。"""

from pathlib import Path

_REAL_ROOT = Path(__file__).resolve().parents[5]


def test_own_pyproject_skills_match_testing_md_table():
    """md 表落後檔案系統（漏列有 pyproject 的 skill）時翻紅。"""
    skills_dir = _REAL_ROOT / ".claude" / "skills"
    derived = {p.parent.name for p in skills_dir.glob("*/pyproject.toml")}
    md = (_REAL_ROOT / ".claude/references/agent-dispatch-testing.md").read_text()
    listed = {"ticket"}
    for line in md.splitlines():
        if line.startswith("| skills/doc"):
            names = line.split("|")[1].strip().removeprefix("skills/")
            listed |= {n.strip() for n in names.split("、")}
    assert derived == listed
