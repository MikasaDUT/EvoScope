"""``metrics`` 的单元测试：圈复杂度、嵌套深度、注解覆盖率。"""

from __future__ import annotations

import pytest

from evoscope.metrics import (
    cyclomatic_complexity,
    file_metrics,
    function_metrics,
    max_nesting,
)


def test_complexity_of_linear_code_is_one():
    import ast

    tree = ast.parse("def f(x):\n    return x\n")
    assert cyclomatic_complexity(tree.body[0]) == 1


def test_complexity_counts_decisions():
    src = """
def f(x):
    if x > 0:
        return 1
    elif x == 0:
        return 0
    else:
        return -1
"""
    import ast

    tree = ast.parse(src)
    # 1 + if + elif(其实是嵌套 if) = 3
    assert cyclomatic_complexity(tree.body[0]) == 3


def test_complexity_counts_bool_ops():
    import ast

    tree = ast.parse("def f(a, b, c):\n    return a and b or c\n")
    # 1 + (2-1) for `and` + (2-1) for `or`
    assert cyclomatic_complexity(tree.body[0]) == 3


def test_complexity_counts_comprehension_ifs():
    import ast

    tree = ast.parse("def f(xs):\n    return [x for x in xs if x > 0]\n")
    assert cyclomatic_complexity(tree.body[0]) == 2


def test_nesting_depth():
    src = """
def f(x):
    if x:
        for i in x:
            while i:
                pass
"""
    import ast

    tree = ast.parse(src)
    assert max_nesting(tree) == 4  # function -> if -> for -> while


def test_annotation_coverage_full():
    src = "def f(a: int, b: str = 'x') -> bool:\n    return True\n"
    m = file_metrics(src, "sha", "a.py")
    assert m.annotation_coverage == pytest.approx(1.0)


def test_annotation_coverage_partial():
    src = "def f(a: int, b):\n    return a\n"
    m = file_metrics(src, "sha", "a.py")
    # 2 个形参 + 1 个返回位 = 3 个位置，其中 1 个已注解
    assert m.annotation_coverage == pytest.approx(1 / 3)


def test_file_metrics_aggregates():
    src = """
def small():
    return 1

def big(a, b):
    if a and b:
        return 1
    return 0
"""
    m = file_metrics(src, "sha", "a.py")
    assert m is not None
    assert m.n_functions == 2
    assert m.max_complexity == 3
    assert m.avg_complexity == pytest.approx((1 + 3) / 2)


def test_syntax_error_returns_none():
    assert file_metrics("def broken(:\n", "sha", "bad.py") is None


def test_function_metrics_names_are_qualified():
    src = """
class A:
    def m(self):
        return 1

def top():
    pass
"""
    names = [f.name for f in function_metrics(src)]
    assert "A.m" in names and "top" in names
