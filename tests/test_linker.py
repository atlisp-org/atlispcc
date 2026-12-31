"""Tests for the FAS4 linker — merging multiple .fas files."""
import os
import tempfile

import pytest
from compiler.linker import link_fas
from compiler.cli import cmd_compile as compile_lsp
from decompiler.fas4_decompiler import Fas4Parser, Disassembler, ControlFlowAnalyzer, LispGenerator, is_compact_stub


def _compile(source: str) -> str:
    fas = os.path.join(tempfile.gettempdir(), 'test_lk_' + os.urandom(4).hex() + '.fas')
    compile_lsp(source, fas)
    return fas


def _decompile(path: str) -> str:
    parser = Fas4Parser()
    fas = parser.parse(path)
    disasm = Disassembler(short_subr=is_compact_stub(fas.bytecode, fas.function_catalog))
    instrs = disasm.disassemble(fas.bytecode, fas.nsyms)
    cfa = ControlFlowAnalyzer(instrs, fas.function_catalog)
    funcs = cfa.find_functions()
    gen = LispGenerator(fas)
    return gen.generate(funcs, path)


def test_link_two_basic_files():
    """Link two simple .fas files, verify both functions present."""
    src1 = """(defun add (a b) (+ a b))
"""
    src2 = """(defun mul (a b) (* a b))
"""
    fas1 = _compile(src1)
    fas2 = _compile(src2)

    out = os.path.join(tempfile.gettempdir(), 'test_lk_out.fas')

    try:
        link_fas([fas1, fas2], out, verbose=True)
        code = _decompile(out)
        assert 'defun add' in code.lower() or '(add' in code.lower()
        assert 'defun mul' in code.lower() or '(mul' in code.lower()
    finally:
        for p in [fas1, fas2, out]:
            if os.path.exists(p):
                os.unlink(p)


def test_link_cross_file_call():
    """Function in file2 calls function from file1."""
    src1 = """(defun square (x) (* x x))
"""
    src2 = """(defun sum-squares (a b) (+ (square a) (square b)))
"""
    fas1 = _compile(src1)
    fas2 = _compile(src2)

    out = os.path.join(tempfile.gettempdir(), 'test_lk_cross.fas')

    try:
        link_fas([fas1, fas2], out)
        code = _decompile(out)
        assert 'square' in code.lower()
        assert 'sum-squares' in code.lower()
    finally:
        for p in [fas1, fas2, out]:
            if os.path.exists(p):
                os.unlink(p)


def test_link_shared_builtins():
    """Both files use same builtins; merged symbol table dedups."""
    src1 = """(defun greet (name) (strcat "Hello, " name))
"""
    src2 = """(defun farewell (name) (strcat "Goodbye, " name))
"""
    fas1 = _compile(src1)
    fas2 = _compile(src2)

    out = os.path.join(tempfile.gettempdir(), 'test_lk_shared.fas')

    try:
        link_fas([fas1, fas2], out)
        code = _decompile(out)
        assert 'strcat' in code
    finally:
        for p in [fas1, fas2, out]:
            if os.path.exists(p):
                os.unlink(p)


def test_link_three_files():
    """Link three files."""
    src1 = """(defun f1 (x) (+ x 1))
"""
    src2 = """(defun f2 (x) (+ x 2))
"""
    src3 = """(defun f3 (x) (+ x 3))
"""
    fas_list = [_compile(s) for s in [src1, src2, src3]]
    out = os.path.join(tempfile.gettempdir(), 'test_lk_three.fas')

    try:
        link_fas(fas_list, out)
        code = _decompile(out)
        assert '(f1' in code.lower() or 'f1' in code
        assert '(f2' in code.lower() or 'f2' in code
    finally:
        for p in fas_list + [out]:
            if os.path.exists(p):
                os.unlink(p)


