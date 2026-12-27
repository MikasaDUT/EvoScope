"""``store`` 与 ``analyzer`` 的集成测试：临时 git 仓库 → 流水线 → 统计。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from evoscope.analyzer import EvolutionAnalyzer
from evoscope.pipeline import AnalysisPipeline
from evoscope.store import EvoStore

V1 = '''\
"""示例模块 v1"""

__version__ = "1.0"

def add(a, b):
    return a + b

def sub(a, b):
    return a - b
'''

V2 = '''\
"""示例模块 v2"""

__version__ = "1.1"

def add(a, b):
    return a + b

def sub(a, b, absolute=False):
    if absolute:
        return abs(a - b)
    return a - b
'''

V3 = '''\
"""示例模块 v3"""

__version__ = "1.1"

def add(a: int, b: int) -> int:
    return a + b
'''


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture()
def sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "demo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Alice")
    _git(repo, "config", "user.email", "alice@example.com")
    _git(repo, "config", "commit.gpgsign", "false")

    versions = [
        (V1, "初始版本"),
        (V2, "feat: sub 支持绝对差"),
        (V3, "refactor: 去掉 sub 并加类型注解"),
    ]
    for i, (content, msg) in enumerate(versions, start=1):
        (repo / "demo.py").write_text(content, encoding="utf-8")
        (repo / "notes.txt").write_text(f"note {i}\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(
            repo,
            "-c",
            "user.name=Alice",
            "-c",
            "user.email=alice@example.com",
            "commit",
            "-q",
            "-m",
            msg,
        )
    return repo


@pytest.fixture()
def built_db(sample_repo: Path, tmp_path: Path):
    db = tmp_path / "evo.db"
    pipeline = AnalysisPipeline(sample_repo, db, ignore_paths=())
    stats = pipeline.run()
    return db, stats


def test_pipeline_collects_all_commits(built_db):
    _, stats = built_db
    assert stats.commits == 3
    assert stats.api_deltas > 0
    assert stats.metrics_rows > 0


def test_store_schema_and_counts(built_db):
    db, _ = built_db
    with EvoStore(db) as store:
        counts = store.counts()
        assert counts["evo_commits"] == 3
        assert counts["evo_file_changes"] >= 3
        assert counts["evo_api_deltas"] >= 2
        assert store.path.name == "evo.db"
        commit = store.rows("SELECT * FROM evo_commits ORDER BY committed_at")[0]
        assert commit["author_name"] == "Alice"
        assert commit["intent"] == "chore"


def test_store_reset_is_idempotent(built_db):
    db, _ = built_db
    with EvoStore(db) as store:
        store.reset()
        assert store.counts()["evo_commits"] == 0


def test_api_deltas_reflect_signature_change(built_db):
    db, _ = built_db
    with EvoStore(db) as store:
        rows = store.rows(
            "SELECT symbol, kind, detail FROM evo_api_deltas WHERE symbol='sub'"
        )
        kinds = {r["kind"] for r in rows}
        assert "MODIFIED" in kinds
        assert any("absolute" in (r["detail"] or "") for r in rows)


def test_api_deltas_detect_removal(built_db):
    db, _ = built_db
    with EvoStore(db) as store:
        rows = store.rows(
            "SELECT kind FROM evo_api_deltas WHERE symbol='sub' AND kind='REMOVED'"
        )
        assert len(rows) == 1


def test_analyzer_overview(built_db):
    db, _ = built_db
    with EvolutionAnalyzer(db) as analyzer:
        report = analyzer.build()
    ov = report.overview
    assert ov["commits"] == 3
    assert ov["distinct_authors"] == 1
    assert ov["api_removed"] >= 1
    assert ov["breaking_changes"] >= 1
    assert 0 <= ov["breaking_rate"] <= 1
    assert report.monthly is not None and len(report.monthly) >= 1
    assert report.intent is not None


def test_analyzer_bus_factor_and_hotspots(built_db):
    db, _ = built_db
    with EvolutionAnalyzer(db) as analyzer:
        authors = analyzer.authors()
        hotspots = analyzer.hotspots()
        survival = analyzer.survival()
    assert authors.attrs["bus_factor"] == 1
    assert authors.attrs["top1_share"] == pytest.approx(1.0)
    assert hotspots.iloc[0]["path"] == "demo.py"
    assert "deleted" in survival.columns


def test_report_json_export(built_db, tmp_path: Path):
    db, _ = built_db
    with EvolutionAnalyzer(db) as analyzer:
        report = analyzer.build()
    out = report.to_json(tmp_path / "report.json")
    assert out.exists() and out.stat().st_size > 100


def test_metrics_trend_has_quarters(built_db):
    db, _ = built_db
    with EvolutionAnalyzer(db) as analyzer:
        trend = analyzer.metrics_trend()
    assert len(trend) >= 1
    assert "avg_complexity" in trend.columns
