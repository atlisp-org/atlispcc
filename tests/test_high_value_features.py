"""Tests for FAS VM, optimizer differential, workspace build, positions and extras."""

import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, ".")

from compiler.fas_vm import FasVM, run_fas_files
from compiler.compile_cmd import cmd_compile
from compiler.roundtrip import run_roundtrip


def _compile(src_text, path, **kwargs):
    src = str(path) + ".lsp"
    with open(src, "w", encoding="utf-8") as f:
        f.write(src_text)
    cmd_compile(src, str(path), verify=kwargs.get("verify", False), opt_level=kwargs.get("opt_level", 0))
    return str(path)


def test_fas_vm_direct_execution(tmp_path):
    fas = _compile(
        """
(setq *base* 10)
(defun add (a b) (+ a b))
(defun fact (n) (if (<= n 1) 1 (* n (fact (- n 1)))))
(defun sum (lst / s) (setq s 0) (foreach x lst (setq s (+ s x))) s)
(defun rep (n / s) (setq s 0) (repeat n (setq s (1+ s))) s)
(defun main () (list (add *base* 2) (fact 5) (sum '(1 2 3)) (rep 4)))
""",
        tmp_path / "vm.fas",
    )
    rc, out, err = run_fas_files(
        [fas], evals=["(add *base* 2)", "(fact 5)", "(sum '(1 2 3))", "(rep 4)", "(rep 0)", "(main)"]
    )
    assert rc == 0, err
    assert "=> 12" in out and "=> 120" in out
    assert "=> 6" in out and "=> 4" in out and "=> 0" in out
    assert "(12 120 6 4)" in out


def test_fas_vm_quoted_lists_and_kwote(tmp_path):
    qfas = _compile(
        "(defun q1 () '(a b c))\n(defun q2 () '(1 . 2))\n",
        tmp_path / "q.fas",
    )
    rc, out, err = run_fas_files([qfas], evals=["(q1)", "(q2)"])
    assert rc == 0, err
    assert "=> (A B C)" in out
    assert "=> (1 . 2)" in out

    kfas = _compile(
        """
(defun apply2 (f x) (apply f (list x)))
(defun kd () (apply2 (function (lambda (n) (* n 2))) 21))
(defun mapd (lst) (mapcar '(lambda (x) (* x 2)) lst))
""",
        tmp_path / "k.fas",
    )
    rc, out, err = run_fas_files([kfas], evals=["(kd)", "(mapd '(1 2 3))"])
    assert rc == 0, err
    assert "=> 42" in out
    assert "=> (2 4 6)" in out


def test_vm_cli_diff_and_json(tmp_path, capsys):
    from compiler.vm_cmd import run_vm

    src = tmp_path / "a.lsp"
    src.write_text("(defun inc (x) (+ x 1))\n", encoding="utf-8")
    fas = tmp_path / "a.fas"
    cmd_compile(str(src), str(fas), verify=False)
    rc = run_vm([str(fas)], evals=["(inc 4)"], diff_source=str(src))
    assert rc == 0
    assert "VM diff" in capsys.readouterr().out

    rc = run_vm([str(fas)], evals=["(inc 4)"], json_out=True)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True and "=> 5" in data["stdout"]


def test_optdiff_and_fuzz(tmp_path, capsys):
    from compiler.optdiff import fuzz_optimize_differential, optimize_differential

    src = tmp_path / "opt.lsp"
    src.write_text(
        "(defun f (x) (setq a (+ x 1)) (if (> a 2) (setq a (* a 2)) (setq a 0)) a)\n",
        encoding="utf-8",
    )
    rep = optimize_differential(str(src), ["(f 1)", "(f 5)"])
    assert rep["ok"] is True, rep
    fuzz = fuzz_optimize_differential(3, seed=7, levels=(0, 3))
    assert fuzz["ok"] is True, fuzz["failures"][:1]