def test_link_result_is_valid_fas():
    """Linked output is a valid FAS that can be parsed and decompiled."""
    src1 = """(defun inc (x) (+ x 1))
"""
    src2 = """(defun dec (x) (- x 1))
"""
    fas1 = _compile(src1)
    fas2 = _compile(src2)

    out = os.path.join(tempfile.gettempdir(), 'test_lk_valid.fas')

    try:
        link_fas([fas1, fas2], out)
        parser = Fas4Parser()
        fas = parser.parse(out)
        from compiler.linker import _extract_functions
        assert fas.nsyms > 0
        assert len(fas.bytecode) > 0
        assert len(_extract_functions(fas)) >= 2
    finally:
        for p in [fas1, fas2, out]:
            if os.path.exists(p):
                os.unlink(p)


def test_link_with_constants():
    """Files with string/integer constants get correct merged symbols."""
    src1 = """(defun hi () (princ "Hello"))
"""
    src2 = """(defun bye () (princ "Goodbye"))
"""
    fas1 = _compile(src1)
    fas2 = _compile(src2)

    out = os.path.join(tempfile.gettempdir(), 'test_lk_const.fas')

    try:
        link_fas([fas1, fas2], out)
        code = _decompile(out)
        assert 'Hello' in code or '"Hello"' in code
        assert 'Goodbye' in code or '"Goodbye"' in code
    finally:
        for p in [fas1, fas2, out]:
            if os.path.exists(p):
                os.unlink(p)


def test_link_needs_two_inputs():
    """Link must have at least 2 inputs."""
    import pytest
    with pytest.raises(ValueError):
        link_fas(['single.fas'], '/dev/null')


def test_link_function_name_collision_warns(capsys):
    """Duplicate function names across files emit a warning."""
    src1 = """(defun foo (x) (+ x 1))
"""
    src2 = """(defun foo (x) (* x 100))
"""
    fas1 = _compile(src1)
    fas2 = _compile(src2)

    out = os.path.join(tempfile.gettempdir(), 'test_lk_collision.fas')

    try:
        link_fas([fas1, fas2], out)
        captured = capsys.readouterr()
        assert 'function name collision' in captured.err
        assert 'foo' in captured.err or 'FOO' in captured.err
        code = _decompile(out)
        assert 'defun foo' in code or '(foo' in code.lower()
    finally:
        for p in [fas1, fas2, out]:
            if os.path.exists(p):
                os.unlink(p)


def test_link_command_name_collision_warns(capsys):
    """Duplicate C: command names across files emit a warning."""
    src1 = """(defun c:run () (princ "one"))
"""
    src2 = """(defun c:run () (princ "two"))
"""
    fas1 = _compile(src1)
    fas2 = _compile(src2)

    out = os.path.join(tempfile.gettempdir(), 'test_lk_cmd.fas')

    try:
        link_fas([fas1, fas2], out)
        captured = capsys.readouterr()
        assert 'function name collision' in captured.err
        assert 'c:run' in captured.err or 'C:RUN' in captured.err
    finally:
        for p in [fas1, fas2, out]:
            if os.path.exists(p):
                os.unlink(p)


def test_link_first_definition_wins(capsys):
    """Colliding function keeps the FIRST definition's behavior."""
    src1 = """(defun foo (x) (+ x 1))
(defun call-foo (x) (foo x))
"""
    src2 = """(defun foo (x) (* x 100))
"""
    fas1 = _compile(src1)
    fas2 = _compile(src2)

    out = os.path.join(tempfile.gettempdir(), 'test_lk_first.fas')

    try:
        link_fas([fas1, fas2], out)
        capsys.readouterr()  # discard warning
        code = _decompile(out)
        # 首次定义（foo 体 + 1）保留；重复定义（* 100）不泄露。
        # 注：反编译参数名有 3.4 缺陷（x 可能解析为其它符号），断言兼容参数名。
        assert 'foo_2' not in code, f'duplicate function leaked: {code}'
        assert '* 100' not in code, f'duplicate definition leaked: {code}'
        assert '(+ foo 1)' in code or '+ x 1' in code or '+ 1' in code, f'first definition lost: {code}'
    finally:
        for p in [fas1, fas2, out]:
            if os.path.exists(p):
                os.unlink(p)


