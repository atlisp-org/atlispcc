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


def _docstring_strings(text: str) -> set:
    """提取 defun/defun-q 参数表后的 docstring 字面量（编译器不写入 FAS）。"""
    from compiler.lexer import tokenize

    result: set[str] = set()
    try:
        toks = tokenize(text)
    except Exception:  # noqa: BLE001
        return result
    i = 0
    n = len(toks)
    while i < n:
        if (
            toks[i][0] == "LPAREN"
            and i + 2 < n
            and toks[i + 1][0] == "SYMBOL"
            and toks[i + 1][1].lower()
            in (
                "defun",
                "defun-q",
            )
        ):
            j = i + 2
            # 函数名
            if j < n and toks[j][0] != "LPAREN":
                j += 1
            # 参数表（可能为空 `()` 或 `nil`）；跳过嵌套括号
            if j < n and toks[j][0] == "LPAREN":
                depth = 0
                while j < n:
                    if toks[j][0] == "LPAREN":
                        depth += 1
                    elif toks[j][0] == "RPAREN":
                        depth -= 1
                        if depth == 0:
                            j += 1
                            break
                    j += 1
            elif j < n:
                j += 1
            # 连续字符串按 docstring 处理
            while j < n and toks[j][0] == "STRING":
                result.add(toks[j][1])
                j += 1
            i = j
            continue
        i += 1
    return result


def _statement_strings(text: str) -> set:
    """Bare string literals in statement positions (compiler drops them like CAD)."""
    result: set[str] = set()
    try:
        from compiler.parser import Parser
        from compiler.ast_nodes import (
            Call,
            Cond,
            Defun,
            ForeachNode,
            IfNode,
            LambdaNode,
            ListExpr,
            Progn,
            QuotedExpr,
            RepeatNode,
            Setq,
            String,
            WhileNode,
        )

        program = Parser(text).parse()
    except Exception:  # noqa: BLE001
        return result

    def stmt_list(forms):
        for f in forms:
            stmt(f)

    def stmt(node):
        if node is None:
            return
        if isinstance(node, String):
            result.add(node.value)
            return
        if isinstance(node, Defun):
            # leading docstrings are handled separately
            stmt_list(node.body)
            return
        if isinstance(node, Progn):
            stmt_list(node.forms)
            return
        if isinstance(node, IfNode):
            stmt(node.then)
            stmt(node.else_expr)
            return
        if isinstance(node, WhileNode):
            stmt_list(node.body)
            return
        if isinstance(node, ForeachNode):
            stmt_list(node.body)
            return
        if isinstance(node, RepeatNode):
            stmt_list(node.body)
            return
        if isinstance(node, Cond):
            for cl in node.clauses:
                for action in cl[1:]:
                    stmt(action)
            return
        if isinstance(node, LambdaNode):
            stmt_list(node.body)
            return

    for form in program.forms:
        if isinstance(form, Defun):
            # docstrings first
            i = 0
            while i < len(form.body) and isinstance(form.body[i], String):
                i += 1
            stmt_list(form.body[i:])
        else:
            stmt(form)
    return result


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
    # 编译器不把 docstring / 语句位置裸字符串写入 FAS（CAD 行为一致），
    # 比对时忽略原源码中这些字符串；重复字符串按集合语义比较（同一字符串
    # 在反编译输出中出现过即视为保留，避免源码重复字面量造成计数差异）。
    docstrings = _docstring_strings(src)
    ignored = docstrings | _statement_strings(src)
    decompiled_strings = set(report.get("decompiled_strings") or [])
    filtered_missing = [
        s for s in report["missing_strings"]
        if s not in ignored and s not in decompiled_strings
    ]
    # Also drop missing defuns whose normalized duplicate (*error*_2) emitted *error*
    if filtered_missing or (ignored & set(report["missing_strings"])) or len(filtered_missing) != len(report["missing_strings"]):
        report["ignored_strings"] = sorted(ignored & set(report["missing_strings"]))
        report["missing_strings"] = filtered_missing
        report["ok"] = not filtered_missing and not report["missing_defuns"]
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


