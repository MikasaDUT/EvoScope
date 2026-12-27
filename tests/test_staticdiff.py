"""``staticdiff`` 的单元测试：符号指纹抽取与变更分类。"""

from __future__ import annotations

import pytest

from evoscope.entities import ApiChangeKind
from evoscope.staticdiff import diff_fingerprints, fingerprint, is_breaking

BASE = '''\
import os

VERSION = "1.0"


class Client:
    """客户端"""

    timeout = 10

    def __init__(self, base_url):
        self.base_url = base_url

    def get(self, path, **kwargs):
        if not path:
            raise ValueError(path)
        return path

    def _secret(self, token):
        return token


def build(base_url, retries=3):
    if retries > 0:
        return Client(base_url)
    return None
'''


def _deltas(new_source: str):
    old = fingerprint(BASE, "m.py")
    new = fingerprint(new_source, "m.py")
    return diff_fingerprints(old, new, "deadbeef", "m.py")


def test_fingerprint_collects_qualified_names():
    fp = fingerprint(BASE, "m.py")
    assert fp.ok
    assert "Client" in fp.symbols
    assert "Client.get" in fp.symbols
    assert "Client.__init__" in fp.symbols
    assert "build" in fp.symbols
    assert "VERSION" in fp.symbols
    # 类内方法不会被平铺成模块级符号
    assert "get" not in fp.symbols
    assert fp.symbols["Client.get"].parent == "Client"


def test_visibility_rules():
    fp = fingerprint(BASE, "m.py")
    assert fp.symbols["build"].is_public_api
    assert not fp.symbols["Client._secret"].is_public_api
    assert not fp.symbols["Client.__init__"].is_public_api
    # 模块级 import 不算公开 API
    assert "os" in fp.symbols
    assert not fp.symbols["os"].is_public_api


def test_no_change_yields_no_delta():
    assert _deltas(BASE) == []


def test_added_and_removed_symbols():
    new = BASE + "\n\ndef extra(x):\n    return x\n"
    kinds = {(d.symbol, d.kind) for d in _deltas(new)}
    assert ("extra", ApiChangeKind.ADDED) in kinds

    new2 = BASE.replace(
        '''def build(base_url, retries=3):
    if retries > 0:
        return Client(base_url)
    return None
''',
        "",
    )
    kinds2 = {(d.symbol, d.kind) for d in _deltas(new2)}
    assert ("build", ApiChangeKind.REMOVED) in kinds2


def test_signature_change_is_modified_breaking():
    new = BASE.replace("def get(self, path, **kwargs):", "def get(self, path, timeout=None, **kwargs):")
    deltas = [d for d in _deltas(new) if d.symbol == "Client.get"]
    assert len(deltas) == 1
    d = deltas[0]
    assert d.kind is ApiChangeKind.MODIFIED
    assert "timeout=None" in d.detail
    assert d.is_public
    assert is_breaking(d)


def test_return_annotation_change_is_modified():
    new = BASE.replace(
        "def build(base_url, retries=3):", "def build(base_url, retries=3) -> Client:"
    )
    d = next(x for x in _deltas(new) if x.symbol == "build")
    assert d.kind is ApiChangeKind.MODIFIED
    assert "返回类型" in d.detail


def test_body_only_change_is_internal_and_not_breaking():
    new = BASE.replace("        return path\n", "        return path.strip()\n")
    d = next(x for x in _deltas(new) if x.symbol == "Client.get")
    assert d.kind is ApiChangeKind.INTERNAL
    assert not is_breaking(d)


def test_formatting_only_change_is_noise_free():
    """纯空白/空行变化不应产生任何符号级变更。"""
    new = BASE.replace("    def _secret(self, token):\n        return token\n",
                       "    def _secret(self, token):\n\n\n        return token\n")
    assert _deltas(new) == []


def test_rename_detected_via_body_identity():
    new = BASE.replace("def build(base_url, retries=3):", "def construct(base_url, retries=3):")
    renamed = [d for d in _deltas(new) if d.kind is ApiChangeKind.RENAMED]
    assert len(renamed) == 1
    assert "build" in renamed[0].detail and "construct" in renamed[0].detail


def test_class_body_ignores_method_edits():
    """只改方法体时，类本身不应再被记一条内部变更。"""
    new = BASE.replace("        return path\n", "        return path.strip()\n")
    assert not [d for d in _deltas(new) if d.symbol == "Client"]


def test_syntax_error_is_tolerated():
    fp = fingerprint("def broken(:\n    pass\n", "bad.py")
    assert fp.ok is False
    assert fp.error
    assert fp.symbols == {}
    assert diff_fingerprints(fp, None, "sha", "bad.py") == []


def test_empty_source_is_not_analyzed():
    fp = fingerprint("\n\n   \n", "blank.py")
    assert fp.ok is False


def test_new_file_marks_everything_added():
    new = fingerprint(BASE, "m.py")
    deltas = diff_fingerprints(None, new, "sha", "m.py")
    assert deltas
    assert all(d.kind is ApiChangeKind.ADDED for d in deltas)


def test_one_line_def_is_supported():
    src = "def f(x): return x + 1\n"
    fp = fingerprint(src, "one.py")
    assert fp.ok and "f" in fp.symbols
