"""Tests for scripts/quick_validate.py and related compile crash regressions."""

import importlib.util
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _load_quick_validate():
    path = os.path.join(ROOT, "scripts", "quick_validate.py")
    spec = importlib.util.spec_from_file_location("atlispcc_quick_validate", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def test_statement_if_const_then_else_does_not_crash(tmp_path):
    """回归：语句上下文 `(if c nil 1)` 曾因 `_then_imm` 未赋值抛 UnboundLocalError。"""
    src = tmp_path / "if_const.lsp"
    src.write_text(
        "(defun f (c)\n" "  (if c nil 1)\n" "  (if c nil nil)\n" "  (foreach x '(1 2)\n" "    (if x nil 3))\n" "  c)\n",
        encoding="utf-8",
    )
    out = tmp_path / "if_const.fas"
    quick_validate = _load_quick_validate()
    result = quick_validate.compile_in_process("if_const.lsp", str(src), str(out))
    assert result["status"] == "ok", result
    assert out.is_file() and result["bytes"] > 0


def test_run_quick_validate_in_process_reports_results(tmp_path):
    quick_validate = _load_quick_validate()
    src_dir = tmp_path / "src"
    _write(str(src_dir / "pkg" / "good.lsp"), "(defun good-fn (x) (+ x 1))\n")
    _write(str(src_dir / "pkg" / "bad.lsp"), "(defun bad-fn (x)\n")

    payload, failed = quick_validate.run_quick_validate(str(src_dir), jobs=1, progress=False)

    assert payload["command"] == "quick-validate"
    assert payload["summary"]["total"] == 2
    assert payload["summary"]["processed"] == 2
    assert payload["summary"]["ok"] == 1
    assert payload["summary"]["failed"] == 1
    assert len(failed) == 1 and failed[0]["rel"] == "pkg/bad.lsp"
    by_rel = {r["rel"]: r for r in payload["results"]}
    assert by_rel["pkg/good.lsp"]["status"] == "ok"
    assert by_rel["pkg/good.lsp"]["bytes"] > 0
    assert by_rel["pkg/bad.lsp"]["status"] == "error"
    assert "Parse error" in by_rel["pkg/bad.lsp"]["error"]


def test_quick_validate_cli_json_and_report_parallel(tmp_path):
    src_dir = tmp_path / "src"
    _write(str(src_dir / "a.lsp"), "(defun a (x) (* x 2))\n")
    _write(str(src_dir / "sub" / "b.lsp"), '(defun b () "ok")\n')
    report = tmp_path / "reports" / "nested" / "baseline.json"

    proc = subprocess.run(
        [
            sys.executable,
            os.path.join(ROOT, "scripts", "quick_validate.py"),
            "--src",
            str(src_dir),
            "--jobs",
            "2",
            "--json",
            "--report",
            str(report),
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["summary"]["ok"] == 2
    assert payload["summary"]["failed"] == 0
    assert payload["options"]["jobs"] == 2
    assert report.is_file()
    saved = json.loads(report.read_text(encoding="utf-8"))
    assert saved["summary"] == payload["summary"]
    assert {r["rel"] for r in saved["results"]} == {"a.lsp", "sub/b.lsp"}


def test_quick_validate_cli_failure_exit_code_and_json(tmp_path):
    src_dir = tmp_path / "src"
    _write(str(src_dir / "ok.lsp"), "(defun ok-fn () 1)\n")
    _write(str(src_dir / "broken.lsp"), "(defun broken (x)\n")

    proc = subprocess.run(
        [
            sys.executable,
            os.path.join(ROOT, "scripts", "quick_validate.py"),
            "--src",
            str(src_dir),
            "--json",
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["summary"]["ok"] == 1
    assert payload["summary"]["failed"] == 1
    bad = [r for r in payload["results"] if r["rel"] == "broken.lsp"]
    assert len(bad) == 1 and bad[0]["status"] == "error"
