"""性能基准测试。

产出 ``out/benchmark.json``，供报告第 6 章"性能测试"引用。分四组：

1. **端到端吞吐**：对最近 N 个提交跑完整流水线，记录耗时与吞吐（提交/秒）；
2. **度量开关对比**：同一区间关闭代码度量（``--no-metrics``）复跑，量化度量层的
   时间占比；
3. **语法解析吞吐**：对仓库中真实的 ``.py`` 文件批量做符号指纹抽取，得到
   "文件/秒"这一与仓库无关的纯解析指标；
4. **查询响应**：热点文件、文件存活两条跨表聚合 SQL 的耗时。
"""

from __future__ import annotations

import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evoscope.analyzer import EvolutionAnalyzer  # noqa: E402
from evoscope.pipeline import AnalysisPipeline  # noqa: E402
from evoscope.staticdiff import fingerprint  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT / "repos" / "requests"
OUT = ROOT / "out"
SAMPLE_COMMITS = 300


def _timed(fn, *args, **kwargs):
    started = time.perf_counter()
    result = fn(*args, **kwargs)
    return result, round(time.perf_counter() - started, 2)


def collect_benchmark(max_commits: int, compute_metrics: bool, db_name: str) -> dict:
    db = OUT / db_name
    pipeline = AnalysisPipeline(
        REPO, db, max_commits=max_commits, compute_metrics=compute_metrics
    )
    stats, elapsed = _timed(pipeline.run)
    return {
        "commits": stats.commits,
        "api_deltas": stats.api_deltas,
        "parse_count": stats.blob_parse_count,
        "cache_hits": stats.blob_cache_hits,
        "elapsed_seconds": elapsed,
        "commits_per_second": round(stats.commits / max(elapsed, 1e-6), 3),
        "metrics_enabled": compute_metrics,
    }


def parse_throughput(sample: int = 400) -> dict:
    files = sorted(REPO.rglob("*.py"))
    files = [f for f in files if "test" not in f.name and "/tests/" not in str(f)]
    files = files[:sample]
    times: list[float] = []
    total_loc = 0
    failures = 0
    for path in files:
        source = path.read_text("utf-8", "replace")
        total_loc += source.count("\n") + 1
        started = time.perf_counter()
        fp = fingerprint(source, str(path))
        times.append(time.perf_counter() - started)
        if not fp.ok:
            failures += 1
    total = sum(times)
    return {
        "files": len(files),
        "total_loc": total_loc,
        "elapsed_seconds": round(total, 3),
        "files_per_second": round(len(files) / max(total, 1e-6), 1),
        "loc_per_second": round(total_loc / max(total, 1e-6), 0),
        "median_ms_per_file": round(statistics.median(times) * 1000, 2),
        "p95_ms_per_file": round(sorted(times)[int(len(times) * 0.95) - 1] * 1000, 2),
        "parse_failures": failures,
    }


def query_benchmark(db: Path) -> dict:
    with EvolutionAnalyzer(db, exclude_paths=("requests/packages/",)) as analyzer:
        (_, t_hot) = _timed(analyzer.hotspots)
        (_, t_surv) = _timed(analyzer.survival)
        (_, t_api) = _timed(analyzer.api_yearly)
        (_, t_overview) = _timed(analyzer.overview)
        (_, t_build) = _timed(analyzer.build)
    return {
        "hotspots_ms": round(t_hot * 1000, 1),
        "survival_ms": round(t_surv * 1000, 1),
        "api_yearly_ms": round(t_api * 1000, 1),
        "overview_ms": round(t_overview * 1000, 1),
        "build_all_ms": round(t_build * 1000, 1),
    }


def plot_benchmark(db: Path) -> dict:
    from evoscope.viz import ReportPlotter

    with EvolutionAnalyzer(db, exclude_paths=("requests/packages/",)) as analyzer:
        report = analyzer.build()
    plotter = ReportPlotter(OUT / "bench_figures")
    _, elapsed = _timed(plotter.plot_all, report)
    return {"figures": len(plotter.produced), "elapsed_seconds": elapsed}


def test_suite_time() -> dict:
    started = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests", "-q"],
        cwd=str(ROOT), capture_output=True, text=True,
    )
    elapsed = round(time.perf_counter() - started, 2)
    tail = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    return {"elapsed_seconds": elapsed, "summary": tail, "returncode": proc.returncode}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    result: dict = {"sample_commits": SAMPLE_COMMITS}

    print("[1/5] 端到端：含代码度量 ……", flush=True)
    result["collect_with_metrics"] = collect_benchmark(
        SAMPLE_COMMITS, True, "bench_metrics.db"
    )
    print("      ", result["collect_with_metrics"], flush=True)

    print("[2/5] 端到端：不含代码度量 ……", flush=True)
    result["collect_without_metrics"] = collect_benchmark(
        SAMPLE_COMMITS, False, "bench_nometrics.db"
    )
    print("      ", result["collect_without_metrics"], flush=True)

    print("[3/5] 语法解析吞吐 ……", flush=True)
    result["parse_throughput"] = parse_throughput()
    print("      ", result["parse_throughput"], flush=True)

    print("[4/5] 查询响应 ……", flush=True)
    result["queries"] = query_benchmark(OUT / "evo.db")
    result["plot"] = plot_benchmark(OUT / "evo.db")
    print("      ", result["queries"], result["plot"], flush=True)

    print("[5/5] 测试套件 ……", flush=True)
    result["test_suite"] = test_suite_time()
    print("      ", result["test_suite"], flush=True)

    path = OUT / "benchmark.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
    print("写出:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
