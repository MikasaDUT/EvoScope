"""基于 LibCST 的语法级（API 级）差异分析。

设计动机
--------
传统的 ``git diff`` 只能告诉你"第 118 行删掉了一行、第 119 行新增了一行"，
无法回答"这个提交到底改动了哪个函数、改了它的什么"。而对一个开源项目做
演化分析，真正有价值的问题是：

1. 这个提交是**新增**了公开 API，还是**删除/修改**了公开 API（破坏性变更）？
2. 改动只发生在函数体内部（重构），还是改变了对外签名（接口演化）？
3. 有没有"改名"这类在行级 diff 里看起来像一删一增、语义上却是重命名的操作？

LibCST 的保真语法树（Concrete Syntax Tree）能精确定位每个 ``FunctionDef`` /
``ClassDef`` 的边界，并且能在不丢失格式信息的前提下把子树重新渲染成源码。
本模块利用这一点，把每个文件的每个版本压缩成一张"符号指纹表"
(``qualified_name -> 签名 + 函数体哈希``)，再对相邻两个版本做集合运算，
从而在**语法层**而非文本层判断演化类型。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

import libcst as cst

from .entities import ApiChangeKind, ApiDelta, SymbolInfo, SymbolKind, Visibility

_WS_RE = re.compile(r"[ \t]+")
_DEFAULT_MAX_LEN = 48
_MAX_DEPTH = 2  # module -> class -> method，不再深入函数的局部嵌套


@dataclass(slots=True)
class ModuleFingerprint:
    """一个 Python 文件在某个版本上的符号指纹表。"""

    path: str
    symbols: dict[str, SymbolInfo] = field(default_factory=dict)
    ok: bool = True
    error: str = ""
    loc: int = 0

    def public_symbols(self) -> dict[str, SymbolInfo]:
        return {k: v for k, v in self.symbols.items() if v.is_public_api}


def _normalize(code: str) -> str:
    """把代码渲染结果归一化：压缩空白、去掉空行，消除纯格式噪声。"""
    lines = []
    for line in code.splitlines():
        stripped = _WS_RE.sub(" ", line).rstrip()
        if stripped:
            lines.append(stripped)
    return "\n".join(lines)


def _hash(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8", "replace"), digest_size=8).hexdigest()


def _visibility(qualified_name: str) -> Visibility:
    leaf = qualified_name.split(".")[-1]
    if leaf.startswith("__") and leaf.endswith("__"):
        return Visibility.MAGIC
    if leaf.startswith("_"):
        return Visibility.PRIVATE
    return Visibility.PUBLIC


class _SignatureBuilder:
    """把 LibCST 节点渲染成结构化的签名字典。"""

    def __init__(self, module: cst.Module) -> None:
        self._module = module

    def _code(self, node: cst.CSTNode | None) -> str:
        if node is None:
            return ""
        try:
            return _normalize(self._module.code_for_node(node))
        except Exception:  # pragma: no cover - 极少数节点无法渲染
            return "?"

    def _param(self, param: cst.Param) -> str:
        name = param.name.value if isinstance(param.name, cst.Name) else "*"
        ann = ""
        if isinstance(param.annotation, cst.Annotation):
            ann = ":" + self._code(param.annotation.annotation)
        default = ""
        if isinstance(param.default, cst.BaseExpression):
            text = self._code(param.default)
            if len(text) > _DEFAULT_MAX_LEN:
                text = text[:_DEFAULT_MAX_LEN] + "..."
            default = "=" + text
        return f"{name}{ann}{default}"

    def params(self, params: cst.Parameters) -> list[str]:
        out: list[str] = []
        for p in params.posonly_params:
            out.append(self._param(p))
        if params.posonly_params:
            out[-1] = out[-1] + " /"
        for p in params.params:
            out.append(self._param(p))
        if isinstance(params.star_arg, cst.Param):
            if isinstance(params.star_arg.name, cst.Name) and params.star_arg.name.value:
                out.append("*" + self._param(params.star_arg))
            else:
                out.append("*")
        for p in params.kwonly_params:
            out.append(self._param(p))
        if isinstance(params.star_kwarg, cst.Param):
            out.append("**" + self._param(params.star_kwarg))
        return out

    def decorators(self, node: cst.FunctionDef | cst.ClassDef) -> list[str]:
        if not node.decorators:
            return []
        return [self._code(d.decorator) for d in node.decorators]

    def function(self, node: cst.FunctionDef) -> dict:
        returns = ""
        if isinstance(node.returns, cst.Annotation):
            returns = self._code(node.returns.annotation)
        return {
            "kind": SymbolKind.FUNCTION.value,
            "params": self.params(node.params),
            "returns": returns,
            "decorators": self.decorators(node),
            "async": bool(node.asynchronous),
        }

    def klass(self, node: cst.ClassDef) -> dict:
        return {
            "kind": SymbolKind.CLASS.value,
            "bases": [self._code(b.value) for b in node.bases],
            "decorators": self.decorators(node),
        }

    def body_hash(self, body: cst.CSTNode) -> str:
        return _hash(self._code(body))

    def class_own_body_hash(self, node: cst.ClassDef) -> str:
        """类自身的"非方法"语句哈希。

        若不排除方法定义，任一方法改动都会让类体哈希变化，从而把类本身也记为
        "内部实现变更"，造成统计上的重复计数。这里只纳入类级属性、文档字符串等
        真正属于类自身的内容。
        """
        kept = [
            stmt
            for stmt in _iter_small(node.body.body)
            if not isinstance(stmt, (cst.FunctionDef, cst.ClassDef))
        ]
        if not kept:
            return "empty"
        return _hash("\n".join(self._code(s) for s in kept))


def _iter_small(items) -> list:
    """展开 SimpleStatementLine / SimpleStatementSuite，得到小语句列表。"""
    out = []
    for item in items:
        if isinstance(item, (cst.SimpleStatementLine, cst.SimpleStatementSuite)):
            out.extend(item.body)
        else:
            out.append(item)
    return out


def _body_items(node: cst.FunctionDef | cst.ClassDef) -> list:
    body = node.body
    if isinstance(body, (cst.IndentedBlock, cst.SimpleStatementSuite)):
        return _iter_small(body.body)
    return []


def _collect(
    items,
    prefix: str,
    depth: int,
    builder: _SignatureBuilder,
    out: dict[str, SymbolInfo],
    module: cst.Module,
) -> None:
    parent = prefix or "<module>"
    for stmt in _iter_small(items):
        if isinstance(stmt, (cst.FunctionDef, cst.ClassDef)):
            name = stmt.name.value
            qname = f"{prefix}.{name}" if prefix else name
            is_class = isinstance(stmt, cst.ClassDef)
            kind = (
                SymbolKind.CLASS
                if is_class
                else (SymbolKind.METHOD if prefix else SymbolKind.FUNCTION)
            )
            sig = builder.klass(stmt) if is_class else builder.function(stmt)
            out[qname] = SymbolInfo(
                qualified_name=qname,
                parent=parent,
                kind=kind,
                visibility=_visibility(qname),
                lineno=getattr(stmt, "lineno", 0) or 0,
                signature=json.dumps(sig, sort_keys=True, ensure_ascii=False),
                body_hash=(
                    builder.class_own_body_hash(stmt)
                    if is_class
                    else builder.body_hash(stmt.body)
                ),
                decorators=tuple(sig.get("decorators", [])),
            )
            if depth < _MAX_DEPTH:
                _collect(_body_items(stmt), qname, depth + 1, builder, out, module)
        elif isinstance(stmt, (cst.Assign, cst.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, cst.Assign) else [stmt]
            for t in targets:
                target = t.target if isinstance(t, cst.AssignTarget) else t.target
                if not isinstance(target, cst.Name):
                    continue
                if prefix:
                    continue  # 只收集模块级常量
                qname = target.value
                ann = ""
                if isinstance(stmt, cst.AnnAssign) and stmt.annotation is not None:
                    ann = _normalize(module.code_for_node(stmt.annotation.annotation))
                out[qname] = SymbolInfo(
                    qualified_name=qname,
                    parent=parent,
                    kind=SymbolKind.CONSTANT,
                    visibility=_visibility(qname),
                    lineno=getattr(stmt, "lineno", 0) or 0,
                    signature=json.dumps(
                        {"kind": SymbolKind.CONSTANT.value, "annotation": ann},
                        sort_keys=True,
                    ),
                    body_hash=_hash(_normalize(builder._code(stmt.value)))
                    if getattr(stmt, "value", None) is not None
                    else "",
                )
        elif isinstance(stmt, (cst.Import, cst.ImportFrom)) and not prefix:
            code = _normalize(module.code_for_node(stmt))
            for alias in stmt.names:
                if not isinstance(alias, cst.ImportAlias):
                    continue
                bound = alias.asname.name.value if alias.asname else None
                if bound is None:
                    text = module.code_for_node(alias.name).strip()
                    bound = text.split(".")[-1]
                out[bound] = SymbolInfo(
                    qualified_name=bound,
                    parent=parent,
                    kind=SymbolKind.IMPORT,
                    visibility=_visibility(bound),
                    lineno=getattr(stmt, "lineno", 0) or 0,
                    signature=json.dumps(
                        {"kind": SymbolKind.IMPORT.value, "code": code}, sort_keys=True
                    ),
                    body_hash="",
                )


def fingerprint(source: str, path: str = "<memory>") -> ModuleFingerprint:
    """把一段 Python 源码压缩成符号指纹表。

    解析失败（Python 2 语法、语法错误、空文件等）时返回 ``ok=False`` 的对象
    而不是抛异常——开源仓库的历史文件里这类情况很常见，必须能容错跳过。
    """
    fp = ModuleFingerprint(path=path, loc=source.count("\n") + 1)
    if not source.strip():
        fp.ok = False
        fp.error = "empty"
        return fp
    try:
        module = cst.parse_module(source)
    except Exception as exc:  # noqa: BLE001 - 任何解析错误都视为不可分析
        fp.ok = False
        fp.error = f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}"
        return fp
    builder = _SignatureBuilder(module)
    try:
        _collect(module.body, "", 0, builder, fp.symbols, module)
    except Exception as exc:  # noqa: BLE001
        fp.ok = False
        fp.error = f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}"
    return fp


def _sig_parts(info: SymbolInfo) -> dict:
    try:
        return json.loads(info.signature)
    except Exception:  # pragma: no cover
        return {}


def _describe_change(old: SymbolInfo, new: SymbolInfo) -> str:
    """生成"改了什么"的人类可读说明，用于报告与文档。"""
    a, b = _sig_parts(old), _sig_parts(new)
    notes: list[str] = []
    pa, pb = a.get("params"), b.get("params")
    if pa is not None and pb is not None and pa != pb:
        added = [p for p in pb if p not in pa]
        removed = [p for p in pa if p not in pb]
        bits = []
        if added:
            bits.append("+参数 " + ", ".join(added))
        if removed:
            bits.append("-参数 " + ", ".join(removed))
        if not bits:
            bits.append("参数顺序或默认值调整")
        notes.append("；".join(bits))
    if a.get("returns") != b.get("returns"):
        notes.append(f"返回类型 {a.get('returns') or 'None'} → {b.get('returns') or 'None'}")
    if a.get("decorators") != b.get("decorators"):
        notes.append(
            f"装饰器 {a.get('decorators') or '无'} → {b.get('decorators') or '无'}"
        )
    if a.get("async") != b.get("async"):
        notes.append("同步/异步属性变化")
    if a.get("bases") != b.get("bases"):
        notes.append(f"基类 {a.get('bases')} → {b.get('bases')}")
    if a.get("annotation") != b.get("annotation"):
        notes.append("类型注解变化")
    if a.get("code") != b.get("code"):
        notes.append("导入语句变化")
    return "；".join(notes) if notes else "签名元信息变化"


def diff_fingerprints(
    old: ModuleFingerprint | None,
    new: ModuleFingerprint | None,
    sha: str,
    path: str,
    include_private: bool = True,
) -> list[ApiDelta]:
    """对比同一文件两个版本的指纹表，产出符号级变更列表。

    Parameters
    ----------
    old, new : 旧/新版本的指纹。文件新增时 ``old=None``，删除时 ``new=None``。
    include_private : 是否一并记录私有符号的变更。默认为 True（内部重构同样
        是演化信号），公开性通过 ``ApiDelta.is_public`` 区分。
    """
    deltas: list[ApiDelta] = []
    old_syms = dict(old.symbols) if old else {}
    new_syms = dict(new.symbols) if new else {}

    if old is not None and not old.ok:
        return deltas
    if new is not None and not new.ok:
        return deltas

    only_old = [k for k in old_syms if k not in new_syms]
    only_new = [k for k in new_syms if k not in old_syms]

    # ---- 重命名识别：同一父作用域下，签名与函数体哈希完全一致的"一删一增" ----
    renames: list[tuple[str, str]] = []
    for o in list(only_old):
        cand = [
            n
            for n in only_new
            if old_syms[o].parent == new_syms[n].parent
            and old_syms[o].kind == new_syms[n].kind
            and _sig_parts(old_syms[o]).get("kind") == _sig_parts(new_syms[n]).get("kind")
            and old_syms[o].body_hash
            and old_syms[o].body_hash == new_syms[n].body_hash
            and old_syms[o].visibility == new_syms[n].visibility
        ]
        if len(cand) == 1:
            renames.append((o, cand[0]))
            only_old.remove(o)
            only_new.remove(cand[0])

    for o, n in renames:
        deltas.append(
            ApiDelta(
                sha=sha,
                path=path,
                kind=ApiChangeKind.RENAMED,
                symbol=n,
                parent=old_syms[o].parent,
                detail=f"{o} → {n}",
                is_public=old_syms[o].is_public_api,
            )
        )

    for name in only_new:
        info = new_syms[name]
        if not include_private and not info.is_public_api:
            continue
        deltas.append(
            ApiDelta(
                sha=sha,
                path=path,
                kind=ApiChangeKind.ADDED,
                symbol=name,
                parent=info.parent,
                detail=info.kind.value,
                is_public=info.is_public_api,
            )
        )

    for name in only_old:
        info = old_syms[name]
        if not include_private and not info.is_public_api:
            continue
        deltas.append(
            ApiDelta(
                sha=sha,
                path=path,
                kind=ApiChangeKind.REMOVED,
                symbol=name,
                parent=info.parent,
                detail=info.kind.value,
                is_public=info.is_public_api,
            )
        )

    for name in new_syms:
        if name not in old_syms:
            continue
        o, n = old_syms[name], new_syms[name]
        if o.signature != n.signature:
            if not include_private and not n.is_public_api:
                continue
            deltas.append(
                ApiDelta(
                    sha=sha,
                    path=path,
                    kind=ApiChangeKind.MODIFIED,
                    symbol=name,
                    parent=n.parent,
                    detail=_describe_change(o, n),
                    is_public=n.is_public_api,
                )
            )
        elif o.body_hash != n.body_hash:
            if not include_private and not n.is_public_api:
                continue
            deltas.append(
                ApiDelta(
                    sha=sha,
                    path=path,
                    kind=ApiChangeKind.INTERNAL,
                    symbol=name,
                    parent=n.parent,
                    detail="实现变更（签名不变）",
                    is_public=n.is_public_api,
                )
            )
    return deltas


def is_breaking(delta: ApiDelta) -> bool:
    """判断一条符号变更是否属于破坏性 API 变更。

    判定规则对齐语义化版本的精神：删除公开符号、修改公开符号签名为破坏性；
    新增、重命名、内部实现变更不算破坏性。
    """
    if not delta.is_public:
        return False
    return delta.kind in (ApiChangeKind.REMOVED, ApiChangeKind.MODIFIED)
