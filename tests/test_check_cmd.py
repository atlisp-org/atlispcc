"""Tests for ``atlispcc check`` / ``verify`` unified safety gate."""

import json
import os
import sys

import pytest

sys.path.insert(0, ".")

from compiler.check_cmd import check_file, run_check
from compiler.cli import main as cli_main


def _compile(src_path, out_path):
    from compiler.compile_cmd import cmd_compile

    cmd_compile(src_path, out_path)
    return out_path


def test_check_lsp_ok():
    res = check_file("tests/fun.lsp")
    assert res["kind"] == "lsp"
    assert res["ok"] is True
    assert res["errors"] == []
    assert res["info"]["nsyms"] > 0


def test_check_lsp_syntax_error():
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".lsp", delete=False, encoding="utf-8") as handle:
        handle.write("(defun broken () ")
        path = handle.name
    try:
        res = check_file(path)
        assert res["ok"] is False
        assert res["errors"]
    finally:
        os.unlink(path)


def test_check_fas_and_vlx(tmp_path):
    src = tmp_path / "a.lsp"
    src.write_text("(defun add (a b) (+ a b))\n(setq *top* 1)\n", encoding="utf-8")
    fas = tmp_path / "a.fas"
    _compile(str(src), str(fas))
    res = check_file(str(fas))
    assert res["ok"] is True
    assert res["info"]["nsyms"] > 0

    from compiler.vlx_builder import build_vlx

    vlx = tmp_path / "a.vlx"
    build_vlx([str(fas)], str(vlx))
    res_vlx = check_file(str(vlx))
    assert res_vlx["ok"] is True
    assert res_vlx["info"]["member_count"] == 1


def test_check_corrupt_fas_and_vlx(tmp_path):
    bad_fas = tmp_path / "bad.fas"
    bad_fas.write_bytes(b"not a fas")
    res = check_file(str(bad_fas))
    assert res["ok"] is False
    assert res["errors"]

    bad_vlx = tmp_path / "bad.vlx"
    bad_vlx.write_bytes(b"not a vlx")
    res2 = check_file(str(bad_vlx))
    assert res2["ok"] is False
    assert res2["errors"]


def test_check_json_sarif_and_strict(tmp_path, capsys):
    # unused local warning -> warning but ok; --strict makes it fail
    warn_lsp = tmp_path / "warn.lsp"
    warn_lsp.write_text("(defun f (x / unused) x)\n", encoding="utf-8")
    code = run_check([str(warn_lsp)], json_out=True)
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["warnings"] >= 1
    assert data["files"][0]["ok"] is True

    code = run_check([str(warn_lsp)], strict=True)
    assert code == 1
    capsys.readouterr()

    code = run_check([str(warn_lsp)], sarif=True)
    sarif = json.loads(capsys.readouterr().out)
    assert sarif["version"] == "2.1.0"
    assert sarif["runs"][0]["tool"]["driver"]["name"] == "atlispcc"
    assert sarif["runs"][0]["results"]


def test_check_cli_verify_alias(tmp_path, capsys):
    out = tmp_path / "ok.fas"
    _compile("tests/fun.lsp", str(out))
    old = sys.argv
    try:
        sys.argv = ["atlispcc", "verify", str(out)]
        rc = cli_main()
    finally:
        sys.argv = old
    assert rc == 0
    assert "[OK]" in capsys.readouterr().out


def test_check_report_file(tmp_path, capsys):
    report = tmp_path / "check.json"
    code = run_check(["tests/fun.lsp"], json_out=True, report_path=str(report))
    assert code == 0
    assert report.is_file()
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["ok"] is True


def _raw_fas(path, seg0, nsyms=1):
    """把任意 seg0 字节流与合法资源段写为 .fas（用于构造越界/UNK/warning 样本）。"""
    from compiler.fas_writer import FasWriter
    from compiler.resource_builder import ResourceBuilder
    from compiler.symbol_table import SymbolTable

    st = SymbolTable()
    st.get_or_add("a")
    seg1 = ResourceBuilder(st).build(func_offsets={}, module_code=b"", stub_format=True)
    FasWriter(st, date="2/3/26", salt="deterministic").write(
        str(path), seg0, seg1, nsyms=nsyms
    )
    return str(path)


def _opcode(name):
    from asm.opcodes import OPCODES

    for op, (op_name, _fmt) in OPCODES.items():
        if op_name == name:
            return op
    raise KeyError(name)


