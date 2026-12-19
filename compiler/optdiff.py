"""Optimizer semantic differential checker (``atlispcc optdiff``).

Compiles a source file at several optimization levels (``-O0``..``-O3``) and
executes every resulting FAS directly in :mod:`compiler.fas_vm`, then compares
the evaluation results and captured output.  A small deterministic program
generator supports ``--fuzz N`` for quick differential fuzzing.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import random
import shutil
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

from compiler.fas_vm import FasVM, format_value
from core.fas_core import decode_source_text

__all__ = ["optimize_differential", "fuzz_optimize_differential", "run_optdiff"]


def _read_source(path_or_text: str) -> str:
    if os.path.exists(path_or_text):
        with open(path_or_text, "rb") as handle:
            return decode_source_text(handle.read())
    return path_or_text


def _compile_source(src_text: str, opt_level: int, out_fas: str) -> Optional[str]:
    from compiler.compile_cmd import cmd_compile

    tmp_src = out_fas + ".lsp"
    with open(tmp_src, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(src_text)
    out_buf, err_buf = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            cmd_compile(tmp_src, out_fas, opt_level=opt_level, verify=True)
        if not os.path.isfile(out_fas):
            return "compile produced no output"
        return None
    except SystemExit as exc:
        msg = (err_buf.getvalue() + out_buf.getvalue()).strip()
        return msg or f"compile failed with exit code {exc.code}"
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"
    finally:
        try:
            os.unlink(tmp_src)
        except OSError:
            pass


def _run_level(
    src_text: str,
    opt_level: int,
    evals: Sequence[str],
    workdir: str,
) -> Dict[str, Any]:
    fas_path = os.path.join(workdir, f"opt{opt_level}.fas")
    err = _compile_source(src_text, opt_level, fas_path)
    if err:
        return {"ok": False, "compile_error": err}
    try:
        vm = FasVM()
        record = vm.load_fas(fas_path)
        load_output = vm.clear_output()
        results: List[Dict[str, Any]] = []
        stdout_parts: List[str] = [load_output]
        for expr in evals:
            try:
                val = vm.eval(expr)
                out = vm.clear_output()
                if out:
                    stdout_parts.append(out)
                results.append({"expr": expr, "ok": True, "value": format_value(val)})
            except Exception as exc:  # noqa: BLE001
                out = vm.clear_output()
                if out:
                    stdout_parts.append(out)
                results.append({"expr": expr, "ok": False, "error": str(exc)})
        return {
            "ok": True,
            "level": opt_level,
            "last_value": format_value(record.get("last_value")),
            "stdout": "".join(stdout_parts),
            "results": results,
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "level": opt_level, "runtime_error": str(exc)}


def optimize_differential(
    source: str,
    evals: Optional[Sequence[str]] = None,
    levels: Sequence[int] = (0, 1, 2, 3),
) -> Dict[str, Any]:
    """Compile/run ``source`` at each level and compare semantics."""
    src_text = _read_source(source)
    eval_list = list(evals or [])
    workdir = tempfile.mkdtemp(prefix="atlispcc_optdiff_")
    report: Dict[str, Any] = {
        "tool": "atlispcc",
        "command": "optdiff",
        "source": source if os.path.exists(source) else "<inline>",
        "levels": list(levels),
        "evals": eval_list,
        "ok": True,
        "differences": [],
        "results": {},
    }
    try:
        for level in levels:
            report["results"][str(level)] = _run_level(src_text, int(level), eval_list, workdir)
        baseline = report["results"][str(levels[0])] if levels else {}
        baseline_sig = {
            "ok": baseline.get("ok"),
            "compile_error": baseline.get("compile_error"),
            "runtime_error": baseline.get("runtime_error"),
            "last_value": baseline.get("last_value"),
            "stdout": baseline.get("stdout"),
            "results": baseline.get("results"),
        }
        for level in levels[1:]:
            cur = report["results"][str(level)]
            sig = {
                "ok": cur.get("ok"),
                "compile_error": cur.get("compile_error"),
                "runtime_error": cur.get("runtime_error"),
                "last_value": cur.get("last_value"),
                "stdout": cur.get("stdout"),
                "results": cur.get("results"),
            }
            if sig != baseline_sig:
                report["differences"].append(
                    {
                        "baseline": str(levels[0]),
                        "level": str(level),
                        "baseline_value": baseline_sig,
                        "level_value": sig,
                    }
                )
        report["ok"] = not report["differences"] and all(r.get("ok") for r in report["results"].values())
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return report


def _random_program(rng: random.Random, index: int) -> Tuple[str, List[str], List[str]]:
    """Generate one deterministic small AutoLISP program + test expressions."""
    a = rng.randint(-5, 9)
    b = rng.randint(1, 7)
    op = rng.choice(["+", "-", "*"])
    cmp_op = rng.choice(["<", "<=", ">", ">=", "="])
    # function with arithmetic/if and loop/repeat/list
    loop_kind = rng.choice(["repeat", "while", "foreach"])
    if loop_kind == "repeat":
        loop_code = f"(setq acc 0) (repeat {b} (setq acc (+ acc {a})))"
    elif loop_kind == "while":
        loop_code = f"(setq i 0 acc 0) (while (< i {b}) (setq acc (+ acc i) i (1+ i)))"
    else:
        loop_code = f"(setq acc 0) (foreach x '(1 2 {b}) (setq acc (+ acc x)))"
    src = (
        f"(defun f{index} (x y)\n"
        f"  (setq acc ({op} x y))\n"
        f"  (if ({cmp_op} x y) (setq acc (+ acc 1)) (setq acc (- acc 1)))\n"
        f"  {loop_code}\n"
        f'  (list acc (if ({cmp_op} x {a}) "yes" "no") (strcat "n" (itoa acc))))\n'
        f"(defun g{index} (n / s)\n"
        f"  (setq s 0)\n"
        f"  (repeat n (setq s (+ s n)))\n"
        f"  s)\n"
    )
    evals = [f"(f{index} {a} {b})", f"(g{index} {b})"]
    return src, evals, []


def fuzz_optimize_differential(
    count: int = 10,
    seed: int = 0,
    levels: Sequence[int] = (0, 1, 2, 3),
) -> Dict[str, Any]:
    """Generate deterministic random programs and compare O0..O3 behavior."""
    rng = random.Random(seed)
    cases: List[Dict[str, Any]] = []
    all_ok = True
    for i in range(count):
        src, evals, _ = _random_program(rng, i)
        rep = optimize_differential(src, evals=evals, levels=levels)
        rep["index"] = i
        cases.append(rep)
        if not rep.get("ok"):
            all_ok = False
    return {
        "tool": "atlispcc",
        "command": "optdiff --fuzz",
        "count": count,
        "seed": seed,
        "levels": list(levels),
        "ok": all_ok,
        "failures": [c for c in cases if not c.get("ok")],
        "cases": cases,
    }


def run_optdiff(
    source: str = "",
    evals: Optional[Sequence[str]] = None,
    levels: Sequence[int] = (0, 1, 2, 3),
    json_out: bool = False,
    report_path: str = "",
    fuzz: int = 0,
    seed: int = 0,
) -> int:
    if fuzz and fuzz > 0:
        report = fuzz_optimize_differential(fuzz, seed=seed, levels=levels)
    else:
        if not source:
            print("Error: optdiff needs a source file or --fuzz N")
            return 2
        report = optimize_differential(source, evals=evals, levels=levels)
    if report_path:
        with open(report_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2, ensure_ascii=False))
    if json_out:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        if fuzz:
            print(
                f"Optimizer fuzz: {report['count']} case(s), "
                f"{'OK' if report['ok'] else str(len(report['failures'])) + ' difference(s)'} "
                f"(seed={seed}, levels={','.join(str(x) for x in levels)})"
            )
            for fail in report["failures"][:4]:
                print(f"  case #{fail.get('index')}: differences={len(fail.get('differences', []))}")
                for d in fail.get("differences", [])[:2]:
                    print(f"    O{d['baseline']} vs O{d['level']}: {d['baseline_value']} != {d['level_value']}")
        else:
            print(f"Optimizer differential: {report['source']} -> " f"{'OK' if report['ok'] else 'DIFF'}")
            for level in levels:
                r = report["results"].get(str(level), {})
                if r.get("ok"):
                    vals = ", ".join(
                        f"{x.get('expr')} => {x.get('value') if x.get('ok') else 'ERROR: ' + str(x.get('error'))}"
                        for x in r.get("results", [])
                    )
                    print(f"  -O{level}: {vals or 'last=' + str(r.get('last_value'))}")
                else:
                    err = r.get("compile_error") or r.get("runtime_error") or "failed"
                    print(f"  -O{level}: ERROR: {err}")
    return 0 if report.get("ok") else 1
