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


# ── P1-3 follow-up: top-level forms, let, explicit degradation, semantics ──


def test_pure_top_level_has_no_bogus_command_defun(tmp_path):
    """Pure top-level FAS must not synthesize a bogus `(defun c:main () nil)`."""
    src = '(setq *a* 1)\n(princ "hi")\n'
    fas, code = _compile_decompile(tmp_path, "pure", src)
    assert "(defun c:main" not in code
    assert "(setq *a* 1)" in code
    assert '(princ "hi")' in code


def test_top_level_command_and_registration_preserved(tmp_path):
    src = (
        '(setq *v* 1)\n'
        '(defun c:hello () (princ "hi"))\n'
        '(defun helper (x) (+ x 1))\n'
        "(vl-ACAD-defun 'helper)\n"
        '(princ "ready")\n'
    )
    fas, code = _compile_decompile(tmp_path, "cmdreg", src)
    assert "(defun c:hello ()" in code
    assert "(defun helper (x)" in code
    assert "vl-acad-defun 'helper" in code.lower()
    assert "(setq *v* 1)" in code
    assert '(princ "ready")' in code
    out2 = tmp_path / "cmdreg2.fas"
    cmd_compile(str(tmp_path / "cmdreg.dec.lsp"), str(out2))
    assert out2.is_file()


def test_i18n_top_level_expressions_restored(tmp_path):
    src = os.path.join("tests", "compile_src", "16_i18n.lsp")
    from pathlib import Path

    text = Path(src).read_text(encoding="utf-8")
    _fas, code = _compile_decompile(tmp_path, "i18n", text)
    assert '(setq @::*lang* "zh_CN")' in code
    assert '(setq @::*codepage* "ANSI_936")' in code
    assert "(if @::*codepage*" in code
    assert "(set '@::_ @::translate)" in code
    assert "DEGRADED" not in code


def test_t_series_top_level_restored(tmp_path):
    from pathlib import Path

    text = Path("tests/compile_src/11_top_level.lsp").read_text(encoding="utf-8")
    _fas, code = _compile_decompile(tmp_path, "t11", text)
    assert '(setq *version* "1.0")' in code
    assert '(princ "Loading library...")' in code
    assert "(defun t10-init-hello ()" in code


def test_top_level_foreach_repeat_no_local_setup_leak(tmp_path):
    src = (
        "(setq *s* 0)\n"
        "(foreach x '(1 2 3) (setq *s* (+ *s* x)))\n"
        "(setq *n* 0)\n"
        "(repeat 3 (setq *n* (1+ *n*)))\n"
    )
    fas, code = _compile_decompile(tmp_path, "loops", src)
    assert "(setq local_" not in code
    assert "(foreach x '(1 2 3)" in code
    assert "(repeat 3" in code
    out2 = tmp_path / "loops2.fas"
    cmd_compile(str(tmp_path / "loops.dec.lsp"), str(out2))
    assert out2.is_file()


def test_top_level_let_roundtrip_restored(tmp_path):
    src = (
        "(setq *a* 1)\n"
        "(let ((x 2) (y 3)) (setq *b* (+ x y)))\n"
        "(princ *b*)\n"
    )
    fas, code = _compile_decompile(tmp_path, "lettop", src)
    assert "(let ((x 2) (y 3))" in code
    assert "(setq *b* (+ x y))" in code
    assert "DEGRADED" not in code
    out2 = tmp_path / "lettop2.fas"
    cmd_compile(str(tmp_path / "lettop.dec.lsp"), str(out2))
    assert out2.is_file()


def test_function_let_roundtrip_restored(tmp_path):
    src = "(defun twice (a) (let ((x (* a 2))) (+ x 1)))\n"
    fas, code = _compile_decompile(tmp_path, "letfn", src)
    assert "(let ((x (* a 2)))" in code
    assert "(+ x 1)" in code
    assert "DEGRADED" not in code


def test_complex_top_level_let_explicitly_degrades(tmp_path):
    from decompiler.fas4_decompiler import DecompileError

    src = (
        "(setq *a* 1)\n"
        "(let ((x 2)) (if x (setq *b* 3) (setq *b* 4)))\n"
    )
    fas, code = _compile_decompile(tmp_path, "letif", src)
    assert ";; ;; DEGRADED: control-flow: let" in code
    # still recompilable after degradation
    out2 = tmp_path / "letif2.fas"
    cmd_compile(str(tmp_path / "letif.dec.lsp"), str(out2))
    assert out2.is_file()
    # strict mode refuses silently-degraded output
    with pytest.raises(DecompileError):
        Fas4Decompiler().decompile(str(fas), str(tmp_path / "strict.lsp"), strict=True)


def test_synthetic_top_level_semantic_equivalence():
    from compiler.roundtrip import _semantic_compare, roundtrip

    src = (
        '(setq *version* "1.0")\n'
        "(defun add (a b) (+ a b))\n"
        "(setq *sum* (add 2 3))\n"
        '(princ "loaded")\n'
        "(if (> *sum* 4) (setq *big* T) (setq *big* nil))\n"
        "(setq *i* 0)\n"
        "(while (< *i* 3) (setq *i* (1+ *i*)))\n"
        "(setq *s* 0)\n"
        "(foreach x '(1 2 3) (setq *s* (+ *s* x)))\n"
        "(setq *n* 0)\n"
        "(repeat 2 (setq *n* (1+ *n*)))\n"
        "(set 'legacy *sum*)\n"
    )
    decompiled, report, err = roundtrip(src, pipeline="cli")
    assert err is None and report["ok"] is True
    assert "DEGRADED" not in decompiled
    assert "(defun c:main" not in decompiled
    ok, msg = _semantic_compare(
        src,
        decompiled,
        [
            "*version*",
            "*sum*",
            "*big*",
            "*i*",
            "*s*",
            "*n*",
            "legacy",
            "(add 4 5)",
        ],
    )
    assert ok, msg


def test_roundtrip_cli_evals_top_level_semantics(tmp_path):
    from compiler.roundtrip import run_roundtrip

    src = tmp_path / "rt_sem.lsp"
    src.write_text(
        '(setq *version* "1.0")\n'
        "(defun add (a b) (+ a b))\n"
        "(setq *sum* (add 2 3))\n"
        "(if (> *sum* 4) (setq *big* T) (setq *big* nil))\n"
        "(setq *i* 0)\n"
        "(while (< *i* 3) (setq *i* (1+ *i*)))\n"
        "(set 'legacy *sum*)\n",
        encoding="utf-8",
    )
    rc = run_roundtrip(
        str(src),
        pipeline="cli",
        evals=["*version*", "*sum*", "*big*", "*i*", "legacy"],
    )
    assert rc == 0
