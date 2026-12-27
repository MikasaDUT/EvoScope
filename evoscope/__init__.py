"""EvoScope —— 基于 LibCST / AST 的 Python 开源项目演化分析工具。

本包面向"开源软件基础"课程大作业，围绕一个真实开源仓库（默认 psf/requests）
完成从提交历史采集、语法级 API 变更识别、代码度量、演化规律统计到可视化
的全流程分析。

模块划分
--------
entities      : 领域实体定义，核心提交实体为 :class:`EvoCommit`
collector     : 基于 GitPython 的历史采集器
staticdiff    : 基于 LibCST 的语法级（API 级）差异分析
metrics       : 基于标准库 ast 的代码度量
store         : 基于 SQLite 的持久化仓储（数据库名 evo.db）
analyzer      : 演化规律统计与指标计算
tracer        : 基于 PySnooper 的动态追踪，为静态结论提供运行时证据
viz           : 基于 matplotlib 的图表绘制
cli           : 命令行入口
"""

__version__ = "1.0.0"

__all__ = ["__version__"]
