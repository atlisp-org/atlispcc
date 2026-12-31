"""Tests for ``atlispcc run`` / ``test`` (SBCL engine headless execution)."""

import json
import os
import shutil
import sys

import pytest

sys.path.insert(0, ".")

from compiler.engine_cmd import find_engine, find_sbcl, run_cli
from compiler.engine_cmd import test_cli as run_tests_cli

_HAS_ENGINE = bool(find_engine() and find_sbcl())
pytestmark = pytest.mark.skipif(not _HAS_ENGINE, reason="SBCL engine not available")


def test_run_eval_and_print(tmp_path, capsys):
    src = tmp_path / "calc.lsp"
    src.write_text("(defun double (x) (* x 2))\n", encoding="utf-8")
    rc = run_cli([str(src)], evals=["(double 21)"])
    assert rc == 0
    assert "=> 42" in capsys.readouterr().out


def test_run_print_last(tmp_path, capsys):
    src = tmp_path / "last.lsp"
    src.write_text("(setq *x* 7)\n(+ *x* 1)\n", encoding="utf-8")
    rc = run_cli([str(src)], print_last=True)
    assert rc == 0
    assert "8" in capsys.readouterr().out


def test_run_error_exit_code(tmp_path, capsys):
    src = tmp_path / "err.lsp"
    src.write_text('(assert-equal 1 2 "boom")\n', encoding="utf-8")
    rc = run_cli([str(src)])
    assert rc == 1
    assert "boom" in capsys.readouterr().out.lower()


def test_test_passes_and_fails(tmp_path, capsys):
    good = tmp_path / "good.lsp"
    good.write_text(
        "(defun inc (x) (+ x 1))\n"
        "(assert-equal 5 (inc 4))\n"
        "(assert (equal '(1 2) '(1 2)))\n"
        "(assert-nil nil)\n",
        encoding="utf-8",
    )
    bad = tmp_path / "bad.lsp"
    bad.write_text('(assert-equal 1 2 "nope")\n', encoding="utf-8")

    assert run_tests_cli([str(good)]) == 0
    assert "[PASS]" in capsys.readouterr().out

    assert run_tests_cli([str(bad)]) == 1
    out = capsys.readouterr().out
    assert "[FAIL]" in out and "nope" in out


def test_test_json_and_dir_discovery(tmp_path, capsys):
    d = tmp_path / "suite"
    d.mkdir()
    (d / "a.lsp").write_text("(assert t)\n", encoding="utf-8")
    (d / "b.lsp").write_text("(assert-equal 2 (+ 1 1))\n", encoding="utf-8")
    rc = run_tests_cli([str(d)], json_out=True)
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["summary"] == {"total": 2, "passed": 2, "failed": 0}
    assert len(report["files"]) == 2


def test_test_stop_on_error(tmp_path, capsys):
    bad = tmp_path / "bad.lsp"
    bad.write_text("(assert nil)\n", encoding="utf-8")
    good = tmp_path / "good.lsp"
    good.write_text("(assert T)\n", encoding="utf-8")
    rc = run_tests_cli([str(bad), str(good)], stop_on_error=True, json_out=True)
    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    assert report["summary"]["total"] == 1


def test_run_and_test_fas(tmp_path, capsys):
    from compiler.compile_cmd import cmd_compile

    src = tmp_path / "f.lsp"
    src.write_text("(defun add (a b) (+ a b))\n(setq *top* 40)\n", encoding="utf-8")
    fas = tmp_path / "f.fas"
    cmd_compile(str(src), str(fas))
    rc = run_cli([str(fas)], evals=["(add *top* 2)"])
    assert rc == 0
    assert "=> 42" in capsys.readouterr().out

    # test 直接接受 .fas（含断言）
    test_src = tmp_path / "t.lsp"
    test_src.write_text(
        "(defun inc (x) (+ x 1))\n(assert-equal 5 (inc 4))\n",
        encoding="utf-8",
    )
    test_fas = tmp_path / "t.fas"
    cmd_compile(str(test_src), str(test_fas))
    assert run_tests_cli([str(test_fas)]) == 0
    assert "[PASS]" in capsys.readouterr().out


