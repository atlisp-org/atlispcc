"""``atlispcc diff``：FAS / ZELX / VLX / LSP 结构化对比。

用途：版本升级排查、CAD golden 对拍、优化器/反编译回归定位、VLX 成员对比。
输出支持文本与 ``--json``；退出码 0 = 完全相同，1 = 存在差异，2 = 参数/读取错误。
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import tempfile
from typing import Any, Dict, List, Optional, Tuple

__all__ = ["diff_files", "run_diff"]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _first_diff(a: bytes, b: bytes) -> Optional[int]:
    n = min(len(a), len(b))
    for i in range(n):
        if a[i] != b[i]:
            return i
    if len(a) != len(b):
        return n
    return None


def _diff_fas(path_a: str, path_b: str) -> Dict[str, Any]:
    from decompiler.fas4_decompiler import Fas4Parser, extract_stub_function_names

    fas_a = Fas4Parser().parse(path_a)
    fas_b = Fas4Parser().parse(path_b)
    seg0_diff = _first_diff(bytes(fas_a.bytecode), bytes(fas_b.bytecode))
    seg1_diff = _first_diff(bytes(fas_a.sec2_data), bytes(fas_b.sec2_data))
    symbols_a = [str(s) for s in fas_a.symbols]
    symbols_b = [str(s) for s in fas_b.symbols]
    set_a, set_b = set(symbols_a), set(symbols_b)
    func_a = set(extract_stub_function_names(fas_a).values())
    func_b = set(extract_stub_function_names(fas_b).values())
    differences: List[str] = []
    if fas_a.nsyms != fas_b.nsyms:
        differences.append(f"nsyms differs: {fas_a.nsyms} vs {fas_b.nsyms}")
    if len(fas_a.bytecode) != len(fas_b.bytecode):
        differences.append(f"seg0 size differs: {len(fas_a.bytecode)} vs {len(fas_b.bytecode)}")
    if seg0_diff is not None:
        differences.append(f"seg0 differs at offset 0x{seg0_diff:x}")
    if len(fas_a.sec2_data) != len(fas_b.sec2_data):
        differences.append(f"seg1(decrypted) size differs: {len(fas_a.sec2_data)} vs {len(fas_b.sec2_data)}")
    if seg1_diff is not None:
        differences.append(f"seg1 differs at offset 0x{seg1_diff:x}")
    if fas_a.sec2_items != fas_b.sec2_items:
        differences.append(f"sec2 items differs: {fas_a.sec2_items} vs {fas_b.sec2_items}")
    if func_a != func_b:
        differences.append("function set differs")
    only_sym_a = sorted(set_a - set_b)
    only_sym_b = sorted(set_b - set_a)
    if only_sym_a or only_sym_b:
        differences.append("symbol set differs")
    identical = (
        not differences
        and bytes(fas_a.bytecode) == bytes(fas_b.bytecode)
        and bytes(fas_a.sec2_data) == bytes(fas_b.sec2_data)
    )
    return {
        "kind": "fas",
        "a": path_a,
        "b": path_b,
        "identical": identical,
        "differences": differences,
        "nsyms": {"a": fas_a.nsyms, "b": fas_b.nsyms},
        "seg0": {
            "size_a": len(fas_a.bytecode),
            "size_b": len(fas_b.bytecode),
            "sha_a": _sha(bytes(fas_a.bytecode)),
            "sha_b": _sha(bytes(fas_b.bytecode)),
            "first_diff": seg0_diff,
        },
        "seg1": {
            "size_a": len(fas_a.sec2_data),
            "size_b": len(fas_b.sec2_data),
            "sha_a": _sha(bytes(fas_a.sec2_data)),
            "sha_b": _sha(bytes(fas_b.sec2_data)),
            "first_diff": seg1_diff,
            "items_a": fas_a.sec2_items,
            "items_b": fas_b.sec2_items,
        },
        "symbols": {
            "count_a": len(symbols_a),
            "count_b": len(symbols_b),
            "only_a": only_sym_a,
            "only_b": only_sym_b,
        },
        "functions": {
            "only_a": sorted(func_a - func_b),
            "only_b": sorted(func_b - func_a),
        },
        "catalog": {
            "a": fas_a.function_catalog,
            "b": fas_b.function_catalog,
        },
    }


def _diff_zelx(path_a: str, path_b: str) -> Dict[str, Any]:
    from tools.zelx_to_fas import zelx_to_fas

    tmpdir = tempfile.mkdtemp(prefix="atlispcc_diff_zelx_")
    try:
        fa = os.path.join(tmpdir, "a.fas")
        fb = os.path.join(tmpdir, "b.fas")
        zelx_to_fas(path_a, fa)
        zelx_to_fas(path_b, fb)
        res = _diff_fas(fa, fb)
        res["kind"] = "zelx"
        res["a"] = path_a
        res["b"] = path_b
        # raw container comparison too
        raw_a, raw_b = open(path_a, "rb").read(), open(path_b, "rb").read()
        res["raw"] = {
            "size_a": len(raw_a),
            "size_b": len(raw_b),
            "sha_a": _sha(raw_a),
            "sha_b": _sha(raw_b),
            "first_diff": _first_diff(raw_a, raw_b),
        }
        res["identical"] = bool(res["identical"] and raw_a == raw_b)
        return res
    finally:
        for name in os.listdir(tmpdir):
            try:
                os.unlink(os.path.join(tmpdir, name))
            except OSError:
                pass
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass


def _diff_vlx(path_a: str, path_b: str, encoding: str = "ansi") -> Dict[str, Any]:
    from compiler.vlx_builder import decode_text, parse_vlx, verify_vlx

    raw_a = open(path_a, "rb").read()
    raw_b = open(path_b, "rb").read()
    arch_a = parse_vlx(raw_a)
    arch_b = parse_vlx(raw_b)
    load_a = decode_text(arch_a.load_spec(), encoding)
    load_b = decode_text(arch_b.load_spec(), encoding)

    def members(arch):
        return {m.display_name(encoding): m for m in arch.members()}

    ma, mb = members(arch_a), members(arch_b)
    changed: List[str] = []
    for name in sorted(set(ma) & set(mb)):
        if ma[name].tag != mb[name].tag:
            changed.append(f"{name}: tag {ma[name].tag} != {mb[name].tag}")
        elif ma[name].payload != mb[name].payload:
            changed.append(f"{name}: payload differs ({_sha(ma[name].payload)} vs {_sha(mb[name].payload)})")
    only_a = sorted(set(ma) - set(mb))
    only_b = sorted(set(mb) - set(ma))
    differences: List[str] = []
    if load_a != load_b:
        differences.append("LOAD spec differs")
    if only_a:
        differences.append(f"only in a: {only_a}")
    if only_b:
        differences.append(f"only in b: {only_b}")
    differences.extend(changed)
    issues_a = verify_vlx(arch_a)
    issues_b = verify_vlx(arch_b)
    return {
        "kind": "vlx",
        "a": path_a,
        "b": path_b,
        "identical": bool(raw_a == raw_b and not differences),
        "differences": differences,
        "raw": {
            "size_a": len(raw_a),
            "size_b": len(raw_b),
            "sha_a": _sha(raw_a),
            "sha_b": _sha(raw_b),
            "first_diff": _first_diff(raw_a, raw_b),
        },
        "load": {"a": load_a, "b": load_b},
        "members": {
            "a": [{"name": m.display_name(encoding), "tag": m.tag, "size": len(m.payload)} for m in arch_a.members()],
            "b": [{"name": m.display_name(encoding), "tag": m.tag, "size": len(m.payload)} for m in arch_b.members()],
            "only_a": only_a,
            "only_b": only_b,
            "changed": changed,
        },
        "verify": {"a": issues_a, "b": issues_b},
    }


def _diff_lsp(path_a: str, path_b: str) -> Dict[str, Any]:
    from core.fas_core import decode_source_text
    from tools.compare_lsp import compare_texts

    text_a = decode_source_text(open(path_a, "rb").read())
    text_b = decode_source_text(open(path_b, "rb").read())
    cmp = compare_texts(text_a, text_b)
    diff_lines = list(
        difflib.unified_diff(text_a.splitlines(), text_b.splitlines(), fromfile=path_a, tofile=path_b, lineterm="")
    )
    differences: List[str] = []
    if cmp["missing_defuns"] or cmp["extra_defuns"]:
        differences.append("defun set differs")
    if cmp["missing_strings"] or cmp["extra_strings"]:
        differences.append("string set differs")
    if text_a != text_b and not differences:
        differences.append("source text differs")
    return {
        "kind": "lsp",
        "a": path_a,
        "b": path_b,
        "identical": text_a == text_b,
        "differences": differences,
        "defuns": {
            "only_a": cmp["missing_defuns"],
            "only_b": cmp["extra_defuns"],
        },
        "strings": {
            "only_a": cmp["missing_strings"],
            "only_b": cmp["extra_strings"],
        },
        "symbols": {
            "only_a": cmp["missing_symbols"],
            "only_b": cmp["extra_symbols"],
        },
        "line_diff": {
            "a_lines": len(text_a.splitlines()),
            "b_lines": len(text_b.splitlines()),
            "unified_preview": diff_lines[:200],
        },
    }


def diff_files(path_a: str, path_b: str, encoding: str = "ansi") -> Dict[str, Any]:
    """自动识别文件类型并返回结构化 diff 报告。"""
    for path in (path_a, path_b):
        if not os.path.isfile(path):
            return {
                "kind": "error",
                "a": path_a,
                "b": path_b,
                "identical": False,
                "differences": [f"file not found: {path}"],
                "error": f"file not found: {path}",
            }
    low_a, low_b = path_a.lower(), path_b.lower()

    def ext(path: str) -> str:
        for candidate in (".fas", ".zelx", ".vlx"):
            if path.lower().endswith(candidate):
                return candidate
        return ".lsp"

    ea, eb = ext(path_a), ext(path_b)
    if ea != eb:
        return {
            "kind": "error",
            "a": path_a,
            "b": path_b,
            "identical": False,
            "differences": [f"incompatible file types: {ea} vs {eb}"],
            "error": f"incompatible file types: {ea} vs {eb}",
        }
    try:
        if ea == ".fas":
            return _diff_fas(path_a, path_b)
        if ea == ".zelx":
            return _diff_zelx(path_a, path_b)
        if ea == ".vlx":
            return _diff_vlx(path_a, path_b, encoding)
        return _diff_lsp(path_a, path_b)
    except Exception as exc:  # noqa: BLE001 - CLI reports cleanly
        return {
            "kind": ea.lstrip("."),
            "a": path_a,
            "b": path_b,
            "identical": False,
            "differences": [f"{type(exc).__name__}: {exc}"],
            "error": f"{type(exc).__name__}: {exc}",
        }


def _print_text(report: Dict[str, Any]) -> None:
    print(f"Diff ({report.get('kind')}): {report['a']}  vs  {report['b']}")
    if report.get("error"):
        print(f"Error: {report['error']}")
        return
    print(f"Result: {'IDENTICAL' if report.get('identical') else 'DIFFERENT'}")
    for msg in report.get("differences", []):
        print(f"  - {msg}")
    kind = report.get("kind")
    if kind in ("fas", "zelx"):
        for key in ("nsyms", "seg0", "seg1", "raw"):
            if key in report and isinstance(report[key], dict):
                val = report[key]
                if "size_a" in val and "size_b" in val:
                    fd = val.get("first_diff")
                    print(
                        f"  {key}: size {val['size_a']} vs {val['size_b']}"
                        + (f", first_diff=0x{fd:x}" if isinstance(fd, int) else "")
                    )
        if "seg0" in report:
            print(f"  nsyms: {report['nsyms']['a']} vs {report['nsyms']['b']}")
        sym = report.get("symbols") or {}
        if sym.get("only_a") or sym.get("only_b"):
            print(f"  symbols only_a={sym.get('only_a')} only_b={sym.get('only_b')}")
        func = report.get("functions") or {}
        if func.get("only_a") or func.get("only_b"):
            print(f"  functions only_a={func.get('only_a')} only_b={func.get('only_b')}")
    elif kind == "vlx":
        print(f"  load a: {report['load']['a']}")
        print(f"  load b: {report['load']['b']}")
    elif kind == "lsp":
        for key in ("defuns", "strings", "symbols"):
            part = report[key]
            if part["only_a"] or part["only_b"]:
                print(f"  {key}: only_a={part['only_a']} only_b={part['only_b']}")
                if key == "symbols" and (len(part["only_a"]) > 20 or len(part["only_b"]) > 20):
                    print("  (source comparison incomplete; files may use different local names)")


def run_diff(
    path_a: str,
    path_b: str,
    json_out: bool = False,
    encoding: str = "ansi",
    report_path: str = "",
    source: bool = False,
) -> int:
    report = diff_files(path_a, path_b, encoding=encoding)
    if source and report.get("kind") == "fas":
        # 额外附带反编译源码层面的结构 diff（可能较慢，按需启用）
        from decompiler.fas4_decompiler import Fas4Decompiler

        tmpdir = tempfile.mkdtemp(prefix="atlispcc_diff_src_")
        try:
            la = os.path.join(tmpdir, "a.lsp")
            lb = os.path.join(tmpdir, "b.lsp")
            Fas4Decompiler().decompile(path_a, la)
            Fas4Decompiler().decompile(path_b, lb)
            report["source_diff"] = _diff_lsp(la, lb)
        except Exception as exc:  # noqa: BLE001
            report["source_diff"] = {"error": f"{type(exc).__name__}: {exc}"}
        finally:
            for name in os.listdir(tmpdir):
                try:
                    os.unlink(os.path.join(tmpdir, name))
                except OSError:
                    pass
            try:
                os.rmdir(tmpdir)
            except OSError:
                pass
    if report_path:
        with open(report_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2, ensure_ascii=False))
    if json_out:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        _print_text(report)
    if report.get("error"):
        return 2
    return 0 if report.get("identical") else 1
