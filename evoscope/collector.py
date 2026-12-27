"""基于 GitPython 的历史采集器。

职责
----
把一个开放的 git 仓库，按"时间正序"逐条读成 :class:`EvoCommit`，并为每个
提交同时给出**变更文件的旧/新源码对**，供语法级差异分析直接消费。

两个关键工程决策
----------------
1. **增量不重建**：每条提交都只与它的第一父提交做树级 diff，因此采集复杂度
   是 O(提交数 × 单次变更量)，而不是 O(提交数 × 仓库大小)。
2. **源码按需读取**：只对 ``.py`` 文件、且体积小于阈值（默认 512 KiB）的
   变更读取 blob，避免把二进制资源或测试数据读进内存。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from git import InvalidGitRepositoryError, Repo
from git.objects.commit import Commit

from .entities import ChangeType, FileChange, EvoCommit

MAX_BLOB_BYTES = 512 * 1024

# 测试代码不属于"对外接口面"。若不排除，测试文件在目录重构时（从仓库根目录的
# test_requests.py 搬到 tests/test_requests.py）会被符号级分析记成数百条
# "公开 API 删除"，直接把破坏性变更统计打爆。
_TEST_DIRS = ("tests/", "test/", "testing/")
_TEST_FILES = ("conftest.py",)
_TEST_FILE_RE = re.compile(r"^(test_.*|.*_test)\.py$")


@dataclass(slots=True)
class PyFilePair:
    """一个 Python 文件在相邻两个版本上的源码对。

    ``old_source`` 为 ``None`` 表示文件新增，``new_source`` 为 ``None`` 表示文件被删除。
    """

    path: str
    old_source: str | None
    new_source: str | None
    old_path: str | None = None
    change_type: ChangeType = ChangeType.MODIFIED

    @property
    def is_new_file(self) -> bool:
        return self.old_source is None and self.new_source is not None

    @property
    def is_deleted_file(self) -> bool:
        return self.new_source is None and self.old_source is not None


def _decode(blob_bytes: bytes) -> str:
    return blob_bytes.decode("utf-8", "replace")


def _as_naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class GitCollector:
    """遍历仓库提交历史。"""

    def __init__(
        self,
        repo_path: str | Path,
        rev: str = "HEAD",
        since: str | None = None,
        until: str | None = None,
        max_commits: int | None = None,
        python_only: bool = True,
        skip_merges: bool = False,
        ignore_paths: tuple[str, ...] = ("docs/", "tests/", ".github/"),
    ) -> None:
        self.repo_path = Path(repo_path)
        if not (self.repo_path / ".git").exists() and not self.repo_path.is_dir():
            raise FileNotFoundError(f"仓库路径不存在: {self.repo_path}")
        try:
            self.repo = Repo(str(self.repo_path))
        except InvalidGitRepositoryError as exc:  # pragma: no cover
            raise ValueError(f"不是 git 仓库: {self.repo_path}") from exc
        self.rev = rev
        self.since = since
        self.until = until
        self.max_commits = max_commits
        self.python_only = python_only
        self.skip_merges = skip_merges
        self.ignore_paths = ignore_paths
        self._blob_cache: dict[str, str | None] = {}

    # ------------------------------------------------------------------ 工具
    @staticmethod
    def clone(url: str, target: str | Path, depth: int | None = None) -> Path:
        """克隆仓库到本地目录（已存在则直接复用）。"""
        target = Path(target)
        if (target / ".git").exists():
            return target
        target.mkdir(parents=True, exist_ok=True)
        kwargs = {"depth": depth} if depth else {}
        Repo.clone_from(url, str(target), **kwargs)
        return target

    def _blob_text(self, commit: Commit, path: str) -> str | None:
        key = f"{commit.hexsha}:{path}"
        if key in self._blob_cache:
            return self._blob_cache[key]
        text: str | None = None
        try:
            tree = commit.tree
            blob = tree / path
            size = getattr(blob, "size", 0)
            if size <= MAX_BLOB_BYTES and blob.type == "blob":
                text = _decode(blob.data_stream.read())
        except (KeyError, ValueError):
            text = None
        self._blob_cache[key] = text
        return text

    def _is_interesting(self, path: str) -> bool:
        if any(path.startswith(p) for p in self.ignore_paths):
            return False
        if any(path.startswith(d) for d in _TEST_DIRS):
            return False
        name = os.path.basename(path)
        if name in _TEST_FILES or _TEST_FILE_RE.match(name):
            return False
        return path.endswith(".py") if self.python_only else True

    @staticmethod
    def _change_type(raw: str | None) -> ChangeType:
        mapping = {
            "A": ChangeType.ADDED,
            "M": ChangeType.MODIFIED,
            "D": ChangeType.DELETED,
            "R": ChangeType.RENAMED,
            "T": ChangeType.MODIFIED,
        }
        return mapping.get(raw or "M", ChangeType.MODIFIED)

    # ------------------------------------------------------------------ 主体
    def iter_commits(self) -> Iterator[tuple[EvoCommit, list[PyFilePair]]]:
        revision = self.repo.iter_commits(
            rev=self.rev,
            since=self.since,
            until=self.until,
            max_count=self.max_commits,
            reverse=True,
        )
        stats_failed = 0
        for raw in revision:
            if self.skip_merges and len(raw.parents) > 1:
                continue
            commit = EvoCommit(
                sha=raw.hexsha,
                author_name=raw.author.name or "unknown",
                author_email=raw.author.email or "unknown",
                committed_at=_as_naive_utc(raw.committed_datetime),
                message=raw.message,
                is_merge=len(raw.parents) > 1,
                parents=tuple(p.hexsha for p in raw.parents),
            )

            try:
                file_stats = raw.stats.files
            except Exception:  # noqa: BLE001 - 极少数提交统计失败
                stats_failed += 1
                file_stats = {}

            pairs: list[PyFilePair] = []
            change_type_map: dict[str, tuple[ChangeType, str | None]] = {}
            if raw.parents:
                try:
                    for d in raw.parents[0].diff(raw, create_patch=False):
                        path = d.b_path or d.a_path
                        if not path:
                            continue
                        ct = self._change_type(d.change_type)
                        old = d.rename_from if ct is ChangeType.RENAMED else None
                        change_type_map[path] = (ct, old)
                except Exception:  # noqa: BLE001
                    pass

            for path, stat in file_stats.items():
                if path.startswith("{") or path.endswith("=>"):  # 重命名汇总行
                    continue
                ct, old = change_type_map.get(path, (ChangeType.MODIFIED, None))
                fc = FileChange(
                    sha=commit.sha,
                    path=path,
                    change_type=ct,
                    insertions=int(stat.get("insertions", 0)),
                    deletions=int(stat.get("deletions", 0)),
                    old_path=old,
                    is_python=path.endswith(".py"),
                )
                commit.file_changes.append(fc)

                if not self._is_interesting(path):
                    continue
                new_src = (
                    None
                    if ct is ChangeType.DELETED
                    else self._blob_text(raw, path)
                )
                old_src = None
                if raw.parents:
                    src_path = old or path
                    old_src = self._blob_text(raw.parents[0], src_path)
                if old_src is None and new_src is None:
                    continue
                pairs.append(
                    PyFilePair(
                        path=path,
                        old_source=old_src,
                        new_source=new_src,
                        old_path=old,
                        change_type=ct,
                    )
                )
            if stats_failed:
                pass
            yield commit, pairs

    # ------------------------------------------------------------------ 元信
    def repo_summary(self) -> dict:
        """仓库级元信息：分支、首个/末个提交时间、提交总数估计。"""
        head = self.repo.head.commit
        first = next(self.repo.iter_commits(rev=self.rev, reverse=True))
        return {
            "path": str(self.repo_path),
            "remote": (self.repo.remotes[0].url if self.repo.remotes else ""),
            "branch": self.repo.active_branch.name if self.repo.head.is_valid() else "",
            "head": head.hexsha,
            "first_commit_at": _as_naive_utc(first.committed_datetime).isoformat(),
            "head_commit_at": _as_naive_utc(head.committed_datetime).isoformat(),
            "total_commits": self.repo.git.rev_list("--count", self.rev),
            "py_files_at_head": sum(
                1
                for b in head.tree.traverse()
                if getattr(b, "path", "").endswith(".py")
            ),
            "os": os.name,
        }