def test_run_invalid_fas_fails(tmp_path, capsys):
    bad = tmp_path / "bad.fas"
    bad.write_bytes(b"not a fas")
    assert run_cli([str(bad)]) == 1
    assert "Error" in capsys.readouterr().out


def test_engine_vl_builtins(tmp_path, capsys):
    src = tmp_path / "vl.lsp"
    src.write_text(
        '(assert-equal 2 (vl-string-search "c" "abcdef"))\n'
        '(assert-equal "abXYef" (vl-string-subst "XY" "cd" "abcdef"))\n'
        '(assert-equal "abc" (vl-string-trim " " "  abc  "))\n'
        '(assert-equal \'(97 98) (vl-string->list "ab"))\n'
        '(assert-equal "ab" (vl-list->string \'(97 98)))\n'
        "(assert-equal 1 (vl-position 2 '(1 2 3)))\n"
        "(assert (vl-every 'numberp '(1 2 3)))\n"
        "(assert (vl-some 'numberp '(a 2 b)))\n"
        "(assert-equal '(1 3) (vl-remove-if-not 'numberp '(1 a 3)))\n"
        '(assert (wcmatch "abc123" "abc###"))\n'
        '(assert (wcmatch "abc" "a*"))\n'
        '(assert-equal "42" (vl-princ-to-string 42))\n'
        "(assert (vl-catch-all-error-p (vl-catch-all-apply '/ '(1 0))))\n",
        encoding="utf-8",
    )
    assert run_tests_cli([str(src)]) == 0
    assert "[PASS]" in capsys.readouterr().out


def test_engine_exception_semantics(tmp_path, capsys):
    src = tmp_path / "exc.lsp"
    src.write_text(
        "(setq *seen* nil)\n"
        "(defun *error* (m) (setq *seen* m))\n"
        '(setq e (vl-catch-all-apply \'/ \'(1 0)))\n'
        "(assert (vl-catch-all-error-p e))\n"
        '(assert (> (strlen (vl-catch-all-error-message e)) 0))\n'
        "(assert-equal 42 (vl-catch-all-apply \'(lambda (x) (* x 2)) \'(21)))\n"
        '(defun boom (m) (error m))\n'
        '(setq e2 (vl-catch-all-apply \'boom \'("kaput")))\n'
        "(assert (vl-catch-all-error-p e2))\n"
        '(assert (wcmatch (vl-catch-all-error-message e2) "*kaput*"))\n'
        "(assert-nil *seen*)\n",
        encoding="utf-8",
    )
    assert run_tests_cli([str(src)]) == 0
    assert "[PASS]" in capsys.readouterr().out

    # Uncaught error invokes the global *error* handler.
    err = tmp_path / "uncaught.lsp"
    err.write_text(
        '(defun *error* (m) (princ "HANDLED:") (princ m))\n'
        '(error "bang")\n',
        encoding="utf-8",
    )
    rc = run_cli([str(err)])
    assert rc == 1
    assert "HANDLED:bang" in capsys.readouterr().out


