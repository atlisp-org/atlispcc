"""Tests for ``atlispcc check`` / ``verify`` unified safety gate."""

import json
import os
import sys

import pytest

sys.path.insert(0, ".")

from compiler.check_cmd import check_file, run_check
from compiler.cli import main as cli_main


def _compile(src_path, out_path):
    from compiler.compile_cmd import cmd_compile

    cmd_compile(src_path, out_path)
    return out_path


def test_check_lsp_ok():
    res = check_file("tests/fun.lsp")
    assert res["kind"] == "lsp"
    assert res["ok"] is True
    assert res["errors"] == []
    assert res["info"]["nsyms"] > 0


def test_check_lsp_syntax_error():
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".lsp", delete=False, encoding="utf-8") as handle:
        handle.write("(defun broken () ")
        path = handle.name
    try:
        res = check_file(path)
        assert res["ok"] is False
        assert res["errors"]
    finally:
        os.unlink(path)


def test_check_fas_and_vlx(tmp_path):
    src = tmp_path / "a.lsp"
    src.write_text("(defun add (a b) (+ a b))\n(setq *top* 1)\n", encoding="utf-8")
    fas = tmp_path / "a.fas"
    _compile(str(src), str(fas))
    res = check_file(str(fas))
    assert res["ok"] is True
    assert res["info"]["nsyms"] > 0

    from compiler.vlx_builder import build_vlx

    vlx = tmp_path / "a.vlx"
    build_vlx([str(fas)], str(vlx))
    res_vlx = check_file(str(vlx))
    assert res_vlx["ok"] is True
    assert res_vlx["info"]["member_count"] == 1


def test_check_corrupt_fas_and_vlx(tmp_path):
    bad_fas = tmp_path / "bad.fas"
    bad_fas.write_bytes(b"not a fas")
    res = check_file(str(bad_fas))
    assert res["ok"] is False
    assert res["errors"]

    bad_vlx = tmp_path / "bad.vlx"
    bad_vlx.write_bytes(b"not a vlx")
    res2 = check_file(str(bad_vlx))
    assert res2["ok"] is False
    assert res2["errors"]


def test_check_json_sarif_and_strict(tmp_path, capsys):
    # unused local warning -> warning but ok; --strict makes it fail
    warn_lsp = tmp_path / "warn.lsp"
    warn_lsp.write_text("(defun f (x / unused) x)\n", encoding="utf-8")
    code = run_check([str(warn_lsp)], json_out=True)
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["warnings"] >= 1
    assert data["files"][0]["ok"] is True

    code = run_check([str(warn_lsp)], strict=True)
    assert code == 1
    capsys.readouterr()

    code = run_check([str(warn_lsp)], sarif=True)
    sarif = json.loads(capsys.readouterr().out)
    assert sarif["version"] == "2.1.0"
    assert sarif["runs"][0]["tool"]["driver"]["name"] == "atlispcc"
    assert sarif["runs"][0]["results"]


def test_check_cli_verify_alias(tmp_path, capsys):
    out = tmp_path / "ok.fas"
    _compile("tests/fun.lsp", str(out))
    old = sys.argv
    try:
        sys.argv = ["atlispcc", "verify", str(out)]
        rc = cli_main()
    finally:
        sys.argv = old
    assert rc == 0
    assert "[OK]" in capsys.readouterr().out


def test_check_report_file(tmp_path, capsys):
    report = tmp_path / "check.json"
    code = run_check(["tests/fun.lsp"], json_out=True, report_path=str(report))
    assert code == 0
    assert report.is_file()
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["ok"] is True
