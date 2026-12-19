"""``atlispcc vm`` — direct FAS bytecode execution and source/FAS differential run."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
from typing import Any, Dict, List, Optional, Sequence

from compiler.fas_vm import FasVM, FasVMError, format_value, run_fas_files

__all__ = ["run_vm", "vm_diff_source_fas"]


def vm_diff_source_fas(
    source: str,
    fas_path: str,
    evals: Optional[Sequence[str]] = None,
    opt_level: int = 0,
) -> Dict[str, Any]:
    """Compile ``source`` to a temporary FAS and compare VM behavior with ``fas_path``."""
    from compiler.compile_cmd import cmd_compile
    from core.fas_core import decode_source_text

    eval_list = list(evals or [])
    workdir = tempfile.mkdtemp(prefix="atlispcc_vm_diff_")
    report: Dict[str, Any] = {
        "tool": "atlispcc",
        "command": "vm --diff",
        "source": source,
        "fas": fas_path,
        "ok": True,
        "evals": eval_list,
        "differences": [],
    }
    try:
        if os.path.isfile(source):
            with open(source, "rb") as handle:
                src_text = decode_source_text(handle.read())
            tmp_src = os.path.join(workdir, os.path.basename(source))
            with open(tmp_src, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(src_text)
            compile_src = tmp_src
        else:
            compile_src = source
        ref_fas = os.path.join(workdir, "ref.fas")
        out_buf, err_buf = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                cmd_compile(compile_src, ref_fas, opt_level=opt_level, verify=True)
        except Exception as exc:  # noqa: BLE001
            report["ok"] = False
            report["error"] = f"source compile failed: {exc}"
            return report
        if not os.path.isfile(ref_fas):
            report["ok"] = False
            report["error"] = "source compile produced no output"
            return report

        def run_one(path: str) -> Dict[str, Any]:
            vm = FasVM()
            record = vm.load_fas(path)
            load_out = vm.clear_output()
            res: List[Dict[str, Any]] = []
            out_parts = [load_out]
            for expr in eval_list:
                try:
                    val = vm.eval(expr)
                    out = vm.clear_output()
                    if out:
                        out_parts.append(out)
                    res.append({"expr": expr, "ok": True, "value": format_value(val)})
                except Exception as exc:  # noqa: BLE001
                    out = vm.clear_output()
                    if out:
                        out_parts.append(out)
                    res.append({"expr": expr, "ok": False, "error": str(exc)})
            return {
                "last_value": format_value(record.get("last_value")),
                "stdout": "".join(out_parts),
                "results": res,
            }

        try:
            ref_res = run_one(ref_fas)
        except Exception as exc:  # noqa: BLE001
            report["ok"] = False
            report["error"] = f"source FAS runtime error: {exc}"
            return report
        try:
            target_res = run_one(fas_path)
        except Exception as exc:  # noqa: BLE001
            report["ok"] = False
            report["error"] = f"target FAS runtime error: {exc}"
            return report
        report["reference"] = ref_res
        report["target"] = target_res
        for key in ("last_value", "stdout"):
            if ref_res.get(key) != target_res.get(key):
                report["differences"].append(
                    {
                        "kind": key,
                        "reference": ref_res.get(key),
                        "target": target_res.get(key),
                    }
                )
        rs = ref_res.get("results", [])
        ts = target_res.get("results", [])
        if len(rs) != len(ts):
            report["differences"].append({"kind": "eval_count", "reference": len(rs), "target": len(ts)})
        else:
            for r, t in zip(rs, ts):
                if r != t:
                    report["differences"].append({"kind": "eval", "expr": r.get("expr"), "reference": r, "target": t})
        report["ok"] = not report["differences"]
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return report


def run_vm(
    files: Sequence[str],
    evals: Optional[Sequence[str]] = None,
    print_last: bool = False,
    diff_source: str = "",
    json_out: bool = False,
    report_path: str = "",
    opt_level: int = 0,
) -> int:
    if not files:
        print("Error: vm needs at least one .fas/.zelx/.vlx input")
        return 2
    missing = [p for p in files if not os.path.isfile(p)]
    if missing:
        for p in missing:
            print(f"Error: input not found: {p}")
        return 2
    if diff_source:
        if not os.path.isfile(diff_source):
            print(f"Error: source not found: {diff_source}")
            return 2
        target = files[0]
        report = vm_diff_source_fas(diff_source, target, evals=evals, opt_level=opt_level)
        if report_path:
            with open(report_path, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(report, indent=2, ensure_ascii=False))
        if json_out:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            if report.get("ok"):
                print(f"VM diff: {diff_source} == {target} (OK)")
            else:
                print(f"VM diff: {diff_source} != {target}")
                if report.get("error"):
                    print(f"  error: {report['error']}")
                for d in report.get("differences", [])[:20]:
                    print(f"  {d}")
                if evals:
                    ref = report.get("reference", {})
                    for r in ref.get("results", []):
                        print(f"  ref {r.get('expr')} => {r.get('value') if r.get('ok') else r.get('error')}")
                    tgt = report.get("target", {})
                    for t in tgt.get("results", []):
                        print(f"  fas {t.get('expr')} => {t.get('value') if t.get('ok') else t.get('error')}")
        return 0 if report.get("ok") else 1
    code, out, err = run_fas_files(files, evals=evals, print_last=print_last)
    if json_out:
        report = {
            "tool": "atlispcc",
            "command": "vm",
            "ok": code == 0,
            "exit_code": code,
            "stdout": out,
            "stderr": err,
        }
        if report_path:
            with open(report_path, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(report, indent=2, ensure_ascii=False))
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        if out:
            print(out, end="" if out.endswith("\n") else "\n")
        if err:
            print(err, end="" if err.endswith("\n") else "\n")
        if report_path:
            with open(report_path, "w", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {"tool": "atlispcc", "command": "vm", "ok": code == 0, "stdout": out, "stderr": err},
                        indent=2,
                        ensure_ascii=False,
                    )
                )
    return code