#: 链接器 CAD golden 回归：合并多文件的输出与 CAD `vlisp-compile` 直接编译
#: 同源码逐字节一致（seg0 + sec2 + nsyms + sec2_items）。
#: golden 由 AutoCAD 24.1s `vlisp-compile 'st` 生成（tests/cad/link/*_cad.fas，
#: 2026-08-08）。CAD 真机验证：add/mul、square/sum-squares、f1/f2/f3 均可调用。
LINK_GOLDEN_PAIRS = [
    # (golden 名, [输入源码列表])
    ('addmul', ['(defun add (a b) (+ a b))\n', '(defun mul (a b) (* a b))\n']),
    ('sqsum',
     ['(defun square (x) (* x x))\n',
      '(defun sum-squares (a b) (+ (square a) (square b)))\n']),
    ('three',
     ['(defun f1 (x) (+ x 1))\n', '(defun f2 (x) (+ x 2))\n',
      '(defun f3 (x) (+ x 3))\n']),
]


@pytest.mark.parametrize('name,srcs', LINK_GOLDEN_PAIRS,
                         ids=[p[0] for p in LINK_GOLDEN_PAIRS])
def test_link_byte_identity_with_cad_golden(name, srcs):
    """链接多文件输出与 CAD 直接编译同源码逐字节一致。

    §3.6 回归：分隔符（16 vs 01 00 16）、参数绑定/读取槽（合并 gvar 槽-1 /
    参数逆序 nsyms-1-arg_rev）、sec2_items（2*nfuncs+2）等修复的守卫。
    链接器此前输出在 CAD 真机功能错误（add/square/sum-squares 调用失败），
    修复后 byte-identity 且 CAD 真机全部可调用。
    """
    _BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cad', 'link')
    golden = os.path.join(_BASE, f'{name}_cad.fas')
    if not os.path.exists(golden):
        pytest.skip(f'missing linker golden: {golden}')
    fas_list = [_compile(s) for s in srcs]
    out = os.path.join(tempfile.gettempdir(), f'test_lk_golden_{name}.fas')
    try:
        link_fas(fas_list, out)
        ours = Fas4Parser().parse(out)
        ref = Fas4Parser().parse(golden)
        assert ours.nsyms == ref.nsyms, f'{name}: nsyms {ours.nsyms} != {ref.nsyms}'
        assert ours.bytecode == ref.bytecode, (
            f'{name}: seg0 differs from CAD golden\n'
            f'  ours: {ours.bytecode.hex()}\n  CAD : {ref.bytecode.hex()}'
        )
        assert ours.sec2_data == ref.sec2_data, f'{name}: sec2 differs'
        assert ours.sec2_items == ref.sec2_items, (
            f'{name}: sec2_items {ours.sec2_items} != {ref.sec2_items}'
        )
    finally:
        for p in fas_list + [out]:
            if os.path.exists(p):
                os.unlink(p)


# ── Route C: top-level (module code) merging ────────────────────────────

def _tmp_fas(tag: str) -> str:
    return os.path.join(tempfile.gettempdir(), f"test_lk_{tag}_" + os.urandom(4).hex() + ".fas")


def _module_map(path: str):
    from compiler._gvar_map import build_module_gvar_map

    fas = Fas4Parser().parse(path)
    return fas, build_module_gvar_map(fas.sec2_data)


