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
