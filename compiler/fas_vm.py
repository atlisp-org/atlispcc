"""Direct FAS4 bytecode virtual machine.

This module executes compiled ``.fas`` / ``.zelx`` artifacts without going
through the decompiler.  It is intentionally self contained: the bytecode
instruction stream and the resource gvar tables are decoded with the same
helpers used by the disassembler/decompiler, then interpreted by a stack machine
with AutoLISP dynamic binding and a compact builtin library.

It is used by ``atlispcc run`` / ``atlispcc test`` for ``.fas`` inputs,
``atlispcc vm`` (source-vs-FAS differential execution) and the optimization
differential checker (``atlispcc optdiff``).
"""

from __future__ import annotations

import io
import math
import os
import re
import struct
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple


class FasVMError(Exception):
    """Runtime error raised while executing FAS bytecode."""


# ---------------------------------------------------------------------------
# Runtime values
# ---------------------------------------------------------------------------


class LSymbol:
    """AutoLISP symbol value (case-insensitive equality)."""

    __slots__ = ("name",)

    def __init__(self, name: str):
        self.name = str(name)

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"LSymbol({self.name!r})"

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, LSymbol):
            return self.name.upper() == other.name.upper()
        if isinstance(other, str):
            return self.name.upper() == other.upper()
        return False

    def __hash__(self) -> int:
        return hash(self.name.upper())


@dataclass
class Cons:
    """Dotted pair / cons cell (proper lists are represented as Python lists)."""

    car: Any
    cdr: Any


@dataclass
class FunctionValue:
    """A function object stored in a gvar slot or global variable."""

    name: str = ""
    offset: Optional[int] = None
    info: Optional["FuncInfo"] = None
    closure: Optional["UserClosure"] = None


@dataclass
class UserClosure:
    """Quoted lambda data interpreted by apply/mapcar/eval."""

    params: List[str]
    body: List[Any]
    env: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CatchError:
    message: str

    def __str__(self) -> str:
        return self.message


@dataclass
class FuncInfo:
    name: str
    fd: Any
    offset: int


def is_nil(value: Any) -> bool:
    return value is None or value == [] if isinstance(value, list) else value is None


def truthy(value: Any) -> bool:
    return not (value is None or (isinstance(value, list) and len(value) == 0))


def is_number(value: Any) -> bool:
    return type(value) in (int, float)


def _i32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value >= 0x80000000 else value


def list_to_py(value: Any) -> List[Any]:
    """Convert a proper list / nil to a Python list."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, Cons):
        out: List[Any] = []
        cur: Any = value
        while isinstance(cur, Cons):
            out.append(cur.car)
            cur = cur.cdr
        if cur is not None:
            out.append(cur)
        return out
    raise FasVMError(f"not a list: {format_value(value)}")


def make_list(items: Sequence[Any]) -> Any:
    if not items:
        return None
    return list(items)


def pair_to_list(items: Sequence[Any], tail: Any = None) -> Any:
    result = tail
    if result is not None and not isinstance(result, (list, Cons)):
        result = result
    elif isinstance(result, list):
        result = list(result)
    for item in reversed(items):
        if isinstance(result, list):
            result = [item] + result
        elif result is None:
            result = [item]
        else:
            result = Cons(item, result)
    return result


def car_of(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, list):
        return value[0] if value else None
    if isinstance(value, Cons):
        return value.car
    raise FasVMError(f"bad argument type: consp {format_value(value)}")


def cdr_of(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, list):
        return value[1:] if len(value) > 1 else None
    if isinstance(value, Cons):
        return value.cdr
    raise FasVMError(f"bad argument type: consp {format_value(value)}")


def cons_of(a: Any, b: Any) -> Any:
    if b is None:
        return [a]
    if isinstance(b, list):
        return [a] + b
    return Cons(a, b)


def equal_values(a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    if type(a) is bool or type(b) is bool:
        return a is b
    if is_number(a) and is_number(b):
        return float(a) == float(b)
    if isinstance(a, LSymbol) and isinstance(b, LSymbol):
        return a == b
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    if isinstance(a, list) or isinstance(b, list) or isinstance(a, Cons) or isinstance(b, Cons):
        try:
            la, lb = list_to_py(a), list_to_py(b)
        except FasVMError:
            return False
        return len(la) == len(lb) and all(equal_values(x, y) for x, y in zip(la, lb))
    return a == b


def format_value(value: Any) -> str:
    """Format a value like the SBCL engine's ``al-print`` (princ style)."""
    if value is None:
        return "nil"
    if value is True:
        return "T"
    if value is False:
        return "nil"
    if type(value) is int:
        return str(value)
    if type(value) is float:
        # engine uses ~,12F
        return f"{value:.12f}"
    if isinstance(value, str):
        return value
    if isinstance(value, LSymbol):
        return value.name
    if isinstance(value, CatchError):
        return f"#<error {value.message}>"
    if isinstance(value, FunctionValue):
        return f"#<function {value.name or 'LAMBDA'}>"
    if isinstance(value, UserClosure):
        return "#<function LAMBDA>"
    if isinstance(value, list):
        return "(" + " ".join(format_value(x) for x in value) + ")"
    if isinstance(value, Cons):
        parts: List[str] = []
        cur: Any = value
        while isinstance(cur, Cons):
            parts.append(format_value(cur.car))
            cur = cur.cdr
        if cur is not None:
            parts.append(".")
            parts.append(format_value(cur))
        return "(" + " ".join(parts) + ")"
    return str(value)


def format_readable(value: Any) -> str:
    """prin1-ish format (strings quoted)."""
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, list):
        return "(" + " ".join(format_readable(x) for x in value) + ")"
    if isinstance(value, Cons):
        parts: List[str] = []
        cur: Any = value
        while isinstance(cur, Cons):
            parts.append(format_readable(cur.car))
            cur = cur.cdr
        if cur is not None:
            parts.extend([".", format_readable(cur)])
        return "(" + " ".join(parts) + ")"
    return format_value(value)


# ---------------------------------------------------------------------------
# Low level fas helpers
# ---------------------------------------------------------------------------


class _SlotDecoder:
    """Translate raw instruction operands into resource items/values."""

    def __init__(self, fas, gen):
        self.fas = fas
        self.gen = gen
        self.module_slots: List[Any] = []
        try:
            info = gen._analyze_module_code()
            if info:
                self.module_slots = list(info.get("slots") or [])
        except Exception:
            self.module_slots = []

    def item(self, operand: int, module: bool = False) -> Any:
        if module:
            if 0 <= operand < len(self.module_slots):
                return self.module_slots[operand]
            # module code may reference slots beyond the table rebuilt from
            # the resource stream (function objects etc.)
            return None
        try:
            item = self.gen._gvar_item(operand)
        except Exception:
            item = None
        return item

    def symbol_name(self, operand: int, module: bool = False) -> Optional[str]:
        item = self.item(operand, module=module)
        text = self._symbol_text(item)
        if text:
            return text
        if not module:
            try:
                name = self.gen._gvar_symbol_gvar(operand)
            except Exception:
                name = None
            if name:
                return name
            try:
                name = self.gen._gvar_symbol(operand)
            except Exception:
                name = None
            if name:
                return name
        return None

    @staticmethod
    def _symbol_text(item: Any) -> Optional[str]:
        if isinstance(item, str):
            return item
        if isinstance(item, tuple) and len(item) == 2 and item[0] in ("SYMBOL", "STRING"):
            return str(item[1])
        return None

    def value(self, operand: int, module: bool = False) -> Any:
        item = self.item(operand, module=module)
        return self.convert(item)

    def callable_name_or_value(self, operand: int, module: bool = False) -> Any:
        item = self.item(operand, module=module)
        if isinstance(item, tuple) and item and item[0] == "FUNC":
            return self.convert(item)
        name = self.symbol_name(operand, module=module)
        if name:
            return name
        return self.convert(item)

    def convert(self, item: Any) -> Any:
        if item is None:
            return None
        # deferred constant placeholder resolution (mirrors LispGenerator)
        try:
            gen = self.gen
            deref = gen._deref_deferred_constant(item)
            if deref is not None and deref is not item:
                item = deref
        except Exception:
            pass
        if isinstance(item, bool):
            return True
        if isinstance(item, int):
            return _i32(item)
        if isinstance(item, float):
            return item
        if isinstance(item, str):
            return LSymbol(item)
        if isinstance(item, tuple):
            if len(item) == 2 and item[0] == "SYMBOL":
                name = str(item[1])
                if name.upper() == "T":
                    return True
                return LSymbol(name)
            if len(item) == 2 and item[0] == "STRING":
                return str(item[1])
            if len(item) == 2 and item[0] == "REAL":
                try:
                    return float(item[1])
                except (TypeError, ValueError):
                    return 0.0
            if len(item) == 2 and item[0] in ("INT", "INT8", "INT32"):
                return int(item[1])
            if len(item) >= 4 and item[0] == "FUNC":
                inner = item[1]
                name = ""
                if isinstance(inner, tuple) and len(inner) >= 2:
                    name = str(inner[1])
                elif isinstance(inner, str):
                    name = inner
                start = item[2] if isinstance(item[2], int) else None
                return FunctionValue(name=name, offset=start)
            if len(item) == 3 and item[0] == "CONS":
                return Cons(self.convert(item[1]), self.convert(item[2]))
            if len(item) == 2 and item[0] == "LIST":
                return make_list([self.convert(x) for x in item[1]])
            # generic tuple/list of elements (quoted list constant)
            return make_list([self.convert(x) for x in item])
        if isinstance(item, list):
            return make_list([self.convert(x) for x in item])
        return item


# ---------------------------------------------------------------------------
# FAS VM
# ---------------------------------------------------------------------------


