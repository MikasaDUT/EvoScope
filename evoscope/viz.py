"""图表绘制。

统一使用 matplotlib 的 Agg 后端（不依赖 GUI，服务器/CI 上可跑），
并做中文字体逐级回退：优先微软雅黑，其次黑体，最后退回英文字面量，
保证在没装中文字体的机器上不会出现"豆腐块"。
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402

from .analyzer import EvolutionReport  # noqa: E402

_CJK_CANDIDATES = ("Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Source Han Sans SC")
_DPI = 160
_PALETTE = ("#3B6EA5", "#C0504D", "#4F81BD", "#9BBB59", "#8064A2", "#F79646", "#2C4D75")


def _setup_style() -> bool:
    """配置中文字体，返回是否成功启用中文。"""
    installed = {f.name for f in font_manager.fontManager.ttflist}
    for name in _CJK_CANDIDATES:
        if name in installed:
            plt.rcParams["font.sans-serif"] = [name, "DejaVu Sans"]
            plt.rcParams["axes.unicode_minus"] = False
            plt.rcParams["font.size"] = 10
            plt.rcParams["axes.titlesize"] = 12
            plt.rcParams["axes.grid"] = True
            plt.rcParams["grid.alpha"] = 0.25
            plt.rcParams["grid.linestyle"] = "--"
            plt.rcParams["figure.autolayout"] = True
            return True
    plt.rcParams["font.size"] = 10
    plt.rcParams["axes.grid"] = True
    plt.rcParams["grid.alpha"] = 0.25
    return False


class ReportPlotter:
    """把 :class:`EvolutionReport` 画成一组 PNG。"""

    def __init__(self, out_dir: str | Path, prefix: str = "") -> None:
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.prefix = prefix
        self.cjk = _setup_style()
        self.produced: list[Path] = []

    def _save(self, fig, name: str) -> Path:
        path = self.out_dir / f"{self.prefix}{name}.png"
        fig.savefig(path, dpi=_DPI, bbox_inches="tight", facecolor="white")
        plt.close(fig)
        self.produced.append(path)
        return path

    # ------------------------------------------------------------------ 图 1
    def monthly_activity(self, report: EvolutionReport) -> Path:
        df = report.monthly
        fig, ax1 = plt.subplots(figsize=(10, 4.2))
        ax1.bar(df["ym"], df["commits"], color=_PALETTE[0], alpha=0.75, label="提交数")
        ax1.set_ylabel("每月提交数")
        ax1.set_xlabel("年-月")
        step = max(len(df) // 14, 1)
        ax1.set_xticks(range(0, len(df), step))
        ax1.set_xticklabels(df["ym"][::step], rotation=45, ha="right", fontsize=8)

        ax2 = ax1.twinx()
        ax2.plot(df["ym"], df["churn"], color=_PALETTE[1], lw=1.6, label="代码churn")
        ax2.fill_between(range(len(df)), df["churn"], color=_PALETTE[1], alpha=0.12)
        ax2.set_ylabel("增删行数（churn）")
        ax2.grid(False)

        lines1, labels1 = ax1.get_legend_handles_labels()
        lines2, labels2 = ax2.get_legend_handles_labels()
        ax1.legend(lines1 + lines2, labels1 + labels2, loc="upper left", framealpha=0.85)
        return self._save(fig, "monthly_activity")

    # ------------------------------------------------------------------ 图 2
    def intent_distribution(self, report: EvolutionReport) -> Path:
        df = report.intent
        fig, ax = plt.subplots(figsize=(7.2, 3.8))
        labels = df["intent"]
        ax.barh(labels[::-1], df["commits"][::-1], color=_PALETTE[2])
        for y, (n, share) in enumerate(zip(df["commits"][::-1], df["share"][::-1])):
            ax.text(n, y, f" {n} ({share:.1%})", va="center", fontsize=8.5)
        ax.set_xlabel("提交数")
        ax.set_xlim(0, df["commits"].max() * 1.28)
        return self._save(fig, "intent_distribution")

    # ------------------------------------------------------------------ 图 3
    def api_change_mix(self, report: EvolutionReport) -> Path:
        df = report.api_kind
        kinds = ["ADDED", "REMOVED", "MODIFIED", "RENAMED", "INTERNAL"]
        pub = [int(df[(df["kind"] == k) & (df["is_public"] == 1)]["count"].sum()) if len(df) and ((df["kind"] == k) & (df["is_public"] == 1)).any() else 0 for k in kinds]
        priv = [int(df[(df["kind"] == k) & (df["is_public"] == 0)]["count"].sum()) if len(df) and ((df["kind"] == k) & (df["is_public"] == 0)).any() else 0 for k in kinds]
        fig, ax = plt.subplots(figsize=(7.2, 3.8))
        x = range(len(kinds))
        ax.bar(x, pub, color=_PALETTE[0], label="公开符号")
        ax.bar(x, priv, bottom=pub, color="#C9C9C9", label="私有符号")
        for i, (p, q) in enumerate(zip(pub, priv)):
            ax.text(i, p + q, f"{p + q}", ha="center", va="bottom", fontsize=8.5)
        ax.set_xticks(list(x))
        ax.set_xticklabels(
            ["新增", "删除", "签名修改", "重命名", "内部实现"], fontsize=9
        )
        ax.set_ylabel("符号变更次数")
        ax.legend()
        return self._save(fig, "api_change_mix")

    # ------------------------------------------------------------------ 图 4
    def api_yearly(self, report: EvolutionReport) -> Path:
        df = report.api_yearly
        if df.empty:
            return self._save(plt.subplots(figsize=(7, 3))[0], "api_yearly")
        fig, ax1 = plt.subplots(figsize=(9, 4))
        years = df["year"]
        ax1.bar(years, df["ADDED"], color=_PALETTE[3], label="公开 API 新增")
        ax1.bar(
            years, df["MODIFIED"], bottom=df["ADDED"], color=_PALETTE[5], label="签名修改"
        )
        ax1.bar(
            years,
            df["REMOVED"],
            bottom=df["ADDED"] + df["MODIFIED"],
            color=_PALETTE[1],
            label="公开 API 删除",
        )
        ax1.set_ylabel("公开符号变更次数")
        ax1.set_xlabel("年份")
        plt.setp(ax1.get_xticklabels(), rotation=45, ha="right", fontsize=8)

        ax2 = ax1.twinx()
        ax2.plot(years, df["breaking_ratio"], color="#333333", marker="o", ms=4, lw=1.4)
        ax2.set_ylabel("破坏性变更占比")
        ax2.set_ylim(0, 1.05)
        ax2.grid(False)

        h1, l1 = ax1.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax1.legend(
            h1 + h2, l1 + l2, loc="lower left", bbox_to_anchor=(0.0, 1.0),
            ncol=4, fontsize=8, framealpha=0.9, borderaxespad=0.2,
        )
        return self._save(fig, "api_yearly")

    # ------------------------------------------------------------------ 图 5
    def hotspots(self, report: EvolutionReport) -> Path:
        df = report.hotspots
        fig, ax = plt.subplots(figsize=(8.2, 4.4))
        y = range(len(df))
        ax.barh(list(y), df["modifications"][::-1], color=_PALETTE[4])
        ax.set_yticks(list(y))
        ax.set_yticklabels(
            [p if len(p) < 38 else "…" + p[-37:] for p in df["path"][::-1]], fontsize=8
        )
        for i, (m, ch) in enumerate(zip(df["modifications"][::-1], df["churn"][::-1])):
            ax.text(m, i, f" {m}次 / churn {ch}", va="center", fontsize=8)
        ax.set_xlabel("被修改次数")
        ax.set_xlim(0, df["modifications"].max() * 1.3)
        return self._save(fig, "hotspots")

    # ------------------------------------------------------------------ 图 6
    def author_pareto(self, report: EvolutionReport) -> Path:
        df = report.authors
        fig, ax1 = plt.subplots(figsize=(8, 4))
        ax1.bar(df["author_name"], df["commits"], color=_PALETTE[0])
        ax1.set_ylabel("提交数")
        plt.setp(ax1.get_xticklabels(), rotation=35, ha="right", fontsize=8)
        ax2 = ax1.twinx()
        ax2.plot(df["author_name"], df["cum_share"], color=_PALETTE[1], marker="o", ms=4)
        ax2.axhline(0.5, color="#999999", ls=":", lw=1)
        ax2.set_ylabel("累计贡献占比")
        ax2.set_ylim(0, 1.05)
        ax2.grid(False)
        bf = df.attrs.get("bus_factor", "?")
        return self._save(fig, "author_pareto")

    # ------------------------------------------------------------------ 图 7
    def complexity_trend(self, report: EvolutionReport) -> Path:
        df = report.metrics_trend
        fig, ax1 = plt.subplots(figsize=(9, 4))
        ax1.plot(df["quarter"], df["avg_complexity"], color=_PALETTE[0], marker="o", ms=3.5, label="平均圈复杂度")
        ax1.plot(df["quarter"], df["avg_function_length"] / 10, color=_PALETTE[5], marker="s", ms=3, label="平均函数长度(/10)")
        ax1.set_ylabel("复杂度 / 长度")
        # 季度序列很长（60+ 个点），逐点标日期会糊成一片：只保留每年 1 季度的刻度
        ticks = [i for i, q in enumerate(df["quarter"]) if str(q).endswith("Q1")]
        ax1.set_xticks(ticks)
        ax1.set_xticklabels([str(df["quarter"][i])[:4] for i in ticks],
                            rotation=45, ha="right", fontsize=8)
        ax2 = ax1.twinx()
        ax2.plot(df["quarter"], df["annotation_coverage"] * 100, color=_PALETTE[3], ls="--", label="类型注解覆盖率(%)")
        ax2.set_ylabel("注解覆盖率 (%)")
        ax2.grid(False)
        h1, l1 = ax1.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax1.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=8)
        return self._save(fig, "complexity_trend")

    # ------------------------------------------------------------------ 全部
    def plot_all(self, report: EvolutionReport) -> list[Path]:
        self.monthly_activity(report)
        self.intent_distribution(report)
        self.api_change_mix(report)
        self.api_yearly(report)
        self.hotspots(report)
        self.author_pareto(report)
        self.complexity_trend(report)
        return self.produced