def test_link_merges_top_level_expressions():
    """`--merge-top-level` keeps top-level setq in the merged module code."""
    from compiler.linker import _split_module_code

    src1 = '(defun ma (x) (+ x 1))\n(setq *loaded-a* (list "A" 1))\n'
    src2 = '(defun mb (y) (* y 2))\n(setq *loaded-b* (list "B" 2))\n'
    f1, f2 = _compile(src1), _compile(src2)
    out = _tmp_fas("top")
    try:
        link_fas([f1, f2], out, merge_top_level=True)
        fas, modmap = _module_map(out)
        assert "*LOADED-A*" in modmap, modmap
        assert "*LOADED-B*" in modmap, modmap

        mc = _split_module_code(fas)
        insts = Disassembler(short_subr=False).disassemble(mc, fas.nsyms)
        setq_targets = {i.operands[0] for i in insts if i.op_name == "SETQ_G"}
        assert modmap["*LOADED-A*"] in setq_targets
        assert modmap["*LOADED-B*"] in setq_targets
    finally:
        for p in (f1, f2, out):
            if os.path.exists(p):
                os.unlink(p)


def test_link_merges_control_flow_top_level():
    """Control-flow top-level module code (if/while/let) is merged and runnable."""
    from compiler.fas_vm import run_fas_files

    src1 = "(setq *x* 1)\n(if (> *x* 0) (setq *y* 10) (setq *y* 20))\n(defun ma (n) (+ n *x* *y*))\n"
    src2 = "(setq *z* 5)\n(while (< *z* 8) (setq *z* (1+ *z*)))\n(defun mb () (+ (ma 1) *z*))\n"
    f1, f2 = _compile(src1), _compile(src2)
    out = _tmp_fas("control")
    try:
        link_fas([f1, f2], out, merge_top_level=True)
        rc, stdout, err = run_fas_files([out], evals=["(ma 1)", "(mb)", "*x*", "*y*", "*z*"])
        assert rc == 0, err
        assert "=> 12" in stdout and "=> 20" in stdout
        assert "=> 8" in stdout
    finally:
        for p in (f1, f2, out):
            if os.path.exists(p):
                os.unlink(p)


def test_link_warns_when_top_level_dropped(capsys):
    src1 = "(defun ma (x) (+ x 1))\n(setq *loaded-a* 1)\n"
    src2 = "(defun mb (y) (* y 2))\n"
    f1, f2 = _compile(src1), _compile(src2)
    out = _tmp_fas("warn")
    try:
        link_fas([f1, f2], out)
        captured = capsys.readouterr()
        assert "top-level expressions" in captured.err
        assert "--merge-top-level" in captured.err
    finally:
        for p in (f1, f2, out):
            if os.path.exists(p):
                os.unlink(p)


def test_link_balances_tail_top_level_statement():
    """A tail `princ` (leaves a value) gets a trailing POP, not a broken stack."""
    src1 = '(defun ma (x) (+ x 1))\n(princ "hi")\n'
    src2 = "(defun mb (y) (* y 2))\n"
    f1, f2 = _compile(src1), _compile(src2)
    out = _tmp_fas("tail")
    try:
        link_fas([f1, f2], out, merge_top_level=True)
        fas, modmap = _module_map(out)
        assert "PRINC" in modmap, modmap
        assert Fas4Parser().parse(out).bytecode
    finally:
        for p in (f1, f2, out):
            if os.path.exists(p):
                os.unlink(p)


def test_link_merges_top_level_chinese_strings():
    """Non-ASCII strings survive the module-code remap (GBK round-trip)."""
    src1 = '(defun za () 1)\n(setq *中文甲* (list "你好" 1))\n'
    src2 = '(defun zb () 2)\n(setq *中文乙* (list "世界" 2))\n'
    f1 = os.path.join(tempfile.gettempdir(), "test_lk_za_" + os.urandom(4).hex() + ".fas")
    f2 = os.path.join(tempfile.gettempdir(), "test_lk_zb_" + os.urandom(4).hex() + ".fas")
    compile_lsp(src1, f1, encoding="gbk")
    compile_lsp(src2, f2, encoding="gbk")
    out = _tmp_fas("zh")
    try:
        link_fas([f1, f2], out, merge_top_level=True, encoding="gbk")
        _fas, modmap = _module_map(out)
        assert "*中文甲*" in modmap, modmap
        assert "*中文乙*" in modmap, modmap
        assert "你好" in modmap, modmap
        assert "世界" in modmap, modmap
    finally:
        for p in (f1, f2, out):
            if os.path.exists(p):
                os.unlink(p)


