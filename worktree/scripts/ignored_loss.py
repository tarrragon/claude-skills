#!/usr/bin/env python3
"""移除 worktree 前，找出會一起消失的被忽略檔。

唯一對外入口 removal_findings：依序執行 LOSS_CHECKS 登記的檢查，並列出會照刪的自用檔。
新增一種檢查只要寫一個 (LossContext) -> LossFinding 或 None 的函式並加入 LOSS_CHECKS，
cleanup 的四條路徑與兩支 hook 不必改。讀不到一律拋 IgnoredFilesUnavailable，呼叫端判為不可清。
"""
import filecmp
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional

_CLAUDE_DIR = str(Path(__file__).resolve().parents[3])
if _CLAUDE_DIR not in sys.path:
    sys.path.insert(0, _CLAUDE_DIR)

from lib.sync_exclude_manifest import (  # noqa: E402
    ALL_TOOL_ARTIFACT_PATTERNS, CREDENTIAL_PATTERNS, EXCLUDE_SUFFIXES,
)

try:
    from .framework_copy import FrameworkCompareUnavailable, has_copy_record, modified_framework_files
except ImportError:
    from framework_copy import FrameworkCompareUnavailable, has_copy_record, modified_framework_files

IGNORED_SCAN_TIMEOUT_SECONDS = 60
# 名稱相符的目錄整個略過，不走訪：內容可重新產生，或只屬本次執行
REGENERABLE_DIRS = ALL_TOOL_ARTIFACT_PATTERNS | {
    "node_modules", "build", ".dart_tool", "Pods", "public", "hook-logs", "hook-state",
}
KEEP_NAMES = CREDENTIAL_PATTERNS | {"settings.local.json", "key.properties"}
KEEP_SUFFIXES = tuple(sorted((EXCLUDE_SUFFIXES - {".pyc"}) | {".keystore"}))
KEEP_ROOTS = (".claude/plans/", ".claude/analyses/", ".claude/handoff/")
DISPOSABLE_ROOT = "scratch/"


class IgnoredFilesUnavailable(Exception):
    """讀不到被忽略的檔（git 失敗、逾時、走訪或比對失敗）。"""


class LossContext(NamedTuple):
    worktree: str          # 要移除的 worktree 絕對路徑
    main: str              # 主 checkout 絕對路徑
    ignored: List[str]     # 被忽略的檔（相對 worktree 根，不含 scratch/ 與可重新產生的目錄）
    deadline: float        # time.monotonic() 的期限；檢查函式自行以 check_deadline 查


class LossFinding(NamedTuple):
    label: str             # 接在數量後面的說明，例如「個被忽略且無法還原的檔」
    files: List[str]


class RemovalFindings(NamedTuple):
    blockers: List[LossFinding]
    disposable: List[str]


