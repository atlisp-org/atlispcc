#!/usr/bin/env python3
"""Engine 语义抽检：异常语义、VLISP 内建与 packages/lib 用法扫描。

对一组覆盖 ``*error*`` / ``vl-catch-all-*`` / ``vl-string-*`` / ``wcmatch``
等语义的探针用 SBCL engine（``--backend engine``）或 FAS VM（``--backend vm``）
执行，并可扫描 ``../packages``、``../lib/src`` 中实际使用到的相关内建。
探针失败返回 1；后端不可用返回 2。

用法:
  python scripts/engine_semantic_probe.py
  python scripts/engine_semantic_probe.py --backend vm --json
  python scripts/engine_semantic_probe.py --root ../packages --root ../lib/src
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
from typing import Any, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

SCAN_NEEDLES = [
    "vl-string-translate",
    "vl-string-position",
    "vl-string-mismatch",
    "vl-string-elt",
    "vl-string-",
    "wcmatch",
    "vl-catch-all-apply",
    "vl-catch-all-error-p",
    "vl-catch-all-error-message",
    "*error*",
]

# name -> (source, kind, expected_substring)
#   kind "pass"  : 期望成功退出（assert 失败则非零退出）
#   kind "error" : 期望未捕获错误非零退出，且输出含 expected_substring
PROBES: List[Dict[str, Any]] = [
    {
        "name": "catch-all-divide-by-zero",
        "source": (
            "(setq e (vl-catch-all-apply '/ '(1 0)))\n"
            "(assert (vl-catch-all-error-p e))\n"
            "(assert (> (strlen (vl-catch-all-error-message e)) 0))\n"
            "(assert-equal 6 (vl-catch-all-apply '+ '(1 2 3)))\n"
            "(assert-nil (vl-catch-all-error-p 6))\n"
            '(assert-equal "" (vl-catch-all-error-message 6))\n'
        ),
        "kind": "pass",
    },
    {
        "name": "catch-all-user-error-and-unwind",
        "source": (
            "(setq *after* 0)\n"
            "(defun inner-boom (m) (error m))\n"
            "(defun outer-boom (m) (inner-boom m) (setq *after* 1))\n"
            '(setq e (vl-catch-all-apply (quote outer-boom) (list "kaput")))\n'
            "(assert (vl-catch-all-error-p e))\n"
            '(assert (wcmatch (vl-catch-all-error-message e) "*kaput*"))\n'
            "(assert-equal 0 *after*)\n"
            "(assert-equal 42 (vl-catch-all-apply '(lambda (x) (* x 2)) '(21)))\n"
        ),
        "kind": "pass",
    },
    {
        "name": "star-error-handler-uncaught",
        "source": (
            "(defun *error* (m) (princ \"HANDLED:\") (princ m))\n"
            '(error "bang")\n'
        ),
        "kind": "error",
        "contains": "HANDLED:bang",
    },
    {
        "name": "star-error-not-called-when-caught",
        "source": (
            "(setq *seen* nil)\n"
            '(defun *error* (m) (setq *seen* m))\n'
            '(vl-catch-all-apply \'error \'("caught"))\n'
            "(assert-nil *seen*)\n"
        ),
        "kind": "pass",
    },
    {
        "name": "vl-string-index-functions",
        "source": (
            '(assert-equal 98 (vl-string-elt "abc" 1))\n'
            '(assert-nil (vl-string-elt "abc" 5))\n'
            '(assert-equal 2 (vl-string-position 99 "abcde"))\n'
            '(assert-equal 2 (vl-string-position 97 "abaca" 1))\n'
            '(assert-equal 4 (vl-string-position 97 "abaca" 0 T))\n'
            '(assert-nil (vl-string-position 120 "abcde"))\n'
            '(assert-equal 3 (vl-string-mismatch "abcdef" "abcxyz"))\n'
            '(assert-equal 3 (vl-string-mismatch "xxabc" "yyabc" 2 2))\n'
            '(assert-equal 4 (vl-string-mismatch "ABCd" "abcD" 0 0 T))\n'
            '(assert-equal 1 (vl-string-mismatch "ab" "a"))\n'
        ),
        "kind": "pass",
    },
    {
        "name": "vl-string-translate-and-search",
        "source": (
            '(assert-equal "abc" (vl-string-translate "`;$=?[]*?#" "" "a`b;c"))\n'
            '(assert-equal "aXcY" (vl-string-translate "bd" "XY" "abcd"))\n'
            '(assert-equal "aB" (vl-string-translate "b" "X" "aB"))\n'
            '(assert-equal 3 (vl-string-search "de" "abcde"))\n'
            '(assert-equal 4 (vl-string-search "a" "ababa" 3))\n'
            '(assert-nil (vl-string-search "z" "abc"))\n'
            '(assert-equal "abXYef" (vl-string-subst "XY" "cd" "abcdef"))\n'
            '(assert-equal "ab-cd-XYef" (vl-string-subst "XY" "cd" "ab-cd-cdef" 5))\n'
            '(assert-equal "abc" (vl-string-trim " " "  abc  "))\n'
            '(assert-equal "abc  " (vl-string-left-trim " " "  abc  "))\n'
            '(assert-equal "  abc" (vl-string-right-trim " " "  abc  "))\n'
            "(assert-equal '(97 98) (vl-string->list \"ab\"))\n"
            '(assert-equal "ab" (vl-list->string \'(97 98)))\n'
        ),
        "kind": "pass",
    },
    {
        "name": "wcmatch-wildcards-and-classes",
        "source": (
            '(assert (wcmatch "abc123" "abc###"))\n'
            '(assert-nil (wcmatch "abc12a" "abc###"))\n'
            '(assert (wcmatch "A" "@"))\n'
            '(assert-nil (wcmatch "1" "@"))\n'
            '(assert (wcmatch "-" "."))\n'
            '(assert (wcmatch "." "."))\n'
            '(assert (wcmatch "a-b" "a.b"))\n'
            '(assert-nil (wcmatch "axb" "a.b"))\n'
            '(assert-nil (wcmatch "ABC" "abc"))\n'
            '(assert (wcmatch "a?c" "a*c"))\n'
            '(assert (wcmatch "abc" "a[bd]c"))\n'
            '(assert-nil (wcmatch "aec" "a[bd]c"))\n'
            '(assert (wcmatch "abc" "a[a-z]c"))\n'
            '(assert (wcmatch "aZc" "a[~a-z]c"))\n'
            '(assert-nil (wcmatch "abc" "a[~a-z]c"))\n'
            '(assert (wcmatch "foo.txt" "~*.bak"))\n'
            '(assert-nil (wcmatch "foo.bak" "~*.bak"))\n'
            '(assert (wcmatch "HTTP://x" "HTTP://*,HTTPS://*"))\n'
            '(assert-nil (wcmatch "FTP://x" "HTTP://*,HTTPS://*"))\n'
            '(assert (wcmatch "a*b" "a`*b"))\n'
            '(assert (wcmatch "a,b" "a`,b"))\n'
        ),
        "kind": "pass",
    },
    {
        "name": "vl-list-helpers",
        "source": (
            "(assert (vl-consp '(1 2)))\n"
            "(assert-nil (vl-consp nil))\n"
            "(assert (vl-stringp \"x\"))\n"
            "(assert-nil (vl-stringp 1))\n"
            "(assert-equal 3 (vl-list-length '(1 2 3)))\n"
            "(assert-nil (vl-list-length '(1 . 2)))\n"
            "(assert (equal '(1 2 3) (vl-list* 1 2 '(3))))\n"
            "(setq __dotted (vl-list* 1 2))\n"
            "(assert-equal 1 (car __dotted))\n"
            "(assert-equal 2 (cdr __dotted))\n"
            "(assert (equal '(2 3) (vl-member-if 'numberp '(a 2 3))))\n"
            "(assert (equal '(2 3) (vl-member-if-not 'symbolp '(a 2 3))))\n"
            "(assert-nil (vl-member-if 'numberp '(a b)))\n"
        ),
        "kind": "pass",
    },
    {
        "name": "lambda-value-and-funcall",
        "source": (
            "(assert-equal 5 (funcall '(lambda (x) (1+ x)) 4))\n"
            "(assert-equal 10 (apply '(lambda (x) (* x 2)) '(5)))\n"
        ),
        "kind": "pass",
    },
    {
        "name": "packages-lib-idioms",
        "source": (
            "(defun safe-clean (s) (vl-string-translate \"`;$\" \"\" s))\n"
            "(defun @::url-p (u) (wcmatch (strcase u) \"HTTP://*,HTTPS://*\"))\n"
            '(assert-equal "abc" (safe-clean "a`b;c"))\n'
            '(assert (@::url-p "http://example.com/x"))\n'
            '(assert-nil (@::url-p "file:///tmp/x"))\n'
            '(assert-equal 3 (vl-string-position 47 "a/b/c" 0 T))\n'
            '(assert-equal 2 (vl-string-mismatch "abX" "abY"))\n'
            '(assert-equal "XYZ" (strcase "xyz"))\n'
            '(assert-equal "xyz" (strcase "XYZ" T))\n'
        ),
        "kind": "pass",
    },
]


def _compile_for_vm(source: str, tmpdir: str, name: str) -> str:
    """Compile one probe source to a temp .fas with the project compiler."""
    from compiler.compile_cmd import cmd_compile

    lsp = os.path.join(tmpdir, name + ".lsp")
    fas = os.path.join(tmpdir, name + ".fas")
    with open(lsp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source)
    out_buf, err_buf = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            cmd_compile(lsp, fas, verify=False)
    except SystemExit as exc:
        if exc.code not in (0, None):
            raise RuntimeError((err_buf.getvalue() or out_buf.getvalue() or "compile failed").strip())
    return fas


def _run_backend_vm(source: str, tmpdir: str, name: str) -> Dict[str, Any]:
    from compiler.fas_vm import run_fas_files

    fas = _compile_for_vm(source, tmpdir, name)
    code, out, err = run_fas_files([fas])
    return {"exit_code": code, "output": out + err, "stdout": out, "stderr": err}


def _run_backend_engine(source: str, tmpdir: str, name: str, timeout: float) -> Dict[str, Any]:
    from compiler.engine_cmd import find_engine, find_sbcl, run_engine

    if find_engine() is None:
        return {"available": False, "reason": "engine/ not found"}
    if not find_sbcl():
        return {"available": False, "reason": "sbcl not found"}
    lsp = os.path.join(tmpdir, name + ".lsp")
    with open(lsp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source)
    code, out, err, _elapsed = run_engine([lsp], engine_dir=os.path.join(ROOT, "engine"), timeout=timeout)
    return {"exit_code": code, "output": out + err, "stdout": out, "stderr": err}


def run_probes(backend: str = "auto", timeout: float = 30.0) -> Dict[str, Any]:
    """Run the built-in semantic probe suite; returns a JSON-able report."""
    if backend == "auto":
        from compiler.engine_cmd import find_sbcl

        backend = "engine" if find_sbcl() else "vm"

    results: List[Dict[str, Any]] = []
    available = True
    reason = ""
    tmpdir = tempfile.mkdtemp(prefix="atlispcc_semantic_probe_")
    try:
        for probe in PROBES:
            name = probe["name"]
            source = probe["source"]
            if backend == "engine":
                run = _run_backend_engine(source, tmpdir, name, timeout)
            else:
                try:
                    run = _run_backend_vm(source, tmpdir, name)
                except Exception as exc:  # noqa: BLE001
                    run = {"exit_code": 1, "output": f"probe setup failed: {exc}"}
            if run.get("available") is False:
                available = False
                reason = str(run.get("reason", "backend unavailable"))
                break
            code = int(run.get("exit_code", 1))
            output = str(run.get("output", ""))
            kind = probe.get("kind", "pass")
            if kind == "error":
                ok = code != 0 and probe.get("contains", "") in output
            else:
                ok = code == 0
            results.append(
                {
                    "name": name,
                    "status": "passed" if ok else "failed",
                    "exit_code": code,
                    "output": output[-2000:],
                }
            )
    finally:
        import shutil

        shutil.rmtree(tmpdir, ignore_errors=True)

    if not available:
        return {
            "tool": "atlispcc",
            "command": "engine-semantic-probe",
            "backend": backend,
            "available": False,
            "error": reason,
            "probes": results,
        }
    passed = sum(1 for r in results if r["status"] == "passed")
    failed = len(results) - passed
    return {
        "tool": "atlispcc",
        "command": "engine-semantic-probe",
        "backend": backend,
        "available": True,
        "summary": {"total": len(results), "passed": passed, "failed": failed},
        "probes": results,
    }


def scan_roots(roots: List[str], limit: int = 0) -> List[Dict[str, Any]]:
    """Scan packages/lib .lsp sources for VLISP/exception builtin usage counts."""
    reports: List[Dict[str, Any]] = []
    for root in roots:
        path = root if os.path.isabs(root) else os.path.join(ROOT, root)
        path = os.path.normpath(path)
        entry: Dict[str, Any] = {
            "path": path,
            "exists": os.path.isdir(path),
            "files": 0,
            "hits": {needle: 0 for needle in SCAN_NEEDLES},
            "files_with_hits": [],
        }
        if os.path.isdir(path):
            seen = 0
            for dirpath, _dirnames, filenames in os.walk(path):
                for filename in sorted(filenames):
                    if not filename.lower().endswith(".lsp"):
                        continue
                    seen += 1
                    if limit and seen > limit:
                        break
                    full = os.path.join(dirpath, filename)
                    try:
                        with open(full, "r", encoding="utf-8", errors="replace") as handle:
                            text = handle.read()
                    except OSError:
                        continue
                    entry["files"] += 1
                    file_hit = False
                    for needle in SCAN_NEEDLES:
                        count = text.count(needle)
                        if count:
                            entry["hits"][needle] += count
                            file_hit = True
                    if file_hit:
                        rel = os.path.relpath(full, path).replace("\\", "/")
                        entry["files_with_hits"].append(rel)
                if limit and seen > limit:
                    break
        entry["hit_files"] = len(entry["files_with_hits"])
        reports.append(entry)
    return reports


def _load_scan_roots_default() -> List[str]:
    parent = os.path.dirname(ROOT)
    return [
        os.path.join(parent, "packages"),
        os.path.join(parent, "lib", "src"),
    ]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="engine 语义抽检（异常语义/VLISP 内建/packages-lib 扫描）")
    parser.add_argument("--backend", choices=["auto", "engine", "vm"], default="auto")
    parser.add_argument("--root", action="append", default=[], help="额外/指定扫描目录（可多次）")
    parser.add_argument("--limit", type=int, default=0, help="每个目录最多扫描文件数（0=不限）")
    parser.add_argument("--timeout", type=float, default=30.0, help="SBCL 单探针超时秒")
    parser.add_argument("--json", action="store_true", help="输出 JSON 报告")
    parser.add_argument("--report", default="", help="写入 JSON 报告路径")
    args = parser.parse_args(argv)

    roots = args.root or _load_scan_roots_default()
    report = run_probes(backend=args.backend, timeout=args.timeout)
    report["sources"] = scan_roots(roots, limit=args.limit)
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2, ensure_ascii=False))

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        if not report.get("available", False):
            print(f"engine semantic probe unavailable ({report.get('backend')}): {report.get('error', '')}")
        else:
            summary = report["summary"]
            print(
                f"engine semantic probe ({report['backend']}): "
                f"{summary['passed']}/{summary['total']} passed, {summary['failed']} failed"
            )
            for probe in report["probes"]:
                if probe["status"] != "passed":
                    print(f"  [FAIL] {probe['name']}: {probe['output'].strip()[:300]}")
        for src in report["sources"]:
            state = f"{src['files']} files" if src["exists"] else "not found"
            print(f"scan {src['path']}: {state}, {src['hit_files']} files with VLISP/error hits")

    if not report.get("available", False):
        return 2
    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