# ── P1-5: control-flow (if/while/let/foreach) + command registration ──────

def test_link_merges_foreach_top_level():
    """Top-level foreach blocks from multiple files merge and execute in order."""
    from compiler.fas_vm import run_fas_files

    src1 = (
        "(setq *items* nil)\n"
        "(foreach x (list 1 2 3) (setq *items* (cons x *items*)))\n"
        "(defun ma () *items*)\n"
    )
    src2 = (
        "(setq *sum* 0)\n"
        "(foreach y (list 4 5) (setq *sum* (+ *sum* y)))\n"
        "(defun mb () *sum*)\n"
    )
    f1, f2 = _compile(src1), _compile(src2)
    out = _tmp_fas("foreach")
    try:
        link_fas([f1, f2], out, merge_top_level=True)
        rc, stdout, err = run_fas_files([out], evals=["(ma)", "(mb)"])
        assert rc == 0, err
        assert "=> (3 2 1)" in stdout
        assert "=> 9" in stdout
    finally:
        for p in (f1, f2, out):
            if os.path.exists(p):
                os.unlink(p)


def test_link_merges_let_top_level():
    """Top-level LET binders remap to merged module slots correctly."""
    from compiler.fas_vm import run_fas_files

    src1 = (
        "(setq *v* 0)\n"
        "(let ((y 4)) (setq *v* (+ y 1)))\n"
        "(defun ma () *v*)\n"
    )
    src2 = (
        "(setq *w* 0)\n"
        "(let ((z 10)) (setq *w* (* z 2)))\n"
        "(defun mb () *w*)\n"
    )
    f1, f2 = _compile(src1), _compile(src2)
    out = _tmp_fas("let")
    try:
        link_fas([f1, f2], out, merge_top_level=True)
        rc, stdout, err = run_fas_files([out], evals=["(ma)", "(mb)", "*v*", "*w*"])
        assert rc == 0, err
        assert "=> 5" in stdout
        assert "=> 20" in stdout
        # top-level let survives decompilation (roundtrip-friendly)
        code = _decompile(out)
        assert "(let ((y 4))" in code
        assert "(let ((z 10))" in code
    finally:
        for p in (f1, f2, out):
            if os.path.exists(p):
                os.unlink(p)


def test_link_merges_command_registration_groups():
    """Command functions keep CAD vl-ACAD-defun registration after linking."""
    from compiler.fas_vm import run_fas_files

    src1 = (
        '(setq *v* 1)\n'
        '(defun c:hello () (princ "hello"))\n'
        '(princ "top")\n'
    )
    src2 = (
        '(defun helper () 42)\n'
        '(setq *other* 7)\n'
    )
    f1, f2 = _compile(src1), _compile(src2)
    out = _tmp_fas("cmd")
    try:
        link_fas([f1, f2], out, merge_top_level=True)
        fas, modmap = _module_map(out)
        from compiler.linker import _split_module_code

        assert "VL-ACAD-DEFUN" in modmap, modmap
        mc = _split_module_code(fas)
        insts = Disassembler(short_subr=False).disassemble(mc, fas.nsyms)
        vl_slot = modmap["VL-ACAD-DEFUN"]
        cmd_slot = modmap["C:HELLO"]
        # Command registration: PUSH_G c; USUBR(1, vl); PUSH_NIL; POP; PUSH_G c
        has_cmd_reg = any(
            inst.op_name == "USUBR"
            and len(inst.operands) >= 2
            and int(inst.operands[0]) == 1
            and int(inst.operands[1]) == vl_slot
            for inst in insts
        )
        assert has_cmd_reg, [(i.op_name, i.operands) for i in insts]
        assert any(
            inst.op_name == "PUSH_G"
            and inst.operands
            and int(inst.operands[0]) == cmd_slot
            for inst in insts
        )
        rc, stdout, err = run_fas_files(
            [out], evals=["(c:hello)", "(helper)", "*v*", "*other*"]
        )
        assert rc == 0, err
        assert "hello=> hello" in stdout
        assert "=> 42" in stdout
        assert "=> 1" in stdout
        assert "=> 7" in stdout
    finally:
        for p in (f1, f2, out):
            if os.path.exists(p):
                os.unlink(p)


