"""Tests for seg1 module-code (top-level) decompilation + recompile roundtrip."""

import os
import sys

import pytest

sys.path.insert(0, ".")

from compiler.compile_cmd import cmd_compile
from compiler.roundtrip import roundtrip, run_roundtrip
from decompiler.fas4_decompiler import Fas4Decompiler

MIXED = """\
(setq *version* "1.2.3")
(setq *flag* T)
(defun add (a b) (+ a b))
(princ "loaded")
(set 'legacy-add add)
"""

MIXED_CONTROL = """\
(setq *x* 10)
(setq *lst* '(a b c))
(defun add (a b) (+ a b))
(if (> *x* 5) (setq *big* T) (setq *big* nil))
(while (< *x* 12) (setq *x* (1+ *x*)))
(princ (add *x* 1))
(progn (setq *p* 1) (setq *q* 2))
"""


def _compile_decompile(tmp_path, name, src):
    lsp = tmp_path / f"{name}.lsp"
    lsp.write_text(src, encoding="utf-8")
    fas = tmp_path / f"{name}.fas"
    cmd_compile(str(lsp), str(fas))
    dec = tmp_path / f"{name}.dec.lsp"
    code = Fas4Decompiler().decompile(str(fas), str(dec))
    return str(fas), code


def test_top_level_linear_preserved(tmp_path):
    fas, code = _compile_decompile(tmp_path, "mixed", MIXED)
    assert '(setq *version* "1.2.3")' in code
    assert '(princ "loaded")' in code
    assert "(set 'legacy-add add)" in code
    assert "(defun add" in code and "(defun c:demo" not in code
    # 可再编译
    out2 = tmp_path / "again.fas"
    dec_path = tmp_path / "mixed.dec.lsp"
    cmd_compile(str(dec_path), str(out2))
    assert out2.is_file()


def test_top_level_control_flow_and_quote(tmp_path):
    fas, code = _compile_decompile(tmp_path, "control", MIXED_CONTROL)
    assert "(setq *x* 10)" in code
    assert "'(a b c)" in code
    assert "(if (> *x* 5)" in code
    assert "(while (< *x* 12)" in code
    assert "(princ (add *x* 1))" in code
    assert "(setq *p* 1)" in code and "(setq *q* 2)" in code
    out2 = tmp_path / "again.fas"
    cmd_compile(str(tmp_path / "control.dec.lsp"), str(out2))
    assert out2.is_file()


def test_top_level_only_file(tmp_path):
    src = '(setq *x* 1)\n(princ "hi")\n(setq *l* \'(a b))\n'
    fas, code = _compile_decompile(tmp_path, "topoff", src)
    assert "(setq *x* 1)" in code
    assert '(princ "hi")' in code
    assert "'(a b)" in code


def test_roundtrip_cli_pipeline_preserves_top_level():
    report_code = MIXED_CONTROL
    decompiled, report, err = roundtrip(report_code, pipeline="cli")
    assert err is None
    assert report["ok"] is True
    assert "setq *x* 10" in decompiled
    assert "while" in decompiled.lower()


def test_run_roundtrip_cli_recompiles(tmp_path):
    src = tmp_path / "rt.lsp"
    src.write_text(MIXED_CONTROL, encoding="utf-8")
    assert run_roundtrip(str(src), pipeline="cli") == 0
