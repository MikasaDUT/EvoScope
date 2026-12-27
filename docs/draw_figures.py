"""绘制文档所需的架构图与算法流程图。

用 matplotlib 的矢量图元手工布局，而不是截图或外部工具：

* 输出为 PNG（160 dpi）可直接嵌入 Word，字迹锐利；
* 布局由代码定义，改动一行即可重排，便于随设计演进同步更新；
* 与 ``evoscope.viz`` 共用中文字体回退逻辑，保证不出现方块字。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

from evoscope.viz import _setup_style  # noqa: E402

C_DARK = "#2C4D75"
C_MID = "#3B6EA5"
C_LIGHT = "#DCE6F1"
C_ACCENT = "#C0504D"
C_SOFT = "#F2F2F2"
C_GREEN = "#9BBB59"


def _box(ax, x, y, w, h, text, fc=C_LIGHT, ec=C_MID, tc="#1A1A1A", size=10.5,
         bold=False, radius=0.02, lw=1.2):
    patch = FancyBboxPatch(
        (x, y), w, h,
        boxstyle=f"round,pad=0.008,rounding_size={radius}",
        linewidth=lw, edgecolor=ec, facecolor=fc, zorder=2,
    )
    ax.add_patch(patch)
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center",
            fontsize=size, color=tc, fontweight="bold" if bold else "normal",
            zorder=3, linespacing=1.45)


def _arrow(ax, xy_from, xy_to, color=C_MID, style="-|>", lw=1.3, ls="-", rad=0.0):
    arrow = FancyArrowPatch(
        xy_from, xy_to, arrowstyle=style, mutation_scale=13,
        color=color, linewidth=lw, linestyle=ls, zorder=1,
        connectionstyle=f"arc3,rad={rad}",
    )
    ax.add_patch(arrow)


def architecture(out_dir: Path) -> Path:
    _setup_style()
    fig, ax = plt.subplots(figsize=(11, 6.4))
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 62)
    ax.axis("off")

    left = 8
    width = 52

    # 第 1 层：目标仓库
    _box(ax, left, 55, width, 5.4,
         "目标仓库  psf/requests   （6 499 个提交，2011-02 — 2026-12）",
         fc="#EDF2F9", ec=C_DARK, size=10.5)

    # 第 2 层：采集层
    _box(ax, left, 45.5, width, 5.6,
         "采集层  GitCollector\ngit 树级 diff · 按需读取 blob（≤512 KiB）· 时间正序",
         fc=C_LIGHT, size=10)

    # 第 3 层：分析层（三列）
    y3, h3 = 31.5, 8.2
    _box(ax, left, y3, 16, h3, "语法差异\nstaticdiff\nLibCST", fc="#E8F0E8", ec=C_GREEN, size=9.5)
    _box(ax, left + 18, y3, 16, h3, "代码度量\nmetrics\nast", fc="#E8F0E8", ec=C_GREEN, size=9.5)
    _box(ax, left + 36, y3, 16, h3, "动态追踪\ntracer\nPySnooper", fc="#E8F0E8", ec=C_GREEN, size=9.5)

    # 第 4 层：存储层
    _box(ax, left, 21.5, width, 6.4,
         "存储层  EvoStore  →  evo.db\n"
         "evo_commits · evo_file_changes · evo_api_deltas · evo_metrics",
         fc="#FBE9E7", ec=C_ACCENT, size=9.8)

    # 第 5 层：统计层
    _box(ax, left, 13.5, width, 5.4,
         "统计层  EvolutionAnalyzer（pandas 向量化聚合）\n"
         "活跃度 · 意图 · 协作 · 接口稳定性 · 复杂度 · 文件存活 · 迁移识别",
         fc=C_LIGHT, size=9.5)

    # 第 6 层：输出层
    y6 = 4.2
    _box(ax, left, y6, 16, 6.6, "图表\nviz · matplotlib", fc=C_SOFT, ec="#7F7F7F", size=9)
    _box(ax, left + 18, y6, 16, 6.6, "指标\nreport.json", fc=C_SOFT, ec="#7F7F7F", size=9)
    _box(ax, left + 36, y6, 16, 6.6, "文档\nbuild_report", fc=C_SOFT, ec="#7F7F7F", size=9)

    # 纵向箭头
    cx = left + width / 2
    _arrow(ax, (cx, 55), (cx, 51.3))
    _arrow(ax, (cx, 45.5), (cx, 39.9))
    _arrow(ax, (cx, 31.5), (cx, 28.1))
    _arrow(ax, (cx, 21.5), (cx, 19.1))
    _arrow(ax, (cx, 13.5), (10.6, 10.9), rad=0.0)
    _arrow(ax, (cx, 13.5), (left + 26, 10.9))
    _arrow(ax, (cx, 13.5), (left + 44, 10.9))

    # 右侧：职责说明
    notes = [
        (55.0, "输入：一个 git 仓库，无需预处理"),
        (45.5, "输出：EvoCommit + 旧/新源码对"),
        (31.5, "输出：ApiDelta / FileMetrics\n按内容哈希缓存，避免重复解析"),
        (21.5, "单一数据源，支持跨提交连接查询"),
        (13.5, "纯计算层，可替换为其他指标集"),
        (4.2, "三条出口：图 / JSON / Word 文档"),
    ]
    for y, text in notes:
        ax.text(62.5, y + 3.3, text, fontsize=8.6, color="#444444", va="center",
                linespacing=1.4)

    # 贯穿全流程的"领域实体"标注
    ax.annotate(
        "", xy=(4.2, 4.6), xytext=(4.2, 60.4),
        arrowprops=dict(arrowstyle="-", color="#BBBBBB", lw=1.0, ls="--"),
    )
    ax.text(2.9, 32.5, "EvoCommit 全流程主键", rotation=90, fontsize=8.6,
            color="#777777", ha="center", va="center")

    # 图题已由文档的图注（"图 4-1 ……"）给出，图内不再重复标题
    path = out_dir / "architecture.png"
    fig.savefig(path, dpi=160, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


def diff_flow(out_dir: Path) -> Path:
    _setup_style()
    fig, ax = plt.subplots(figsize=(11, 4.6))
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 44)
    ax.axis("off")

    _box(ax, 2, 30, 17, 7, "旧版本源码\ncommit^ 的 blob", fc=C_SOFT, ec="#7F7F7F", size=9.5)
    _box(ax, 2, 11, 17, 7, "新版本源码\ncommit 的 blob", fc=C_SOFT, ec="#7F7F7F", size=9.5)

    _box(ax, 24, 30, 15, 7, "LibCST 解析\n保真语法树", fc="#E8F0E8", ec=C_GREEN, size=9.5)
    _box(ax, 24, 11, 15, 7, "LibCST 解析\n保真语法树", fc="#E8F0E8", ec=C_GREEN, size=9.5)

    _box(ax, 44, 30, 16, 7, "指纹表 A\nqualified_name →\n签名 + body_hash", fc=C_LIGHT, size=9)
    _box(ax, 44, 11, 16, 7, "指纹表 B\nqualified_name →\n签名 + body_hash", fc=C_LIGHT, size=9)

    _box(ax, 65, 12, 14, 24,
         "集合运算\n\n只在 A：REMOVED\n只在 B：ADDED\n签名不同：MODIFIED\n仅 body 不同：\nINTERNAL\n签名与 body 全同\n的一删一增：\nRENAMED",
         fc="#FBE9E7", ec=C_ACCENT, size=9)

    _box(ax, 84, 20, 14, 8, "ApiDelta 列表\n→ evo_api_deltas", fc=C_DARK, ec=C_DARK,
         tc="white", size=9.5, bold=True)

    _arrow(ax, (19, 33.5), (24, 33.5))
    _arrow(ax, (19, 14.5), (24, 14.5))
    _arrow(ax, (39, 33.5), (44, 33.5))
    _arrow(ax, (39, 14.5), (44, 14.5))
    _arrow(ax, (60, 33.5), (65, 30))
    _arrow(ax, (60, 14.5), (65, 18))
    _arrow(ax, (79, 24), (84, 24))

    # 同样交给文档的图注，图内不重复写标题
    path = out_dir / "diff_flow.png"
    fig.savefig(path, dpi=160, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


if __name__ == "__main__":
    out = Path("out/figures")
    out.mkdir(parents=True, exist_ok=True)
    for p in (architecture(out), diff_flow(out)):
        print("写出:", p)
