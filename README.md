# EvoScope —— 基于 LibCST / AST 的 Python 开源项目演化分析工具

> 2026 年《开源软件基础》课程大作业
>
> 用**语法树**而不是**文本行**去理解一个开源项目的十年演化史。

EvoScope 以一个真实的流行开源项目（默认 [`psf/requests`](https://github.com/psf/requests)）
为对象，把它的完整提交历史还原成"提交 → 文件 → 符号"三层结构，在此之上回答
四类问题：

1. **活跃度**：项目的提交量与代码变动量如何随时间变化？什么时候爆发、什么时候衰退？
2. **协作结构**：作者贡献有多集中？关键人风险（bus factor）有多大？
3. **接口演化**：公开 API 是在收敛还是在持续破坏？破坏性变更集中在哪些年份、哪些符号？
4. **代码质量演化**：重构真的降低了复杂度吗？类型注解的采纳是渐进还是突变？

与常见的"统计一下 commit 数和代码行数"不同，EvoScope 的核心能力是
**语法级（AST 级）变更识别**：它知道某个提交删掉的不是一个 20 行的段落，
而是公开函数 `requests.api.delete` 的一个参数；它也能认出"一删一增"其实是
一次重命名而不是一次破坏性删除。

---

## 1. 为什么值得做

开源项目的演化分析（MSR, Mining Software Repositories）是软件工程领域的经典
方向，但绝大多数入门作业停在"行级 diff + 词云"的层面，原因很简单：行级信息
不足以支撑语义结论。

举一个真实例子。`psf/requests` 历史上大量出现下面这种 diff：

```diff
-    def get(self, url, **kwargs):
+    def get(self, url, params=None, **kwargs):
```

行级视角下这只是"1 行删除 + 1 行新增"，和"改了一个错别字"在统计上完全等价。
但语义上它是**一次公开 API 的签名扩展**——对下游所有调用方都有影响。要让
"破坏性变更率""接口稳定性"这类指标有意义，就必须把 diff 从"行"提升到"符号"。

LibCST 正好提供了这个能力：它是 Instagram 开源的、带完整位置信息且可无损
还原源码的 Python 语法树库，解析结果既结构化又不丢格式，非常适合做"对历史
代码做结构比对"这种需要大量容错解析的场景。

---

## 2. 核心设计

### 2.1 三层数据模型

```
提交 EvoCommit  ──┬── 文件变更 FileChange   (路径 / A·M·D·R / 增删行)
                     ├── 符号变更 ApiDelta     (ADDED·REMOVED·MODIFIED·RENAMED·INTERNAL)
                     └── 代码度量 FileMetrics  (LOC / 圈复杂度 / 注解覆盖率 / 嵌套深度)
```

### 2.2 符号指纹（Symbol Fingerprint）

对每个 `.py` 文件的每个版本，EvoScope 不存源码，而是抽出一张"指纹表"：

```
qualified_name → (kind, signature, body_hash, visibility, parent)
```

* **signature**：结构化签名（形参列表、返回注解、装饰器、是否 async、基类），
  序列化为规范 JSON。签名相同 ⇔ 对外接口等价。
* **body_hash**：函数/类体源码归一化（压空白、去空行）后的 BLAKE2b 哈希。
  签名相同但 body_hash 不同 ⇔ **内部实现变更**，不影响调用方。
* 类体的哈希**刻意排除方法定义**，否则任何一个方法改动都会让类本身也被记一笔，
  造成重复计数。

基于指纹表的集合运算，五种变更类型可以被无歧义地判定：

| 变更类型 | 判定条件 | 语义 |
|---|---|---|
| `ADDED` | 只在新版本出现 | 新增接口/内部符号 |
| `REMOVED` | 只在旧版本出现 | 删除接口（公开符号即破坏性） |
| `MODIFIED` | 两版都有，signature 不同 | 接口签名演化 |
| `RENAMED` | 一删一增，且 parent/kind/body_hash 完全一致 | 重命名（**非**破坏性） |
| `INTERNAL` | 两版都有，signature 相同，body_hash 不同 | 内部重构 |

`RENAMED` 的识别是本工具相对"行级统计"最有价值的增量：在没有它的情况下，
一次重命名会被记成"1 次删除 + 1 次新增"，直接虚高破坏性变更率。

### 2.3 公开 API 判定

两条规则叠加：

1. **命名约定**：限定名任一层以 `_` 开头即为私有；`__x__` 记为魔术方法。
2. **排除 import 绑定**：模块级 `import` / `from ... import` 只是名字搬运，
   不构成对外接口。否则每升级一次依赖，`import sys` 都会被记成一次"公开 API 新增"。

### 2.4 性能：内容级缓存

历史里大量文件长期不变（`setup.py`、`__init__.py`），同一份内容会在不同提交中
反复出现。EvoScope 用**源码内容哈希**做指纹与度量的缓存键，把重复解析次数从
"提交数 × 文件数"压到"不同内容数"。实测在 6499 个提交的 `requests` 仓库上，
真实解析 4205 次、缓存命中 9476 次，命中率约 69%。

---

## 3. 安装

```bash
pip install -r requirements.txt
```

Python ≥ 3.10。依赖：`libcst`（语法树）、`GitPython`（历史遍历）、`pandas`
（聚合统计）、`matplotlib`（出图）、`PySnooper`（动态追踪验证）、`pytest`（测试）。

## 4. 使用

```bash
# 一键跑通全流程（克隆 → 采集 → 报告 → 出图 → 动态追踪）
python -m evoscope all --url https://github.com/psf/requests.git --dir repos/requests --out out

# 或分步执行
python -m evoscope clone   --url https://github.com/psf/requests.git --dir repos/requests
python -m evoscope info    --repo repos/requests
python -m evoscope collect --repo repos/requests --db out/evo.db --stats-out out/collect_stats.json
python -m evoscope report  --db out/evo.db --out out
python -m evoscope plot    --db out/evo.db --out out/figures
python -m evoscope trace   --repo repos/requests --db out/evo.db --out out

# 只分析最近 500 个提交（快速验证）
python -m evoscope collect --repo repos/requests --db out/quick.db --max-commits 500
```

### 输出产物

| 文件 | 说明 |
|---|---|
| `out/evo.db` | SQLite 分析库（4 张 `evo_*` 表） |
| `out/collect_stats.json` | 采集性能指标（耗时、缓存命中、解析失败数） |
| `out/report.json` | 全部演化指标的结构化结果 |
| `out/figures/*.png` | 7 张演化图表 |
| `out/trace_*.log` / `trace_summary.json` | PySnooper 动态追踪日志与摘要 |

---

## 5. 关于 `evo` 命名约束

课程要求"将项目中的某个实体/类/数据库名称设置为 evo"。本项目采用
**实体—表—库三级一致**的命名约定，而不是随便塞一个变量名：

| 层级 | 名称 | 位置 |
|---|---|---|
| 实体（类） | `EvoCommit` | `evoscope/entities.py`，全系统的数据主键 |
| 表 | `evo_commits` 等 4 张 | `evoscope/store.py` 的 `SCHEMA` |
| 数据库 | `evo.db` | `evoscope/store.py` 的 `DEFAULT_DB_NAME` |

`EvoCommit` 不是装饰性命名：它承载了 `sha` 主键，所有文件变更、符号变更、
度量记录都通过 `sha` 挂在它下面，删除它整条流水线就无法运转。

---

## 6. 测试

```bash
python -m pytest tests -q
```

33 个用例，覆盖：

* `test_staticdiff.py`：符号抽取、可见性规则、五种变更类型判定、
  **纯格式变动不产生噪声**、重命名识别、语法错误容错、单行函数体（`def f(): return 1`）。
* `test_metrics.py`：圈复杂度（线性/分支/布尔运算/推导式）、嵌套深度、注解覆盖率、
  聚合均值。
* `test_pipeline_store.py`：临时 git 仓库端到端跑流水线，校验入库行数、
  破坏性变更识别、bus factor、热点文件、报告导出。

## 7. 目录结构

```
evoscope/
├── entities.py     领域实体（EvoCommit 等），零依赖，可单测
├── collector.py    GitPython 历史采集（增量 diff、按需读 blob）
├── staticdiff.py   LibCST 符号指纹 + 五种变更判定   ← 核心
├── metrics.py      标准库 ast 的圈复杂度/注解覆盖率 ← 核心
├── store.py        SQLite 仓储（evo.db）
├── pipeline.py     流水线编排 + 内容级缓存
├── analyzer.py     pandas 演化指标
├── viz.py          matplotlib 图表（中文字体回退）
├── tracer.py       PySnooper 动态追踪
└── cli.py          命令行入口
tests/              33 个 pytest 用例
docs/               报告生成脚本与成稿
```

## 8. 已知限制

* 符号识别以"文件内限定名"为单位，跨文件的移动（`a.py:X` → `b.py:X`）会被记为
  一次删除 + 一次新增，尚未做跨文件重命名对齐。
* 公开 API 判定基于命名约定，未解析 `__all__` 与 `py.typed`；对使用
  `__all__` 白名单导出的包会低估私有符号数。
* 只分析语法结构，无法识别"签名不变但语义不兼容"的隐性破坏性变更。
* 被 `# type: ignore` 或动态生成的代码（如 `exec`）不在分析范围内。

## 9. 许可

MIT License。分析对象 `psf/requests` 采用 Apache-2.0 许可，其代码仅作为
分析输入，未被复制进本项目。