def test_diagnostic_positions_and_sarif(tmp_path):
    from compiler.check_cmd import check_file, run_check

    src = tmp_path / "diag.lsp"
    src.write_text("(defun f (x)\n  (undefined-fn x)\n  (g 1 2))\n(defun g (a) a)\n", encoding="utf-8")
    res = check_file(str(src))
    assert any("undefined function: undefined-fn" in w for w in res["warnings"])
    detail = next(d for d in res["warning_details"] if d["code"] == "undefined-function")
    assert detail["line"] == 2 and detail["column"] >= 3
    rc = run_check([str(src)], sarif=True)
    assert rc == 0
    # run_check prints SARIF; direct helper checks region
    from compiler.check_cmd import _sarif

    sarif = _sarif([res])
    regions = [
        r["locations"][0]["physicalLocation"].get("region")
        for r in sarif["runs"][0]["results"]
        if r["locations"][0]["physicalLocation"].get("region")
    ]
    assert any(reg["startLine"] == 2 for reg in regions)


def test_roundtrip_opt_all_and_semantic(tmp_path, capsys):
    src = tmp_path / "r.lsp"
    src.write_text("(defun add (a b) (+ a b))\n(defun sq (x) (* x x))\n", encoding="utf-8")
    rc = run_roundtrip(str(src), opt_all=True, evals=["(add 2 3)", "(sq 5)"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Optimization O3" in out and "semantic (2 eval): OK" in out


def test_workspace_build_graph_and_cache(tmp_path, capsys):
    from compiler.workspace_cmd import build_workspace

    root = tmp_path / "packages"
    for name, src, req in [
        ("dep", "(defun dep:inc (x) (+ x 1))\n", ""),
        ("app", "(require 'dep:*)\n(defun app () 1)\n", '(:REQUIRED . "dep")'),
    ]:
        d = root / name
        d.mkdir(parents=True)
        (d / "pkg.lsp").write_text(f'(@::def-pkg \'((:NAME . "{name}") {req} (:FILES "{name}")))\n', encoding="utf-8")
        (d / f"{name}.lsp").write_text(src, encoding="utf-8")
    r = build_workspace(str(root), incremental=True, jobs=2)
    assert r["ok"] is True and r["summary"]["ok"] == 2
    assert r["graph"]["order"][:2] == ["pkg:dep", "pkg:app"]
    assert {n["id"] for n in r["graph"]["nodes"]} >= {"pkg:dep", "pkg:app"}
    assert any(e["from"] == "pkg:app" and e["to"] == "pkg:dep" for e in r["graph"]["edges"])
    r2 = build_workspace(str(root), incremental=True, jobs=2)
    assert r2["summary"]["cached"] == 2


def test_listing_expression_map(tmp_path):
    from compiler.listing import build_listing

    src = '(defun add (a b)\n  (+ a b))\n(princ "x")\n'
    src_path = tmp_path / "l.lsp"
    src_path.write_text(src, encoding="utf-8")
    fas = tmp_path / "l.fas"
    cmd_compile(str(src_path), str(fas), verify=False)
    data = build_listing(src, str(fas))
    func = data["functions"][0]
    assert func["source_column"] == 1
    assert func["expressions"]
    call = next(e for e in func["expressions"] if e["kind"] == "Call")
    assert call["source_line"] == 2 and call["bytecode_offset"] >= 0
    assert data["top_level_forms"][0]["column"] == 1


def test_bundle_split_dir(tmp_path):
    from compiler.bundle_cmd import bundle_project

    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "pkg.lsp").write_text('(@::def-pkg \'((:NAME . "demo") (:FILES "a" "b")))\n', encoding="utf-8")
    (pkg / "a.lsp").write_text("(defun a () 1)\n", encoding="utf-8")
    (pkg / "b.lsp").write_text("(defun b () 2)\n", encoding="utf-8")
    out = tmp_path / "split"
    rep = bundle_project(str(pkg), split_dir=str(out))
    assert rep["errors"] == []
    assert rep["compiled"]["split_modules"] == 2
    assert (out / "manifest.json").is_file()
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["load_order"] == ["demo/a.fas", "demo/b.fas"]
    assert all((out / rel).is_file() for rel in manifest["load_order"])
