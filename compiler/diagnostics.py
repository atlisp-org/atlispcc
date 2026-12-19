"""静态诊断（供 ``atlispcc check`` 的 .lsp 检查使用）。

在语法验证之外，基于 AST 做保守的语义检查（全部为 warning 级，不阻断编译）：

- ``undefined function``：调用既非内建、也非本文件定义/包限定/动态调用的符号；
- ``too few/many arguments``：调用本文件已定义且非变参函数的实参数量不匹配；
- ``possibly unbound variable``：读取既非参数/局部变量/全局赋值/常量/内建的符号
  （跳过带 ``:``/``@`` 的命名空间符号和 ``T``/``nil``/``pi`` 等常量）。

本模块不抛异常；AST 无法解析时返回空列表。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

__all__ = ["static_diagnostics", "static_diagnostics_detailed", "format_diagnostic"]


_SPECIAL_FORMS = {
    "defun",
    "defun-q",
    "setq",
    "set",
    "quote",
    "function",
    "if",
    "progn",
    "cond",
    "while",
    "foreach",
    "repeat",
    "lambda",
    "let",
    "vlax-for",
    "and",
    "or",
    "defpackage",
    "in-package",
    "use-package",
}

# 常见 CAD/VLISP 函数补充（避免对标准 API 误报 undefined function）
_EXTRA_BUILTINS = {
    "alert",
    "vl-load-com",
    "vl-string-search",
    "vl-string-subst",
    "vl-string-trim",
    "vl-string-left-trim",
    "vl-string-right-trim",
    "vl-string->list",
    "vl-list->string",
    "vl-list-length",
    "vl-consp",
    "vl-numberp",
    "vl-stringp",
    "vl-filename-mktemp",
    "vl-file-delete",
    "vl-file-rename",
    "vl-file-copy",
    "vl-file-directory-p",
    "vl-file-size",
    "vl-directory-files",
    "vl-catch-all-apply",
    "vl-catch-all-error-p",
    "vl-catch-all-error-message",
    "vl-symbol-name",
    "vl-symbol-value",
    "vl-symbolp",
    "vl-prin1-to-string",
    "vl-princ-to-string",
    "vl-sort",
    "vl-sort-i",
    "vl-remove",
    "vl-remove-if",
    "vl-remove-if-not",
    "vl-every",
    "vl-some",
    "vl-position",
    "vl-member-if",
    "vl-member-if-not",
    "vlax-curve-getstartpoint",
    "vlax-curve-getendpoint",
    "vlax-curve-getclosestpointto",
    "vlax-curve-getdistatparam",
    "vlax-curve-getpointatdist",
    "load_dialog",
    "unload_dialog",
    "new_dialog",
    "start_dialog",
    "done_dialog",
    "action_tile",
    "get_tile",
    "set_tile",
    "mode_tile",
    "dimx_tile",
    "dimy_tile",
    "start_list",
    "add_list",
    "end_list",
    "initget",
    "entsel",
    "nentsel",
    "nentselp",
    "entget",
    "entmod",
    "entmake",
    "entmakex",
    "entdel",
    "entlast",
    "entnext",
    "entupd",
    "ssget",
    "ssadd",
    "ssdel",
    "sslength",
    "ssname",
    "sssetfirst",
    "getvar",
    "setvar",
    "getpoint",
    "getcorner",
    "getdist",
    "getreal",
    "getint",
    "getstring",
    "getkword",
    "getangle",
    "getfiled",
    "trans",
    "polar",
    "distance",
    "angle",
    "inters",
    "osnap",
    "redraw",
    "vport",
    "grread",
    "grtext",
    "grdraw",
    "grvecs",
    "menucmd",
    "regapp",
    "xdrx_*",
}

_CONSTANTS = {"t", "nil", "pi", "pause"}


def _walk_nodes(node, fn):
    if node is None:
        return
    fn(node)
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
        Symbol,
    )

    if isinstance(node, Call):
        for a in node.args:
            _walk_nodes(a, fn)
    elif isinstance(node, ListExpr):
        for it in node.items:
            _walk_nodes(it, fn)
        if node.dotted is not None:
            _walk_nodes(node.dotted, fn)
    elif isinstance(node, QuotedExpr):
        return  # 引号内是数据，不做变量/调用检查
    elif isinstance(node, Setq):
        for target, value in node.pairs:
            _walk_nodes(value, fn)
    elif isinstance(node, IfNode):
        _walk_nodes(node.cond, fn)
        _walk_nodes(node.then, fn)
        _walk_nodes(node.else_expr, fn)
    elif isinstance(node, WhileNode):
        _walk_nodes(node.cond, fn)
        for b in node.body:
            _walk_nodes(b, fn)
    elif isinstance(node, ForeachNode):
        _walk_nodes(node.list_expr, fn)
        for b in node.body:
            _walk_nodes(b, fn)
    elif isinstance(node, RepeatNode):
        _walk_nodes(node.count, fn)
        for b in node.body:
            _walk_nodes(b, fn)
    elif isinstance(node, Progn):
        for f in node.forms:
            _walk_nodes(f, fn)
    elif isinstance(node, Cond):
        for clause in node.clauses:
            for c in clause:
                _walk_nodes(c, fn)
    elif isinstance(node, LambdaNode):
        for b in node.body:
            _walk_nodes(b, fn)
    elif isinstance(node, Defun):
        for b in node.body:
            _walk_nodes(b, fn)


def _node_span(node: Any) -> Tuple[int, int, int, int]:
    line = int(getattr(node, "_line", 1) or 1)
    col = int(getattr(node, "_col", 1) or 1)
    end_line = int(getattr(node, "_end_line", line) or line)
    end_col = int(getattr(node, "_end_col", col) or col)
    return line, col, end_line, end_col


def format_diagnostic(detail: Dict[str, Any]) -> str:
    msg = str(detail.get("message", ""))
    line = detail.get("line")
    col = detail.get("column")
    if line:
        return f"{msg} (line {line}, col {col or 1})"
    return msg


def static_diagnostics_detailed(text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """返回 ``(error_details, warning_details)``，每项含消息/代码/行列范围。"""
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
        Symbol,
        Integer,
        Real,
        WhileNode,
    )

    try:
        from compiler.parser import Parser

        program = Parser(text).parse()
    except Exception:  # noqa: BLE001 - validation handles syntax errors
        return [], []

    from compiler.symbol_table import BUILTIN_FUNCTIONS

    builtins = {str(name).lower() for name in BUILTIN_FUNCTIONS} | {
        name.lower() for name in _EXTRA_BUILTINS if "*" not in name
    }
    builtins |= {name.lower() for name in _SPECIAL_FORMS}

    # 函数定义表
    defuns: Dict[str, Defun] = {}
    duplicate_defuns: List[Defun] = []

    def _collect_defuns(node) -> None:
        if node is None:
            return
        if isinstance(node, Defun):
            key = node.name.lower()
            if key in defuns:
                duplicate_defuns.append(node)
            else:
                defuns[key] = node
            for b in node.body:
                _collect_defuns(b)
        elif isinstance(node, Progn):
            for f in node.forms:
                _collect_defuns(f)
        elif isinstance(node, IfNode):
            _collect_defuns(node.cond)
            _collect_defuns(node.then)
            _collect_defuns(node.else_expr)
        elif isinstance(node, WhileNode):
            for b in node.body:
                _collect_defuns(b)
        elif isinstance(node, ForeachNode):
            for b in node.body:
                _collect_defuns(b)
        elif isinstance(node, RepeatNode):
            for b in node.body:
                _collect_defuns(b)
        elif isinstance(node, Cond):
            for cl in node.clauses:
                for c in cl:
                    _collect_defuns(c)
        elif isinstance(node, ListExpr):
            for it in node.items:
                _collect_defuns(it)
        elif isinstance(node, LambdaNode):
            for b in node.body:
                _collect_defuns(b)

    for form in program.forms:
        _collect_defuns(form)

    # 全局赋值收集：setq/set/foreach 变量（保守地视为可能已绑定）
    globals_set: Set[str] = set(["t", "nil", "pi", "pause"])

    def _collect_globals(node) -> None:
        if node is None:
            return
        if isinstance(node, Setq):
            for tgt, _val in node.pairs:
                if isinstance(tgt, Symbol):
                    globals_set.add(str(tgt.name).lower())
            for _tgt, val in node.pairs:
                _collect_globals(val)
        elif isinstance(node, Call):
            if node.name.lower() == "set" and node.args:
                first = node.args[0]
                if isinstance(first, QuotedExpr) and isinstance(first.expr, Symbol):
                    globals_set.add(first.expr.name.lower())
            for a in node.args:
                _collect_globals(a)
        elif isinstance(node, Defun):
            for b in node.body:
                _collect_globals(b)
        elif isinstance(node, ForeachNode):
            if isinstance(node.var, Symbol):
                globals_set.add(node.var.name.lower())
            _collect_globals(node.list_expr)
            for b in node.body:
                _collect_globals(b)
        elif isinstance(node, (IfNode,)):
            _collect_globals(node.cond)
            _collect_globals(node.then)
            _collect_globals(node.else_expr)
        elif isinstance(node, WhileNode):
            _collect_globals(node.cond)
            for b in node.body:
                _collect_globals(b)
        elif isinstance(node, RepeatNode):
            _collect_globals(node.count)
            for b in node.body:
                _collect_globals(b)
        elif isinstance(node, Progn):
            for f in node.forms:
                _collect_globals(f)
        elif isinstance(node, Cond):
            for cl in node.clauses:
                for c in cl:
                    _collect_globals(c)
        elif isinstance(node, ListExpr):
            for it in node.items:
                _collect_globals(it)
        elif isinstance(node, LambdaNode):
            for b in node.body:
                _collect_globals(b)

    for form in program.forms:
        _collect_globals(form)

    warnings: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, int, int]] = set()

    def warn(msg: str, node: Any = None, code: str = "diagnostic", severity: str = "warning") -> None:
        line, col, end_line, end_col = _node_span(node)
        key = (msg, line, col)
        if key in seen:
            return
        seen.add(key)
        warnings.append(
            {
                "message": msg,
                "code": code,
                "severity": severity,
                "line": line,
                "column": col,
                "end_line": end_line,
                "end_column": end_col,
            }
        )

    for dup in duplicate_defuns:
        warn(f"duplicate definition: {dup.name}", dup, code="duplicate-definition")

    # 未使用的局部变量（声明在 defun 的 / 之后但在函数体中从未出现）
    def _collect_symbols(node: Any, acc: Set[str]) -> None:
        if node is None:
            return
        if isinstance(node, Symbol):
            acc.add(str(node.name).lower())
            return
        if isinstance(node, QuotedExpr):
            return
        if isinstance(node, (Integer, Real, String)):
            return
        if isinstance(node, Call):
            # count symbols in arguments and head as used names
            acc.add(str(node.name).lower())
            for a in node.args:
                _collect_symbols(a, acc)
            return
        if isinstance(node, ListExpr):
            for it in node.items:
                _collect_symbols(it, acc)
            return
        if isinstance(node, Setq):
            for tgt, val in node.pairs:
                _collect_symbols(tgt, acc)
                _collect_symbols(val, acc)
            return
        if isinstance(node, IfNode):
            _collect_symbols(node.cond, acc)
            _collect_symbols(node.then, acc)
            _collect_symbols(node.else_expr, acc)
            return
        if isinstance(node, WhileNode):
            _collect_symbols(node.cond, acc)
            for b in node.body:
                _collect_symbols(b, acc)
            return
        if isinstance(node, ForeachNode):
            _collect_symbols(node.var, acc)
            _collect_symbols(node.list_expr, acc)
            for b in node.body:
                _collect_symbols(b, acc)
            return
        if isinstance(node, RepeatNode):
            _collect_symbols(node.count, acc)
            for b in node.body:
                _collect_symbols(b, acc)
            return
        if isinstance(node, Progn):
            for f in node.forms:
                _collect_symbols(f, acc)
            return
        if isinstance(node, Cond):
            for cl in node.clauses:
                for c in cl:
                    _collect_symbols(c, acc)
            return
        if isinstance(node, LambdaNode):
            for b in node.body:
                _collect_symbols(b, acc)
            return
        if isinstance(node, Defun):
            for b in node.body:
                _collect_symbols(b, acc)
            return

    for df in defuns.values():
        used: Set[str] = set()
        for stmt in df.body:
            _collect_symbols(stmt, used)
        for local in df.locals:
            if str(local).lower() not in used:
                warn(f"unused variable: {local}", df, code="unused-variable")

    def is_namespaced(name: str) -> bool:
        return ":" in name or "@" in name

    def check_call(call: Call, bound: Set[str]) -> None:
        fname = str(call.name).lower()
        if fname in defuns:
            df = defuns[fname]
            min_arg = len(df.args) + (0 if df.optional else 0)
            # 必填参数数量：defun 的 args 含必填；optional 另计
            required = len(df.args)
            has_rest = df.rest is not None
            total = required + len(df.optional)
            argc = len(call.args)
            if not has_rest and argc > total:
                warn(
                    f"too many arguments for {call.name}: expected at most {total}, got {argc}",
                    call,
                    code="too-many-arguments",
                )
            elif argc < required:
                warn(
                    f"too few arguments for {call.name}: expected at least {required}, got {argc}",
                    call,
                    code="too-few-arguments",
                )
        elif (
            fname not in builtins
            and not fname.startswith("c:")
            and not is_namespaced(str(call.name))
            and not str(call.name).startswith("&")
        ):
            warn(f"undefined function: {call.name}", call, code="undefined-function")
        if fname in ("quit", "exit", "startapp", "vl-file-delete", "vl-file-copy", "vl-file-rename"):
            warn(f"dangerous function call: {call.name}", call, code="dangerous-call")
        if fname in ("command", "command-s", "vl-cmdf", "vl-cmd-s") and call.args:
            first = call.args[0]
            if isinstance(first, String):
                cmd = str(first.value).strip().lower().lstrip("_.")
                if cmd in (
                    "shell",
                    "s",
                    "dos",
                    "del",
                    "erase",
                    "rename",
                    "ren",
                    "copy",
                    "xcopy",
                    "mkdir",
                    "md",
                    "rmdir",
                    "rd",
                    "type",
                    "vbastmt",
                    "vbaman",
                    "script",
                ):
                    warn(f"dangerous command call: {first.value}", call, code="dangerous-command")
        for a in call.args:
            check_expr(a, bound)

    def check_expr(node, bound: Set[str]) -> None:
        if node is None:
            return
        if isinstance(node, Symbol):
            name = str(node.name)
            low = name.lower()
            if low in _CONSTANTS or is_namespaced(name) or name.startswith("&"):
                return
            if low in builtins and low not in bound:
                # 单独出现的内建名通常是函数对象/变量引用，保守跳过
                return
            if low not in bound and low not in globals_set and low not in defuns:
                warn(f"possibly unbound variable: {name}", node, code="possibly-unbound-variable")
            return
        if isinstance(node, (Integer, Real, String)):
            return
        if isinstance(node, QuotedExpr):
            return
        if isinstance(node, Call):
            check_call(node, bound)
            return
        if isinstance(node, Setq):
            for tgt, val in node.pairs:
                check_expr(val, bound)
            return
        if isinstance(node, IfNode):
            check_expr(node.cond, bound)
            check_expr(node.then, bound)
            check_expr(node.else_expr, bound)
            return
        if isinstance(node, WhileNode):
            check_expr(node.cond, bound)
            for b in node.body:
                check_expr(b, bound)
            return
        if isinstance(node, ForeachNode):
            check_expr(node.list_expr, bound)
            inner = set(bound)
            if isinstance(node.var, Symbol):
                inner.add(node.var.name.lower())
            for b in node.body:
                check_expr(b, inner)
            return
        if isinstance(node, RepeatNode):
            check_expr(node.count, bound)
            for b in node.body:
                check_expr(b, bound)
            return
        if isinstance(node, Progn):
            for f in node.forms:
                check_expr(f, bound)
            return
        if isinstance(node, Cond):
            for cl in node.clauses:
                for c in cl:
                    check_expr(c, bound)
            return
        if isinstance(node, LambdaNode):
            inner = set(bound) | {str(a).lower() for a in node.args}
            for b in node.body:
                check_expr(b, inner)
            return
        if isinstance(node, Defun):
            # 嵌套 defun 作用域
            nested_bound = set(globals_set)
            nested_bound |= {str(a).lower() for a in node.args}
            nested_bound |= {str(a).lower() for a in node.optional}
            if node.rest:
                nested_bound.add(str(node.rest).lower())
            nested_bound |= {str(a).lower() for a in node.locals}
            for b in node.body:
                check_expr(b, nested_bound)
            return
        if isinstance(node, ListExpr):
            if node.items:
                check_expr(node.items[0], bound)
                for it in node.items[1:]:
                    check_expr(it, bound)
            if node.dotted is not None:
                check_expr(node.dotted, bound)
            return

    # 顶层检查
    top_bound = set(globals_set) | set(defuns)
    for form in program.forms:
        if isinstance(form, Defun):
            inner = set(globals_set) | set(defuns)
            inner |= {str(a).lower() for a in form.args}
            inner |= {str(a).lower() for a in form.optional}
            if form.rest:
                inner.add(str(form.rest).lower())
            inner |= {str(a).lower() for a in form.locals}
            for stmt in form.body:
                # 函数体返回值即使为符号也检查
                check_expr(stmt, inner)
        else:
            check_expr(form, top_bound)
    return [], warnings


def static_diagnostics(text: str) -> Tuple[List[str], List[str]]:
    """返回 ``(errors, warnings)``；纯 warning 级静态语义诊断。"""
    errors, details = static_diagnostics_detailed(text)
    return errors, [format_diagnostic(d) for d in details]  # type: ignore[return-value]