class FasVM:
    """Execute FAS bytecode directly."""

    def __init__(self, verbose: bool = False):
        self.functions: Dict[str, FuncInfo] = {}
        self.functions_by_offset: Dict[int, FuncInfo] = {}
        self.globals: Dict[str, Any] = {}
        self.dyn: Dict[str, List[Any]] = {}
        self.frames: List[Dict[str, List[Any]]] = []
        self.output = io.StringIO()
        self.verbose = verbose
        self._decoder: Optional[_SlotDecoder] = None
        self._current_decoder: Optional[_SlotDecoder] = None
        self._loaded_records: List[Dict[str, Any]] = []
        self._builtins: Dict[str, Callable[[List[Any]], Any]] = self._make_builtins()

    # -- public API ---------------------------------------------------------

    @property
    def stdout(self) -> str:
        return self.output.getvalue()

    def clear_output(self) -> str:
        out = self.output.getvalue()
        self.output = io.StringIO()
        return out

    def _current_error_handler(self) -> Any:
        """Resolve the AutoLISP ``*error*`` handler (dynamic/global/function)."""
        key = "*ERROR*"
        stack = self.dyn.get(key)
        if stack:
            value = stack[-1]
            if value is None:
                return None
            if isinstance(value, (FunctionValue, UserClosure)):
                return value
            if isinstance(value, str):
                return value
            if isinstance(value, LSymbol):
                return self._resolve_function(value, 1)
            return None
        if key in self.globals:
            value = self.globals.get(key)
            if value is None:
                return None
            if isinstance(value, (FunctionValue, UserClosure)):
                return value
            if isinstance(value, str):
                return value
            if isinstance(value, LSymbol):
                return self._resolve_function(value, 1)
            return None
        return self._resolve_function(LSymbol("*ERROR*"), 1)

    def invoke_error_handler(self, message: str) -> None:
        """Invoke ``*error*`` on an uncaught VM error without recursing."""
        if getattr(self, "_in_error_handler", False):
            return
        handler = self._current_error_handler()
        if handler is None:
            return
        self._in_error_handler = True
        try:
            self._call_value(handler, [message])
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._in_error_handler = False

    def load_fas(self, path: str) -> Dict[str, Any]:
        """Parse and load a ``.fas`` file; execute its module top-level code."""
        from compiler.fas_verify import verify_fas
        from decompiler.fas4_decompiler import (
            ControlFlowAnalyzer,
            Disassembler,
            Fas4Parser,
            LispGenerator,
            extract_stub_function_names,
            use_short_subr,
        )

        try:
            fas = Fas4Parser().parse(path)
        except Exception as exc:  # noqa: BLE001
            raise FasVMError(f"{os.path.basename(path)}: not a valid FAS ({type(exc).__name__}: {exc})") from exc
        ok, issues = verify_fas(fas.bytecode, fas.sec2_data, fas.nsyms, label=os.path.basename(path))
        fatal = [m for m in issues if not m.startswith("WARN ")]
        if not ok or fatal:
            raise FasVMError(f"{os.path.basename(path)}: FAS verification failed: " + "; ".join(fatal[:5]))

        gen = LispGenerator(fas)
        decoder = _SlotDecoder(fas, gen)
        short = use_short_subr(fas.bytecode, fas.nsyms, fas.function_catalog, len(fas.symbol_slots))
        dis = Disassembler(short_subr=short)
        instructions = dis.disassemble(
            fas.bytecode,
            fas.nsyms,
            sym_count=len(fas.symbol_slots) or None,
        )
        names = extract_stub_function_names(fas)
        # Build function ranges from DEFUN headers.  ControlFlowAnalyzer splits at
        # every DEFUN, which cuts a host function at its nested (kwote/lambda)
        # DEFUN; we instead keep nested ranges inside the host and register the
        # nested function separately by offset.
        from decompiler.fas4_decompiler import FunctionDef as _FD

        defun_idxs = [i for i, inst in enumerate(instructions) if inst.op_name in ("DEFUN", "DEFUN_ALT")]
        nested_offsets = set()
        for i in range(len(instructions) - 1):
            inst = instructions[i]
            nxt = instructions[i + 1]
            if inst.op_name in ("JUMP", "JUMP_ALT") and nxt.op_name in ("DEFUN", "DEFUN_ALT"):
                rel = int(inst.operands[0]) if inst.operands else 0
                target = inst.offset + inst.size + rel
                if target > nxt.offset:
                    for j in range(i + 1, len(instructions)):
                        o = instructions[j]
                        if o.offset >= target:
                            break
                        if o.op_name in ("DEFUN", "DEFUN_ALT"):
                            nested_offsets.add(o.offset)

        top_defun_idxs = [i for i in defun_idxs if instructions[i].offset not in nested_offsets]
        nested_idxs = [i for i in defun_idxs if i not in top_defun_idxs]
        fds: List[Any] = []
        for pos, start_idx in enumerate(top_defun_idxs):
            end_idx = top_defun_idxs[pos + 1] if pos + 1 < len(top_defun_idxs) else len(instructions)
            insts = instructions[start_idx:end_idx]
            off = instructions[start_idx].offset
            nm = names.get(off) or f"c:fn{pos}"
            fd = _FD(nm, pos, [], [], start_idx, end_idx - 1, insts)
            info = FuncInfo(name=nm, fd=fd, offset=off)
            if nm:
                self.functions.setdefault(nm.lower(), info)
            self.functions_by_offset[off] = info
            fds.append(fd)
        for npos, start_idx in enumerate(nested_idxs):
            # nested function ends at matching END_DEFUN
            depth = 0
            end_idx = len(instructions)
            for j in range(start_idx, len(instructions)):
                o = instructions[j].op_name
                if o in ("DEFUN", "DEFUN_ALT"):
                    depth += 1
                elif o == "END_DEFUN":
                    depth -= 1
                    if depth <= 0:
                        end_idx = j + 1
                        break
            insts = instructions[start_idx:end_idx]
            off = instructions[start_idx].offset
            nm = names.get(off) or "-lambda-"
            fd = _FD(nm, npos, [], [], start_idx, end_idx - 1, insts)
            info = FuncInfo(name=nm, fd=fd, offset=off)
            # do not shadow a top-level name with the nested name
            if nm.lower() not in self.functions:
                self.functions[nm.lower()] = info
            self.functions_by_offset[off] = info
            fds.append(fd)

        # remember a map from function objects to FuncInfo
        self._decoder = decoder
        self._current_decoder = decoder

        last_value: Any = None
        try:
            module_info = gen._analyze_module_code()
        except Exception:
            module_info = None
        if module_info and module_info.get("instructions"):
            clean = module_info["instructions"]
            # execute top-level module expressions (registration groups are NOP)
            last_value = self._execute_instructions(
                clean,
                stack=[],
                frame=None,
                module=True,
                decoder=decoder,
                function_info=None,
            )

        # execute seg0 prelude (bare pipeline top-level code) if present
        first_top = top_defun_idxs[0] if top_defun_idxs else len(instructions)
        if first_top > 0:
            prelude = instructions[:first_top]
            try:
                last_value = self._execute_instructions(
                    prelude,
                    stack=[],
                    frame=None,
                    module=False,
                    decoder=decoder,
                    function_info=FuncInfo("c:init", _FD("c:init", -1, [], [], 0, len(prelude) - 1, prelude), 0),
                )
            except Exception as exc:
                if self.verbose:
                    print(f"warning: prelude execution failed: {exc}")

        record = {
            "path": path,
            "nsyms": fas.nsyms,
            "functions": [fd.name for fd in fds],
            "last_value": last_value,
        }
        self._loaded_records.append(record)
        return record

    def load_zelx(self, path: str) -> Dict[str, Any]:
        import tempfile

        from tools.zelx_to_fas import zelx_to_fas

        fd, tmp = tempfile.mkstemp(suffix=".fas", prefix="atlispcc_vm_zelx_")
        os.close(fd)
        try:
            zelx_to_fas(path, tmp)
            return self.load_fas(tmp)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def load_vlx(self, path: str) -> List[Dict[str, Any]]:
        from compiler.vlx_builder import TAG_FAS4, read_vlx

        archive = read_vlx(path)
        results: List[Dict[str, Any]] = []
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix="atlispcc_vm_vlx_")
        try:
            for idx, rec in enumerate(archive.members()):
                if rec.tag != TAG_FAS4:
                    continue
                member = os.path.join(tmpdir, f"member_{idx}.fas")
                with open(member, "wb") as handle:
                    handle.write(rec.payload)
                results.append(self.load_fas(member))
        finally:
            import shutil

            shutil.rmtree(tmpdir, ignore_errors=True)
        return results

    def load(self, path: str) -> Any:
        low = path.lower()
        if low.endswith(".fas"):
            return self.load_fas(path)["last_value"]
        if low.endswith(".zelx"):
            return self.load_zelx(path)["last_value"]
        if low.endswith(".vlx"):
            res = self.load_vlx(path)
            return res[-1]["last_value"] if res else None
        raise FasVMError(f"unsupported executable artifact: {path}")

    def eval(self, expr: str) -> Any:
        """Evaluate a small AutoLISP expression (used by run --eval)."""
        from compiler.parser import Parser
        from compiler.ast_nodes import (
            Call,
            Cond,
            Defun,
            ForeachNode,
            IfNode,
            Integer,
            LambdaNode,
            ListExpr,
            Progn,
            QuotedExpr,
            Real,
            RepeatNode,
            Setq,
            String,
            Symbol,
            WhileNode,
            Program,
        )

        tree = Parser(expr).parse()

        def ev(node: Any, env: Dict[str, Any]) -> Any:
            if isinstance(node, Integer):
                return node.value
            if isinstance(node, Real):
                return node.value
            if isinstance(node, String):
                return node.value
            if isinstance(node, Symbol):
                return self._eval_symbol_value(node.name)
            if isinstance(node, QuotedExpr):
                return self._ast_to_value(node.expr)
            if isinstance(node, ListExpr):
                return make_list([self._ast_to_value(it) for it in node.items])
            if isinstance(node, Progn):
                val: Any = None
                for f in node.forms:
                    val = ev(f, env)
                return val
            if isinstance(node, IfNode):
                if truthy(ev(node.cond, env) if node.cond else None):
                    return ev(node.then, env) if node.then else None
                return ev(node.else_expr, env) if node.else_expr else None
            if isinstance(node, Setq):
                val = None
                for target, value in node.pairs:
                    val = ev(value, env) if value is not None else None
                    if isinstance(target, Symbol):
                        self._set_var(target.name, val)
                return val
            if isinstance(node, Call):
                args = [ev(a, env) for a in node.args]
                return self._call_value(LSymbol(node.name), args)
            if isinstance(node, LambdaNode):
                return self._closure_from_ast(node, env)
            if isinstance(node, Defun):
                # expression evaluator cannot compile new code; treat as nil
                return None
            if isinstance(node, WhileNode):
                val = None
                guard = 0
                while truthy(ev(node.cond, env) if node.cond else None):
                    guard += 1
                    if guard > 1_000_000:
                        raise FasVMError("while loop limit exceeded")
                    for f in node.body:
                        val = ev(f, env)
                return val
            if isinstance(node, ForeachNode):
                seq = list_to_py(ev(node.list_expr, env) if node.list_expr else None)
                val: Any = None
                for item in seq:
                    if isinstance(node.var, Symbol):
                        env[node.var.name.upper()] = item
                    for f in node.body:
                        val = ev(f, env)
                return val
            if isinstance(node, Cond):
                for clause in node.clauses:
                    if not clause:
                        continue
                    test_node = clause[0]
                    if isinstance(test_node, Symbol) and test_node.name.lower() == "t":
                        val = None
                        for f in clause[1:]:
                            val = ev(f, env)
                        return val
                    if truthy(ev(test_node, env)):
                        val = None
                        for f in clause[1:]:
                            val = ev(f, env)
                        return val
                return None
            return None

        val = None
        for form in tree.forms:
            val = ev(form, {})
        return val

    # -- AST -> value helpers (for eval --eval) -----------------------------

    def _ast_to_value(self, node: Any) -> Any:
        from compiler.ast_nodes import (
            Call,
            Integer,
            ListExpr,
            QuotedExpr,
            Real,
            String,
            Symbol,
        )

        if isinstance(node, Integer):
            return node.value
        if isinstance(node, Real):
            return node.value
        if isinstance(node, String):
            return node.value
        if isinstance(node, Symbol):
            name = node.name
            if name.lower() == "nil":
                return None
            if name.lower() == "t":
                return True
            return LSymbol(name)
        if isinstance(node, QuotedExpr):
            return self._ast_to_value(node.expr)
        if isinstance(node, ListExpr):
            if node.dotted is not None:
                return Cons(self._ast_to_value(node.items[0]), self._ast_to_value(node.dotted))
            return make_list([self._ast_to_value(it) for it in node.items])
        if isinstance(node, Call):
            return make_list([LSymbol(node.name)] + [self._ast_to_value(a) for a in node.args])
        return None

    def _closure_from_ast(self, node: Any, env: Dict[str, Any]) -> UserClosure:
        def conv(n: Any) -> Any:
            from compiler.ast_nodes import (
                Call,
                Cond,
                ForeachNode,
                IfNode,
                Integer,
                ListExpr,
                Progn,
                QuotedExpr,
                Real,
                RepeatNode,
                Setq,
                String,
                Symbol,
                WhileNode,
            )

            if isinstance(n, Integer):
                return n.value
            if isinstance(n, Real):
                return n.value
            if isinstance(n, String):
                return n.value
            if isinstance(n, Symbol):
                return LSymbol(n.name)
            if isinstance(n, QuotedExpr):
                return [LSymbol("quote"), conv(n.expr)]
            if isinstance(n, ListExpr):
                return make_list([conv(x) for x in n.items])
            if isinstance(n, Call):
                return make_list([LSymbol(n.name)] + [conv(a) for a in n.args])
            if isinstance(n, Progn):
                return make_list([LSymbol("progn")] + [conv(x) for x in n.forms])
            if isinstance(n, IfNode):
                return make_list(
                    [LSymbol("if"), conv(n.cond), conv(n.then)]
                    + ([conv(n.else_expr)] if n.else_expr is not None else [])
                )
            if isinstance(n, Setq):
                items: List[Any] = [LSymbol("setq")]
                for t, v in n.pairs:
                    items.extend([conv(t), conv(v)])
                return make_list(items)
            if isinstance(n, WhileNode):
                return make_list([LSymbol("while"), conv(n.cond)] + [conv(x) for x in n.body])
            if isinstance(n, ForeachNode):
                return make_list([LSymbol("foreach"), conv(n.var), conv(n.list_expr)] + [conv(x) for x in n.body])
            if isinstance(n, RepeatNode):
                return make_list([LSymbol("repeat"), conv(n.count)] + [conv(x) for x in n.body])
            if isinstance(n, Cond):
                return make_list([LSymbol("cond")] + [make_list([conv(x) for x in cl]) for cl in n.clauses])
            return None

        body = [conv(b) for b in node.body]
        return UserClosure(params=list(node.args), body=body, env=dict(env))

    def _eval_symbol_value(self, name: str) -> Any:
        low = name.lower()
        if low == "nil":
            return None
        if low == "t":
            return True
        if low in ("pi",):
            return math.pi
        if low.startswith(":"):
            return LSymbol(name)
        # unquoted symbol that names a known function evaluates to function object
        fn = self.functions.get(low)
        if fn is not None:
            return FunctionValue(name=fn.name, offset=fn.offset, info=fn)
        if low in self._builtins:
            return FunctionValue(name=name)
        val = self._read_var(name)
        if val is None and low in self.globals:
            return self.globals[low]
        return val

    # -- execution ----------------------------------------------------------

    def _bind(self, name: str, value: Any) -> None:
        key = str(name).upper()
        if self.frames:
            self.dyn.setdefault(key, []).append(value)
            self._frame_added.append(key)
        else:
            self.globals[key] = value

    def _read_var(self, name: str) -> Any:
        key = str(name).upper()
        if key == "NIL":
            return None
        if key == "T":
            return True
        if key == "PI":
            return math.pi
        stack = self.dyn.get(key)
        if stack:
            return stack[-1]
        if key.startswith(":"):
            return LSymbol(name)
        return self.globals.get(key, None)

    def _set_var(self, name: str, value: Any) -> Any:
        key = str(name).upper()
        stack = self.dyn.get(key)
        if stack:
            stack[-1] = value
        else:
            self.globals[key] = value
        return value

    def _resolve_function(self, target: Any, args_count: int = 0) -> Any:
        if isinstance(target, FunctionValue):
            if target.info is not None:
                return target.info
            if target.closure is not None:
                return target.closure
            # resolve by offset first, then name
            if target.offset is not None and target.offset in self.functions_by_offset:
                return self.functions_by_offset[target.offset]
            if target.name:
                low = target.name.lower()
                if low in self.functions:
                    return self.functions[low]
                if low in self._builtins:
                    return low
                # global alias / dynamic
                gv = self._read_var(target.name)
                if isinstance(gv, (FunctionValue, UserClosure)):
                    return self._resolve_function(gv, args_count)
            return target
        if isinstance(target, UserClosure):
            return target
        if isinstance(target, LSymbol):
            name = target.name
        elif isinstance(target, str):
            name = target
        else:
            # maybe list lambda data
            if isinstance(target, (list, Cons)):
                return self._make_closure(target)
            return target
        low = name.lower()
        if low in self.functions:
            return self.functions[low]
        if low in self._builtins or low == "_al-bind-alist":
            return low
        # global variable holding a function (top-level set/setq lambda)
        gv = self.globals.get(name.upper())
        if isinstance(gv, FunctionValue):
            return self._resolve_function(gv, args_count)
        if isinstance(gv, UserClosure):
            return gv
        if isinstance(gv, (list, Cons)) and self._is_lambda_data(gv):
            return self._make_closure(gv)
        return None

    @staticmethod
    def _is_lambda_data(value: Any) -> bool:
        try:
            items = list_to_py(value)
        except FasVMError:
            return False
        if not items:
            return False
        head = items[0]
        return isinstance(head, LSymbol) and head.name.upper() == "LAMBDA"

    def _make_closure(self, data: Any) -> UserClosure:
        items = list_to_py(data)
        if not items:
            raise FasVMError("bad lambda")
        # (lambda (params...) body...)
        if len(items) < 3:
            return UserClosure(params=[], body=[])
        head = items[0]
        if not (isinstance(head, LSymbol) and head.name.upper() == "LAMBDA"):
            raise FasVMError(f"not a lambda: {format_value(data)}")
        params_raw = items[1]
        params: List[str] = []
        if isinstance(params_raw, list):
            params = [p.name if isinstance(p, LSymbol) else str(p) for p in params_raw]
        elif isinstance(params_raw, LSymbol):
            params = [params_raw.name]
        return UserClosure(params=params, body=list(items[2:]))

    def _call_value(self, target: Any, args: List[Any]) -> Any:
        resolved = self._resolve_function(target, len(args))
        if resolved is None:
            name = target.name if isinstance(target, LSymbol) else str(target)
            # LET binding protocol: USUBR/FUNC(1, var-symbol) where var is an
            # unbound variable symbol used by LET.  Only treat as binder when
            # the call instruction was pre-marked by _run_function.
            raise FasVMError(f"no function definition: {name}")
        if isinstance(resolved, FuncInfo):
            return self._call_funcinfo(resolved, args)
        if isinstance(resolved, UserClosure):
            return self._call_closure(resolved, args)
        if isinstance(resolved, str):
            return self._call_builtin(resolved, args)
        if callable(resolved):
            return resolved(args)
        raise FasVMError(f"Attempt to call non-function: {format_value(target)}")

    def _call_funcinfo(self, info: FuncInfo, args: List[Any]) -> Any:
        fd = info.fd
        insts = fd.instructions
        stack: List[Any] = []
        # Shape numeric local frame according to the DEFUN header.  Compact stub
        # header operands are [b1, min/max, max, rest_flag]; for &rest the last
        # parameter slot receives the list of remaining actual arguments.
        shaped_args = list(args)
        try:
            header = insts[0].operands if insts and insts[0].op_name in ("DEFUN", "DEFUN_ALT") else []
            if len(header) >= 4:
                b1, b2, b3, b4 = (int(header[0]), int(header[1]), int(header[2]), int(header[3]))
                pair_count = 0
                for ins in insts[1:]:
                    if ins.op_name == "INIT_ARGS" and ins.operands:
                        total = int(ins.operands[0])
                        pair_count = (total - 1) // 2 if total % 2 == 1 else total // 2
                        break
                if b4 == 1 and pair_count >= 2:
                    required = max(0, min(b2, pair_count - 1))
                    optional_count = max(0, pair_count - required - 1)
                    fixed_count = required + optional_count
                    fixed = [args[i] if i < len(args) else None for i in range(fixed_count)]
                    rest_list = list(args[fixed_count:]) if len(args) > fixed_count else []
                    shaped_args = fixed + [make_list(rest_list)]
                elif pair_count > 0:
                    shaped_args = [args[i] if i < len(args) else None for i in range(pair_count)]
                    # preserve extra actual args for optional/rest fallback
                    if len(args) > pair_count and b4 == 0:
                        shaped_args.extend(args[pair_count:])
        except Exception:
            shaped_args = list(args)
        # frame setup
        saved_added = self._frame_added
        self._frame_added = []
        self.frames.append({})
        try:
            result = self._execute_instructions(
                insts,
                stack=stack,
                frame=None,
                module=False,
                decoder=self._current_decoder,
                function_info=info,
                skip_first_defun=True,
                call_args=shaped_args,
            )
            if stack:
                return stack[-1]
            return result
        finally:
            # unwind all dynamic bindings created during this call
            for key in reversed(self._frame_added):
                stk = self.dyn.get(key)
                if stk:
                    stk.pop()
                    if not stk:
                        self.dyn.pop(key, None)
            self.frames.pop()
            self._frame_added = saved_added

    def _call_closure(self, closure: UserClosure, args: List[Any]) -> Any:
        # bind params in dynamic scope
        saved_added = self._frame_added
        self._frame_added = []
        self.frames.append({})
        try:
            for name, val in zip(closure.params, args):
                self._bind(name, val)
            val: Any = None
            for form in closure.body:
                val = self._eval_data(form)
            return val
        finally:
            for key in reversed(self._frame_added):
                stk = self.dyn.get(key)
                if stk:
                    stk.pop()
                    if not stk:
                        self.dyn.pop(key, None)
            self.frames.pop()
            self._frame_added = saved_added

    def _call_builtin(self, name: str, args: List[Any]) -> Any:
        low = name.lower()
        if low == "_al-bind-alist":
            vals = args[0] if args else None
            for sym in list_to_py(vals):
                if isinstance(sym, LSymbol):
                    self._bind(sym.name, None)
                elif isinstance(sym, str):
                    self._bind(sym, None)
            return None
        fn = self._builtins.get(low)
        if fn is None:
            raise FasVMError(f"no function definition: {name}")
        return fn(args)

    # ---------------- evaluator for quoted lambda data ---------------------

    def _eval_data(self, form: Any, env: Optional[Dict[str, Any]] = None) -> Any:
        if form is None or isinstance(form, (int, float, str)):
            return form
        if isinstance(form, LSymbol):
            key = form.name.upper()
            if key == "NIL":
                return None
            if key == "T":
                return True
            if key == "PI":
                return math.pi
            if isinstance(env, dict) and key in env:
                return env[key]
            return self._read_var(form.name)
        if not isinstance(form, (list, Cons)):
            return form
        try:
            items = list_to_py(form)
        except FasVMError:
            return form
        if not items:
            return None
        head = items[0]
        if isinstance(head, LSymbol):
            hname = head.name.lower()
            if hname == "quote":
                return items[1] if len(items) > 1 else None
            if hname == "function":
                arg = items[1] if len(items) > 1 else None
                if self._is_lambda_data(arg):
                    return self._make_closure(arg)
                return self._resolve_function(arg)
            if hname == "lambda":
                return self._make_closure(form)
            if hname == "progn":
                val: Any = None
                for x in items[1:]:
                    val = self._eval_data(x, env)
                return val
            if hname == "if":
                cond = self._eval_data(items[1], env) if len(items) > 1 else None
                if truthy(cond):
                    return self._eval_data(items[2], env) if len(items) > 2 else None
                return self._eval_data(items[3], env) if len(items) > 3 else None
            if hname == "setq":
                val: Any = None
                i = 1
                while i + 1 < len(items):
                    tgt, valform = items[i], items[i + 1]
                    val = self._eval_data(valform, env)
                    if isinstance(tgt, LSymbol):
                        self._set_var(tgt.name, val)
                    i += 2
                return val
            if hname in ("and", "or"):
                val = True if hname == "and" else None
                for x in items[1:]:
                    val = self._eval_data(x, env)
                    if hname == "and" and not truthy(val):
                        return None
                    if hname == "or" and truthy(val):
                        return True
                return True if hname == "and" else None
            if hname == "cond":
                for clause in items[1:]:
                    cl = list_to_py(clause)
                    if not cl:
                        continue
                    if isinstance(cl[0], LSymbol) and cl[0].name.upper() == "T":
                        val = None
                        for x in cl[1:]:
                            val = self._eval_data(x, env)
                        return val
                    if truthy(self._eval_data(cl[0], env)):
                        val = None
                        for x in cl[1:]:
                            val = self._eval_data(x, env)
                        return val
                return None
            if hname == "foreach":
                seq = list_to_py(self._eval_data(items[2], env) if len(items) > 2 else None)
                var = items[1]
                val = None
                for item in seq:
                    if isinstance(var, LSymbol):
                        self._set_var(var.name, item)
                    for x in items[3:]:
                        val = self._eval_data(x, env)
                return val
            if hname == "while":
                val = None
                guard = 0
                while truthy(self._eval_data(items[1], env) if len(items) > 1 else None):
                    guard += 1
                    if guard > 1_000_000:
                        raise FasVMError("while loop limit exceeded")
                    for x in items[2:]:
                        val = self._eval_data(x, env)
                return val
            if hname == "repeat":
                count = self._eval_data(items[1], env) if len(items) > 1 else 0
                val = None
                for _ in range(max(0, int(count or 0))):
                    for x in items[2:]:
                        val = self._eval_data(x, env)
                return val
            # regular function call
            args = [self._eval_data(x, env) for x in items[1:]]
            return self._call_value(head, args)
        # computed function call head is a list/value
        fn = self._eval_data(head, env)
        args = [self._eval_data(x, env) for x in items[1:]]
        return self._call_value(fn, args)

    # ---------------- bytecode interpreter ---------------------------------

    def _execute_instructions(
        self,
        instructions: List[Any],
        stack: List[Any],
        frame: Optional[Dict[str, Any]],
        module: bool,
        decoder: Optional[_SlotDecoder],
        function_info: Optional[FuncInfo],
        skip_first_defun: bool = False,
        call_args: Optional[List[Any]] = None,
    ) -> Any:
        if decoder is None:
            raise FasVMError("decoder missing")
        # map byte offsets to instruction indexes
        offset_to_pc: Dict[int, int] = {inst.offset: i for i, inst in enumerate(instructions)}
        end_offset = 0
        if instructions:
            last = instructions[-1]
            end_offset = last.offset + last.size
        offset_to_pc[end_offset] = len(instructions)

        numeric_locals: List[Any] = list(call_args or [])
        saved_frame_added = self._frame_added if hasattr(self, "_frame_added") else []
        if not hasattr(self, "_frame_added"):
            self._frame_added = []

        # pre-scan for LET binding symbols: unknown USUBR(1, sym) where sym is
        # also referenced via PUSH_VALUE/SETQ_G in the same code stream.  Run
        # for both function bodies and seg1 module-code top-level expressions.
        let_binders: set = set()
        used_vars: set = set()
        for ins in instructions:
            if ins.op_name in ("PUSH_VALUE", "SETQ_G") and ins.operands and ins.size >= 3:
                nm = decoder.symbol_name(ins.operands[0], module=module)
                if nm:
                    used_vars.add(nm.upper())
        for idx_ins, ins in enumerate(instructions):
            if ins.op_name in ("USUBR", "FUNC") and len(ins.operands) >= 2:
                if int(ins.operands[0]) == 1:
                    target = decoder.callable_name_or_value(ins.operands[1], module=module)
                    tname = (
                        target.name if isinstance(target, LSymbol) else (target if isinstance(target, str) else None)
                    )
                    if tname and tname.upper() in used_vars:
                        low = tname.lower()
                        if low not in self.functions and low not in self._builtins:
                            let_binders.add(idx_ins)

        repeat_cmp_idxs: set = set()
        for _i in range(len(instructions) - 1):
            _ins = instructions[_i]
            if _ins.op_name != "FIX_LEQ":
                continue
            _prev = instructions[_i - 1] if _i > 0 else None
            _next = instructions[_i + 1]
            if _next.op_name == "JMP32_IFNOT" and _prev is not None and _prev.op_name == "PUSH_INT8":
                if not _prev.operands or int(_prev.operands[0]) == 0:
                    repeat_cmp_idxs.add(_i)

        pc = 1 if skip_first_defun else 0
        while pc < len(instructions):
            inst = instructions[pc]
            op = inst.op_name
            ops = inst.operands or []
            # Advance helper
            next_pc = pc + 1

            def pop() -> Any:
                if not stack:
                    raise FasVMError(f"stack underflow at {op} @0x{inst.offset:x}")
                return stack.pop()

            def push(val: Any) -> None:
                stack.append(val)

            if op in ("DEFUN", "DEFUN_ALT"):
                # function header / nested defun marker: skip header only.
                # A nested defun block is normally skipped by an explicit JUMP;
                # if execution reaches one, skip its body to END_DEFUN.
                if skip_first_defun and pc == 0:
                    next_pc = pc + 1
                else:
                    depth = 0
                    j = pc
                    while j < len(instructions):
                        o = instructions[j].op_name
                        if o in ("DEFUN", "DEFUN_ALT"):
                            depth += 1
                        elif o == "END_DEFUN":
                            depth -= 1
                            if depth <= 0:
                                j += 1
                                break
                        j += 1
                    next_pc = j
            elif op in ("END_DEFUN", "END_DEFUN_CLEANUP"):
                break
            elif op in ("NOP", "INIT_DONE", "END_DEFUN", "DEFCODE", "BETA", "NOP_ALT", "NOP_ALT2"):
                pass
            elif op == "NIL":
                # 0x00 is a call-cleanup marker in compact stubs, never a value push
                pass
            elif op == "PUSH_NIL":
                # `NIL; PUSH_NIL; NIL` is the compact-stub FUNC cleanup trio;
                # treat it as a no-op rather than pushing a nil onto the stack.
                _is_cleanup = (
                    pc > 0
                    and pc + 1 < len(instructions)
                    and instructions[pc - 1].op_name == "NIL"
                    and instructions[pc + 1].op_name == "NIL"
                )
                if not _is_cleanup:
                    push(None)
            elif op == "PUSH_T":
                push(True)
            elif op == "PUSH_INT8":
                val = int(ops[0]) if ops else 0
                if val > 127:
                    val -= 256
                push(_i32(val))
            elif op == "PUSH_INT32":
                push(_i32(int(ops[0])))
            elif op == "PUSH_REAL":
                # operand may be string or numeric
                raw = ops[0] if ops else "0"
                try:
                    push(float(raw))
                except (TypeError, ValueError):
                    push(0.0)
            elif op == "PUSH_VALUE":
                # single byte 03 is the post-call cleanup placeholder
                if inst.size == 1 or not ops:
                    pass
                else:
                    name = decoder.symbol_name(ops[0], module=module)
                    if name is None:
                        # fallback: literal value at slot (rare)
                        push(decoder.value(ops[0], module=module))
                    else:
                        key = name.upper()
                        if key == "NIL":
                            push(None)
                        elif key == "T":
                            push(True)
                        elif key == "PI":
                            push(math.pi)
                        elif name.startswith(":"):
                            push(LSymbol(name))
                        else:
                            push(self._read_var(name))
            elif op in ("PUSH_G", "PUSH_G_ALT"):
                if not ops:
                    push(None)
                elif op == "PUSH_G_ALT":
                    # alternate encoding unknown; treat like PUSH_G
                    push(decoder.value(ops[0], module=module))
                else:
                    val = decoder.value(ops[0], module=module)
                    if isinstance(val, FunctionValue):
                        val = self._resolve_function(val) or val
                    push(val)
            elif op == "DUP":
                if not stack:
                    raise FasVMError(f"stack underflow at DUP @0x{inst.offset:x}")
                push(stack[-1])
            elif op == "POP":
                pop()
            elif op == "SETQ_G":
                if not ops:
                    pop()
                else:
                    val = pop()
                    name = decoder.symbol_name(ops[0], module=module)
                    if name is None:
                        # function registration target sometimes targets slot
                        pass
                    else:
                        self._set_var(name, val)
            elif op == "SET_LOCAL":
                slot = int(ops[0]) if ops else 0
                val = pop()
                while len(numeric_locals) <= slot:
                    numeric_locals.append(None)
                numeric_locals[slot] = val
            elif op == "GET_LOCAL":
                slot = int(ops[0]) if ops else 0
                push(numeric_locals[slot] if slot < len(numeric_locals) else None)
            elif op == "GET_LOCAL_WIDE":
                slot = int(ops[0]) if ops else 0
                push(numeric_locals[slot] if slot < len(numeric_locals) else None)
            elif op == "CLEAR_LOCAL":
                slot = int(ops[0]) if ops else 0
                if slot < len(numeric_locals):
                    numeric_locals[slot] = None
            elif op == "CLEAR_ARGS":
                count = int(ops[0]) if ops else 0
                # Pop dynamic bindings introduced by INIT_ARGS/foreach preload.
                # Function-level params are also cleaned on return.
                for _ in range(min(count, len(self._frame_added))):
                    key = self._frame_added.pop()
                    stk = self.dyn.get(key)
                    if stk:
                        stk.pop()
                        if not stk:
                            self.dyn.pop(key, None)
            elif op == "INIT_ARGS":
                total = int(ops[0]) if ops else 0
                pairs = max(0, (total - 1) // 2) if total % 2 == 1 else max(0, total // 2)
                # For LET-style? Function args prelude has 2*argc+1.
                for _ in range(pairs):
                    # stack order: ... symbol value (value on top)
                    val = pop()
                    sym = pop()
                    if isinstance(sym, LSymbol):
                        self._bind(sym.name, val)
                    elif isinstance(sym, str):
                        self._bind(sym, val)
            elif op == "CAR":
                push(car_of(pop()))
            elif op == "CDR":
                push(cdr_of(pop()))
            elif op == "CONS":
                right = pop()
                left = pop()
                push(cons_of(left, right))
            elif op == "NOT":
                val = pop()
                push(None if truthy(val) else True)
            elif op == "ATOM":
                val = pop()
                push(True if not isinstance(val, (list, Cons)) else None)
            elif op == "INC":
                val = pop()
                push(val + 1 if is_number(val) else _i32(int(val or 0) + 1))
            elif op == "DEC":
                val = pop()
                push(val - 1 if is_number(val) else _i32(int(val or 0) - 1))
            elif op == "BUILD_LIST":
                count = int(ops[0]) if ops else 0
                vals = [pop() for _ in range(count)]
                vals.reverse()
                push(make_list(vals))
            elif op in ("BUILD_LIST_ALT",):
                count = int(ops[0]) if ops else 0
                vals = [pop() for _ in range(count)]
                push(make_list(list(reversed(vals))))
            elif op in (
                "FIX_ADD",
                "FIX_SUB",
                "FIX_MUL",
                "FIX_DIV",
                "FIX_MOD",
                "FIX_LEQ",
                "FIX_GEQ",
                "FIX_LT",
                "FIX_GT",
            ):
                b = pop()
                a = pop()
                if not is_number(a) or not is_number(b):
                    raise FasVMError(f"bad argument type for {op}: {format_value(a)}, {format_value(b)}")
                if op == "FIX_ADD":
                    push(float(a + b) if isinstance(a, float) or isinstance(b, float) else _i32(a + b))
                elif op == "FIX_SUB":
                    push(float(a - b) if isinstance(a, float) or isinstance(b, float) else _i32(a - b))
                elif op == "FIX_MUL":
                    push(float(a * b) if isinstance(a, float) or isinstance(b, float) else _i32(a * b))
                elif op == "FIX_DIV":
                    if b == 0:
                        raise FasVMError("Divide by zero")
                    if isinstance(a, float) or isinstance(b, float):
                        push(float(a) / float(b))
                    else:
                        # AutoLISP truncates toward zero
                        push(int(a / b))
                elif op == "FIX_MOD":
                    if b == 0:
                        raise FasVMError("Divide by zero")
                    if isinstance(a, float) or isinstance(b, float):
                        push(math.fmod(float(a), float(b)))
                    else:
                        push(_i32(a - int(a / b) * b))
                elif op == "FIX_LEQ":
                    if pc in repeat_cmp_idxs:
                        # repeat stub emits `GET_LOCAL n; PUSH_INT8 0; FIX_LEQ`
                        # to test `n > 0` (loop continues while count positive).
                        push(True if a > b else None)
                    else:
                        push(True if a <= b else None)
                elif op == "FIX_GEQ":
                    push(True if a >= b else None)
                elif op == "FIX_LT":
                    push(True if a < b else None)
                elif op == "FIX_GT":
                    push(True if a > b else None)
            elif op in ("JMP32_IFNOT", "JMP16_IFNOT", "JMP16_IFNOT_ALT", "JMP16_IF", "JMP16_IF_ALT"):
                cond = pop()
                rel = int(ops[0]) if ops else 0
                target = inst.offset + inst.size + rel
                is_if = op in ("JMP16_IF", "JMP16_IF_ALT")
                take = truthy(cond) if is_if else not truthy(cond)
                if take:
                    if target in offset_to_pc:
                        next_pc = offset_to_pc[target]
                    else:
                        # find first instruction with offset >= target
                        found = len(instructions)
                        for j, ins in enumerate(instructions):
                            if ins.offset >= target:
                                found = j
                                break
                        next_pc = found
            elif op in ("JUMP", "JUMP_ALT"):
                rel = int(ops[0]) if ops else 0
                target = inst.offset + inst.size + rel
                if target in offset_to_pc:
                    next_pc = offset_to_pc[target]
                else:
                    found = len(instructions)
                    for j, ins in enumerate(instructions):
                        if ins.offset >= target:
                            found = j
                            break
                    next_pc = found
            elif op == "COND_OR":
                # truthy: jump keeping value on stack (short-circuit result)
                # falsy: pop value and continue
                rel = int(ops[0]) if ops else 0
                target = inst.offset + inst.size + rel
                if not stack:
                    raise FasVMError(f"stack underflow at COND_OR @0x{inst.offset:x}")
                if truthy(stack[-1]):
                    if target in offset_to_pc:
                        next_pc = offset_to_pc[target]
                    else:
                        found = len(instructions)
                        for j, ins in enumerate(instructions):
                            if ins.offset >= target:
                                found = j
                                break
                        next_pc = found
                else:
                    pop()
            elif op == "COND_AND":
                # falsy: jump keeping value; truthy: pop and continue
                rel = int(ops[0]) if ops else 0
                target = inst.offset + inst.size + rel
                if not stack:
                    raise FasVMError(f"stack underflow at COND_AND @0x{inst.offset:x}")
                if not truthy(stack[-1]):
                    if target in offset_to_pc:
                        next_pc = offset_to_pc[target]
                    else:
                        found = len(instructions)
                        for j, ins in enumerate(instructions):
                            if ins.offset >= target:
                                found = j
                                break
                        next_pc = found
                else:
                    pop()
            elif op == "EVAL":
                argc = int(ops[0]) if ops else 0
                flags = int(ops[1]) if len(ops) > 1 else 0
                # LET marker: EVAL 0,7 with no callable on stack is a no-op.
                if not stack:
                    pass
                else:
                    fn_val = stack[-1]
                    resolved = self._resolve_function(fn_val, argc)
                    if resolved is None and argc == 0:
                        pass  # LET
                    else:
                        stack.pop()
                        if argc:
                            if len(stack) < argc:
                                raise FasVMError(f"stack underflow at EVAL @0x{inst.offset:x}")
                            args = stack[-argc:]
                            del stack[-argc:]
                        else:
                            args = []
                        push(self._call_value(fn_val if resolved is None else resolved, args))
            elif op in ("USUBR", "FUNC"):
                argc = int(ops[0]) if ops else 0
                if len(ops) < 2:
                    raise FasVMError(f"bad {op} operands")
                idx = int(ops[1])
                target = decoder.callable_name_or_value(idx, module=module)
                # resolve call name (for function refs that are Symbols)
                if isinstance(target, LSymbol):
                    tname = target.name
                elif isinstance(target, str):
                    tname = target
                else:
                    tname = None
                resolved = self._resolve_function(target, argc) if target is not None else None
                # LET binder special-case
                if resolved is None and pc in let_binders:
                    if argc == 1:
                        val = pop()
                        if tname:
                            self._bind(tname, val)
                        # LET binder consumes and pushes nothing
                        next_pc = pc + 1
                        pc = next_pc
                        continue
                if resolved is None:
                    # dynamic global alias / error
                    if tname:
                        # maybe symbol was bound to function dynamically via dyn
                        dv = self._read_var(tname)
                        if isinstance(dv, (FunctionValue, UserClosure)):
                            resolved = self._resolve_function(dv, argc)
                    if resolved is None:
                        # CAD command function may legitimately be absent only
                        # when actually calling; surface clear error
                        raise FasVMError(f"no function definition: {tname or format_value(target)}")
                if len(stack) < argc:
                    raise FasVMError(f"stack underflow at {op} @0x{inst.offset:x}")
                args = stack[-argc:] if argc else []
                if argc:
                    del stack[-argc:]
                if isinstance(resolved, FuncInfo):
                    result = self._call_funcinfo(resolved, args)
                elif isinstance(resolved, UserClosure):
                    result = self._call_closure(resolved, args)
                elif isinstance(resolved, str):
                    result = self._call_builtin(resolved, args)
                else:
                    result = self._call_value(resolved, args)
                push(result)
            elif op in ("ALPHA", "BETA"):
                pass
            elif op in ("NOP_ALT", "NOP_ALT2", "EXIT_IF_NOT_ZERO", "EXIT_IF_ZERO"):
                pass
            else:
                if op.startswith("UNK_"):
                    raise FasVMError(f"unsupported/unknown opcode {op} @0x{inst.offset:x}")
                raise FasVMError(f"unsupported opcode {op} @0x{inst.offset:x}")
            pc = next_pc
        return stack[-1] if stack else None

    # -- builtins -----------------------------------------------------------

    def _write(self, text: str) -> None:
        self.output.write(text)

    def _make_builtins(self) -> Dict[str, Callable[[List[Any]], Any]]:
        B: Dict[str, Callable[[List[Any]], Any]] = {}

        def reg(names: Sequence[str]):
            def deco(fn):
                for n in names:
                    B[n.lower()] = fn
                return fn

            return deco

        def need_num(v: Any, op: str = "arithmetic") -> Any:
            if not is_number(v):
                raise FasVMError(f"bad argument type: numberp {format_value(v)}")
            return v

        def add(args: List[Any]) -> Any:
            if not args:
                return 0
            if any(isinstance(a, float) for a in args):
                return sum(float(need_num(a)) for a in args)
            acc = 0
            for a in args:
                acc += need_num(a)
            return _i32(acc)

        def sub(args: List[Any]) -> Any:
            if not args:
                return 0
            if len(args) == 1:
                a = need_num(args[0])
                return -float(a) if isinstance(a, float) else _i32(-a)
            if any(isinstance(a, float) for a in args):
                acc = float(need_num(args[0]))
                for a in args[1:]:
                    acc -= float(need_num(a))
                return acc
            acc = need_num(args[0])
            for a in args[1:]:
                acc -= need_num(a)
            return _i32(acc)

        def mul(args: List[Any]) -> Any:
            if not args:
                return 1
            if any(isinstance(a, float) for a in args):
                acc = 1.0
                for a in args:
                    acc *= float(need_num(a))
                return acc
            acc = 1
            for a in args:
                acc *= need_num(a)
            return _i32(acc)

        def div(args: List[Any]) -> Any:
            if not args:
                return 0
            if len(args) == 1:
                a = need_num(args[0])
                if a == 0:
                    raise FasVMError("Divide by zero")
                return 1.0 / float(a) if isinstance(a, float) else int(1 / a)
            acc = need_num(args[0])
            for a in args[1:]:
                b = need_num(a)
                if b == 0:
                    raise FasVMError("Divide by zero")
                if isinstance(acc, float) or isinstance(b, float):
                    acc = float(acc) / float(b)
                else:
                    acc = int(acc / b)
            return acc

        def rem(args: List[Any]) -> Any:
            a, b = args[0], args[1]
            if b == 0:
                raise FasVMError("Divide by zero")
            if isinstance(a, float) or isinstance(b, float):
                return math.fmod(float(a), float(b))
            return _i32(a - int(a / b) * b)

        @reg(
            [
                "+",
            ]
        )
        def _add(args):
            return add(args)

        @reg(["-"])
        def _sub(args):
            return sub(args)

        @reg(["*"])
        def _mul(args):
            return mul(args)

        @reg(["/"])
        def _div(args):
            return div(args)

        @reg(["rem"])
        def _rem(args):
            return rem(args)

        @reg(["1+"])
        def _inc1(args):
            a = need_num(args[0])
            return float(a) + 1.0 if isinstance(a, float) else _i32(a + 1)

        @reg(["1-"])
        def _dec1(args):
            a = need_num(args[0])
            return float(a) - 1.0 if isinstance(a, float) else _i32(a - 1)

        @reg(["abs"])
        def _abs(args):
            a = need_num(args[0])
            return abs(float(a)) if isinstance(a, float) else _i32(abs(a))

        @reg(["max"])
        def _max(args):
            return max(args)

        @reg(["min"])
        def _min(args):
            return min(args)

        @reg(["fix"])
        def _fix(args):
            return math.floor(float(args[0]))

        @reg(["float"])
        def _float(args):
            return float(args[0])

        @reg(["logand", "logior", "logxor"])
        def _bitop(args, _name=None):
            raise NotImplementedError

        def bitop(op):
            def fn(args):
                acc = int(args[0]) if args else 0
                for a in args[1:]:
                    b = int(a)
                    if op == "and":
                        acc &= b
                    elif op == "or":
                        acc |= b
                    else:
                        acc ^= b
                return _i32(acc)

            return fn

        B["logand"] = bitop("and")
        B["logior"] = bitop("or")
        B["logxor"] = bitop("xor")

        @reg(["lsh"])
        def _lsh(args):
            val, n = int(args[0]), int(args[1])
            return _i32(val << n if n >= 0 else val >> (-n))

        def chain_cmp(args: List[Any], cmp: Callable[[Any, Any], bool]) -> Any:
            if len(args) < 2:
                return True
            for a, b in zip(args, args[1:]):
                if is_number(a) and is_number(b):
                    ok = cmp(float(a), float(b)) if isinstance(a, float) or isinstance(b, float) else cmp(a, b)
                elif isinstance(a, str) and isinstance(b, str):
                    ok = cmp(a, b)
                else:
                    raise FasVMError(f"bad argument type for comparison: {format_value(a)}")
                if not ok:
                    return None
            return True

        @reg(["="])
        def _eqnum(args):
            if not args:
                return True
            for a, b in zip(args, args[1:]):
                if not equal_values(a, b) and not (is_number(a) and is_number(b) and float(a) == float(b)):
                    return None
            return True

        @reg(["/="])
        def _nenum(args):
            if not args:
                return None
            vals = list_to_py(args[0]) if False else args
            for i in range(len(vals)):
                for j in range(i + 1, len(vals)):
                    if equal_values(vals[i], vals[j]) or (
                        is_number(vals[i]) and is_number(vals[j]) and float(vals[i]) == float(vals[j])
                    ):
                        return None
            return True

        @reg(["<"])
        def _lt(args):
            return chain_cmp(args, lambda a, b: a < b)

        @reg(["<="])
        def _le(args):
            return chain_cmp(args, lambda a, b: a <= b)

        @reg([">"])
        def _gt(args):
            return chain_cmp(args, lambda a, b: a > b)

        @reg([">="])
        def _ge(args):
            return chain_cmp(args, lambda a, b: a >= b)

        @reg(["kwote"])
        def _kwote(args):
            return args[0] if args else None

        @reg(["null"])
        def _null(args):
            return None if truthy(args[0] if args else None) else True

        @reg(["not"])
        def _not(args):
            return None if truthy(args[0] if args else None) else True

        @reg(["atom"])
        def _atom(args):
            v = args[0] if args else None
            return None if isinstance(v, (list, Cons)) else True

        @reg(["listp"])
        def _listp(args):
            v = args[0] if args else None
            return True if v is None or isinstance(v, (list, Cons)) else None

        @reg(["consp"])
        def _consp(args):
            v = args[0] if args else None
            return True if isinstance(v, (list, Cons)) and list_to_py(v) else None

        @reg(["numberp"])
        def _numberp(args):
            return True if is_number(args[0]) else None

        @reg(["integerp"])
        def _integerp(args):
            return True if type(args[0]) is int else None

        @reg(["realp"])
        def _realp(args):
            return True if type(args[0]) is float else None

        @reg(["zerop"])
        def _zerop(args):
            return True if is_number(args[0]) and args[0] == 0 else None

        @reg(["minusp"])
        def _minusp(args):
            return True if is_number(args[0]) and args[0] < 0 else None

        @reg(["stringp"])
        def _stringp(args):
            return True if isinstance(args[0], str) else None

        @reg(["vl-stringp"])
        def _vl_stringp(args):
            return True if isinstance(args[0], str) else None

        @reg(["vl-consp"])
        def _vl_consp(args):
            return True if isinstance(args[0], (list, Cons)) and list_to_py(args[0]) else None

        @reg(["vl-numberp"])
        def _vl_numberp(args):
            return True if is_number(args[0]) else None

        @reg(["symbolp", "vl-symbolp"])
        def _symbolp(args):
            return True if isinstance(args[0], LSymbol) else None

        @reg(["eq"])
        def _eq(args):
            a, b = args[0], args[1]
            if isinstance(a, LSymbol) and isinstance(b, LSymbol):
                return True if a == b else None
            if a is b:
                return True
            if is_number(a) and is_number(b) and type(a) is type(b) and a == b:
                return True
            if isinstance(a, str) and isinstance(b, str) and a is b:
                return True
            if a is None and b is None:
                return True
            return None

        @reg(["equal"])
        def _equal(args):
            return True if equal_values(args[0], args[1]) else None

        @reg(["type"])
        def _type(args):
            v = args[0] if args else None
            if v is None:
                return LSymbol("NIL")
            if v is True:
                return LSymbol("T")
            if type(v) is int:
                return LSymbol("INT")
            if type(v) is float:
                return LSymbol("REAL")
            if isinstance(v, str):
                return LSymbol("STR")
            if isinstance(v, LSymbol):
                return LSymbol("SYM")
            if isinstance(v, (FunctionValue, UserClosure)) or self._resolve_function(v) is not None:
                return LSymbol("SUBR")
            if isinstance(v, (list, Cons)):
                return LSymbol("LIST")
            return LSymbol("UNKNOWN")

        @reg(["boundp"])
        def _boundp(args):
            v = args[0] if args else None
            if isinstance(v, LSymbol):
                key = v.name.upper()
                if key in self.dyn or key in self.globals:
                    return True
            return None

        @reg(["list"])
        def _list(args):
            return make_list(args)

        @reg(["cons"])
        def _cons(args):
            return cons_of(args[0], args[1] if len(args) > 1 else None)

        @reg(["car"])
        def _car(args):
            return car_of(args[0] if args else None)

        @reg(["cdr"])
        def _cdr(args):
            return cdr_of(args[0] if args else None)

        def _cxr(path: str):
            def fn(args):
                v = args[0] if args else None
                for ch in reversed(path):
                    v = car_of(v) if ch == "a" else cdr_of(v)
                return v

            return fn

        for name, path in {
            "caar": "aa",
            "cadr": "ad",
            "cdar": "da",
            "cddr": "dd",
            "caaar": "aaa",
            "caadr": "aad",
            "cadar": "ada",
            "caddr": "add",
            "cdaar": "daa",
            "cdadr": "dad",
            "cddar": "dda",
            "cdddr": "ddd",
            "cadddr": "addd",
        }.items():
            B[name.lower()] = _cxr(path)

        @reg(["last"])
        def _last(args):
            vals = list_to_py(args[0] if args else None)
            return vals[-1] if vals else None

        @reg(["length"])
        def _length(args):
            return len(list_to_py(args[0] if args else None))

        @reg(["reverse"])
        def _reverse(args):
            vals = list(list_to_py(args[0] if args else None))
            vals.reverse()
            return make_list(vals)

        @reg(["append"])
        def _append(args):
            out: List[Any] = []
            for a in args:
                out.extend(list_to_py(a))
            return make_list(out)

        @reg(["nth"])
        def _nth(args):
            n = int(args[0])
            vals = list_to_py(args[1] if len(args) > 1 else None)
            return vals[n] if 0 <= n < len(vals) else None

        @reg(["member"])
        def _member(args):
            needle = args[0]
            vals = list_to_py(args[1] if len(args) > 1 else None)
            for i, v in enumerate(vals):
                if equal_values(v, needle):
                    return make_list(vals[i:])
            return None

        @reg(["assoc"])
        def _assoc(args):
            key = args[0]
            vals = list_to_py(args[1] if len(args) > 1 else None)
            for item in vals:
                if isinstance(item, (list, Cons)):
                    k = car_of(item)
                    if equal_values(k, key):
                        return item
            return None

        @reg(["listp", "vl-list-length", "vl-list-length"])
        def _vl_list_length(args):
            return len(list_to_py(args[0] if args else None))

        @reg(["mapcar"])
        def _mapcar(args):
            fn = args[0]
            seqs = [list_to_py(a) for a in args[1:]]
            if not seqs:
                return None
            n = min(len(s) for s in seqs)
            out = []
            for i in range(n):
                out.append(self._call_value(fn, [s[i] for s in seqs]))
            return make_list(out)

        @reg(["apply"])
        def _apply(args):
            fn = args[0]
            arglist = list_to_py(args[1]) if len(args) > 1 else []
            return self._call_value(fn, arglist)

        @reg(["funcall"])
        def _funcall(args):
            fn = args[0] if args else None
            return self._call_value(fn, list(args[1:]))

        @reg(["eval"])
        def _eval(args):
            v = args[0] if args else None
            if isinstance(v, LSymbol):
                return self._read_var(v.name)
            if isinstance(v, (list, Cons)):
                return self._eval_data(v)
            return v

        @reg(["set"])
        def _set(args):
            sym = args[0] if args else None
            val = args[1] if len(args) > 1 else None
            if isinstance(sym, LSymbol):
                self._set_var(sym.name, val)
            elif isinstance(sym, str):
                self._set_var(sym, val)
            return val

        @reg(["setq"])
        def _setq_builtin(args):
            # rarely called as function; pairs
            val = None
            i = 0
            while i + 1 < len(args):
                sym = args[i]
                val = args[i + 1]
                if isinstance(sym, LSymbol):
                    self._set_var(sym.name, val)
                i += 2
            return val

        @reg(["strcat"])
        def _strcat(args):
            return "".join(format_value(a) for a in args)

        @reg(["strlen"])
        def _strlen(args):
            return len(str(args[0]) if args else "")

        @reg(["substr"])
        def _substr(args):
            s = str(args[0])
            start = int(args[1])
            length = int(args[2]) if len(args) > 2 else None
            # AutoLISP substr is 1-based; negative length counts from end
            if start <= 0:
                start = 1
            begin = start - 1
            if length is None:
                return s[begin:]
            if length < 0:
                return s[begin : len(s) + length]
            return s[begin : begin + length]

        @reg(["strcase"])
        def _strcase(args):
            s = str(args[0])
            mode = args[1] if len(args) > 1 else None
            # AutoLISP: default uppercase; non-nil flag (usually T) -> lowercase
            return s.lower() if truthy(mode) else s.upper()

        @reg(["strleft", "strtrim", "strright"])
        def _old_str(args):
            raise NotImplementedError

        B["strleft"] = lambda a: str(a[0])[: int(a[1])] if a else ""
        B["strright"] = lambda a: str(a[0])[-int(a[1]) :] if a and int(a[1]) else ("" if a else "")
        B["strtrim"] = lambda a: str(a[0]).strip(str(a[1]) if len(a) > 1 else " \t\r\n")

        @reg(["itoa"])
        def _itoa(args):
            return str(int(args[0]))

        @reg(["atoi"])
        def _atoi(args):
            s = str(args[0] if args else "").strip()
            m = re.match(r"[+-]?\d+", s)
            return int(m.group(0)) if m else 0

        @reg(["atof", "distof"])
        def _atof(args):
            s = str(args[0] if args else "").strip()
            m = re.match(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", s)
            return float(m.group(0)) if m else 0.0

        @reg(["ascii"])
        def _ascii(args):
            s = str(args[0]) if args else ""
            return ord(s[0]) if s else 0

        @reg(["chr"])
        def _chr(args):
            return chr(int(args[0]) & 0xFF)

        @reg(["print", "prin1", "princ", "prompt"])
        def _print(args):
            if not args:
                return None
            text = format_value(args[0]) if len(args) == 1 and True else format_value(args[0])
            self._write(text)
            return args[0]

        @reg(["terpri"])
        def _terpri(args):
            self._write("\n")
            return None

        @reg(["princ-to-string", "vl-princ-to-string"])
        def _princ_str(args):
            return format_value(args[0]) if args else ""

        @reg(["prin1-to-string", "vl-prin1-to-string"])
        def _prin1_str(args):
            return format_readable(args[0]) if args else ""

        @reg(["vl-symbol-name"])
        def _sym_name(args):
            v = args[0] if args else None
            if isinstance(v, LSymbol):
                return v.name
            if v is None:
                return "nil"
            if v is True:
                return "T"
            return format_value(v)

        @reg(["vl-symbol-value"])
        def _sym_value(args):
            v = args[0] if args else None
            if isinstance(v, LSymbol):
                return self._read_var(v.name)
            return None

        @reg(["vl-string-search"])
        def _str_search(args):
            pat = str(args[0])
            s = str(args[1])
            start = int(args[2]) if len(args) > 2 else 0
            pos = s.find(pat, start)
            return pos if pos >= 0 else None

        @reg(["vl-string-subst"])
        def _str_subst(args):
            new = str(args[0])
            old = str(args[1])
            s = str(args[2])
            start = int(args[3]) if len(args) > 3 else 0
            pos = s.find(old, start)
            if pos < 0:
                return s
            return s[:pos] + new + s[pos + len(old) :]

        @reg(["vl-string-trim"])
        def _str_trim(args):
            chars = str(args[0]) if args else " \t\r\n"
            s = str(args[1]) if len(args) > 1 else ""
            return s.strip(chars)

        @reg(["vl-string-left-trim"])
        def _str_ltrim(args):
            chars = str(args[0]) if args else " \t\r\n"
            s = str(args[1]) if len(args) > 1 else ""
            return s.lstrip(chars)

        @reg(["vl-string-right-trim"])
        def _str_rtrim(args):
            chars = str(args[0]) if args else " \t\r\n"
            s = str(args[1]) if len(args) > 1 else ""
            return s.rstrip(chars)

        @reg(["vl-string->list"])
        def _str_to_list(args):
            s = str(args[0]) if args else ""
            return make_list([ord(c) for c in s])

        @reg(["vl-list->string"])
        def _list_to_str(args):
            vals = list_to_py(args[0] if args else None)
            return "".join(chr(int(v) & 0xFF) for v in vals)

        @reg(["vl-string-elt"])
        def _str_elt(args):
            s = args[0] if args else None
            pos = args[1] if len(args) > 1 else None
            if isinstance(s, str) and isinstance(pos, int) and 0 <= pos < len(s):
                return ord(s[pos])
            return None

        @reg(["vl-string-position"])
        def _str_position(args):
            code = args[0] if args else None
            s = args[1] if len(args) > 1 else None
            start = args[2] if len(args) > 2 and isinstance(args[2], int) else 0
            from_end = bool(args[3]) if len(args) > 3 else False
            if isinstance(code, str) and len(code) == 1:
                code = ord(code)
            if not isinstance(s, str) or not isinstance(code, int) or not (0 <= code <= 0x10FFFF):
                return None
            ch = chr(code)
            start = max(0, min(len(s), start))
            if from_end:
                pos = s.rfind(ch, start)
            else:
                pos = s.find(ch, start)
            return pos if pos >= 0 else None

        @reg(["vl-string-mismatch"])
        def _str_mismatch(args):
            s1 = args[0] if args else None
            s2 = args[1] if len(args) > 1 else None
            p1 = args[2] if len(args) > 2 and isinstance(args[2], int) else 0
            p2 = args[3] if len(args) > 3 and isinstance(args[3], int) else 0
            ignore_case = bool(args[4]) if len(args) > 4 else False
            if not (isinstance(s1, str) and isinstance(s2, str)):
                return 0
            i = max(0, p1)
            j = max(0, p2)
            count = 0
            while i < len(s1) and j < len(s2):
                a, b = s1[i], s2[j]
                same = a.lower() == b.lower() if ignore_case else a == b
                if not same:
                    break
                count += 1
                i += 1
                j += 1
            return count

        @reg(["vl-string-translate"])
        def _str_translate(args):
            source = args[0] if args else None
            target = args[1] if len(args) > 1 else None
            text = args[2] if len(args) > 2 else None
            if not (isinstance(source, str) and isinstance(target, str) and isinstance(text, str)):
                return text if isinstance(text, str) else ""
            mapping: Dict[str, Optional[str]] = {}
            for i, ch in enumerate(source):
                if ch not in mapping:
                    mapping[ch] = target[i] if i < len(target) else None
            out: List[str] = []
            for ch in text:
                if ch in mapping:
                    rep = mapping[ch]
                    if rep is not None:
                        out.append(rep)
                else:
                    out.append(ch)
            return "".join(out)

        @reg(["vl-list*"])
        def _list_star(args):
            if not args:
                return None
            acc = args[-1]
            for item in reversed(args[:-1]):
                if acc is None:
                    acc = [item]
                elif isinstance(acc, list):
                    acc = [item] + acc
                else:
                    acc = Cons(item, acc)
            return acc

        @reg(["vl-list-length"])
        def _list_length(args):
            vals = args[0] if args else None
            if vals is None:
                return 0
            if isinstance(vals, list):
                return len(vals)
            if isinstance(vals, Cons):
                n = 0
                cur: Any = vals
                while isinstance(cur, Cons):
                    n += 1
                    cur = cur.cdr
                return n if cur is None else None
            return None

        @reg(["vl-stringp"])
        def _stringp(args):
            return True if args and isinstance(args[0], str) else None

        @reg(["vl-position"])
        def _vl_position(args):
            needle = args[0]
            vals = list_to_py(args[1] if len(args) > 1 else None)
            for i, v in enumerate(vals):
                if equal_values(v, needle):
                    return i
            return None

        @reg(["vl-remove"])
        def _vl_remove(args):
            needle = args[0]
            vals = list_to_py(args[1] if len(args) > 1 else None)
            return make_list([v for v in vals if not equal_values(v, needle)])

        @reg(["vl-remove-if", "vl-remove-if-not"])
        def _vl_remove_if(args):
            pred = args[0]
            vals = list_to_py(args[1] if len(args) > 1 else None)
            # caller knows whether it was if or not via wrapper below; override
            return make_list(vals)

        def remove_if(keep_matching: bool):
            def fn(args):
                pred = args[0]
                vals = list_to_py(args[1] if len(args) > 1 else None)
                out = []
                for v in vals:
                    hit = truthy(self._call_value(pred, [v]))
                    if hit == keep_matching:
                        out.append(v)
                return make_list(out)

            return fn

        B["vl-remove-if"] = remove_if(False)
        B["vl-remove-if-not"] = remove_if(True)

        @reg(["vl-every"])
        def _vl_every(args):
            pred = args[0]
            seqs = [list_to_py(a) for a in args[1:]]
            if not seqs:
                return True
            n = min(len(s) for s in seqs)
            for i in range(n):
                if not truthy(self._call_value(pred, [s[i] for s in seqs])):
                    return None
            return True

        @reg(["vl-some"])
        def _vl_some(args):
            pred = args[0]
            seqs = [list_to_py(a) for a in args[1:]]
            if not seqs:
                return None
            n = min(len(s) for s in seqs)
            for i in range(n):
                v = self._call_value(pred, [s[i] for s in seqs])
                if truthy(v):
                    return v
            return None

        @reg(["vl-member-if", "vl-member-if-not"])
        def _vl_member_if(args):
            pred = args[0]
            vals = list_to_py(args[1] if len(args) > 1 else None)
            for i, v in enumerate(vals):
                hit = truthy(self._call_value(pred, [v]))
                if B["vl-member-if"] is B.get("vl-member-if") and hit:
                    return make_list(vals[i:])
            return None

        def member_if(keep_matching: bool):
            def fn(args):
                pred = args[0]
                vals = list_to_py(args[1] if len(args) > 1 else None)
                for i, v in enumerate(vals):
                    hit = truthy(self._call_value(pred, [v]))
                    if hit == keep_matching:
                        return make_list(vals[i:])
                return None

            return fn

        B["vl-member-if"] = member_if(True)
        B["vl-member-if-not"] = member_if(False)

        @reg(["vl-sort"])
        def _vl_sort(args):
            vals = list(list_to_py(args[0] if args else None))
            fn = args[1] if len(args) > 1 else None
            if fn is None:
                vals.sort(key=lambda x: float(x) if is_number(x) else str(x))
            else:
                from functools import cmp_to_key

                def cmp(a, b):
                    r = self._call_value(fn, [a, b])
                    if is_number(r):
                        return int(r)
                    # AutoLISP comparator often '<' returning T/nil
                    # determine whether a < b by evaluating both ways
                    r2 = self._call_value(fn, [b, a])
                    if truthy(r):
                        return -1
                    if truthy(r2):
                        return 1
                    return 0

                vals.sort(key=cmp_to_key(cmp))
            return make_list(vals)

        @reg(["vl-sort-i"])
        def _vl_sort_i(args):
            vals = list(list_to_py(args[0] if args else None))
            fn = args[1] if len(args) > 1 else None
            idxs = list(range(len(vals)))
            from functools import cmp_to_key

            def cmp(i, j):
                a, b = vals[i], vals[j]
                if fn is None:
                    return -1 if a < b else (1 if a > b else 0)
                if truthy(self._call_value(fn, [a, b])):
                    return -1
                if truthy(self._call_value(fn, [b, a])):
                    return 1
                return 0

            idxs.sort(key=cmp_to_key(cmp))
            return make_list(idxs)

        @reg(["wcmatch"])
        def _wcmatch_builtin(args):
            s = str(args[0] if args else "")
            pat = str(args[1] if len(args) > 1 else "")
            return True if _wcmatch(s, pat) else None

        @reg(["vl-catch-all-apply"])
        def _catch_apply(args):
            fn = args[0]
            arglist = list_to_py(args[1]) if len(args) > 1 else []
            try:
                return self._call_value(fn, arglist)
            except Exception as exc:  # noqa: BLE001
                return CatchError(str(exc))

        @reg(["vl-catch-all-error-p"])
        def _catch_errp(args):
            return True if isinstance(args[0] if args else None, CatchError) else None

        @reg(["vl-catch-all-error-message"])
        def _catch_msg(args):
            v = args[0] if args else None
            return v.message if isinstance(v, CatchError) else ""

        @reg(["error"])
        def _error(args):
            msg = format_value(args[0]) if args else "error"
            raise FasVMError(msg)

        @reg(["exit", "quit", "abort"])
        def _exit(args):
            raise FasVMError("quit/exit")

        @reg(["assert"])
        def _assert(args):
            if not truthy(args[0] if args else None):
                raise FasVMError("assertion failed")
            return True

        @reg(["assert-true"])
        def _assert_true(args):
            if not truthy(args[0] if args else None):
                msg = format_value(args[1]) if len(args) > 1 else "assertion failed"
                raise FasVMError(msg)
            return True

        @reg(["assert-nil"])
        def _assert_nil(args):
            if truthy(args[0] if args else None):
                msg = format_value(args[1]) if len(args) > 1 else "assert-nil failed"
                raise FasVMError(msg)
            return True

        @reg(["assert-equal"])
        def _assert_equal(args):
            expected = args[0] if args else None
            actual = args[1] if len(args) > 1 else None
            if not equal_values(expected, actual):
                msg = (
                    format_value(args[2])
                    if len(args) > 2
                    else f"assert-equal failed: expected {format_value(expected)}, got {format_value(actual)}"
                )
                raise FasVMError(msg)
            return True

        # CAD / geometry basics (sufficient for common tests, no CAD backend)
        @reg(["distance"])
        def _distance(args):
            p1, p2 = args[0], args[1]
            a, b = list_to_py(p1), list_to_py(p2)
            n = max(len(a), len(b))
            a = a + [0] * (n - len(a))
            b = b + [0] * (n - len(b))
            return math.sqrt(sum((float(x) - float(y)) ** 2 for x, y in zip(a, b)))

        @reg(["angle"])
        def _angle(args):
            p1, p2 = args[0], args[1]
            a, b = list_to_py(p1), list_to_py(p2)
            return math.atan2(float(b[1]) - float(a[1]), float(b[0]) - float(a[0]))

        @reg(["polar"])
        def _polar(args):
            pt, ang, dist = args[0], float(args[1]), float(args[2])
            p = list_to_py(pt)
            if len(p) >= 3:
                return [p[0] + dist * math.cos(ang), p[1] + dist * math.sin(ang), p[2]]
            return [p[0] + dist * math.cos(ang), p[1] + dist * math.sin(ang)]

        @reg(["rtos", "angtos", "cvunit"])
        def _noop_cad(args):
            return ""

        @reg(["getvar"])
        def _getvar(args):
            return self.globals.get("__SYSVAR__" + str(args[0]).upper(), None)

        @reg(["setvar"])
        def _setvar(args):
            self.globals["__SYSVAR__" + str(args[0]).upper()] = args[1] if len(args) > 1 else None
            return args[1] if len(args) > 1 else None

        @reg(["command", "command-s"])
        def _command(args):
            return None

        @reg(["load", "vl-load-com"])
        def _load(args):
            return None

        @reg(["entlast", "entnext", "entget", "ssget", "getpoint", "getstring", "getreal", "getint", "getcorner"])
        def _cad_stub(args):
            return None

        @reg(["initget", "getkword", "redraw", "vport"])
        def _cad_noop(args):
            return None

        # register aliases for legacy names
        B["vl-string-left-trim"] = B["vl-string-left-trim"] if "vl-string-left-trim" in B else B["vl-string-trim"]
        # fix earlier placeholder str funcs (overwritten above)
        return B


def _wc_split_patterns(pattern: str) -> List[str]:
    """Split comma-separated wcmatch alternatives (inside ``[]`` not split)."""
    parts: List[str] = []
    start = 0
    i = 0
    n = len(pattern)
    in_class = False
    while i < n:
        ch = pattern[i]
        if ch in ("`", "\\"):
            i += 2
        elif ch == "[":
            in_class = True
            i += 1
        elif ch == "]":
            in_class = False
            i += 1
        elif ch == "," and not in_class:
            parts.append(pattern[start:i])
            i += 1
            start = i
        else:
            i += 1
    parts.append(pattern[start:])
    return parts


def _wc_compile(pattern: str) -> Tuple[bool, List[Any]]:
    """Compile one AutoLISP wildcard pattern to ``(negate, tokens)``."""
    negate = False
    i = 0
    n = len(pattern)
    if n > 0 and pattern[0] == "~":
        negate = True
        i = 1
    tokens: List[Any] = []
    while i < n:
        ch = pattern[i]
        if ch in ("`", "\\"):
            if i + 1 < n:
                tokens.append(("literal", pattern[i + 1]))
                i += 2
            else:
                i += 1
        elif ch == "*":
            tokens.append(("star",))
            i += 1
        elif ch == "?":
            tokens.append(("any",))
            i += 1
        elif ch == "#":
            tokens.append(("digit",))
            i += 1
        elif ch == "@":
            tokens.append(("alpha",))
            i += 1
        elif ch == ".":
            tokens.append(("nonalnum",))
            i += 1
        elif ch == "[":
            j = i + 1
            neg = False
            if j < n and pattern[j] == "~":
                neg = True
                j += 1
            ranges: List[Tuple[str, str]] = []
            chars: List[str] = []
            closed = False
            while j < n:
                c = pattern[j]
                if c == "]":
                    closed = True
                    j += 1
                    break
                if c in ("`", "\\"):
                    if j + 1 < n:
                        chars.append(pattern[j + 1])
                        j += 2
                    else:
                        j += 1
                    continue
                if j + 2 < n and pattern[j + 1] == "-" and pattern[j + 2] != "]":
                    ranges.append((c, pattern[j + 2]))
                    j += 3
                else:
                    chars.append(c)
                    j += 1
            if closed:
                tokens.append(("class", neg, ranges, chars))
                i = j
            else:
                tokens.append(("literal", "["))
                i += 1
        else:
            tokens.append(("literal", ch))
            i += 1
    return negate, tokens


def _wc_match_tokens(tokens: List[Any], text: str) -> bool:
    from functools import lru_cache

    n_tok = len(tokens)

    @lru_cache(maxsize=None)
    def m(ti: int, si: int) -> bool:
        if ti >= n_tok:
            return si >= len(text)
        tok = tokens[ti]
        kind = tok[0]
        if kind == "star":
            return any(m(ti + 1, k) for k in range(si, len(text) + 1))
        ch = text[si] if si < len(text) else None
        if ch is None:
            return False
        if kind == "any":
            return m(ti + 1, si + 1)
        if kind == "digit":
            return ch.isdigit() and m(ti + 1, si + 1)
        if kind == "alpha":
            return ch.isalpha() and m(ti + 1, si + 1)
        if kind == "nonalnum":
            return (not ch.isalnum()) and m(ti + 1, si + 1)
        if kind == "literal":
            return ch == tok[1] and m(ti + 1, si + 1)
        if kind == "class":
            _kind, neg, ranges, chars = tok
            hit = (ch in chars) or any(lo <= ch <= hi for lo, hi in ranges)
            if neg:
                hit = not hit
            return hit and m(ti + 1, si + 1)
        return False

    return m(0, 0)


def _wc_match_one(pattern: str, text: str) -> bool:
    negate, tokens = _wc_compile(pattern)
    hit = _wc_match_tokens(tokens, text)
    return (not hit) if negate else hit


def _wcmatch(text: str, pattern: str) -> bool:
    """AutoLISP ``wcmatch`` (case-sensitive, comma alternatives, classes)."""
    return any(_wc_match_one(pat, text) for pat in _wc_split_patterns(pattern))


# ---------------------------------------------------------------------------
# Convenience helpers
# ---------------------------------------------------------------------------


def run_fas_files(
    files: Sequence[str],
    evals: Optional[Sequence[str]] = None,
    print_last: bool = False,
) -> Tuple[int, str, str]:
    """Execute files/evals in a fresh VM; return ``(exit_code, stdout, stderr)``."""
    vm = FasVM()
    lines: List[str] = []
    try:
        for idx, path in enumerate(files):
            last = vm.load(path)
            # flush output produced while loading
            out = vm.clear_output()
            if out:
                lines.append(out)
            if print_last and idx == len(files) - 1:
                lines.append(format_value(last) + "\n")
        for expr in evals or []:
            val = vm.eval(expr)
            out = vm.clear_output()
            if out:
                lines.append(out)
            lines.append("=> " + format_value(val) + "\n")
        return 0, "".join(lines), ""
    except FasVMError as exc:
        vm.invoke_error_handler(str(exc))
        out = vm.clear_output()
        return 1, out + "".join(lines), f"Error: {exc}\n"
    except Exception as exc:  # noqa: BLE001
        vm.invoke_error_handler(str(exc))
        out = vm.clear_output()
        return 1, out + "".join(lines), f"Error: {type(exc).__name__}: {exc}\n"
