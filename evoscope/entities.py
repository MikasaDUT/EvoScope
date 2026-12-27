"""领域实体定义。

本模块只包含纯粹的数据结构，不依赖 Git、LibCST 或数据库，便于单元测试
与跨层复用。

命名说明
--------
按照课程大作业约束"将项目中的某个实体/类/数据库名称设置为 evo"，
本项目选定的核心实体是 **提交实体** ``EvoCommit``：它是整个分析流水线
的数据主键，所有文件变更、API 差异与代码度量都通过 ``sha`` 字段挂载在它
下面。与之配套的 SQLite 数据库文件命名为 ``evo.db``，库内所有表统一以
``evo_`` 前缀命名，形成"实体—表—库"三级一致的命名约定。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class ChangeType(str, Enum):
    """文件级变更类型，取值对齐 git diff 的 A/M/D/R 语义。"""

    ADDED = "A"
    MODIFIED = "M"
    DELETED = "D"
    RENAMED = "R"


class ApiChangeKind(str, Enum):
    """语法级的符号变更类型。

    ADDED / REMOVED / MODIFIED / RENAMED 作用于**公开符号**时构成 API 变更，
    INTERNAL 表示签名不变、仅函数体或类体实现发生变化，属于内部重构。
    """

    ADDED = "ADDED"
    REMOVED = "REMOVED"
    MODIFIED = "MODIFIED"
    RENAMED = "RENAMED"
    INTERNAL = "INTERNAL"


class SymbolKind(str, Enum):
    """符号种类。"""

    FUNCTION = "function"
    METHOD = "method"
    CLASS = "class"
    CONSTANT = "constant"
    IMPORT = "import"


class Visibility(str, Enum):
    """可见性。以下划线开头的符号视为私有，双下划线包夹的视为魔术方法。"""

    PUBLIC = "public"
    PRIVATE = "private"
    MAGIC = "magic"


@dataclass(slots=True)
class FileChange:
    """单个提交内某个文件的变更记录。"""

    sha: str
    path: str
    change_type: ChangeType
    insertions: int = 0
    deletions: int = 0
    old_path: str | None = None
    is_python: bool = False

    @property
    def churn(self) -> int:
        return self.insertions + self.deletions

    def to_row(self) -> tuple:
        return (
            self.sha,
            self.path,
            self.change_type.value,
            self.insertions,
            self.deletions,
            self.old_path,
            int(self.is_python),
        )


@dataclass(slots=True)
class EvoCommit:
    """核心实体：一次 git 提交的规范化视图。

    这是整个系统的数据主键。字段刻意保持与 VCS 无关的形态，
    仅保留分析真正需要的部分，避免把 GitPython 的对象泄漏到上层。
    """

    sha: str
    author_name: str
    author_email: str
    committed_at: datetime
    message: str
    is_merge: bool = False
    parents: tuple[str, ...] = ()
    file_changes: list[FileChange] = field(default_factory=list)

    @property
    def short_sha(self) -> str:
        return self.sha[:8]

    @property
    def subject(self) -> str:
        """提交信息首行。"""
        return self.message.strip().splitlines()[0] if self.message.strip() else ""

    @property
    def insertions(self) -> int:
        return sum(fc.insertions for fc in self.file_changes)

    @property
    def deletions(self) -> int:
        return sum(fc.deletions for fc in self.file_changes)

    @property
    def churn(self) -> int:
        return self.insertions + self.deletions

    @property
    def files_changed(self) -> int:
        return len(self.file_changes)

    @property
    def year_month(self) -> str:
        return self.committed_at.strftime("%Y-%m")

    @property
    def intent(self) -> str:
        """从提交信息中粗粒度推断变更意图，用于演化类型分布统计。

        采用关键词优先级规则而非模型分类，保证可复现、可解释。
        """
        msg = self.subject.lower()
        rules = (
            ("fix", ("fix", "bug", "patch", "hotfix", "correct")),
            ("feature", ("add", "feature", "support", "implement", "introduce")),
            ("refactor", ("refactor", "clean", "tidy", "restructure", "move", "rename")),
            ("docs", ("doc", "readme", "comment", "typo")),
            ("test", ("test", "coverage", "ci")),
            ("deps", ("bump", "upgrade", "dependenc", "requirement", "version")),
            ("perf", ("perf", "speed", "optimi", "faster")),
        )
        for label, keys in rules:
            if any(k in msg for k in keys):
                return label
        if msg.startswith("merge"):
            return "merge"
        return "chore"

    def to_row(self) -> tuple:
        return (
            self.sha,
            self.author_name,
            self.author_email,
            self.committed_at.astimezone(timezone.utc).isoformat(),
            self.subject,
            int(self.is_merge),
            len(self.parents),
            self.files_changed,
            self.insertions,
            self.deletions,
            self.intent,
        )


@dataclass(slots=True)
class SymbolInfo:
    """从语法树中抽取出的一个符号定义快照。"""

    qualified_name: str
    parent: str
    kind: SymbolKind
    visibility: Visibility
    lineno: int
    signature: str
    body_hash: str
    decorators: tuple[str, ...] = ()

    @property
    def is_public_api(self) -> bool:
        """是否计入"公开 API"。

        两条规则：不以下划线开头（命名约定），且不是模块级 import 绑定
        （import 只是名字的搬运，不构成对外接口，否则每次软件包升级都会把
        ``import sys`` 记成一次"公开 API 新增"，严重污染统计）。
        """
        return self.visibility is Visibility.PUBLIC and self.kind is not SymbolKind.IMPORT


@dataclass(slots=True)
class ApiDelta:
    """一次提交在某个 Python 文件上产生的符号级变更。"""

    sha: str
    path: str
    kind: ApiChangeKind
    symbol: str
    parent: str = ""
    detail: str = ""
    is_public: bool = False

    def to_row(self) -> tuple:
        return (
            self.sha,
            self.path,
            self.kind.value,
            self.symbol,
            self.parent,
            self.detail,
            int(self.is_public),
        )


@dataclass(slots=True)
class FileMetrics:
    """单个 Python 文件在某个版本上的静态度量结果。"""

    sha: str
    path: str
    loc: int
    n_functions: int
    avg_complexity: float
    max_complexity: int
    avg_function_length: float
    annotation_coverage: float
    max_nesting: int

    def to_row(self) -> tuple:
        return (
            self.sha,
            self.path,
            self.loc,
            self.n_functions,
            round(self.avg_complexity, 3),
            self.max_complexity,
            round(self.avg_function_length, 3),
            round(self.annotation_coverage, 4),
            self.max_nesting,
        )


@dataclass(slots=True)
class CollectStats:
    """采集过程的运行统计，用于文档中的性能测试章节。"""

    commits: int = 0
    py_commits: int = 0
    file_changes: int = 0
    api_deltas: int = 0
    metrics_rows: int = 0
    elapsed_seconds: float = 0.0
    blob_cache_hits: int = 0
    blob_parse_count: int = 0
    parse_errors: int = 0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.as_dict(), ensure_ascii=False, indent=2)
