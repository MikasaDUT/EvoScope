"""SQLite 持久化仓储层。

数据库文件统一命名为 ``evo.db``，库内所有表以 ``evo_`` 为前缀，
与核心实体 :class:`~evoscope.entities.EvoCommit` 形成对应关系：

===============  ==========================================  ==================
表名              内容                                        粒度
===============  ==========================================  ==================
evo_commits    提交元数据（作者、时间、增删行、意图）        每提交一行
evo_file_changes 文件级变更（路径、A/M/D/R、增删行）        每提交每文件一行
evo_api_deltas 语法级符号变更（增/删/改/重命名/内部）        每变更符号一行
evo_metrics    文件级代码度量（复杂度、注解覆盖率等）        每提交每文件一行
===============  ==========================================  ==================

为什么用 SQLite 而不是直接落 Parquet/CSV：分析需要"按文件取全历史"这类
跨提交的连接查询（例如热点文件、存活分析），SQL 的索引能把它压到毫秒级；
同时 SQLite 单文件、零部署，符合"提交到 GitHub 后老师能直接跑起来"的交付
要求。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Sequence

DEFAULT_DB_NAME = "evo.db"

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = OFF;

CREATE TABLE IF NOT EXISTS evo_commits (
    sha          TEXT PRIMARY KEY,
    author_name  TEXT NOT NULL,
    author_email TEXT NOT NULL,
    committed_at TEXT NOT NULL,
    subject      TEXT,
    is_merge     INTEGER NOT NULL DEFAULT 0,
    n_parents    INTEGER NOT NULL DEFAULT 1,
    files_changed INTEGER NOT NULL DEFAULT 0,
    insertions   INTEGER NOT NULL DEFAULT 0,
    deletions    INTEGER NOT NULL DEFAULT 0,
    intent       TEXT
);

CREATE TABLE IF NOT EXISTS evo_file_changes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    sha         TEXT NOT NULL,
    path        TEXT NOT NULL,
    change_type TEXT NOT NULL,
    insertions  INTEGER NOT NULL DEFAULT 0,
    deletions   INTEGER NOT NULL DEFAULT 0,
    old_path    TEXT,
    is_python   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS evo_api_deltas (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    sha       TEXT NOT NULL,
    path      TEXT NOT NULL,
    kind      TEXT NOT NULL,
    symbol    TEXT NOT NULL,
    parent    TEXT,
    detail    TEXT,
    is_public INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS evo_metrics (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    sha                  TEXT NOT NULL,
    path                 TEXT NOT NULL,
    loc                  INTEGER NOT NULL,
    n_functions          INTEGER NOT NULL,
    avg_complexity       REAL NOT NULL,
    max_complexity       INTEGER NOT NULL,
    avg_function_length  REAL NOT NULL,
    annotation_coverage  REAL NOT NULL,
    max_nesting          INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fc_sha    ON evo_file_changes(sha);
CREATE INDEX IF NOT EXISTS idx_fc_path   ON evo_file_changes(path);
CREATE INDEX IF NOT EXISTS idx_ad_sha    ON evo_api_deltas(sha);
CREATE INDEX IF NOT EXISTS idx_ad_symbol ON evo_api_deltas(symbol);
CREATE INDEX IF NOT EXISTS idx_mt_path   ON evo_metrics(path);
CREATE INDEX IF NOT EXISTS idx_mt_sha    ON evo_metrics(sha);
CREATE INDEX IF NOT EXISTS idx_cm_time   ON evo_commits(committed_at);
"""

TABLES = (
    "evo_commits",
    "evo_file_changes",
    "evo_api_deltas",
    "evo_metrics",
)


class EvoStore:
    """围绕 ``evo.db`` 的轻量仓储。"""

    def __init__(self, db_path: str | Path = DEFAULT_DB_NAME) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path))
        self._conn.row_factory = sqlite3.Row
        self.init_schema()

    # ---------------------------------------------------------------- 生命周期
    def init_schema(self) -> None:
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def reset(self) -> None:
        """清空所有分析结果（重复采集时使用）。"""
        for table in reversed(TABLES):
            self._conn.execute(f"DELETE FROM {table}")
        self._conn.commit()

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()

    def __enter__(self) -> "EvoStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ 写入
    def add_commits(self, rows: Iterable[Sequence]) -> None:
        self._conn.executemany(
            "INSERT OR REPLACE INTO evo_commits "
            "(sha, author_name, author_email, committed_at, subject, is_merge, "
            " n_parents, files_changed, insertions, deletions, intent) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )

    def add_file_changes(self, rows: Iterable[Sequence]) -> None:
        self._conn.executemany(
            "INSERT INTO evo_file_changes "
            "(sha, path, change_type, insertions, deletions, old_path, is_python) "
            "VALUES (?,?,?,?,?,?,?)",
            rows,
        )

    def add_api_deltas(self, rows: Iterable[Sequence]) -> None:
        self._conn.executemany(
            "INSERT INTO evo_api_deltas "
            "(sha, path, kind, symbol, parent, detail, is_public) VALUES (?,?,?,?,?,?,?)",
            rows,
        )

    def add_metrics(self, rows: Iterable[Sequence]) -> None:
        self._conn.executemany(
            "INSERT INTO evo_metrics "
            "(sha, path, loc, n_functions, avg_complexity, max_complexity, "
            " avg_function_length, annotation_coverage, max_nesting) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            rows,
        )

    def commit(self) -> None:
        self._conn.commit()

    # ------------------------------------------------------------------ 查询
    def scalar(self, sql: str, params: Sequence = ()) -> object:
        row = self._conn.execute(sql, params).fetchone()
        return row[0] if row else None

    def rows(self, sql: str, params: Sequence = ()) -> list[sqlite3.Row]:
        return list(self._conn.execute(sql, params))

    def counts(self) -> dict[str, int]:
        return {t: int(self.scalar(f"SELECT COUNT(*) FROM {t}") or 0) for t in TABLES}

    @contextmanager
    def batch(self):
        """批量写入上下文，减少 fsync 次数以加速导入。"""
        try:
            yield self
        finally:
            self._conn.commit()
