"""Tests for ``atlispcc bundle`` dependency resolution and packaging."""

import json
import os
import sys

import pytest

sys.path.insert(0, ".")

from compiler.bundle_cmd import (
    bundle_project,
    neutralize_resolved_requires,
    parse_requires,
    run_bundle,
)
from compiler.project_cmd import parse_pkg_manifest


PKG = '(@::def-pkg \'((:NAME . "{name}")\n{extra}(:FILES {files})))\n'


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _make_bundle_tree(tmp_path):
    root = tmp_path / "repo"
    # lib namespace str with dependency on util
    _write(str(root / "lib" / "src" / "util" / "inc.lsp"), "(defun util:inc (x) (+ x 1))\n")
    _write(
        str(root / "lib" / "src" / "str" / "up.lsp"),
        "(require 'util:*)\n(defun str:up (s) (strcase s t))\n",
    )
    # dependency package dep
    _write(
        str(root / "packages" / "dep" / "pkg.lsp"),
        PKG.format(name="dep", extra="", files='"dep"'),
    )
    _write(str(root / "packages" / "dep" / "dep.lsp"), "(defun dep:inc (x) (+ x 1))\n")
    # app package requires dep, uses lib require + resource
    _write(
        str(root / "packages" / "app" / "pkg.lsp"),
        PKG.format(
            name="app",
            extra='              (:REQUIRED . "dep")\n',
            files='"app" "readme.txt"',
        ),
    )
    _write(
        str(root / "packages" / "app" / "app.lsp"),
        '(require \'str:*)\n(defun app-hello (s) (str:up (strcat "hi " s)))\n',
    )
    _write(str(root / "packages" / "app" / "readme.txt"), "readme\n")
    return root


def test_parse_pkg_manifest_required():
    text = '(@::def-pkg \'((:NAME . "x") (:REQUIRED . "base") (:FILES "a")))'
    m = parse_pkg_manifest(text)
    assert m["name"] == "x"
    assert m["required"] == ["base"]
    assert m["files"] == ["a"]


def test_parse_requires_and_neutralize():
    src = "(require 'str:*) (defun f () (require '(a:* b:fn)))\n; (require 'c:*)\n"
    refs = parse_requires(src)
    assert refs == [("str", "*"), ("a", "*"), ("b", "fn")]
    out, n = neutralize_resolved_requires(src, {"str"}, set())
    assert n == 1
    assert "str:*" not in out
    assert "b:fn" in out
    assert "(progn nil)" in out


def test_bundle_deps_lib_and_vlx(tmp_path):
    root = _make_bundle_tree(tmp_path)
    out_vlx = tmp_path / "out" / "app.vlx"
    report = bundle_project(
        str(root / "packages" / "app"),
        output=str(out_vlx),
        fmt="vlx",
        search_paths=[str(root / "packages")],
        lib_root=str(root / "lib" / "src"),
        date="1/1/26",
        salt="deterministic",
    )
    assert report["errors"] == [], report["errors"]
    assert [p["name"] for p in report["packages"]] == ["dep", "app"]
    assert "str" in report["lib"]["namespaces"]
    assert "util" in report["lib"]["namespaces"]
    assert report["stripped_requires"] >= 2
    assert out_vlx.is_file()

    from compiler.check_cmd import check_file
    from compiler.vlx_builder import read_vlx

    assert check_file(str(out_vlx))["ok"] is True
    archive = read_vlx(str(out_vlx))
    names = {m.display_name() for m in archive.members()}
    assert "APP.FAS" in names and "README.TXT" in names


def test_bundle_fas_and_both(tmp_path):
    root = _make_bundle_tree(tmp_path)
    out = tmp_path / "app"
    report = bundle_project(
        str(root / "packages" / "app"),
        output=str(out),
        fmt="both",
        search_paths=[str(root / "packages")],
        lib_root=str(root / "lib" / "src"),
    )
    assert report["errors"] == []
    assert (tmp_path / "app.fas").is_file()
    assert (tmp_path / "app.vlx").is_file()
    assert report["compiled"]["nsyms"] > 0


def test_bundle_dry_run(tmp_path):
    root = _make_bundle_tree(tmp_path)
    report = bundle_project(
        str(root / "packages" / "app"),
        search_paths=[str(root / "packages")],
        lib_root=str(root / "lib" / "src"),
        dry_run=True,
    )
    assert report["errors"] == []
    assert report["compiled"] == {"dry_run": True}
    assert report["sources"]


def test_bundle_missing_dependency_error(tmp_path):
    root = _make_bundle_tree(tmp_path)
    (root / "packages" / "dep" / "pkg.lsp").unlink()
    report = bundle_project(
        str(root / "packages" / "app"),
        search_paths=[str(root / "packages")],
        lib_root=str(root / "lib" / "src"),
    )
    assert any("dependency package not found: dep" in e for e in report["errors"])