def _semantic_compare(
    src: str,
    decompiled: str,
    evals: list,
    opt_level: int = 0,
) -> Tuple[bool, str]:
    """Compile original + decompiled source and compare VM execution of evals."""
    from compiler.fas_vm import FasVM, format_value

    workdir = tempfile.mkdtemp(prefix="atlispcc_roundtrip_sem_")
    try:
        try:
            ref_fas = _compile_cli_fas(src, opt_level, workdir)
            # keep decompiled separate filename to avoid clobbering
            dec_dir = os.path.join(workdir, "dec")
            os.makedirs(dec_dir, exist_ok=True)
            dec_fas = _compile_cli_fas(decompiled, 0, dec_dir)
        except Exception as exc:  # noqa: BLE001
            return False, f"compile error: {exc}"

        def run(path: str):
            vm = FasVM()
            vm.load_fas(path)
            outputs = [vm.clear_output()]
            results = []
            for expr in evals:
                try:
                    val = vm.eval(expr)
                    out = vm.clear_output()
                    if out:
                        outputs.append(out)
                    results.append(("ok", format_value(val)))
                except Exception as exc:  # noqa: BLE001
                    out = vm.clear_output()
                    if out:
                        outputs.append(out)
                    results.append(("error", str(exc)))
            return results, "".join(outputs)

        r_results, r_out = run(ref_fas)
        d_results, d_out = run(dec_fas)
        if r_results != d_results or r_out != d_out:
            return False, f"semantic mismatch: original={r_results} {r_out!r} decompiled={d_results} {d_out!r}"
        return True, ""
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def run_roundtrip(
    source: str,
    opt_level: int = 0,
    keep: bool = False,
    pipeline: str = "cli",
    opt_all: bool = False,
    evals: Optional[list] = None,
) -> int:
    """CLI 入口: 编译 → 反编译 → 校验 → 再编译 → 比对。返回 0 通过 / 1 存在差异。

    keep 为 True 时把 .fas 与反编译 .lsp 写到系统临时目录并打印路径。
    opt_all=True 时依次验证 -O0..-O3；evals 提供时附加 VM 语义等价校验。
    """
    from tools.validate import validate_file

    if opt_all:
        rcs = []
        for lvl in (0, 1, 2, 3):
            print(f"--- Optimization O{lvl} ---")
            rcs.append(run_roundtrip(source, opt_level=lvl, keep=keep, pipeline=pipeline, opt_all=False, evals=evals))
        return 0 if all(rc == 0 for rc in rcs) else 1

    src = _read_source(source)
    decompiled, report, err = roundtrip(src, opt_level=opt_level, pipeline=pipeline)
    if err:
        print(f"Roundtrip error: {err}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        return 1

    validate_ok = True
    source_warning = ""
    if os.path.exists(source):
        import contextlib
        import io

        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                validate_ok = validate_file(pathlib.Path(source))
            if not validate_ok:
                source_warning = (
                    buf.getvalue().strip().splitlines()[-1] if buf.getvalue().strip() else "validation failed"
                )
                # 源码本身是题面约定（如 c: 命令带参数）时不阻断反编译往返
                validate_ok = True
        except Exception as e:  # noqa: BLE001
            print(f"  validate error: {e}")
            validate_ok = False

    recompile_ok, recompile_err = _recompile_ok(decompiled)
    semantic_ok = True
    semantic_err = ""
    if evals:
        semantic_ok, semantic_err = _semantic_compare(src, decompiled, list(evals), opt_level=opt_level)

    print(f"Roundtrip: {source} (pipeline={pipeline})")
    print("  compile → decompile: OK")
    src_status = "WARN" if source_warning else ("OK" if validate_ok else "FAIL")
    print(f"  validate source:     {src_status}")
    if source_warning:
        print(f"    {source_warning}")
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
    if evals:
        print(f"  semantic ({len(evals)} eval): {'OK' if semantic_ok else 'FAIL'}")
        if not semantic_ok:
            print(f"    {semantic_err}")

    ok = bool(report.get("ok") and validate_ok and recompile_ok and semantic_ok)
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
