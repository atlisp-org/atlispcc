"""往返冒烟测试 — `atlispcc roundtrip <lsp> [-O N]`。

compile → decompile → validate → recompile → compare 一键自检。

管线：
- ``cli``（默认，与 `atlispcc compile` 一致）：顶层表达式进入 seg1 模块代码，
  反编译器现已还原顶层表达式，适合验证真实产物（含混合文件/顶层 setq/princ）。
- ``bare``（保持兼容）：裸内存管线，顶层表达式留在 seg0，供旧测试/回归使用。
"""

import os
import shutil
import sys
import tempfile
import traceback
import pathlib
from typing import Optional, Tuple

ENCODE_POP = bytes([0x0A])


def _compile_to_fas(src: str, opt_level: int = 0):
    """裸内存管线编译 .lsp → (seg0, seg1, symtab)。参考 tests 的 compile_and_decompile。"""
    from compiler.parser import Parser
    from compiler.symbol_table import SymbolTable
    from compiler.codegen import CodeGenerator, BytecodeBuffer
    from compiler.resource_builder import ResourceBuilder
    from compiler.opt import optimize
    from compiler.ast_nodes import Defun

    parser = Parser(src)
    program = parser.parse()

    if opt_level:
        program = optimize(program, level=opt_level)

    symtab = SymbolTable()
    symtab.collect_symbols(program)

    codegen = CodeGenerator(symtab)
    all_bc = BytecodeBuffer()
    func_offsets = {}

    other_forms = [f for f in program.forms if not isinstance(f, Defun)]
    for form in other_forms:
        codegen._emit_expr(all_bc, form)
        all_bc.emit(ENCODE_POP)

    for form in program.forms:
        if isinstance(form, Defun):
            offset = len(all_bc.data)
            fb, _ = codegen.generate_function(form)
            func_offsets[form.name] = offset
            all_bc.emit(fb)

    for name, offset in func_offsets.items():
        symtab.add_func_ref(name, offset)

    all_bc.resolve()
    seg0 = bytes(all_bc.data)
    resource = ResourceBuilder(symtab)
    seg1 = resource.build(func_offsets)
    return seg0, seg1, symtab


def decompile_bytes(seg0, seg1, symtab) -> str:
    """写临时 .fas → 反编译回 Lisp 文本。"""
    from compiler.fas_writer import FasWriter
    from decompiler.fas4_decompiler import (
        Fas4Parser,
        Disassembler,
        ControlFlowAnalyzer,
        LispGenerator,
        is_compact_stub,
        use_short_subr,
    )

    fas_path = os.path.join(tempfile.mkdtemp(prefix="atlispcc_roundtrip_"), "roundtrip.fas")
    writer = FasWriter(symtab)
    writer.write(fas_path, seg0, seg1)

    try:
        decomp_parser = Fas4Parser()
        fas = decomp_parser.parse(fas_path)
        disasm = Disassembler(short_subr=use_short_subr(fas.bytecode, fas.nsyms, fas.function_catalog))
        instructions = disasm.disassemble(fas.bytecode, fas.nsyms)
        cfa = ControlFlowAnalyzer(instructions, fas.function_catalog)
        functions = cfa.find_functions()
        gen = LispGenerator(fas)
        return gen.generate(functions, fas_path)
    finally:
        shutil.rmtree(os.path.dirname(fas_path), ignore_errors=True)