def test_link_merges_command_only_files_without_top_level():
    """--merge-top-level still emits command registration when no top forms."""
    from compiler.fas_vm import run_fas_files

    src1 = '(defun c:one () (princ "1"))\n'
    src2 = '(defun c:two () (princ "2"))\n'
    f1, f2 = _compile(src1), _compile(src2)
    out = _tmp_fas("cmdonly")
    try:
        link_fas([f1, f2], out, merge_top_level=True)
        _fas, modmap = _module_map(out)
        assert "VL-ACAD-DEFUN" in modmap, modmap
        rc, stdout, err = run_fas_files([out], evals=["(c:one)", "(c:two)"])
        assert rc == 0, err
        assert "1=> 1" in stdout
        assert "2=> 2" in stdout
    finally:
        for p in (f1, f2, out):
            if os.path.exists(p):
                os.unlink(p)


def test_link_merges_mixed_control_flow_and_commands():
    """Mixed if/while/foreach/let + command function merge with correct semantics."""
    from compiler.fas_vm import run_fas_files

    src1 = (
        "(setq *v* 5)\n"
        "(if *v* (setq *flag* 10) (setq *flag* 20))\n"
        "(let ((y 2)) (setq *sum* (+ *v* y)))\n"
        "(foreach i (list 1 2) (setq *sum* (+ *sum* i)))\n"
        "(while (< *flag* 12) (setq *flag* (1+ *flag*)))\n"
        '(defun c:show () (princ "cmd"))\n'
        "(defun ma () (list *sum* *flag*))\n"
    )
    src2 = (
        "(defun mb () 42)\n"
        "(setq *other* 7)\n"
    )
    f1, f2 = _compile(src1), _compile(src2)
    out = _tmp_fas("mixed")
    try:
        link_fas([f1, f2], out, merge_top_level=True)
        rc, stdout, err = run_fas_files(
            [out], evals=["(c:show)", "(ma)", "(mb)", "*other*"]
        )
        assert rc == 0, err
        assert "cmd=> cmd" in stdout
        assert "=> (10 12)" in stdout
        assert "=> 42" in stdout
        assert "=> 7" in stdout
    finally:
        for p in (f1, f2, out):
            if os.path.exists(p):
                os.unlink(p)


def test_link_merges_mid_control_flow_between_defuns():
    """Top-level control flow between defuns relocates branches across gaps."""
    from compiler.fas_vm import run_fas_files

    src1 = (
        "(defun f1 () 1)\n"
        "(setq *v* 1)\n"
        "(if *v* (setq *flag* 10) (setq *flag* 20))\n"
        "(defun f2 () *flag*)\n"
    )
    src2 = "(defun mb () 42)\n(setq *other* 7)\n"
    f1, f2 = _compile(src1), _compile(src2)
    out = _tmp_fas("midif")
    try:
        link_fas([f1, f2], out, merge_top_level=True)
        rc, stdout, err = run_fas_files(
            [out], evals=["(f1)", "(f2)", "(mb)", "*other*"]
        )
        assert rc == 0, err
        assert "=> 1" in stdout
        assert "=> 10" in stdout
        assert "=> 42" in stdout
        assert "=> 7" in stdout
    finally:
        for p in (f1, f2, out):
            if os.path.exists(p):
                os.unlink(p)