def check_deadline(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise IgnoredFilesUnavailable("逾時")


def _listed(worktree: str, deadline: float) -> List[str]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise IgnoredFilesUnavailable("逾時")
    try:
        result = subprocess.run(
            ["git", "-C", worktree, "ls-files", "-o", "-i", "--exclude-standard", "--directory", "-z"],
            capture_output=True, timeout=remaining,
        )
    except subprocess.TimeoutExpired as exc:
        raise IgnoredFilesUnavailable("逾時") from exc
    except OSError as exc:
        raise IgnoredFilesUnavailable(str(exc)) from exc
    if result.returncode != 0:
        raise IgnoredFilesUnavailable(result.stderr.decode("utf-8", "replace").strip() or "git 結束碼 {}".format(result.returncode))
    return [os.fsdecode(item) for item in result.stdout.split(b"\0") if item]


def _expand(worktree: str, entry: str, deadline: float) -> List[str]:
    """整個被忽略的目錄展開成檔案；可重新產生的目錄不展開。

    這類目錄在 scratch/ 之下仍以「目錄名/」列為一項（照刪但要讓使用者知道），其他位置略過。
    """
    if not entry.endswith("/"):
        return [entry]
    if Path(entry).name in REGENERABLE_DIRS:
        return [entry] if entry.startswith(DISPOSABLE_ROOT) else []

    def fail(exc: OSError) -> None:
        raise IgnoredFilesUnavailable(str(exc)) from exc

    files = []
    for folder, dirs, names in os.walk(os.path.join(worktree, entry), onerror=fail):
        check_deadline(deadline)
        skipped = [Path(os.path.relpath(os.path.join(folder, d), worktree)).as_posix() + "/"
                   for d in dirs if d in REGENERABLE_DIRS]
        files += [rel for rel in skipped if rel.startswith(DISPOSABLE_ROOT)]
        dirs[:] = [d for d in dirs if d not in REGENERABLE_DIRS]
        files += [Path(os.path.relpath(os.path.join(folder, n), worktree)).as_posix() for n in names]
        # 指向目錄的連結不會被走訪，當成檔案列出
        files += [Path(os.path.relpath(os.path.join(folder, d), worktree)).as_posix()
                  for d in dirs if os.path.islink(os.path.join(folder, d))]
    return files


def _is_irreplaceable(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1].lower()
    return (
        rel.startswith(KEEP_ROOTS)
        or any(part.lower() in KEEP_NAMES for part in rel.split("/"))
        or name.startswith(".env.")
        or name.endswith(KEEP_SUFFIXES)
    )


def _same_as_main(ctx: LossContext, rel: str) -> bool:
    source, target = os.path.join(ctx.worktree, rel), os.path.join(ctx.main, rel)
    try:
        return os.path.isfile(target) and filecmp.cmp(source, target, shallow=False)
    except OSError as exc:
        raise IgnoredFilesUnavailable(str(exc)) from exc


def unrecoverable_files(ctx: LossContext) -> Optional[LossFinding]:
    """憑證、本機設定與人寫的內容；符號連結與主 checkout 有相同內容者不算。"""
    hits = []
    for rel in ctx.ignored:
        check_deadline(ctx.deadline)
        if not _is_irreplaceable(rel) or os.path.islink(os.path.join(ctx.worktree, rel)):
            continue
        if not _same_as_main(ctx, rel):
            hits.append(rel)
    return LossFinding("個被忽略且無法還原的檔", sorted(hits)) if hits else None


def modified_framework(ctx: LossContext) -> Optional[LossFinding]:
    """框架不受版控時，worktree 內改過或新增的框架檔。"""
    try:
        files = modified_framework_files(ctx.worktree, ctx.main, timeout=ctx.deadline - time.monotonic())
        if not files:
            return None
        label = "個框架檔有本地修改"
        if not has_copy_record(ctx.worktree, timeout=ctx.deadline - time.monotonic()):
            label += "（沒有複製紀錄，以主 checkout 比對；主 checkout 升級過時會多列）"
    except FrameworkCompareUnavailable as exc:
        raise IgnoredFilesUnavailable(str(exc)) from exc
    return LossFinding(label, files)


LOSS_CHECKS: List[Callable[[LossContext], Optional[LossFinding]]] = [unrecoverable_files, modified_framework]


def removal_findings(worktree: str, main: str, timeout: Optional[float] = None) -> RemovalFindings:
    """移除 worktree 會失去什麼：blockers 要擋下，disposable（專案根 scratch/）照刪但要列出。

    Raises:
        IgnoredFilesUnavailable: 讀不到；呼叫端判為不可清
    """
    if os.path.realpath(worktree) == os.path.realpath(main):
        # 拿自己比對自己會讓每個檔都算「主 checkout 有相同內容」
        raise IgnoredFilesUnavailable("找不到主 checkout")
    deadline = time.monotonic() + (IGNORED_SCAN_TIMEOUT_SECONDS if timeout is None else timeout)
    # 父目錄與子目錄可能同時被列出，展開後去重
    files = list(dict.fromkeys(rel for entry in _listed(worktree, deadline) for rel in _expand(worktree, entry, deadline)))
    disposable = sorted(rel for rel in files if rel.startswith(DISPOSABLE_ROOT))
    ctx = LossContext(worktree, main, [rel for rel in files if not rel.startswith(DISPOSABLE_ROOT)], deadline)
    found = [check(ctx) for check in LOSS_CHECKS]
    return RemovalFindings([f for f in found if f is not None and f.files], disposable)
