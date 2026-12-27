"""命令行入口。

::

    python -m evoscope clone  --url https://github.com/psf/requests.git --dir repos/requests
    python -m evoscope collect --repo repos/requests --db out/evo.db
    python -m evoscope report  --db out/evo.db --out out
    python -m evoscope plot    --db out/evo.db --out out/figures
    python -m evoscope trace   --repo repos/requests --db out/evo.db --out out
    python -m evoscope all     --url https://github.com/psf/requests.git
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .analyzer import EvolutionAnalyzer
from .collector import GitCollector
from .pipeline import AnalysisPipeline
from .store import DEFAULT_DB_NAME, EvoStore


def _print_table(df, cols: list[str] | None = None, max_rows: int = 15) -> None:
    if df is None or len(df) == 0:
        print("  （无数据）")
        return
    view = df if cols is None else df[[c for c in cols if c in df.columns]]
    with_pd = view.head(max_rows).to_string(index=False)
    print(with_pd)


# ---------------------------------------------------------------- 子命令实现
def cmd_clone(args) -> int:
    target = GitCollector.clone(args.url, args.dir, depth=args.depth)
    print(f"仓库已就绪: {target}")
    return 0


def cmd_collect(args) -> int:
    pipeline = AnalysisPipeline(
        repo_path=args.repo,
        db_path=args.db,
        rev=args.rev,
        max_commits=args.max_commits,
        since=args.since,
        compute_metrics=not args.no_metrics,
        progress=lambda m: print(m, flush=True),
    )
    print(f"开始分析 {args.repo} ……")
    stats = pipeline.run()
    print(stats.to_json())
    if args.stats_out:
        Path(args.stats_out).write_text(stats.to_json(), "utf-8")
    with EvoStore(args.db) as store:
        print("库内行数:", store.counts())
    return 0


def cmd_report(args) -> int:
    exclude = tuple(args.exclude or ())
    with EvolutionAnalyzer(args.db, exclude_paths=exclude) as analyzer:
        report = analyzer.build()
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        json_path = report.to_json(out / "report.json")
        print(f"JSON 报告 -> {json_path}")
        ov = report.overview
        print("\n=== 概览 ===")
        keys = [
            "commits", "distinct_authors", "first_commit", "last_commit",
            "span_years", "insertions", "deletions", "distinct_python_files",
            "api_deltas", "public_api_deltas", "breaking_changes",
        ]
        for k in keys:
            print(f"  {k:24s} {ov.get(k)}")
        print("\n=== 提交意图 ===")
        _print_table(report.intent, ["intent", "commits", "share"])
        print("\n=== 热点文件 ===")
        _print_table(report.hotspots, ["path", "modifications", "churn"])
        print("\n=== 作者贡献 ===")
        _print_table(report.authors, ["author_name", "commits", "share", "cum_share"])
        print(f"  bus factor = {report.authors.attrs.get('bus_factor')}")
        print("\n=== 不稳定公开符号 ===")
        _print_table(report.unstable_symbols, ["symbol", "changes", "removed", "modified"])
        print("\n=== 复杂度最高文件 ===")
        _print_table(
            report.file_metrics_latest,
            ["path", "loc", "max_complexity", "annotation_coverage"],
        )
    return 0


def cmd_plot(args) -> int:
    from .viz import ReportPlotter

    exclude = tuple(getattr(args, "exclude", None) or ())
    with EvolutionAnalyzer(args.db, exclude_paths=exclude) as analyzer:
        report = analyzer.build()
    plotter = ReportPlotter(args.out, prefix=args.prefix)
    files = plotter.plot_all(report)
    print(f"共生成 {len(files)} 张图 -> {Path(args.out)}")
    for f in files:
        print(f"  {f.name}")
    if not plotter.cjk:
        print("警告：未找到中文字体，图表文字可能无法正常显示。", file=sys.stderr)
    return 0


def cmd_trace(args) -> int:
    import subprocess

    from .tracer import demo_trace

    repo = Path(args.repo)
    target = args.path
    if target is None:
        with EvoStore(args.db) as store:
            row = store.rows(
                "SELECT path FROM evo_file_changes WHERE is_python=1 AND change_type IN ('M','R') "
                "GROUP BY path ORDER BY COUNT(*) DESC LIMIT 1"
            )
            target = row[0]["path"] if row else "setup.py"
    source = subprocess.run(
        ["git", "-C", str(repo), "show", f"HEAD:{target}"],
        capture_output=True,
        check=False,
    )
    text = source.stdout.decode("utf-8", "replace")
    if not text.strip():
        print(f"无法读取 {target} 在 HEAD 的内容", file=sys.stderr)
        return 1
    payload = demo_trace(text, target, args.out)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_all(args) -> int:
    if args.url and not (Path(args.dir) / ".git").exists():
        cmd_clone(args)
    ns = argparse.Namespace(
        repo=args.dir,
        db=args.db,
        rev=args.rev,
        max_commits=args.max_commits,
        since=args.since,
        no_metrics=False,
        stats_out=str(Path(args.out) / "collect_stats.json"),
    )
    rc = cmd_collect(ns)
    if rc:
        return rc
    rc = cmd_report(argparse.Namespace(db=args.db, out=args.out, exclude=args.exclude))
    if rc:
        return rc
    rc = cmd_plot(
        argparse.Namespace(
            db=args.db, out=str(Path(args.out) / "figures"), prefix="", exclude=args.exclude
        )
    )
    cmd_trace(
        argparse.Namespace(repo=args.dir, db=args.db, out=args.out, path=args.trace_path)
    )
    return 0


def cmd_info(args) -> int:
    collector = GitCollector(args.repo)
    print(json.dumps(collector.repo_summary(), ensure_ascii=False, indent=2))
    return 0


# ---------------------------------------------------------------- 参数解析
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="evoscope",
        description="EvoScope —— Python 开源项目演化分析工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"EvoScope {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_clone = sub.add_parser("clone", help="克隆目标仓库")
    p_clone.add_argument("--url", required=True)
    p_clone.add_argument("--dir", required=True)
    p_clone.add_argument("--depth", type=int, default=None)
    p_clone.set_defaults(func=cmd_clone)

    p_info = sub.add_parser("info", help="打印仓库元信息")
    p_info.add_argument("--repo", required=True)
    p_info.set_defaults(func=cmd_info)

    p_collect = sub.add_parser("collect", help="采集历史并做语法级差异分析")
    p_collect.add_argument("--repo", required=True)
    p_collect.add_argument("--db", default=DEFAULT_DB_NAME)
    p_collect.add_argument("--rev", default="HEAD")
    p_collect.add_argument("--since", default=None)
    p_collect.add_argument("--max-commits", type=int, default=None)
    p_collect.add_argument("--no-metrics", action="store_true")
    p_collect.add_argument("--stats-out", default=None)
    p_collect.set_defaults(func=cmd_collect)

    p_report = sub.add_parser("report", help="生成演化统计报告")
    p_report.add_argument("--db", default=DEFAULT_DB_NAME)
    p_report.add_argument("--out", default="out")
    p_report.add_argument(
        "--exclude",
        action="append",
        metavar="PREFIX",
        help="统计口径中剔除的路径前缀，可重复，如 --exclude requests/packages/",
    )
    p_report.set_defaults(func=cmd_report)

    p_plot = sub.add_parser("plot", help="生成图表")
    p_plot.add_argument("--db", default=DEFAULT_DB_NAME)
    p_plot.add_argument("--out", default="out/figures")
    p_plot.add_argument("--prefix", default="")
    p_plot.add_argument("--exclude", action="append", metavar="PREFIX")
    p_plot.set_defaults(func=cmd_plot)

    p_trace = sub.add_parser("trace", help="用 PySnooper 追踪一次真实分析过程")
    p_trace.add_argument("--repo", required=True)
    p_trace.add_argument("--db", default=DEFAULT_DB_NAME)
    p_trace.add_argument("--out", default="out")
    p_trace.add_argument("--path", default=None)
    p_trace.set_defaults(func=cmd_trace)

    p_all = sub.add_parser("all", help="一键执行 clone/collect/report/plot/trace")
    p_all.add_argument("--url", default="https://github.com/psf/requests.git")
    p_all.add_argument("--dir", default="repos/requests")
    p_all.add_argument("--db", default=DEFAULT_DB_NAME)
    p_all.add_argument("--out", default="out")
    p_all.add_argument("--rev", default="HEAD")
    p_all.add_argument("--since", default=None)
    p_all.add_argument("--max-commits", type=int, default=None)
    p_all.add_argument("--depth", type=int, default=None)
    p_all.add_argument("--trace-path", default=None)
    p_all.add_argument("--exclude", action="append", metavar="PREFIX")
    p_all.set_defaults(func=cmd_all)

    return parser


def main(argv: list[str] | None = None) -> int:
    import warnings

    # 历史文件中大量 Python 2 语法/转义序列会触发 CPython 的 SyntaxWarning，
    # 这些告警已被 pipeline 统计为 parse_errors，无需刷屏。
    warnings.filterwarnings("ignore", category=SyntaxWarning)
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
