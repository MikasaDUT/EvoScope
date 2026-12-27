"""基于标准库 ``ast`` 的静态度量。

与 ``staticdiff`` 的分工
-----------------------
``staticdiff`` 回答"**改了什么**"（结构差异），本模块回答"**有多复杂**"
（数量指标）。两者互补：只统计 churn（增删行数）会把"加了一个 300 行的
巨大函数"和"把 300 行拆成十个 30 行的小函数"看成同一种演化，而圈复杂度
与函数长度的加入，使得"重构是否真的降低了复杂度"这类问题可以被量化。

指标定义
--------
* 圈复杂度(McCabe)：1 + 决策点个数。决策点包括 ``if`` / ``elif`` / ``for`` /
  ``while`` / ``except`` / ``with``(含多条)/ 布尔运算符 / 三元表达式 /
  推导式的 ``if`` 子句 / ``assert``。
* 函数长度：``end_lineno - lineno + 1``。
* 类型注解覆盖率：``(已注解形参 + 是否有返回注解) / (形参总数 + 1)``。
* 最大嵌套深度：复合语句的最大嵌套层数，反映"意大利面条"程度。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

from .entities import FileMetrics

_DECISION_NODES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.ExceptHandler,
    ast.IfExp,
    ast.Assert,
)
_COMPOUND_NODES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.ClassDef,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
)


def cyclomatic_complexity(node: ast.AST) -> int:
    """计算一棵子树（通常是一个函数）的圈复杂度。"""
    score = 1
    for child in ast.walk(node):
        if isinstance(child, _DECISION_NODES):
            score += 1
        elif isinstance(child, ast.BoolOp):
            score += max(len(child.values) - 1, 0)
        elif isinstance(child, ast.comprehension):
            score += len(child.ifs)
        elif isinstance(child, ast.With):
            score += max(len(child.items) - 1, 0)
        elif isinstance(child, ast.AsyncWith):
            score += max(len(child.items) - 1, 0)
    return score


def max_nesting(node: ast.AST, depth: int = 0) -> int:
    """计算复合语句的最大嵌套深度。"""
    best = depth
    for child in ast.iter_child_nodes(node):
        if isinstance(child, _COMPOUND_NODES):
            best = max(best, max_nesting(child, depth + 1))
        else:
            best = max(best, max_nesting(child, depth))
    return best


def _annotation_coverage(func: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[int, int]:
    args = (
        list(func.args.posonlyargs)
        + list(func.args.args)
        + list(func.args.kwonlyargs)
    )
    if func.args.vararg:
        args.append(func.args.vararg)
    if func.args.kwarg:
        args.append(func.args.kwarg)
    total = len(args) + 1  # +1 计入返回注解
    annotated = sum(1 for a in args if a.annotation is not None)
    if func.returns is not None:
        annotated += 1
    return annotated, total


@dataclass(slots=True)
class FunctionMetric:
    """单函数度量，供测试章节做样例展示。"""

    name: str
    lineno: int
    length: int
    complexity: int
    nesting: int


def function_metrics(source: str) -> list[FunctionMetric]:
    """列出文件中所有顶层与类内函数的度量。"""
    tree = ast.parse(source)
    out: list[FunctionMetric] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                end = getattr(child, "end_lineno", child.lineno) or child.lineno
                out.append(
                    FunctionMetric(
                        name=name,
                        lineno=child.lineno,
                        length=end - child.lineno + 1,
                        complexity=cyclomatic_complexity(child),
                        nesting=max_nesting(child),
                    )
                )
                visit(child, name + ".")
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            elif isinstance(child, (ast.Module, ast.If, ast.Try)):
                visit(child, prefix)

    visit(tree, "")
    return out


def file_metrics(source: str, sha: str = "-", path: str = "<memory>") -> FileMetrics | None:
    """计算单个文件的度量汇总。语法错误时返回 ``None``。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None

    funcs = function_metrics(source)
    if funcs:
        complexities = [f.complexity for f in funcs]
        lengths = [f.length for f in funcs]
        avg_c = sum(complexities) / len(complexities)
        max_c = max(complexities)
        avg_len = sum(lengths) / len(lengths)
    else:
        avg_c, max_c, avg_len = 0.0, 0, 0.0

    annotated = total = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a, t = _annotation_coverage(node)
            annotated += a
            total += t

    return FileMetrics(
        sha=sha,
        path=path,
        loc=source.count("\n") + 1,
        n_functions=len(funcs),
        avg_complexity=avg_c,
        max_complexity=max_c,
        avg_function_length=avg_len,
        annotation_coverage=(annotated / total) if total else 0.0,
        max_nesting=max_nesting(tree),
    )