def _run_cli(argv):
    old = sys.argv
    try:
        sys.argv = ["atlispcc"] + argv
        return cli_main()
    finally:
        sys.argv = old


def test_verify_cli_fas_oob_and_unk_json(tmp_path, capsys):
    import struct

    oob = _raw_fas(tmp_path / "oob.fas", bytes([_opcode("PUSH_G")]) + struct.pack("<H", 250))
    assert _run_cli(["verify", oob, "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["command"] == "verify"
    assert data["ok"] is False
    assert data["summary"]["errors"] >= 1
    detail = data["files"][0]["error_details"][0]
    assert detail["severity"] == "error"
    assert detail["code"] == "symbol-out-of-range"
    assert detail["op"] == "PUSH_G"
    assert detail["offset"] == 0

    unk = _raw_fas(tmp_path / "unk.fas", b"\xfe\x00")
    assert _run_cli(["verify", unk, "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["files"][0]["ok"] is False
    assert any(d["code"] == "unk-opcode" for d in data["files"][0]["error_details"])
    assert any("UNK opcodes" in e for e in data["files"][0]["errors"])


def test_verify_cli_fas_warning_and_strict(tmp_path, capsys):
    import struct

    seg0 = bytes([_opcode("DEFUN"), 0, 0, 0, 0, _opcode("SET_LOCAL")]) + struct.pack("<H", 7)
    warn_fas = _raw_fas(tmp_path / "warn.fas", seg0)
    assert _run_cli(["verify", warn_fas, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    res = data["files"][0]
    assert res["ok"] is True
    assert res["errors"] == []
    assert res["warnings"]
    detail = res["warning_details"][0]
    assert detail["severity"] == "warning"
    assert detail["code"] == "local-index"
    assert detail["op"] == "SET_LOCAL"

    assert _run_cli(["verify", warn_fas, "--strict"]) == 1
    out = capsys.readouterr().out
    assert "warning:" in out
    assert "Summary: 1/1 files OK" in out


def test_verify_cli_bad_vlx_member_and_zelx(tmp_path, capsys):
    import struct

    from compiler.vlx_builder import VlxLoadSpec, VlxMember, pack_vlx
    from tools.zelx_build import build_zelx

    # 正常 .zelx：从编译产物生成后可由 verify 恢复并校验
    src = tmp_path / "z.lsp"
    src.write_text("(defun add (a b) (+ a b))\n", encoding="utf-8")
    fas = tmp_path / "z.fas"
    _compile(str(src), str(fas))
    capsys.readouterr()  # drain cmd_compile output
    zelx = tmp_path / "z.zelx"
    build_zelx(str(fas), str(zelx), key_prefix=b"\x01\x02\x03\x04\x05\x06\x07\x08")
    res = check_file(str(zelx))
    assert res["kind"] == "zelx"
    assert res["ok"] is True
    assert res["info"]["nsyms"] > 0

    # 坏 .vlx 成员（PUSH_G 越界）→ 逐成员定位到 offset/opcode
    bad_fas = _raw_fas(tmp_path / "oob.fas", bytes([_opcode("PUSH_G")]) + struct.pack("<H", 250))
    payload = open(bad_fas, "rb").read()
    vlx = tmp_path / "bad-member.vlx"
    data = pack_vlx(
        [
            VlxMember.load(VlxLoadSpec().render()),
            VlxMember.fas4("oob.fas", payload),
        ]
    )
    vlx.write_bytes(data)
    assert _run_cli(["verify", str(vlx), "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    entry = report["files"][0]
    assert entry["kind"] == "vlx"
    assert entry["ok"] is False
    assert entry["error_details"][0]["code"] == "symbol-out-of-range"
    assert entry["info"]["members"][0]["ok"] is False
    assert entry["info"]["members"][0]["warning_details"] == []


def test_check_io_usage_errors_return_2(tmp_path, capsys):
    missing = tmp_path / "missing.fas"
    assert run_check([str(missing)], json_out=True) == 2
    data = json.loads(capsys.readouterr().out)
    assert data["files"][0]["io_error"] is True
    assert data["ok"] is False

    txt = tmp_path / "plain.txt"
    txt.write_text("hello", encoding="utf-8")
    assert run_check([str(txt)]) == 2
    capsys.readouterr()