def test_bundle_missing_lib_error_and_allow(tmp_path):
    root = _make_bundle_tree(tmp_path)
    os.rename(root / "lib" / "src" / "str", root / "lib" / "src" / "str2")
    report = bundle_project(
        str(root / "packages" / "app"),
        search_paths=[str(root / "packages")],
        lib_root=str(root / "lib" / "src"),
        no_deps=True,
    )
    assert any("unresolved library references" in w for w in report["warnings"])
    assert report["errors"] == []
    report2 = bundle_project(
        str(root / "packages" / "app"),
        search_paths=[str(root / "packages")],
        lib_root=str(root / "lib" / "src"),
        no_deps=True,
        allow_missing_lib=True,
    )
    assert report2["warnings"]
    assert report2["errors"] == []


def test_bundle_cycle_error(tmp_path):
    root = _make_bundle_tree(tmp_path)
    _write(
        str(root / "packages" / "dep" / "pkg.lsp"),
        PKG.format(name="dep", extra='              (:REQUIRED . "app")\n', files='"dep"'),
    )
    report = bundle_project(
        str(root / "packages" / "app"),
        search_paths=[str(root / "packages")],
        lib_root=str(root / "lib" / "src"),
    )
    assert any("dependency cycle" in e for e in report["errors"])


def test_bundle_prj_and_prv(tmp_path):
    root = tmp_path / "proj"
    _write(str(root / "a.lsp"), "(defun a () 1)\n")
    _write(str(root / "b.lsp"), "(defun b () 2)\n")
    _write(
        str(root / "x.prj"),
        '(VLISP-PROJECT-LIST :NAME "demo" :OWN-LIST ("a.lsp" "b.lsp"))\n',
    )
    out = tmp_path / "prj.vlx"
    rep = bundle_project(str(root / "x.prj"), output=str(out), fmt="vlx")
    assert rep["errors"] == []
    assert rep["package"] == "demo"
    assert out.is_file()

    _write(str(root / "x.dcl"), "demo : dialog{}\n")
    _write(
        str(root / "app.prv"),
        '(PRV-DEF (:target . "out.vlx")\n'
        '  (:load-file-list (:lsp "a.lsp") (:prj "x.prj"))\n'
        '  (:require-file-list (:dcl "x.dcl")))\n',
    )
    out2 = tmp_path / "prv.vlx"
    rep2 = bundle_project(str(root / "app.prv"), output=str(out2), fmt="vlx")
    assert rep2["errors"] == []
    assert any(r.endswith("x.dcl") for r in rep2["resources"])
    assert out2.is_file()


def test_bundle_missing_resource_is_warning(tmp_path):
    root = _make_bundle_tree(tmp_path)
    _write(
        str(root / "packages" / "app" / "pkg.lsp"),
        PKG.format(name="app", extra="", files='"app" "missing.dll"'),
    )
    rep = bundle_project(
        str(root / "packages" / "app"),
        search_paths=[str(root / "packages")],
        lib_root=str(root / "lib" / "src"),
        dry_run=True,
    )
    assert rep["errors"] == []
    assert any("missing.dll" in w for w in rep["warnings"])


def test_bundle_incremental_cache(tmp_path):
    root = _make_bundle_tree(tmp_path)
    cache = tmp_path / "cache"
    out = tmp_path / "app.vlx"
    opts = dict(
        output=str(out),
        fmt="vlx",
        search_paths=[str(root / "packages")],
        lib_root=str(root / "lib" / "src"),
        incremental=True,
        cache_dir=str(cache),
    )
    r1 = bundle_project(str(root / "packages" / "app"), **opts)
    assert r1["errors"] == [] and r1.get("cached") is False
    assert out.is_file()
    r2 = bundle_project(str(root / "packages" / "app"), **opts)
    assert r2["errors"] == [] and r2.get("cached") is True
    # 修改源码后重新构建
    _write(str(root / "packages" / "app" / "app.lsp"), "(defun app-hello (s) s)\n")
    r3 = bundle_project(str(root / "packages" / "app"), **opts)
    assert r3["errors"] == [] and r3.get("cached") is False


def test_bundle_own_namespace_satisfied(tmp_path):
    root = _make_bundle_tree(tmp_path)
    # 包自身命名空间 at-structure:* 不需要 lib 目录
    _write(
        str(root / "packages" / "app" / "app.lsp"),
        "(require 'app:*)\n(defun app-hello () 1)\n",
    )
    rep = bundle_project(
        str(root / "packages" / "app"),
        search_paths=[str(root / "packages")],
        lib_root=str(root / "lib" / "src"),
        dry_run=True,
    )
    assert rep["errors"] == []
    assert "app" in rep["lib"]["namespaces"]


def test_bundle_run_json_report(tmp_path, capsys):
    root = _make_bundle_tree(tmp_path)
    out = tmp_path / "x.vlx"
    report_path = tmp_path / "bundle.json"
    rc = run_bundle(
        str(root / "packages" / "app"),
        output=str(out),
        fmt="vlx",
        search_paths=[str(root / "packages")],
        lib_root=str(root / "lib" / "src"),
        json_out=True,
        report_path=str(report_path),
    )
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["errors"] == []
    assert json.loads(report_path.read_text(encoding="utf-8"))["package"] == "app"
