"""基于 PySnooper 的动态追踪。

为什么需要动态追踪
------------------
``staticdiff`` 给出的是**静态**结论：''requests/models.py 中最复杂的函数是
``PreparedRequest.prepare_body``，圈复杂度 18''。静态指标只能说明"结构上
复杂"，并不能说明"运行时真的会走到那么多分支"。用 PySnooper 对一个真实
输入做单步追踪，可以得到"实际执行了多少行、进到第几层函数、局部变量长什么
样"的运行时证据，从而对静态结论做**交叉验证**——这也是本工具把静态分析与
动态分析结合起来的落脚点。

产物
----
* ``trace_<name>.log``  : PySnooper 原始追踪日志
* ``trace_summary.json``: 从日志中解析出的结构化摘要（执行行数、调用深度等）
"""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import pysnooper

_LINE_RE = re.compile(
    r"^(?P<time>\d{2}:\d{2}:\d{2}\.\d+)\s+(?P<kind>call|line|return|exception|elapsed)\s+"
    r"(?P<lineno>\d+)?\s?(?P<code>.*)$"
)


@dataclass(slots=True)
class TraceSummary:
    """追踪日志的结构化摘要。"""

    events: int = 0
    executed_lines: int = 0
    unique_lines: int = 0
    max_depth: int = 0
    call_events: int = 0
    exception_events: int = 0
    regex_calls: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "events": self.events,
            "executed_lines": self.executed_lines,
            "unique_lines": self.unique_lines,
            "max_depth": self.max_depth,
            "call_events": self.call_events,
            "exception_events": self.exception_events,
            "regex_calls": self.regex_calls,
        }


def summarize_log(log: str) -> TraceSummary:
    """从 PySnooper 日志中解析执行轨迹摘要。

    深度用"当前缩进量"近似：PySnooper 对被追踪函数内部的调用会以更深的
    缩进输出 ``call`` 行，因此缩进层级即可反映调用深度。
    """
    summary = TraceSummary()
    lines: set[int] = set()
    indent_max = 0
    for raw in log.splitlines():
        m = _LINE_RE.match(raw)
        if not m:
            if "re.compile" in raw or "re.search" in raw:
                summary.regex_calls += 1
            continue
        summary.events += 1
        kind = m.group("kind")
        indent = len(raw) - len(raw.lstrip())
        indent_max = max(indent_max, indent // 4)
        if kind == "call":
            summary.call_events += 1
        elif kind == "exception":
            summary.exception_events += 1
        elif kind == "line":
            summary.executed_lines += 1
            if m.group("lineno"):
                lines.add(int(m.group("lineno")))
    summary.unique_lines = len(lines)
    summary.max_depth = indent_max + 1
    return summary


def trace_call(
    func: Callable[..., Any],
    *args: Any,
    depth: int = 1,
    watch: tuple[str, ...] = (),
    **kwargs: Any,
) -> tuple[Any, str, TraceSummary]:
    """在 PySnooper 追踪下调用一个函数。

    Returns
    -------
    (返回值, 原始日志, 日志摘要)
    """
    buffer = io.StringIO()
    snoop = pysnooper.snoop(
        output=buffer,
        depth=depth,
        watch=list(watch) or None,
        overwrite=False,
        indent_size=4,
    )
    with snoop:
        result = func(*args, **kwargs)
    log = buffer.getvalue()
    return result, log, summarize_log(log)


def demo_trace(
    source: str,
    path: str,
    out_dir: str | Path,
    name: str | None = None,
) -> dict[str, Any]:
    """对一个真实源码文件运行符号指纹提取，并落盘追踪日志与摘要。"""
    from .staticdiff import fingerprint

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = name or Path(path).stem
    fp, log, summary = trace_call(fingerprint, source, path, depth=1)

    log_path = out / f"trace_{stem}.log"
    log_path.write_text(log, encoding="utf-8")
    payload = {
        "target": path,
        "symbols_found": len(fp.symbols),
        "loc": fp.loc,
        "ok": fp.ok,
        **summary.as_dict(),
        "log_file": log_path.name,
        "log_lines": len(log.splitlines()),
    }
    (out / "trace_summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), "utf-8"
    )
    return payload


def trace_signature(func: Callable[..., Any]) -> dict[str, Any]:
    """返回被追踪函数的静态特征，用于与运行时数据对比（如分支数 vs 执行分支数）。"""
    import inspect

    try:
        src = inspect.getsource(func)
    except (OSError, TypeError):  # pragma: no cover
        return {"name": getattr(func, "__name__", "?"), "source": ""}
    return {
        "name": func.__name__,
        "qualname": func.__qualname__,
        "lines": src.count("\n") + 1,
        "branch_keywords": sum(
            src.count(k) for k in ("if ", "for ", "while ", "elif ", "except")
        ),
    }
