"""Tests for incremental project builds, watch, jobs, listing and static diagnostics."""

import json
import os
import sys
import threading

import pytest

sys.path.insert(0, ".")

from compiler.batch import compile_batch, compile_one
from compiler.check_cmd import check_file, run_check
from compiler.cli import main as cli_main
from compiler.compile_cmd import cmd_compile
from compiler.diagnostics import static_diagnostics
from compiler.project_cmd import compile_project, run_project, watch_project


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _make_pkg(tmp_path):
    pkg = tmp_path / "pkg"
    _write(
        str(pkg / "pkg.lsp"),
        '(@::def-pkg \'((:NAME . "demo") (:FILES "a" "b")))\n',
    )
    _write(str(pkg / "a.lsp"), "(defun demo-a () 1)\n")
    _write(str(pkg / "b.lsp"), "(defun demo-b () 2)\n")
    return pkg


def test_incremental_compile_one_cache(tmp_path):
    src = tmp_path / "a.lsp"
    src.write_text("(defun f () 1)\n", encoding="utf-8")
    outdir = tmp_path / "out"
    cache = tmp_path / "cache"
    r1 = compile_one("a", str(src), str(outdir), incremental=True, cache_dir=str(cache))
    assert r1["status"] == "ok" and r1.get("cached") is False
    r2 = compile_one("a", str(src), str(outdir), incremental=True, cache_dir=str(cache))
    assert r2["status"] == "ok" and r2.get("cached") is True
    # 修改源码后重新编译
    src.write_text("(defun f () 2)\n", encoding="utf-8")
    r3 = compile_one("a", str(src), str(outdir), incremental=True, cache_dir=str(cache))
    assert r3["status"] == "ok" and r3.get("cached") is False


def test_compile_batch_jobs_parallel(tmp_path):
    srcs = []
    for i in range(4):
        p = tmp_path / f"m{i}.lsp"
        p.write_text(f"(defun m{i} () {i})\n", encoding="utf-8")
        srcs.append((f"m{i}", str(p)))
    outdir = tmp_path / "out"
    files, summary = compile_batch(srcs, str(outdir), jobs=4)
    assert summary["ok"] == 4
    assert len(list(outdir.glob("*.fas"))) == 4


def test_project_incremental(tmp_path, capsys):
    pkg = _make_pkg(tmp_path)
    out = tmp_path / "out"
    rep1 = compile_project(str(pkg), outdir=str(out), incremental=True)
    assert rep1["summary"]["ok"] == 2
    assert all(f.get("cached") is False for f in rep1["files"])
    rep2 = compile_project(str(pkg), outdir=str(out), incremental=True)
    assert all(f.get("cached") is True for f in rep2["files"])


def test_project_watch_max_iterations(tmp_path, capsys):
    pkg = _make_pkg(tmp_path)
    out = tmp_path / "out"
    rc = watch_project(str(pkg), outdir=str(out), interval=0.01, max_iterations=2)
    assert rc == 0
    assert (out / "a.fas").is_file()
    assert (out / "b.fas").is_file()
    assert "[watch]" in capsys.readouterr().out


def test_compile_listing(tmp_path, capsys):
    src = tmp_path / "a.lsp"
    src.write_text('(defun add (a b) (+ a b))\n(princ "x")\n', encoding="utf-8")
    fas = tmp_path / "a.fas"
    lst = tmp_path / "a.lst"
    cmd_compile(str(src), str(fas), listing=str(lst))
    assert lst.is_file()
    text = lst.read_text(encoding="utf-8")
    assert "function ADD" in text
    assert "source_line=1" in text
    # JSON listing
    lst_json = tmp_path / "a.json"
    cmd_compile(str(src), str(fas), listing=str(lst_json))
    data = json.loads(lst_json.read_text(encoding="utf-8"))
    assert data["functions"][0]["name"] == "ADD"
    assert data["functions"][0]["source_line"] == 1


def test_static_diagnostics_categories():
    errors, warnings = static_diagnostics(
        "(defun f (x) (undefined-fn x) (g x 1 2) (princ missing-var))\n" "(defun g (a) (+ a 1))\n"
    )
    joined = "\n".join(warnings)
    assert "undefined function: undefined-fn" in joined
    assert "too many arguments for g" in joined
    assert "possibly unbound variable: missing-var" in joined


def test_check_includes_static_diagnostics(tmp_path):
    src = tmp_path / "d.lsp"
    src.write_text("(defun f (x) (undefined-fn x))\n", encoding="utf-8")
    res = check_file(str(src))
    assert res["ok"] is True
    assert any("undefined function: undefined-fn" in w for w in res["warnings"])
    # --strict 将 warning 升级为失败
    assert run_check([str(src)], strict=True) == 1
