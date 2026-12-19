"""Tests for ``atlispcc diff`` structural comparison."""

import json
import os
import sys

import pytest

sys.path.insert(0, ".")

from compiler.cli import main as cli_main
from compiler.compile_cmd import cmd_compile
from compiler.diff_cmd import diff_files, run_diff


def _compile(src_text, path, date="1/1/26", salt="deterministic"):
    p = str(path) + ".lsp"
    with open(p, "w", encoding="utf-8") as f:
        f.write(src_text)
    cmd_compile(p, str(path), date=date, salt=salt)
    return str(path)


def test_diff_fas_identical_and_different(tmp_path):
    a = _compile("(defun add (a b) (+ a b))\n", tmp_path / "a.fas")
    b = _compile("(defun add (a b) (+ a b))\n", tmp_path / "b.fas")
    res = diff_files(a, b)
    assert res["kind"] == "fas"
    assert res["identical"] is True
    assert res["differences"] == []

    c = _compile("(defun add (a b) (* a b))\n", tmp_path / "c.fas")
    res2 = diff_files(a, c)
    assert res2["identical"] is False
    assert res2["seg0"]["first_diff"] is not None or res2["seg1"]["first_diff"] is not None
    assert res2["differences"]


def test_diff_lsp(tmp_path, capsys):
    a = tmp_path / "a.lsp"
    b = tmp_path / "b.lsp"
    a.write_text("(defun f (x) (+ x 1))\n", encoding="utf-8")
    b.write_text('(defun f (x) (+ x 1))\n(defun g () "hello")\n', encoding="utf-8")
    res = diff_files(str(a), str(b))
    assert res["kind"] == "lsp"
    assert res["identical"] is False
    assert "g" in res["defuns"]["only_b"]
    assert res["strings"]["only_b"] == ["hello"]

    rc = run_diff(str(a), str(b), json_out=True)
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert data["kind"] == "lsp"


def test_diff_vlx_and_error(tmp_path):
    from compiler.vlx_builder import build_vlx

    fas1 = _compile("(defun f () 1)\n", tmp_path / "f1.fas")
    fas2 = _compile("(defun g () 2)\n", tmp_path / "f2.fas")
    v1 = tmp_path / "v1.vlx"
    v2 = tmp_path / "v2.vlx"
    build_vlx([fas1], str(v1))
    build_vlx([fas2], str(v2))
    assert diff_files(str(v1), str(v1))["identical"] is True
    d = diff_files(str(v1), str(v2))
    assert d["kind"] == "vlx"
    assert d["identical"] is False

    res = diff_files(str(v1), "missing.vlx")
    assert res["kind"] == "error"
    assert run_diff("missing-a", "missing-b") == 2


def test_diff_cli_dispatch(tmp_path, capsys):
    a = _compile("(defun f () 1)\n", tmp_path / "a.fas")
    b = _compile("(defun f () 2)\n", tmp_path / "b.fas")
    capsys.readouterr()  # 清掉编译输出
    old = sys.argv
    try:
        sys.argv = ["atlispcc", "diff", a, b, "--json"]
        rc = cli_main()
    finally:
        sys.argv = old
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert data["kind"] == "fas"