def _compile_cli_fas(src: str, opt_level: int, workdir: str) -> str:
    """按 CLI compile 管线编译源码文本，返回生成的 .fas 路径。"""
    import contextlib
    import io

    from compiler.compile_cmd import cmd_compile

    src_path = os.path.join(workdir, "source.lsp")
    fas_path = os.path.join(workdir, "roundtrip.fas")
    with open(src_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(src)
    out_buf, err_buf = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            cmd_compile(src_path, fas_path, opt_level=opt_level, verify=True)
    except SystemExit as exc:
        log = (err_buf.getvalue() or out_buf.getvalue()).strip()
        raise ValueError(f"compile failed (exit {exc.code}): {log}") from None
    if not os.path.isfile(fas_path):
        raise ValueError("compile produced no output")
    return fas_path


def _decompile_fas_path(fas_path: str, workdir: str) -> str:
    from decompiler.fas4_decompiler import Fas4Decompiler

    out_path = os.path.join(workdir, "decompiled.lsp")
    return Fas4Decompiler().decompile(fas_path, out_path)


def roundtrip(src: str, opt_level: int = 0, pipeline: str = "bare") -> tuple:
    """完整往返链路。返回 (decompiled_lsp_text, compare_report, error_or_none)。"""
    from tools.compare_lsp import compare_texts

    try:
        if pipeline == "cli":
            workdir = tempfile.mkdtemp(prefix="atlispcc_roundtrip_cli_")
            try:
                fas_path = _compile_cli_fas(src, opt_level, workdir)
                decompiled = _decompile_fas_path(fas_path, workdir)
            finally:
                shutil.rmtree(workdir, ignore_errors=True)
        else:
            seg0, seg1, symtab = _compile_to_fas(src, opt_level=opt_level)
            decompiled = decompile_bytes(seg0, seg1, symtab)
    except Exception as e:  # noqa: BLE001
        return "", {"ok": False, "error": f"{type(e).__name__}: {e}"}, str(e)

    report = compare_texts(src, decompiled)
    return decompiled, report, None


def _recompile_ok(decompiled: str) -> Tuple[bool, str]:
    """验证反编译文本可再次通过 validate 与 CLI compile。"""
    from tools.validate import validate_file

    workdir = tempfile.mkdtemp(prefix="atlispcc_roundtrip_recompile_")
    try:
        dec_path = os.path.join(workdir, "decompiled.lsp")
        with open(dec_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(decompiled)
        try:
            validate_ok = validate_file(pathlib.Path(dec_path))
        except Exception as exc:  # noqa: BLE001
            return False, f"validate error: {exc}"
        if not validate_ok:
            return False, "decompiled source failed validate"
        try:
            _compile_cli_fas(decompiled, 0, workdir)
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)
        return True, ""
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _read_source(source: str) -> str:
    from core.fas_core import decode_source_text

    if os.path.exists(source):
        with open(source, "rb") as f:
            return decode_source_text(f.read())
    return source


def run_roundtrip(source: str, opt_level: int = 0, keep: bool = False, pipeline: str = "cli") -> int:
    """CLI 入口: 编译 → 反编译 → 校验 → 再编译 → 比对。返回 0 通过 / 1 存在差异。

    keep 为 True 时把 .fas 与反编译 .lsp 写到系统临时目录并打印路径。
    """
    from tools.validate import validate_file

    src = _read_source(source)
    decompiled, report, err = roundtrip(src, opt_level=opt_level, pipeline=pipeline)
    if err:
        print(f"Roundtrip error: {err}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        return 1

    validate_ok = True
    if os.path.exists(source):
        try:
            validate_ok = validate_file(pathlib.Path(source))
        except Exception as e:  # noqa: BLE001
            print(f"  validate error: {e}")
            validate_ok = False

    recompile_ok, recompile_err = _recompile_ok(decompiled)

    print(f"Roundtrip: {source} (pipeline={pipeline})")
    print("  compile → decompile: OK")
    print(f"  validate source:     {'OK' if validate_ok else 'FAIL'}")
    print(f"  decompiled → compile: {'OK' if recompile_ok else 'FAIL'}")
    if not recompile_ok and recompile_err:
        print(f"    {recompile_err}")
    print(
        f"  defuns:  {len(report['original_defuns'])} → {len(report['decompiled_defuns'])}"
        f"  (missing={len(report['missing_defuns'])}, extra={len(report['extra_defuns'])})"
    )
    print(
        f"  strings: {len(report['original_strings'])} → {len(report['decompiled_strings'])}"
        f"  (missing={len(report['missing_strings'])}, extra={len(report['extra_strings'])})"
    )
    for s in report["missing_strings"]:
        print(f"    missing string: {s!r}")
    for s in report["missing_defuns"]:
        print(f"    missing defun: {s}")

    ok = bool(report.get("ok") and validate_ok and recompile_ok)
    print(f"Result: {'PASS' if ok else 'FAIL'}")

    if keep:
        tmpdir = tempfile.mkdtemp(prefix="atlispcc_roundtrip_")
        fas_path = os.path.join(tmpdir, "roundtrip.fas")
        decomp_path = os.path.join(tmpdir, "decompiled.lsp")
        if pipeline == "cli":
            _compile_cli_fas(src, opt_level, tmpdir)
            # _compile_cli_fas 生成 roundtrip.fas；确保路径名为 roundtrip.fas
        else:
            from compiler.fas_writer import FasWriter

            seg0, seg1, symtab = _compile_to_fas(src, opt_level=opt_level)
            writer = FasWriter(symtab)
            writer.write(fas_path, seg0, seg1)
        with open(decomp_path, "w", encoding="utf-8") as f:
            f.write(decompiled)
        print(f"artifacts: {decomp_path}")
        print(f"           {fas_path}")
    return 0 if ok else 1


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="FAS4 往返冒烟测试")
    ap.add_argument("source", help=".lsp 源文件")
    ap.add_argument("-O", "--opt", type=int, default=0, choices=[0, 1, 2, 3])
    ap.add_argument(
        "--pipeline",
        choices=["cli", "bare"],
        default="cli",
        help="compile pipeline: cli (default) or bare in-memory",
    )
    ap.add_argument("--keep", action="store_true", help="保留中间 .fas 与反编译 .lsp")
    args = ap.parse_args()
    sys.exit(run_roundtrip(args.source, opt_level=args.opt, keep=args.keep, pipeline=args.pipeline))
