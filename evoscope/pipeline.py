"""分析流水线编排。

把"采集 → 语法差异 → 代码度量 → 落库"串起来，是 CLI 与各功能模块之间的
中间层。流水线本身不包含业务规则，只负责调度与缓存；所有缓存都按**源码内容
哈希**建立索引，因为同一个文件内容在历史中会反复出现（例如长期未改动的
``setup.py``），内容级缓存能把重复解析次数压到很低。
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Callable

from .collector import GitCollector
from .entities import ApiDelta, CollectStats, FileMetrics
from .metrics import file_metrics
from .staticdiff import ModuleFingerprint, diff_fingerprints, fingerprint
from .store import EvoStore

_COMMIT_BATCH = 200


def _content_key(source: str) -> str:
    return hashlib.blake2b(source.encode("utf-8", "replace"), digest_size=12).hexdigest()


class AnalysisPipeline:
    """一次完整的仓库演化分析。"""

    def __init__(
        self,
        repo_path: str | Path,
        db_path: str | Path,
        rev: str = "HEAD",
        max_commits: int | None = None,
        since: str | None = None,
        compute_metrics: bool = True,
        ignore_paths: tuple[str, ...] = ("docs/", "tests/", ".github/"),
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.collector = GitCollector(
            repo_path=repo_path,
            rev=rev,
            since=since,
            max_commits=max_commits,
            ignore_paths=ignore_paths,
        )
        self.db_path = Path(db_path)
        self.compute_metrics = compute_metrics
        self.progress = progress or (lambda msg: None)
        self.stats = CollectStats()
        self._fp_cache: dict[str, ModuleFingerprint] = {}
        self._mt_cache: dict[str, FileMetrics | None] = {}

    # ------------------------------------------------------------------ 缓存
    def _fingerprint(self, source: str | None, path: str) -> ModuleFingerprint | None:
        if source is None:
            return None
        key = _content_key(source)
        hit = self._fp_cache.get(key)
        if hit is not None:
            self.stats.blob_cache_hits += 1
            return hit
        self.stats.blob_parse_count += 1
        fp = fingerprint(source, path)
        if not fp.ok:
            self.stats.parse_errors += 1
        self._fp_cache[key] = fp
        return fp

    def _metrics(self, source: str | None, sha: str, path: str) -> FileMetrics | None:
        if source is None or not self.compute_metrics:
            return None
        key = _content_key(source)
        cached = self._mt_cache.get(key)
        if cached is not None:
            return FileMetrics(
                sha=sha,
                path=path,
                loc=cached.loc,
                n_functions=cached.n_functions,
                avg_complexity=cached.avg_complexity,
                max_complexity=cached.max_complexity,
                avg_function_length=cached.avg_function_length,
                annotation_coverage=cached.annotation_coverage,
                max_nesting=cached.max_nesting,
            )
        mt = file_metrics(source, sha=sha, path=path)
        self._mt_cache[key] = mt
        return mt

    # ------------------------------------------------------------------ 主循环
    def run(self) -> CollectStats:
        started = time.perf_counter()
        with EvoStore(self.db_path) as store:
            store.reset()
            commit_rows: list[tuple] = []
            fc_rows: list[tuple] = []
            ad_rows: list[tuple] = []
            mt_rows: list[tuple] = []

            def flush() -> None:
                if commit_rows:
                    store.add_commits(commit_rows)
                    commit_rows.clear()
                if fc_rows:
                    store.add_file_changes(fc_rows)
                    fc_rows.clear()
                if ad_rows:
                    store.add_api_deltas(ad_rows)
                    ad_rows.clear()
                if mt_rows:
                    store.add_metrics(mt_rows)
                    mt_rows.clear()
                store.commit()

            for commit, pairs in self.collector.iter_commits():
                self.stats.commits += 1
                commit_rows.append(commit.to_row())
                self.stats.file_changes += len(commit.file_changes)
                if commit.file_changes:
                    self.stats.py_commits += int(
                        any(fc.is_python for fc in commit.file_changes)
                    )
                for fc in commit.file_changes:
                    fc_rows.append(fc.to_row())

                for pair in pairs:
                    old_fp = self._fingerprint(pair.old_source, pair.old_path or pair.path)
                    new_fp = self._fingerprint(pair.new_source, pair.path)
                    deltas: list[ApiDelta] = diff_fingerprints(
                        old_fp, new_fp, commit.sha, pair.path
                    )
                    for d in deltas:
                        ad_rows.append(d.to_row())
                    self.stats.api_deltas += len(deltas)

                    if pair.new_source is not None:
                        mt = self._metrics(pair.new_source, commit.sha, pair.path)
                        if mt is not None:
                            mt_rows.append(mt.to_row())
                            self.stats.metrics_rows += 1

                if self.stats.commits % _COMMIT_BATCH == 0:
                    flush()
                    self.progress(
                        f"  已处理 {self.stats.commits} 个提交，"
                        f"符号变更 {self.stats.api_deltas} 条"
                    )

            flush()
        self.stats.elapsed_seconds = round(time.perf_counter() - started, 2)
        self.progress(
            f"  完成：{self.stats.commits} 提交 / {self.stats.api_deltas} 符号变更 / "
            f"{self.stats.elapsed_seconds}s"
        )
        return self.stats