def test_engine_extended_vlisp_builtins(tmp_path, capsys):
    src = tmp_path / "vl2.lsp"
    src.write_text(
        '(assert-equal 98 (vl-string-elt "abc" 1))\n'
        '(assert-nil (vl-string-elt "abc" 5))\n'
        '(assert-equal 2 (vl-string-position 99 "abcde"))\n'
        '(assert-equal 4 (vl-string-position 97 "abaca" 0 T))\n'
        '(assert-equal 3 (vl-string-mismatch "abcdef" "abcxyz"))\n'
        '(assert-equal 4 (vl-string-mismatch "ABCd" "abcD" 0 0 T))\n'
        '(assert-equal "abc" (vl-string-translate "`;$" "" "a`b;c"))\n'
        '(assert-equal "aXcY" (vl-string-translate "bd" "XY" "abcd"))\n'
        "(assert (vl-consp \'(1 2)))\n"
        "(assert-nil (vl-consp nil))\n"
        '(assert (vl-stringp "x"))\n'
        '(assert-equal "ABC" (strcase "abc"))\n'
        '(assert-equal "abc" (strcase "ABC" T))\n'
        "(assert-equal 3 (vl-list-length \'(1 2 3)))\n"
        "(assert-nil (vl-list-length \'(1 . 2)))\n"
        "(assert (equal \'(1 2 3) (vl-list* 1 2 \'(3))))\n"
        "(assert (equal \'(2 3) (vl-member-if \'numberp \'(a 2 3))))\n"
        "(assert (equal \'(2 3) (vl-member-if-not \'symbolp \'(a 2 3))))\n"
        '(assert (wcmatch "abc" "a[a-z]c"))\n'
        '(assert (wcmatch "aZc" "a[~a-z]c"))\n'
        '(assert (wcmatch "HTTP://x" "HTTP://*,HTTPS://*"))\n'
        '(assert-nil (wcmatch "ABC" "abc"))\n'
        '(assert (wcmatch "foo.txt" "~*.bak"))\n',
        encoding="utf-8",
    )
    assert run_tests_cli([str(src)]) == 0
    assert "[PASS]" in capsys.readouterr().out


def test_engine_let_set_top_level_builtins(tmp_path, capsys):
    src = tmp_path / "let_set.lsp"
    src.write_text(
        "(setq *a* 5)\n"
        "(let ((x 2) (y 3)) (setq *b* (+ x y)))\n"
        "(set 'legacy *a*)\n",
        encoding="utf-8",
    )
    rc = run_cli([str(src)], evals=["(list *a* *b* legacy)"])
    assert rc == 0
    assert "=> (5 5 5)" in capsys.readouterr().out


def test_engine_cross_eval_top_level_decompile(tmp_path, capsys):
    """compile→decompile→engine evaluation matches the original source."""
    from compiler.roundtrip import roundtrip
    from compiler.engine_cmd import run_engine

    src_text = (
        '(setq *version* "1.0")\n'
        "(defun add (a b) (+ a b))\n"
        "(setq *sum* (add 2 3))\n"
        '(princ "ready")\n'
        "(if (> *sum* 4) (setq *big* T) (setq *big* nil))\n"
        "(setq *i* 0)\n"
        "(while (< *i* 3) (setq *i* (1+ *i*)))\n"
        "(setq *s* 0)\n"
        "(foreach x '(1 2 3) (setq *s* (+ *s* x)))\n"
        "(setq *n* 0)\n"
        "(repeat 2 (setq *n* (1+ *n*)))\n"
        "(let ((x 2) (y 3)) (setq *b* (+ x y)))\n"
        "(set 'legacy *sum*)\n"
    )
    decompiled, report, err = roundtrip(src_text, pipeline="cli")
    assert err is None and report["ok"] is True
    assert "DEGRADED" not in decompiled

    orig = tmp_path / "orig.lsp"
    dec = tmp_path / "dec.lsp"
    orig.write_text(src_text, encoding="utf-8")
    dec.write_text(decompiled, encoding="utf-8")
    evals = [
        "*version*",
        "*sum*",
        "*big*",
        "*i*",
        "*s*",
        "*n*",
        "*b*",
        "legacy",
        "(add 4 5)",
    ]
    rc1, out1, err1, _ = run_engine([str(orig)], evals=evals)
    rc2, out2, err2, _ = run_engine([str(dec)], evals=evals)
    assert rc1 == 0, err1
    assert rc2 == 0, err2
    assert out1 == out2

    # Also exercise the CLI path on the decompiled source itself.
    rc = run_cli([str(dec)], evals=["(list *version* *sum* *big* *i* *s* *n* *b*)", "legacy"])
    assert rc == 0
    assert "=> (1.0 5 T 3 6 2 5)" in capsys.readouterr().out
