"""编译 listing：字节码偏移 → 函数/源码位置映射（``atlispcc compile --listing``）。

输出 JSON 或文本均可：每行包含函数名、源码行号、seg0 偏移/大小与反汇编指令。
用于 CAD 加载报错（如 ``Xsubr(L) 指令 (偏移代码) 错误: N``）时把字节码偏移
对应回源函数与指令。
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

__all__ = ["build_listing", "write_listing"]


def _source_defun_lines(text: str) -> Dict[str, List[int]]:
    """近似定位每个 defun 的源码行号（支持重复名，保留顺序）。"""
    result: Dict[str, List[int]] = {}
    pattern = re.compile(r"\(\s*defun(?:-q)?\s+([^\s()]+)", re.IGNORECASE)
    for match in pattern.finditer(text):
        name = match.group(1).upper()
        line = text.count("\n", 0, match.start()) + 1
        result.setdefault(name, []).append(line)
    return result


def _offset_from_line_col(text: str, line: int, col: int) -> int:
    """Convert 1-based line/column to a character offset (best effort)."""
    cur_line = 1
    idx = 0
    while cur_line < line and idx < len(text):
        if text[idx] == "\n":
            cur_line += 1
        idx += 1
    return min(len(text), idx + max(0, col - 1))


def _span_text(text: str, line: int, col: int, end_line: int, end_col: int) -> str:
    try:
        a = _offset_from_line_col(text, line, col)
        b = _offset_from_line_col(text, end_line, end_col)
        if b > a:
            frag = text[a:b]
            return frag if len(frag) <= 240 else frag[:237] + "..."
    except Exception:
        pass
    return ""


def _top_level_lines(text: str) -> List[Dict[str, Any]]:
    """扫描顶层形式的位置与源码片段（轻量，不构建完整 AST）。"""
    forms: List[Dict[str, Any]] = []
    depth = 0
    i = 0
    n = len(text)
    in_string = False
    in_comment = False
    start_line: Optional[int] = None
    start_col: Optional[int] = None
    line = 1
    col = 1
    while i < n:
        ch = text[i]
        if ch == "\n":
            line += 1
            col = 1
            in_comment = False
            i += 1
            continue
        if in_comment:
            i += 1
            col += 1
            continue
        if in_string:
            if ch == "\\" and i + 1 < n:
                if text[i + 1] == "\n":
                    line += 1
                    col = 1
                else:
                    col += 2
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            col += 1
            continue
        if ch == ";":
            in_comment = True
            i += 1
            col += 1
            continue
        if ch == '"':
            in_string = True
            i += 1
            col += 1
            continue
        if ch == "(":
            if depth == 0:
                start_line = line
                start_col = col
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
            if depth == 0 and start_line is not None:
                forms.append(
                    {
                        "line": start_line,
                        "column": start_col or 1,
                        "end_line": line,
                        "end_column": col + 1,
                        "text": _span_text(text, start_line, start_col or 1, line, col + 1),
                    }
                )
                start_line = None
                start_col = None
        i += 1
        col += 1
    return forms


def _walk_ast_expressions(node: Any, out: List[Any]) -> None:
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
        WhileNode,
    )

    if node is None or isinstance(node, QuotedExpr):
        return
    if isinstance(node, Defun):
        for b in node.body:
            _walk_ast_expressions(b, out)
        return
    out.append(node)
    if isinstance(node, Call):
        for a in node.args:
            _walk_ast_expressions(a, out)
    elif isinstance(node, ListExpr):
        for it in node.items:
            _walk_ast_expressions(it, out)
    elif isinstance(node, Setq):
        for tgt, val in node.pairs:
            _walk_ast_expressions(tgt, out)
            _walk_ast_expressions(val, out)
    elif isinstance(node, IfNode):
        _walk_ast_expressions(node.cond, out)
        _walk_ast_expressions(node.then, out)
        _walk_ast_expressions(node.else_expr, out)
    elif isinstance(node, WhileNode):
        _walk_ast_expressions(node.cond, out)
        for b in node.body:
            _walk_ast_expressions(b, out)
    elif isinstance(node, ForeachNode):
        _walk_ast_expressions(node.var, out)
        _walk_ast_expressions(node.list_expr, out)
        for b in node.body:
            _walk_ast_expressions(b, out)
    elif isinstance(node, RepeatNode):
        _walk_ast_expressions(node.count, out)
        for b in node.body:
            _walk_ast_expressions(b, out)
    elif isinstance(node, Progn):
        for f in node.forms:
            _walk_ast_expressions(f, out)
    elif isinstance(node, Cond):
        for cl in node.clauses:
            for c in cl:
                _walk_ast_expressions(c, out)
    elif isinstance(node, LambdaNode):
        for b in node.body:
            _walk_ast_expressions(b, out)


def _collect_source_defuns(source_text: str) -> Dict[str, List[Dict[str, Any]]]:
    result: Dict[str, List[Dict[str, Any]]] = {}
    try:
        from compiler.parser import Parser
        from compiler.ast_nodes import Call

        program = Parser(source_text).parse()
    except Exception:
        return result
    for form in program.forms:
        from compiler.ast_nodes import Defun

        if not isinstance(form, Defun):
            continue
        exprs: List[Any] = []
        _walk_ast_expressions(form, exprs)
        items: List[Dict[str, Any]] = []
        for node in exprs:
            line = getattr(node, "_line", None)
            if not line:
                continue
            col = getattr(node, "_col", 1)
            eline = getattr(node, "_end_line", line)
            ecol = getattr(node, "_end_col", col)
            name = getattr(node, "name", None)
            if name is None and hasattr(node, "value") and type(node).__name__ == "Symbol":
                name = node.value
            items.append(
                {
                    "kind": type(node).__name__,
                    "name": str(name) if name is not None else None,
                    "line": int(line),
                    "column": int(col),
                    "end_line": int(eline),
                    "end_column": int(ecol),
                    "text": _span_text(source_text, int(line), int(col), int(eline), int(ecol)),
                    "_is_call": isinstance(node, Call),
                }
            )
        result.setdefault(form.name.upper(), []).append(
            {
                "line": getattr(form, "_line", None),
                "column": getattr(form, "_col", 1),
                "end_line": getattr(form, "_end_line", None),
                "end_column": getattr(form, "_end_col", 1),
                "expressions": items,
            }
        )
    return result

def build_listing(source_text: str, fas_path: str) -> Dict[str, Any]:
    from decompiler.fas4_decompiler import (
        ControlFlowAnalyzer,
        Disassembler,
        Fas4Parser,
        extract_stub_function_names,
        use_short_subr,
    )

    fas = Fas4Parser().parse(fas_path)
    short = use_short_subr(fas.bytecode, fas.nsyms, fas.function_catalog, len(fas.symbol_slots))
    dis = Disassembler(short_subr=short)
    instructions = dis.disassemble(fas.bytecode, fas.nsyms, sym_count=len(fas.symbol_slots) or None)
    func_names = extract_stub_function_names(fas)
    cfa = ControlFlowAnalyzer(instructions, fas.function_catalog, function_names=func_names)
    functions = cfa.find_functions()
    source_lines = _source_defun_lines(source_text)
    source_defuns = _collect_source_defuns(source_text)
    used_lines: Dict[str, int] = {}

    funcs: List[Dict[str, Any]] = []
    for fd in functions:
        insts = fd.instructions
        if insts:
            offset = insts[0].offset
            end = insts[-1].offset + insts[-1].size
        else:
            offset, end = 0, 0
        name = fd.name or ""
        line: Optional[int] = None
        col: Optional[int] = None
        end_line: Optional[int] = None
        lines = source_lines.get(name.upper()) if name else None
        src_info: Optional[Dict[str, Any]] = None
        if lines:
            idx = used_lines.get(name.upper(), 0)
            line = lines[idx] if idx < len(lines) else lines[-1]
            used_lines[name.upper()] = idx + 1
        name_entries = source_defuns.get(name.upper()) if name else None
        if name_entries:
            use_i = min(len(name_entries) - 1, used_lines.get(name.upper(), 1) - 1)
            src_info = name_entries[max(0, use_i)]
            if src_info.get("line"):
                line = int(src_info["line"])
                col = int(src_info.get("column") or 1)
                end_line = int(src_info.get("end_line") or line)
        # expression -> bytecode offset map (approximate: call sites are
        # consumed sequentially; other nodes interpolate across all offsets)
        inst_offsets = [inst.offset for inst in insts] or [offset]
        call_offsets = [inst.offset for inst in insts if inst.op_name in ("USUBR", "FUNC", "EVAL")] or inst_offsets
        expr_out: List[Dict[str, Any]] = []
        if src_info:
            call_i = 0
            for ei, ex in enumerate(src_info.get("expressions") or []):
                if ex.get("_is_call"):
                    mapped = call_offsets[min(call_i, len(call_offsets) - 1)]
                    call_i += 1
                else:
                    pos_i = int(ei * len(inst_offsets) / max(1, len(src_info.get("expressions") or [])))
                    mapped = inst_offsets[min(len(inst_offsets) - 1, pos_i)]
                expr_out.append(
                    {
                        "kind": ex.get("kind"),
                        "name": ex.get("name"),
                        "source_line": ex.get("line"),
                        "source_column": ex.get("column"),
                        "source_end_line": ex.get("end_line"),
                        "source_end_column": ex.get("end_column"),
                        "offset": mapped,
                        "bytecode_offset": mapped,
                        "text": ex.get("text", ""),
                    }
                )
        funcs.append(
            {
                "name": name,
                "source_line": line,
                "source_column": col,
                "source_end_line": end_line,
                "offset": offset,
                "size": max(0, end - offset),
                "expressions": expr_out,
                "instructions": [
                    {
                        "offset": inst.offset,
                        "op": inst.op_name,
                        "operands": inst.operands,
                        "size": inst.size,
                    }
                    for inst in insts
                ],
            }
        )
    # 顶层形式（源码行）+ 模块代码指令
    top_forms = _top_level_lines(source_text)
    try:
        from decompiler.fas4_decompiler import LispGenerator

        gen = LispGenerator(fas)
        mi = gen._analyze_module_code() or {}
        minsts = [i for i in (mi.get("instructions") or []) if i.op_name != "NOP"]
        for ti, form in enumerate(top_forms):
            if minsts:
                off = minsts[min(ti * len(minsts) // max(1, len(top_forms)), len(minsts) - 1)].offset
                form["offset"] = off
                form["bytecode_offset"] = off
        if minsts:
            module_instructions = [
                {
                    "offset": inst.offset,
                    "op": inst.op_name,
                    "operands": inst.operands,
                    "size": inst.size,
                }
                for inst in minsts
            ]
        else:
            module_instructions = []
    except Exception:
        module_instructions = []
    return {
        "tool": "atlispcc",
        "command": "compile --listing",
        "fas": os.path.basename(fas_path),
        "nsyms": fas.nsyms,
        "seg0_size": len(fas.bytecode),
        "seg1_size": len(fas.sec2_data),
        "functions": funcs,
        "top_level_forms": top_forms,
        "module_instructions": module_instructions,
    }


def render_listing_text(listing: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append(f"; atlispcc listing: {listing['fas']}")
    lines.append(
        f"; nsyms={listing['nsyms']} seg0={listing['seg0_size']} seg1={listing['seg1_size']} "
        f"functions={len(listing['functions'])}"
    )
    for fd in listing["functions"]:
        line_info = f" source_line={fd['source_line']}" if fd.get("source_line") else ""
        lines.append(f"\n; --- function {fd['name']} @0x{fd['offset']:04x} size={fd['size']}{line_info} ---")
        for inst in fd["instructions"]:
            ops = " ".join(str(x) for x in inst.get("operands", []))
            lines.append(f"  {inst['offset']:04x}: {inst['op']:<16} {ops}".rstrip())
    return "\n".join(lines) + "\n"


def write_listing(source_text: str, fas_path: str, output_path: str) -> str:
    """生成 listing；``output_path == '-'`` 写入 stdout，``.json`` 写 JSON。"""
    listing = build_listing(source_text, fas_path)
    if output_path == "-":
        print(render_listing_text(listing), end="")
        return "-"
    os.makedirs(os.path.dirname(os.path.abspath(output_path)) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as handle:
        if output_path.lower().endswith(".json"):
            handle.write(json.dumps(listing, indent=2, ensure_ascii=False))
        else:
            handle.write(render_listing_text(listing))
    return output_path
