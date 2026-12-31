#!/usr/bin/env python
"""快速验证：仅编译并检查错误，不对比 golden。

用于快速扫描大量 .lsp 文件的编译兼容性，无需 CAD 真机。
默认在进程内调用 ``cmd_compile``（避免逐文件启动子进程），也可用
``--jobs N`` 多进程并行扫描；支持 ``--json`` 输出机器可读结果与
``--report PATH`` 归档完整 JSON 报告。

用法:
  python scripts/quick_validate.py --src ../lib/src
  python scripts/quick_validate.py --src ../packages --jobs 8
  python scripts/quick_validate.py --src ../packages --json
  python scripts/quick_validate.py --src ../packages --jobs 8 \\
      --report reports/packages-compile-baseline.json
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import datetime
import io
import json
import os
import shutil
import sys
import tempfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def collect_src(src_dir):
    files = []
    for dp, _dn, ns in os.walk(src_dir):
        for n in ns:
            if n.lower().endswith(".lsp"):
                rel = os.path.relpath(os.path.join(dp, n), src_dir).replace("\\", "/")
                files.append(rel)
    return sorted(files)


def _log_tail(stdout_text, stderr_text, limit=4000):
    log = (stdout_text + stderr_text).strip()
    return log[-limit:] if log else ""


def _last_error_line(log):
    for line in reversed(log.splitlines()):
        if line.strip():
            return line.strip()[:300]
    return ""


def _extract_warnings(log):
    warnings = []
    for line in log.splitlines():
        stripped = line.strip()
        if stripped.startswith("Warning:") or stripped.startswith("verify: WARN"):
            warnings.append(stripped)
    return warnings


def compile_in_process(rel, src, output, opt_level=0, encoding="ansi", verify=True):
    """在进程内编译单个源文件，返回结构化结果（不抛异常）。"""
    from compiler.compile_cmd import cmd_compile

    started = time.time()
    stdout_buf, stderr_buf = io.StringIO(), io.StringIO()
    result = {
        "rel": rel,
        "source": src,
        "status": "ok",
        "elapsed_ms": 0,
    }
    try:
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            cmd_compile(
                src,
                output,
                opt_level=opt_level,
                encoding=encoding,
                verify=verify,
            )
        if not os.path.isfile(output):
            raise RuntimeError("compiler reported success but output file is missing")
        result["bytes"] = os.path.getsize(output)
    except SystemExit as exc:
        code = exc.code
        if code in (0, None):
            result["bytes"] = os.path.getsize(output) if os.path.isfile(output) else 0
        else:
            log = _log_tail(stdout_buf.getvalue(), stderr_buf.getvalue())
            result["status"] = "error"
            result["error"] = _last_error_line(log) or f"compiler exited with code {code}"
            result["exit_code"] = code
            result["log"] = log
    except Exception as exc:  # noqa: BLE001 - per-file failure must not abort scan
        log = _log_tail(stdout_buf.getvalue(), stderr_buf.getvalue())
        result["status"] = "error"
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["error_type"] = type(exc).__name__
        result["log"] = log
        result["traceback"] = traceback.format_exc()[-2000:]
    finally:
        result["elapsed_ms"] = int((time.time() - started) * 1000)
        if result["status"] == "ok":
            log = _log_tail(stdout_buf.getvalue(), stderr_buf.getvalue())
            warnings = _extract_warnings(log)
            if warnings:
                result["warnings"] = warnings
            if log:
                result["log"] = log
    return result


def _worker(task):
    """ProcessPool 入口：``(rel, src, output, opt_level, encoding, verify)``。"""
    rel, src, output, opt_level, encoding, verify = task
    try:
        return compile_in_process(rel, src, output, opt_level=opt_level, encoding=encoding, verify=verify)
    except BaseException as exc:  # noqa: BLE001 - worker must always return a record
        return {
            "rel": rel,
            "source": src,
            "status": "error",
            "error": f"{type(exc).__name__}: {exc}",
            "error_type": type(exc).__name__,
            "traceback": traceback.format_exc()[-2000:],
            "elapsed_ms": 0,
        }


def run_quick_validate(
    src_dir,
    opt_level=0,
    jobs=1,
    encoding="ansi",
    verify=True,
    stop_on_error=False,
    progress=True,
    out_stream=None,
):
    """扫描 ``src_dir`` 下所有 .lsp 并返回报告 payload。"""
    out = out_stream if out_stream is not None else sys.stdout
    files = collect_src(src_dir)
    if progress:
        print(f"Found {len(files)} .lsp files in {src_dir}\n", file=out, flush=True)

    tmpdir = tempfile.mkdtemp(prefix="atlispcc_quick_validate_")
    results = []
    try:
        tasks = []
        for i, rel in enumerate(files):
            src = os.path.join(src_dir, rel)
            output = os.path.join(tmpdir, f"{i:05d}.fas")
            tasks.append((rel, src, output, opt_level, encoding, verify))

        if jobs and jobs > 1 and len(tasks) > 1 and not stop_on_error:
            with concurrent.futures.ProcessPoolExecutor(max_workers=jobs) as pool:
                for i, result in enumerate(pool.map(_worker, tasks, chunksize=1), 1):
                    results.append(result)
                    if progress:
                        _print_progress(out, i, len(files), result)
        else:
            for i, task in enumerate(tasks, 1):
                result = compile_in_process(
                    task[0],
                    task[1],
                    task[2],
                    opt_level=opt_level,
                    encoding=encoding,
                    verify=verify,
                )
                results.append(result)
                if progress:
                    _print_progress(out, i, len(files), result)
                if result["status"] == "error" and stop_on_error:
                    break
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    ok = sum(1 for r in results if r["status"] == "ok")
    failed = [r for r in results if r["status"] != "ok"]
    summary = {
        "total": len(files),
        "processed": len(results),
        "ok": ok,
        "failed": len(failed),
        "error": len(failed),
    }
    payload = {
        "tool": "atlispcc",
        "command": "quick-validate",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "src": os.path.abspath(src_dir),
        "options": {
            "optimize": opt_level,
            "jobs": jobs,
            "encoding": encoding,
            "verify": verify,
            "stop_on_error": stop_on_error,
        },
        "summary": summary,
        "results": results,
    }
    return payload, failed


def _print_progress(out, index, total, result):
    if result["status"] == "ok":
        detail = "OK"
        warnings = result.get("warnings") or []
        if warnings:
            detail = f"OK ({len(warnings)} warning(s))"
        print(f"[{index}/{total}] {result['rel']} ... {detail}", file=out, flush=True)
    else:
        err = str(result.get("error", "unknown error"))[:160]
        print(f"[{index}/{total}] {result['rel']} ... FAIL: {err}", file=out, flush=True)


def _write_report(report_path, payload):
    report_abs = os.path.abspath(report_path)
    parent = os.path.dirname(report_abs)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(report_abs, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description="快速验证编译兼容性")
    parser.add_argument("--src", required=True, help="源 .lsp 目录")
    parser.add_argument("-O", "--optimize", type=int, default=0, choices=[0, 1, 2, 3], help="优化级别 (默认 0)")
    parser.add_argument("--stop-on-error", action="store_true", help="遇到错误立即停止")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果（stdout 仅含 JSON）")
    parser.add_argument("--report", default="", help="写入 JSON 报告的文件路径")
    parser.add_argument(
        "--jobs",
        "-j",
        type=int,
        default=1,
        help="并行进程数（默认 1=进程内串行；0=CPU 核数）",
    )
    parser.add_argument("--encoding", default="ansi", help="源文件编码（默认 ansi）")
    parser.add_argument("--no-verify", dest="verify", action="store_false", help="跳过编译产物验证")
    args = parser.parse_args(argv)

    src_dir = os.path.join(ROOT, args.src) if not os.path.isabs(args.src) else args.src
    jobs = args.jobs or (os.cpu_count() or 1)

    payload, failed = run_quick_validate(
        src_dir,
        opt_level=args.optimize,
        jobs=jobs,
        encoding=args.encoding,
        verify=args.verify,
        stop_on_error=args.stop_on_error,
        progress=not args.json,
    )
    summary = payload["summary"]

    if args.report:
        _write_report(args.report, payload)

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(f"\n=== Summary: OK={summary['ok']} FAIL={summary['failed']} TOTAL={summary['total']} ===")
        if failed:
            print("\nFailed files:")
            for item in failed:
                print(f"  {item['rel']}: {item.get('error', '')}")
        if args.report:
            print(f"\nReport written to {os.path.abspath(args.report)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
