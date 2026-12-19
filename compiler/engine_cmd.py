"""``atlispcc run`` / ``atlispcc test``：基于 engine/（SBCL）的无 CAD 执行。

- ``run``：顺序加载一个或多个 ``.lsp``，可选 ``--eval EXPR`` 追加求值并打印
  结果；``--print`` 打印最后一个文件的返回值。
- ``test``：把每个 ``.lsp`` 放到独立的 SBCL 进程中执行，非零退出视为失败；
  源文件可用引擎内建的 ``(assert ...)`` / ``(assert-true ...)`` /
  ``(assert-nil ...)`` / ``(assert-equal expected actual [msg])`` 断言。

engine 位于仓库 ``engine/``（可用环境变量 ``ATLISP_ENGINE`` 指定）。未安装
SBCL 时返回清晰的错误（或测试跳过），不依赖 CAD 环境。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple

__all__ = ["find_sbcl", "find_engine", "run_engine", "run_cli", "test_cli"]


def find_sbcl(explicit: str = "") -> Optional[str]:
    candidate = explicit or os.environ.get("ATLISP_SBCL", "")
    if candidate:
        return candidate if (os.path.sep not in candidate or os.path.isfile(candidate)) else shutil.which(candidate)
    return shutil.which("sbcl")


def find_engine(explicit: str = "") -> Optional[str]:
    candidates: List[str] = []
    if explicit:
        candidates.append(explicit)
    env = os.environ.get("ATLISP_ENGINE", "")
    if env:
        candidates.append(env)
    candidates.append(os.path.join(os.getcwd(), "engine"))
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.append(os.path.join(root, "engine"))
    for path in candidates:
        if os.path.isfile(os.path.join(path, "atlisp.asd")):
            return os.path.abspath(path)
    return None


def _lisp_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _driver_program(load_files: List[str], evals: List[str], print_last: bool) -> str:
    """生成在 :atlisp 包内求值的驱动表达式。"""
    body: List[str] = []
    for index, path in enumerate(load_files):
        call = f"(al-run-file {_lisp_string(os.path.abspath(path))})"
        if print_last and index == len(load_files) - 1:
            body.append(f"(let ((__atlisp_last {call})) (al-print __atlisp_last) (terpri))")
        else:
            body.append(call)
    for expr in evals:
        body.append(
            f"(let ((__atlisp_val (al-eval-source {_lisp_string(expr)}))) "
            f'(princ "=> ") (al-print __atlisp_val) (terpri))'
        )
    if not body:
        body.append("nil")
    prog = "(progn " + " ".join(body) + ")"
    return (
        "(handler-case (progn " + prog + " (finish-output) (force-output) (sb-ext:exit :code 0)) "
        '(error (e) (format *error-output* "~&error: ~a~%" e) '
        "(finish-output) (force-output) (sb-ext:exit :code 1)))"
    )


def run_engine(
    load_files: List[str],
    evals: Optional[List[str]] = None,
    print_last: bool = False,
    engine_dir: str = "",
    sbcl: str = "",
    timeout: float = 60.0,
) -> Tuple[int, str, str, float]:
    """在 engine 中执行文件/表达式，返回 ``(exit_code, stdout, stderr, elapsed_ms)``。"""
    started = time.time()
    engine = find_engine(engine_dir)
    if engine is None:
        return 2, "", "engine/ not found (set ATLISP_ENGINE or run from the atlispcc repo)", 0.0
    exe = find_sbcl(sbcl)
    if not exe:
        return 2, "", "sbcl not found (install SBCL or set ATLISP_SBCL)", 0.0
    asd = os.path.join(engine, "atlisp.asd")
    driver = _driver_program(load_files, list(evals or []), print_last)
    cmd = [
        exe,
        "--noinform",
        "--non-interactive",
        "--load",
        asd,
        "--eval",
        "(let ((*compile-verbose* nil) (*compile-print* nil) (*load-verbose* nil)) "
        "(handler-bind ((warning (function muffle-warning))) "
        '(asdf:load-system "atlisp" :verbose nil)))',
        "--eval",
        "(in-package :atlisp)",
        "--eval",
        driver,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        elapsed = (time.time() - started) * 1000.0
        return proc.returncode, proc.stdout, proc.stderr, elapsed
    except subprocess.TimeoutExpired as exc:
        elapsed = (time.time() - started) * 1000.0
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
        return 124, out, (err + f"\ntimeout after {timeout:g}s").strip(), elapsed


def _prepare_fas(path: str, workdir: str) -> Tuple[Optional[str], Optional[str]]:
    """校验并反编译一个 .fas 为临时 .lsp，返回 ``(lsp_path, error)``。

    使用已验证的 FAS 解析/校验 + 反编译器输出，再交给 engine 执行；
    这样编译产物测试与源码测试共享同一 AutoLISP 语义实现。
    """
    from compiler.fas_verify import verify_fas
    from decompiler.fas4_decompiler import Fas4Decompiler, Fas4Parser

    try:
        fas = Fas4Parser().parse(path)
    except Exception as exc:  # noqa: BLE001
        return None, f"{os.path.basename(path)}: not a valid FAS ({type(exc).__name__}: {exc})"
    ok, issues = verify_fas(fas.bytecode, fas.sec2_data, fas.nsyms, label=os.path.basename(path))
    fatal = [msg for msg in issues if not msg.startswith("WARN ")]
    if not ok or fatal:
        return None, f"{os.path.basename(path)}: FAS verification failed: " + "; ".join(fatal[:5])
    out_path = os.path.join(workdir, os.path.splitext(os.path.basename(path))[0] + ".lsp")
    try:
        Fas4Decompiler().decompile(path, out_path)
    except Exception as exc:  # noqa: BLE001
        return None, f"{os.path.basename(path)}: decompile failed ({type(exc).__name__}: {exc})"
    return out_path, None


def _prepare_inputs(
    paths: List[str],
) -> Tuple[List[str], Optional[str], Optional[str]]:
    """把输入列表中的 .fas/.zelx 转成临时 .lsp；返回 (translated, workdir, error)。

    调用方负责在结束后 shutil.rmtree(workdir)。
    """
    import shutil
    import tempfile

    if not any(p.lower().endswith((".fas", ".zelx")) for p in paths):
        return list(paths), None, None
    workdir = tempfile.mkdtemp(prefix="atlispcc_engine_fas_")
    translated: List[str] = []
    for path in paths:
        low = path.lower()
        if low.endswith(".fas"):
            lsp, err = _prepare_fas(path, workdir)
            if err:
                shutil.rmtree(workdir, ignore_errors=True)
                return [], None, err
            assert lsp is not None
            translated.append(lsp)
        elif low.endswith(".zelx"):
            from tools.zelx_to_fas import zelx_to_fas

            tmp_fas = os.path.join(workdir, os.path.splitext(os.path.basename(path))[0] + ".fas")
            try:
                zelx_to_fas(path, tmp_fas)
            except Exception as exc:  # noqa: BLE001
                shutil.rmtree(workdir, ignore_errors=True)
                return [], None, f"{path}: zelx conversion failed ({type(exc).__name__}: {exc})"
            lsp, err = _prepare_fas(tmp_fas, workdir)
            if err:
                shutil.rmtree(workdir, ignore_errors=True)
                return [], None, err
            assert lsp is not None
            translated.append(lsp)
        else:
            translated.append(path)
    return translated, workdir, None


def run_cli(
    files: List[str],
    evals: Optional[List[str]] = None,
    print_last: bool = False,
    engine_dir: str = "",
    sbcl: str = "",
    timeout: float = 60.0,
) -> int:
    """``atlispcc run`` 入口（支持 .lsp 与 .fas/.zelx）。"""
    missing = [p for p in files if not os.path.isfile(p)]
    if missing:
        for path in missing:
            print(f"Error: input not found: {path}")
        return 2
    if not files and not evals:
        print("Error: run needs at least one .lsp/.fas file or --eval expression")
        return 2
    artifact_only = bool(files) and all(
        p.lower().endswith((".fas", ".zelx", ".vlx")) for p in files
    )
    if artifact_only:
        from compiler.fas_vm import run_fas_files

        code, out, err = run_fas_files(files, evals=evals, print_last=print_last)
        if out:
            print(out, end="" if out.endswith("\n") else "\n")
        if err:
            print(err, end="" if err.endswith("\n") else "\n")
        return code
    translated, workdir, prep_err = _prepare_inputs(files)
    if prep_err:
        print(f"Error: {prep_err}")
        return 1
    try:
        code, out, err, _elapsed = run_engine(
            translated,
            evals=evals,
            print_last=print_last,
            engine_dir=engine_dir,
            sbcl=sbcl,
            timeout=timeout,
        )
    finally:
        if workdir:
            import shutil

            shutil.rmtree(workdir, ignore_errors=True)
    if out:
        print(out, end="" if out.endswith("\n") else "\n")
    if err:
        print(err, end="" if err.endswith("\n") else "\n")
    return code


def _collect_test_files(paths: List[str]) -> List[str]:
    files: List[str] = []
    for path in paths:
        if os.path.isdir(path):
            for dirpath, _dirnames, filenames in os.walk(path):
                for name in sorted(filenames):
                    if name.lower().endswith((".lsp", ".fas")):
                        files.append(os.path.join(dirpath, name))
        else:
            files.append(path)
    return files


def test_cli(
    paths: List[str],
    engine_dir: str = "",
    sbcl: str = "",
    timeout: float = 60.0,
    stop_on_error: bool = False,
    json_out: bool = False,
    report_path: str = "",
) -> int:
    """``atlispcc test`` 入口：逐文件独立运行，返回 0 全过 / 1 有失败。"""
    files = _collect_test_files(paths)
    if not files:
        print("Error: no .lsp test files found")
        return 2
    needs_engine = any(not p.lower().endswith((".fas", ".zelx", ".vlx")) for p in files)
    if needs_engine:
        if find_engine(engine_dir) is None:
            print("Error: engine/ not found (set ATLISP_ENGINE or run from the atlispcc repo)")
            return 2
        if not find_sbcl(sbcl):
            print("Error: sbcl not found (install SBCL or set ATLISP_SBCL)")
            return 2

    results: List[Dict[str, Any]] = []
    for path in files:
        if not os.path.isfile(path):
            results.append(
                {
                    "path": path,
                    "status": "missing",
                    "exit_code": 2,
                    "elapsed_ms": 0,
                    "output": "",
                    "error": "file not found",
                }
            )
            if stop_on_error:
                break
            continue
        if path.lower().endswith((".fas", ".zelx", ".vlx")):
            from compiler.fas_vm import run_fas_files

            started = time.time()
            code, out, err = run_fas_files([path])
            elapsed = (time.time() - started) * 1000.0
            combined = (out + (("\n" + err) if err else "")).strip()
            record: Dict[str, Any] = {
                "path": path,
                "status": "passed" if code == 0 else ("timeout" if code == 124 else "failed"),
                "exit_code": code,
                "elapsed_ms": int(elapsed),
                "output": combined[-4000:],
            }
            results.append(record)
            if not json_out:
                label = "PASS" if code == 0 else ("TIMEOUT" if code == 124 else "FAIL")
                print(f"[{label}] {path} ({int(elapsed)}ms)")
                if code != 0 and combined:
                    for line in combined.splitlines()[-30:]:
                        print(f"    {line}")
            if code != 0 and stop_on_error:
                break
            continue
        translated, workdir, prep_err = _prepare_inputs([path])
        if prep_err:
            prep_record: Dict[str, Any] = {
                "path": path,
                "status": "failed",
                "exit_code": 1,
                "elapsed_ms": 0,
                "output": prep_err,
            }
            results.append(prep_record)
            if not json_out:
                print(f"[FAIL] {path}")
                print(f"    {prep_err}")
            if stop_on_error:
                break
            continue
        try:
            code, out, err, elapsed = run_engine(
                translated,
                print_last=False,
                engine_dir=engine_dir,
                sbcl=sbcl,
                timeout=timeout,
            )
        finally:
            if workdir:
                import shutil

                shutil.rmtree(workdir, ignore_errors=True)
        combined = (out + (("\n" + err) if err else "")).strip()
        record: Dict[str, Any] = {
            "path": path,
            "status": "passed" if code == 0 else ("timeout" if code == 124 else "failed"),
            "exit_code": code,
            "elapsed_ms": int(elapsed),
            "output": combined[-4000:],
        }
        results.append(record)
        if not json_out:
            label = "PASS" if code == 0 else ("TIMEOUT" if code == 124 else "FAIL")
            print(f"[{label}] {path} ({int(elapsed)}ms)")
            if code != 0 and combined:
                for line in combined.splitlines()[-30:]:
                    print(f"    {line}")
        if code != 0 and stop_on_error:
            break

    passed = sum(1 for r in results if r["status"] == "passed")
    failed = len(results) - passed
    report = {
        "tool": "atlispcc",
        "command": "test",
        "summary": {
            "total": len(results),
            "passed": passed,
            "failed": failed,
        },
        "files": results,
    }
    if json_out:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"Summary: {passed}/{len(results)} passed, {failed} failed")
    if report_path:
        with open(report_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if failed == 0 else 1
