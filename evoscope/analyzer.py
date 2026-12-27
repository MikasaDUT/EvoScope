"""演化规律统计。

本模块把 ``evo.db`` 里的原始记录转成一组可解释的演化指标，全部用 pandas
做向量化聚合。指标的设计原则是"**一条指标回答一个关于开源项目演化的问题**"：

==============================  ====================================================
指标                             回答的问题
==============================  ====================================================
churn / 提交量时间序列            项目活跃度如何随时间衰减或爆发？
变更意图分布                      维护者把精力花在修 bug 还是加功能？
作者集中度 / bus factor          项目的"关键人风险"有多大？
热点文件 Top-N                    哪些文件是长期的结构性负担？
文件存活分析                      文件的生命周期有多长，多少文件被淘汰？
公开 API 稳定性                   接口在演化中是收敛还是持续破坏？
复杂度演化                        重构真的降低了复杂度吗？
==============================  ====================================================
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path

import pandas as pd


def _connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{Path(db_path).resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


@dataclass(slots=True)
class EvolutionReport:
    """一份完整的演化分析结果。"""

    overview: dict = field(default_factory=dict)
    monthly: pd.DataFrame | None = None
    intent: pd.DataFrame | None = None
    api_kind: pd.DataFrame | None = None
    api_yearly: pd.DataFrame | None = None
    hotspots: pd.DataFrame | None = None
    authors: pd.DataFrame | None = None
    survival: pd.DataFrame | None = None
    unstable_symbols: pd.DataFrame | None = None
    metrics_trend: pd.DataFrame | None = None
    file_metrics_latest: pd.DataFrame | None = None
    migrations: pd.DataFrame | None = None
    spikes: pd.DataFrame | None = None

    def to_json(self, path: str | Path) -> Path:
        payload = {"overview": self.overview}
        for name in (
            "monthly",
            "intent",
            "api_kind",
            "api_yearly",
            "hotspots",
            "authors",
            "survival",
            "unstable_symbols",
            "metrics_trend",
            "file_metrics_latest",
            "migrations",
            "spikes",
        ):
            df = getattr(self, name)
            if isinstance(df, pd.DataFrame):
                payload[name] = df.to_dict(orient="records")
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), "utf-8")
        return p


class EvolutionAnalyzer:
    """从 ``evo.db`` 计算演化指标。

    Parameters
    ----------
    exclude_paths : 分析口径中需要剔除的路径前缀。典型用途是去掉 vendor 目录
        （例如 ``requests/packages/`` 下内嵌的 chardet / urllib3）。内嵌的第三方
        代码不参与项目自身的接口演化，若混入统计，会在"引入 vendoring"的那一年
        制造出成千上万条虚假的"公开 API 新增"，把整条时间序列压平。
    """

    def __init__(
        self, db_path: str | Path, exclude_paths: tuple[str, ...] = ()
    ) -> None:
        self.db_path = Path(db_path)
        self.exclude_paths = tuple(exclude_paths)
        self._conn = _connect(db_path)

    def _filter(self, df: pd.DataFrame) -> pd.DataFrame:
        """按路径剔除。支持三种写法：目录前缀、全路径 glob、文件名 glob。"""
        if not self.exclude_paths or df.empty:
            return df
        keep: list[bool] = []
        for path in df["path"].tolist():
            name = path.rsplit("/", 1)[-1]
            drop = any(
                path.startswith(pattern)
                or fnmatch(path, pattern)
                or fnmatch(name, pattern)
                for pattern in self.exclude_paths
            )
            keep.append(not drop)
        return df[pd.Series(keep, index=df.index, dtype=bool)]

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "EvolutionAnalyzer":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ 基础表
    def _commits(self) -> pd.DataFrame:
        df = pd.read_sql_query(
            "SELECT sha, author_name, author_email, committed_at, subject, is_merge,"
            " n_parents, files_changed, insertions, deletions, intent "
            "FROM evo_commits",
            self._conn,
        )
        df["committed_at"] = pd.to_datetime(df["committed_at"], format="ISO8601", utc=True)
        df["date"] = df["committed_at"].dt.tz_convert("Asia/Shanghai").dt.date
        df["ym"] = df["committed_at"].dt.strftime("%Y-%m")
        df["year"] = df["committed_at"].dt.strftime("%Y")
        local = df["committed_at"].dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
        df["quarter"] = local.dt.to_period("Q").astype(str)
        df["churn"] = df["insertions"] + df["deletions"]
        return df

    def _file_changes(self) -> pd.DataFrame:
        return self._filter(
            pd.read_sql_query(
                "SELECT sha, path, change_type, insertions, deletions, old_path, is_python "
                "FROM evo_file_changes",
                self._conn,
            )
        )

    def _api_deltas(self) -> pd.DataFrame:
        return self._filter(
            pd.read_sql_query(
                "SELECT sha, path, kind, symbol, parent, detail, is_public "
                "FROM evo_api_deltas",
                self._conn,
            )
        )

    def _metrics(self) -> pd.DataFrame:
        return self._filter(
            pd.read_sql_query(
                "SELECT sha, path, loc, n_functions, avg_complexity, max_complexity,"
                " avg_function_length, annotation_coverage, max_nesting FROM evo_metrics",
                self._conn,
            )
        )

    # ------------------------------------------------------------------ 指标
    def overview(self) -> dict:
        c = self._commits()
        fc = self._file_changes()
        ad = self._api_deltas()
        py = fc[fc["is_python"] == 1]

        authors = c["author_email"].nunique()
        churn = int(c["churn"].sum())
        public_ad = ad[ad["is_public"] == 1]
        breaking = public_ad[public_ad["kind"].isin(["REMOVED", "MODIFIED"])]

        commits_per_year = c.groupby("year").size()
        top_year = commits_per_year.idxmax() if len(commits_per_year) else "-"

        # 作者集中度与 bus factor：累计贡献首次过半所需的作者数。
        # 按"人名"而非"邮箱"聚合——同一位维护者常配置多个邮箱，按邮箱统计会把一个人的
        # 贡献拆成几份，从而高估 bus factor、低估集中度。
        per_author = c.groupby("author_name").size().sort_values(ascending=False)
        shares = per_author / per_author.sum()
        cum = shares.cumsum()
        bus_factor = int((cum < 0.5).sum() + 1)

        # 文件存活：最后一次变更即为删除，视为"已淘汰"
        surv = self.survival()
        dead = surv[surv["deleted"]] if not surv.empty else surv
        median_life = (
            float(surv["lifespan_days"].median()) if not surv.empty else 0.0
        )

        return {
            "commits": int(len(c)),
            "distinct_authors": int(authors),
            "distinct_author_names": int(c["author_name"].nunique()),
            "first_commit": str(c["committed_at"].min().date()),
            "last_commit": str(c["committed_at"].max().date()),
            "span_days": int(
                (c["committed_at"].max() - c["committed_at"].min()).days
            ),
            "span_years": round(
                (c["committed_at"].max() - c["committed_at"].min()).days / 365.25, 2
            ),
            "merge_commits": int(c["is_merge"].sum()),
            "insertions": int(c["insertions"].sum()),
            "deletions": int(c["deletions"].sum()),
            "churn": churn,
            "file_change_rows": int(len(fc)),
            "python_file_change_rows": int(len(py)),
            "distinct_files": int(fc["path"].nunique()),
            "distinct_python_files": int(py["path"].nunique()),
            "api_deltas": int(len(ad)),
            "api_added": int((ad["kind"] == "ADDED").sum()),
            "api_removed": int((ad["kind"] == "REMOVED").sum()),
            "api_modified": int((ad["kind"] == "MODIFIED").sum()),
            "api_renamed": int((ad["kind"] == "RENAMED").sum()),
            "api_internal": int((ad["kind"] == "INTERNAL").sum()),
            "public_api_deltas": int(len(public_ad)),
            "breaking_changes": int(len(breaking)),
            "breaking_rate": round(len(breaking) / max(len(public_ad), 1), 4),
            "avg_commit_churn": round(churn / max(len(c), 1), 1),
            "avg_files_per_commit": round(c["files_changed"].mean(), 2),
            "busiest_year": top_year,
            "busiest_year_commits": int(commits_per_year.max()) if len(commits_per_year) else 0,
            "intent_distribution": c["intent"].value_counts().to_dict(),
            "bus_factor": bus_factor,
            "top1_share": round(float(shares.iloc[0]), 4),
            "top3_share": round(float(shares.head(3).sum()), 4),
            "distinct_files_total": int(surv.shape[0]),
            "dead_files": int(len(dead)),
            "dead_file_ratio": round(len(dead) / max(surv.shape[0], 1), 4),
            "median_file_lifespan_days": round(median_life, 1),
        }

    def monthly(self) -> pd.DataFrame:
        c = self._commits()
        g = c.groupby("ym").agg(
            commits=("sha", "count"),
            insertions=("insertions", "sum"),
            deletions=("deletions", "sum"),
            churn=("churn", "sum"),
            authors=("author_email", "nunique"),
        )
        g["net"] = g["insertions"] - g["deletions"]
        return g.reset_index()

    def intent(self) -> pd.DataFrame:
        c = self._commits()
        g = c.groupby("intent").agg(
            commits=("sha", "count"), churn=("churn", "sum")
        )
        g["share"] = g["commits"] / g["commits"].sum()
        return g.sort_values("commits", ascending=False).reset_index()

    def api_kind(self) -> pd.DataFrame:
        ad = self._api_deltas()
        if ad.empty:
            return pd.DataFrame(columns=["kind", "is_public", "count"])
        g = ad.groupby(["kind", "is_public"]).size().reset_index(name="count")
        return g

    def api_yearly(self) -> pd.DataFrame:
        c = self._commits()[["sha", "year"]]
        ad = self._api_deltas()
        if ad.empty:
            return pd.DataFrame(columns=["year", "added", "removed", "modified", "renamed"])
        merged = ad.merge(c, on="sha", how="left")
        pub = merged[merged["is_public"] == 1]
        pivot = pub.pivot_table(
            index="year", columns="kind", values="symbol", aggfunc="count", fill_value=0
        )
        for col in ("ADDED", "REMOVED", "MODIFIED", "RENAMED", "INTERNAL"):
            if col not in pivot.columns:
                pivot[col] = 0
        pivot = pivot[["ADDED", "REMOVED", "MODIFIED", "RENAMED", "INTERNAL"]]
        pivot["breaking"] = pivot["REMOVED"] + pivot["MODIFIED"]
        pivot["breaking_ratio"] = pivot["breaking"] / pivot[["ADDED", "REMOVED", "MODIFIED"]].sum(axis=1).clip(lower=1)
        return pivot.reset_index()

    def hotspots(self, top: int = 12) -> pd.DataFrame:
        """发布代码（非测试）中的修改热点。"""
        fc = self._file_changes()
        py = fc[(fc["is_python"] == 1) & (fc["change_type"].isin(["M", "R"]))]
        # 测试代码的修改频率反映的是"测试写得勤"，与发布代码的结构性负担不是一回事，
        # 混在一起会让 requests/models.py 这类核心文件被测试文件挤出榜单。
        is_test = py["path"].str.startswith("tests/") | py["path"].str.match(
            r"(^|/)(test_.*\.py|.*_test\.py|conftest\.py)$", na=False
        )
        py = py[~is_test]
        g = py.groupby("path").agg(
            modifications=("sha", "count"),
            insertions=("insertions", "sum"),
            deletions=("deletions", "sum"),
            authors=("sha", "nunique"),
        )
        g["churn"] = g["insertions"] + g["deletions"]
        g["hotspot_score"] = g["modifications"] * g["churn"].clip(lower=1) ** 0.5
        return (
            g.sort_values(["modifications", "churn"], ascending=False)
            .head(top)
            .reset_index()
        )

    def authors(self, top: int = 10) -> pd.DataFrame:
        c = self._commits()
        g = c.groupby("author_name").agg(
            commits=("sha", "count"),
            churn=("churn", "sum"),
            first=("committed_at", "min"),
            last=("committed_at", "max"),
        )
        g = g.sort_values("commits", ascending=False)
        g["share"] = g["commits"] / g["commits"].sum()
        g["cum_share"] = g["share"].cumsum()
        bus_factor = int((g["cum_share"] < 0.5).sum() + 1)
        head = g.head(top).reset_index()
        head.attrs["bus_factor"] = bus_factor
        head.attrs["total_authors"] = len(g)
        head.attrs["top1_share"] = round(float(g["share"].iloc[0]), 4)
        head.attrs["top3_share"] = round(float(g["share"].head(3).sum()), 4)
        return head

    def survival(self) -> pd.DataFrame:
        """文件生命周期：首次出现、最后出现、是否被删除、存活天数。"""
        c = self._commits()[["sha", "committed_at"]]
        fc = self._file_changes()
        merged = fc.merge(c, on="sha", how="left", suffixes=("", "_c"))
        g = merged.groupby("path").agg(
            first_seen=("committed_at", "min"),
            last_seen=("committed_at", "max"),
            touches=("sha", "count"),
        )
        last_type = (
            merged.sort_values("committed_at")
            .groupby("path")["change_type"]
            .last()
            .rename("last_change_type")
        )
        g = g.join(last_type)
        g["deleted"] = g["last_change_type"] == "D"
        g["lifespan_days"] = (g["last_seen"] - g["first_seen"]).dt.days
        return g.reset_index()

    def unstable_symbols(self, top: int = 10) -> pd.DataFrame:
        ad = self._api_deltas()
        pub = ad[(ad["is_public"] == 1) & (ad["kind"].isin(["MODIFIED", "REMOVED"]))]
        if pub.empty:
            return pd.DataFrame(columns=["symbol", "changes", "removed", "modified"])
        g = pub.groupby("symbol").agg(
            changes=("kind", "count"),
            removed=("kind", lambda s: int((s == "REMOVED").sum())),
            modified=("kind", lambda s: int((s == "MODIFIED").sum())),
        )
        return g.sort_values("changes", ascending=False).head(top).reset_index()

    def metrics_trend(self) -> pd.DataFrame:
        m = self._metrics()
        c = self._commits()[["sha", "quarter", "year"]]
        if m.empty:
            return pd.DataFrame(columns=["quarter", "avg_complexity", "annotation_coverage"])
        merged = m.merge(c, on="sha", how="left")
        g = merged.groupby("quarter").agg(
            avg_complexity=("avg_complexity", "mean"),
            max_complexity=("max_complexity", "mean"),
            avg_function_length=("avg_function_length", "mean"),
            annotation_coverage=("annotation_coverage", "mean"),
            files=("path", "nunique"),
        )
        return g.reset_index()

    def latest_file_metrics(self, top: int = 10) -> pd.DataFrame:
        """按最后一次出现取每个文件的最新度量，用于"最复杂文件"排名。"""
        c = self._commits()[["sha", "committed_at"]]
        m = self._metrics().merge(c, on="sha", how="left")
        if m.empty:
            return pd.DataFrame(columns=["path", "loc", "max_complexity"])
        idx = m.sort_values("committed_at").groupby("path").tail(1)
        return (
            idx.sort_values("max_complexity", ascending=False)
            .head(top)[
                ["path", "loc", "n_functions", "avg_complexity", "max_complexity",
                 "annotation_coverage"]
            ]
            .reset_index(drop=True)
        )

    def migrations(self) -> pd.DataFrame:
        """识别"文件搬家"造成的伪删除。

        当项目做目录结构重构（例如把 ``requests/`` 整体搬到 ``src/requests/``）时，
        在符号级视角下每个公开函数都会先"从旧路径删除"、再"从新路径新增"，
        于是被记成成百上千条破坏性变更。这里用一条保守的启发式把它们认出来：

        **同一提交内，若路径 A 被删除的符号集合与路径 B 被新增的符号集合完全相同
        （且非空、候选唯一），则判定 A → B 为文件迁移。**

        只用"集合完全相同 + 候选唯一"两个条件，宁可漏判也不误判。
        """
        ad = self._api_deltas()
        if ad.empty:
            return pd.DataFrame(columns=["sha", "from_path", "to_path", "symbols"])
        records: list[dict] = []
        for sha, block in ad.groupby("sha"):
            removed: dict[str, set[str]] = {}
            added: dict[str, set[str]] = {}
            for path, sub in block.groupby("path"):
                rem = set(sub.loc[sub["kind"] == "REMOVED", "symbol"])
                add = set(sub.loc[sub["kind"] == "ADDED", "symbol"])
                if rem:
                    removed[path] = rem
                if add:
                    added[path] = add
            for old_path, syms in list(removed.items()):
                candidates = [p for p, s in added.items() if s == syms and p != old_path]
                if len(candidates) == 1:
                    new_path = candidates[0]
                    records.append(
                        {
                            "sha": sha,
                            "from_path": old_path,
                            "to_path": new_path,
                            "symbols": len(syms),
                        }
                    )
                    added.pop(new_path, None)
                    removed.pop(old_path, None)
        return pd.DataFrame(records) if records else pd.DataFrame(
            columns=["sha", "from_path", "to_path", "symbols"]
        )

    def deletion_spikes(self, min_removed: int = 50) -> pd.DataFrame:
        """检测"单提交集中删除"——目录重构的典型指纹。

        整个包搬家时，若 git 的重命名配对没有把新旧路径正确匹配（内容改动较大时很常见），
        符号级视角下就会出现"某一次提交删掉了几十个公开符号、却几乎没有新增"。这不是
        接口退化，而是一次搬运。本方法把这类提交单独列出，供研究者人工复核，而不是
        直接写进破坏性变更统计。
        """
        ad = self._api_deltas()
        if ad.empty:
            return pd.DataFrame(columns=["sha", "date", "subject", "removed", "added"])
        pub = ad[ad["is_public"] == 1]
        removed = pub[pub["kind"] == "REMOVED"].groupby("sha").size().rename("removed")
        added = pub[pub["kind"] == "ADDED"].groupby("sha").size().rename("added")
        merged = pd.concat([removed, added], axis=1).fillna(0).astype(int)
        merged = merged[merged["removed"] >= min_removed].reset_index()
        if merged.empty:
            return pd.DataFrame(columns=["sha", "date", "subject", "removed", "added"])
        commits = self._commits()[["sha", "committed_at", "subject"]]
        merged = merged.merge(commits, on="sha", how="left")
        merged["date"] = merged["committed_at"].dt.strftime("%Y-%m-%d")
        return merged.sort_values("removed", ascending=False).reset_index(drop=True)

    def corrected_breaking(self) -> dict:
        """扣除"文件搬家"伪删除后的破坏性变更计数。"""
        ad = self._api_deltas()
        mig = self.migrations()
        pub = ad[ad["is_public"] == 1]
        breaking = pub[pub["kind"].isin(["REMOVED", "MODIFIED"])]
        if mig.empty or breaking.empty:
            return {
                "migrations_detected": int(len(mig)),
                "migration_symbols": 0,
                "breaking_corrected": int(len(breaking)),
                "breaking_rate_corrected": 0.0,
            }
        pairs = set(zip(mig["sha"], mig["from_path"]))
        moved = breaking.apply(lambda r: (r["sha"], r["path"]) in pairs, axis=1)
        corrected = breaking[~moved]
        spikes = self.deletion_spikes()
        spike_mask = breaking["sha"].isin(set(spikes["sha"]))
        corrected_ex = breaking[~moved & ~spike_mask]
        return {
            "migrations_detected": int(len(mig)),
            "migration_symbols": int(mig["symbols"].sum()),
            "breaking_corrected": int(len(corrected)),
            "breaking_rate_corrected": round(len(corrected) / max(len(pub), 1), 4),
            "deletion_spike_commits": int(len(spikes)),
            "deletion_spike_symbols": int(spikes["removed"].sum()) if len(spikes) else 0,
            "breaking_excluding_spikes": int(len(corrected_ex)),
            "breaking_rate_excluding_spikes": round(
                len(corrected_ex) / max(len(pub), 1), 4
            ),
        }

    # ------------------------------------------------------------------ 汇总
    def build(self) -> EvolutionReport:
        overview = self.overview()
        overview.update(self.corrected_breaking())
        return EvolutionReport(
            overview=overview,
            monthly=self.monthly(),
            intent=self.intent(),
            api_kind=self.api_kind(),
            api_yearly=self.api_yearly(),
            hotspots=self.hotspots(),
            authors=self.authors(),
            survival=self.survival(),
            unstable_symbols=self.unstable_symbols(),
            metrics_trend=self.metrics_trend(),
            file_metrics_latest=self.latest_file_metrics(),
            migrations=self.migrations(),
            spikes=self.deletion_spikes(),
        )
