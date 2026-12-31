"""``atlispcc check`` / ``atlispcc verify``：统一的源码与产物检查门禁。

支持：

- ``.lsp``：语法验证（``tools.validate``）+ 编译 + 产物字节码验证；
- ``.fas``：``compiler.fas_verify.verify_fas``（UNK 误解析 / 符号越界 /
  指令流完整性 / seg1 gvar 可重建）；
- ``.zelx``：先恢复为临时 ``.fas`` 再验证；
- ``.vlx``：结构校验（LOAD 记录 / 对齐 / 重名）+ 逐个 FAS 成员验证。

输出支持文本、``--json`` 与 ``--sarif``（SARIF 2.1.0），退出码 0 表示通过
（``--strict`` 时 warning 也算失败），1 表示有问题，2 表示用法/IO 错误。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
from typing import Any, Dict, List, Optional, Tuple

__all__ = ["check_file", "run_check"]


def _split_issues(issues: List[str]) -> Tuple[List[str], List[str]]:
    errors: List[str] = []
    warnings: List[str] = []
    for msg in issues:
        if msg.startswith("WARN "):
            warnings.append(msg[5:])
        else:
            errors.append(msg)
    return errors, warnings


def _check_lsp(path: str, encoding: str = "ansi") -> Dict[str, Any]:
    from core.fas_core import decode_source_text, parse_fas4
    from tools.validate import (
        parse_tokens,
        tokenize,
        validate_ast,
        validate_balance,
        validate_command,
        validate_danger,
        validate_unused,
    )

    result: Dict[str, Any] = {
        "path": path,
        "kind": "lsp",
        "ok": False,
        "errors": [],
        "warnings": [],
        "error_details": [],
        "warning_details": [],
        "info": {},
    }
    import re as _re

    def _basic_detail(msg: str, severity: str) -> Dict[str, Any]:
        m = _re.search(r"\bline\s+(\d+)", msg)
        line = int(m.group(1)) if m else 1
        col = 1
        mcol = _re.search(r"\bcol(?:umn)?\s+(\d+)", msg)
        if mcol:
            col = int(mcol.group(1))
        code = "validate"
        low = msg.lower()
        if "unused" in low:
            code = "unused-variable"
        elif "dangerous" in low:
            code = "dangerous-call"
        elif "closing parenthesis" in low or "parentheses" in low:
            code = "syntax"
        return {
            "message": msg,
            "code": code,
            "severity": severity,
            "line": line,
            "column": col,
            "end_line": line,
            "end_column": col,
        }

    with open(path, "rb") as handle:
        text = decode_source_text(handle.read())
    tokens, token_errors = tokenize(text)
    forms, parse_errors = parse_tokens(tokens)
    errors = token_errors + validate_balance(tokens) + parse_errors + validate_ast(forms)
    warnings = validate_danger(forms) + validate_unused(forms) + validate_command(forms)
    if not token_errors and not parse_errors:
        try:
            from compiler.diagnostics import format_diagnostic, static_diagnostics_detailed

            _diag_errors, diag_details = static_diagnostics_detailed(text)
            for detail in diag_details:
                result["warning_details"].append(detail)
                formatted = format_diagnostic(detail)
                warnings.append(formatted)
                result.setdefault("_diag_formatted", set()).add(formatted)
        except Exception:  # noqa: BLE001 - diagnostics are advisory only
            pass
    result["errors"].extend(errors)
    result["warnings"].extend(warnings)
    result["error_details"].extend(_basic_detail(m, "error") for m in errors)
    # details for pre-existing validate warnings (dedup by message)
    existing_msgs = {d.get("message") for d in result["warning_details"]}
    existing_msgs |= set(result.pop("_diag_formatted", set()) or set())
    for wm in warnings:
        if wm in existing_msgs:
            continue
        d = _basic_detail(wm, "warning")
        result["warning_details"].append(d)
        existing_msgs.add(wm)

    if not errors:
        from compiler.compile_cmd import cmd_compile
        from compiler.fas_verify import verify_fas_detailed
        from decompiler.fas4_decompiler import Fas4Parser

        tmpdir = tempfile.mkdtemp(prefix="atlispcc_check_")
        out = os.path.join(tmpdir, "check.fas")
        stdout_buf, stderr_buf = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                cmd_compile(path, out, encoding=encoding, verify=False)
            fas = Fas4Parser().parse(out)
            ok, findings = verify_fas_detailed(
                fas.bytecode,
                fas.sec2_data,
                fas.nsyms,
                label=os.path.basename(path),
            )
            for finding in findings:
                if finding["severity"] == "error":
                    result["errors"].append(finding["message"])
                    result["error_details"].append(finding)
                else:
                    result["warnings"].append(finding["message"])
                    result["warning_details"].append(finding)
            result["info"] = {
                "nsyms": fas.nsyms,
                "seg0_bytes": len(fas.bytecode),
                "seg1_bytes": len(fas.sec2_data),
                "verify_ok": ok,
            }
        except SystemExit as exc:
            log = (stderr_buf.getvalue() + stdout_buf.getvalue()).strip()
            msg = log or f"compiler exited with code {exc.code}"
            result["errors"].append(msg)
        except Exception as exc:  # noqa: BLE001 - report as diagnostic, not crash
            log = (stderr_buf.getvalue() + stdout_buf.getvalue()).strip()
            msg = f"{type(exc).__name__}: {exc}"
            if log:
                msg += ": " + log
            result["errors"].append(msg)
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

    result["ok"] = not result["errors"]
    return result


def _detail_from_issue(message: str, code: str = "verification") -> Dict[str, Any]:
    """把非结构化问题文本包装为诊断条目（无位置信息时）。"""
    return {"message": message, "code": code, "severity": "error"}


def _check_fas_file(path: str, label: Optional[str] = None) -> Dict[str, Any]:
    from compiler.fas_verify import verify_fas_detailed
    from decompiler.fas4_decompiler import Fas4Parser

    name = label or os.path.basename(path)
    result: Dict[str, Any] = {
        "path": path,
        "kind": "fas",
        "ok": False,
        "errors": [],
        "warnings": [],
        "error_details": [],
        "warning_details": [],
        "info": {},
    }
    try:
        fas = Fas4Parser().parse(path)
    except Exception as exc:  # noqa: BLE001 - malformed input is a check failure
        msg = f"{name}: {type(exc).__name__}: {exc}"
        result["errors"].append(msg)
        result["error_details"].append(_detail_from_issue(msg, "parse-error"))
        return result
    ok, findings = verify_fas_detailed(fas.bytecode, fas.sec2_data, fas.nsyms, label=name)
    for finding in findings:
        if finding["severity"] == "error":
            result["errors"].append(finding["message"])
            result["error_details"].append(finding)
        else:
            result["warnings"].append(finding["message"])
            result["warning_details"].append(finding)
    result["info"] = {
        "nsyms": fas.nsyms,
        "seg0_bytes": len(fas.bytecode),
        "seg1_bytes": len(fas.sec2_data),
        "trailer": fas.crunch_date,
        "verify_ok": ok,
    }
    result["ok"] = ok and not result["errors"]
    return result


def _check_zelx(path: str) -> Dict[str, Any]:
    from tools.zelx_to_fas import zelx_to_fas

    tmpdir = tempfile.mkdtemp(prefix="atlispcc_check_zelx_")
    fas = os.path.join(tmpdir, os.path.splitext(os.path.basename(path))[0] + ".fas")
    try:
        zelx_to_fas(path, fas)
        res = _check_fas_file(fas, label=os.path.basename(path))
        res["path"] = path
        res["kind"] = "zelx"
        return res
    except Exception as exc:  # noqa: BLE001
        msg = f"{os.path.basename(path)}: {type(exc).__name__}: {exc}"
        return {
            "path": path,
            "kind": "zelx",
            "ok": False,
            "errors": [msg],
            "warnings": [],
            "error_details": [_detail_from_issue(msg, "parse-error")],
            "warning_details": [],
            "info": {},
        }
    finally:
        if os.path.exists(fas):
            os.unlink(fas)
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass


def _check_vlx(path: str, encoding: str = "ansi") -> Dict[str, Any]:
    from compiler.vlx_builder import (
        TAG_FAS4,
        decode_text,
        read_vlx,
        verify_vlx,
    )

    result: Dict[str, Any] = {
        "path": path,
        "kind": "vlx",
        "ok": False,
        "errors": [],
        "warnings": [],
        "error_details": [],
        "warning_details": [],
        "info": {},
    }
    try:
        archive = read_vlx(path)
    except Exception as exc:  # noqa: BLE001
        msg = f"{os.path.basename(path)}: {type(exc).__name__}: {exc}"
        result["errors"].append(msg)
        result["error_details"].append(_detail_from_issue(msg, "vlx-structure"))
        return result
    for issue in verify_vlx(archive):
        result["errors"].append(issue)
        result["error_details"].append(_detail_from_issue(issue, "vlx-structure"))
    members = []
    tmpdir = tempfile.mkdtemp(prefix="atlispcc_check_vlx_")
    try:
        for index, rec in enumerate(archive.members()):
            name = rec.display_name(encoding)
            m_info: Dict[str, Any] = {
                "name": name,
                "tag": rec.tag,
                "size": len(rec.payload),
            }
            if rec.tag == TAG_FAS4:
                member_path = os.path.join(tmpdir, f"member_{index}.fas")
                with open(member_path, "wb") as handle:
                    handle.write(rec.payload)
                sub = _check_fas_file(member_path, label=f"{os.path.basename(path)}/{name}")
                m_info["ok"] = sub["ok"]
                m_info["errors"] = sub["errors"]
                m_info["warnings"] = sub["warnings"]
                m_info["error_details"] = sub.get("error_details", [])
                m_info["warning_details"] = sub.get("warning_details", [])
                for msg, detail in zip(
                    sub["errors"],
                    sub.get("error_details") or [_detail_from_issue(m) for m in sub["errors"]],
                ):
                    result["errors"].append(msg)
                    result["error_details"].append(detail)
                for msg, detail in zip(
                    sub["warnings"],
                    sub.get("warning_details") or [_detail_from_issue(m) for m in sub["warnings"]],
                ):
                    result["warnings"].append(msg)
                    result["warning_details"].append(detail)
            members.append(m_info)
        result["info"] = {
            "member_count": len(members),
            "load_spec": decode_text(archive.load_spec(), encoding),
            "members": members,
        }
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
    result["ok"] = not result["errors"]
    return result


def _empty_unknown(path: str, message: str, *, io_error: bool = False, usage_error: bool = False) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "path": path,
        "kind": "unknown",
        "ok": False,
        "errors": [message],
        "warnings": [],
        "error_details": [_detail_from_issue(message, "io-error" if io_error else "usage-error")],
        "warning_details": [],
        "info": {},
    }
    if io_error:
        result["io_error"] = True
    if usage_error:
        result["usage_error"] = True
    return result


def check_file(path: str, encoding: str = "ansi") -> Dict[str, Any]:
    """检查单个文件并返回结构化结果（不抛异常；IO 问题记录在 errors）。"""
    low = path.lower()
    if not os.path.isfile(path):
        return _empty_unknown(path, f"file not found: {path}", io_error=True)
    kind = "unknown"
    if low.endswith(".lsp"):
        kind = "lsp"
    elif low.endswith(".fas"):
        kind = "fas"
    elif low.endswith(".zelx"):
        kind = "zelx"
    elif low.endswith(".vlx"):
        kind = "vlx"
    else:
        return _empty_unknown(
            path,
            f"unsupported file type: {path} (expected .lsp/.fas/.zelx/.vlx)",
            usage_error=True,
        )
    try:
        if kind == "lsp":
            return _check_lsp(path, encoding=encoding)
        if kind == "fas":
            return _check_fas_file(path)
        if kind == "zelx":
            return _check_zelx(path)
        return _check_vlx(path, encoding=encoding)
    except OSError as exc:
        msg = f"{os.path.basename(path)}: {type(exc).__name__}: {exc}"
        result = _empty_unknown(path, msg, io_error=True)
        result["kind"] = kind
        return result
    except Exception as exc:  # noqa: BLE001 - malformed input must not crash the gate
        msg = f"{os.path.basename(path)}: {type(exc).__name__}: {exc}"
        result = _empty_unknown(path, msg)
        result["kind"] = kind
        return result


def _sarif(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    from compiler.cli import _package_version

    rules = [
        {
            "id": "atlispcc.error",
            "name": "CheckError",
            "shortDescription": {"text": "Fatal verification or validation issue"},
            "defaultConfiguration": {"level": "error"},
        },
        {
            "id": "atlispcc.warning",
            "name": "CheckWarning",
            "shortDescription": {"text": "Non-fatal verification or validation warning"},
            "defaultConfiguration": {"level": "warning"},
        },
    ]
    sarif_results: List[Dict[str, Any]] = []
    seen_rule_ids = {r["id"] for r in rules}
    for res in results:
        for level, key in (("error", "errors"), ("warning", "warnings")):
            detail_key = "error_details" if level == "error" else "warning_details"
            details = res.get(detail_key) or []
            messages = res.get(key, [])
            if details:
                entries = details
            else:
                entries = [{"message": str(msg)} for msg in messages]
            for detail in entries:
                msg = str(detail.get("message", ""))
                location: Dict[str, Any] = {
                    "physicalLocation": {
                        "artifactLocation": {"uri": os.path.abspath(res["path"]).replace(os.sep, "/")}
                    }
                }
                line = detail.get("line")
                if line:
                    region: Dict[str, Any] = {
                        "startLine": int(line),
                        "startColumn": int(detail.get("column") or 1),
                        "endLine": int(detail.get("end_line") or line),
                        "endColumn": int(detail.get("end_column") or detail.get("column") or 1),
                    }
                    location["physicalLocation"]["region"] = region
                item: Dict[str, Any] = {
                    "ruleId": f"atlispcc.{level}",
                    "level": level,
                    "message": {"text": msg},
                    "locations": [location],
                }
                if detail.get("code"):
                    props: Dict[str, Any] = {"code": detail.get("code")}
                    if detail.get("offset") is not None:
                        props["byteOffset"] = detail.get("offset")
                    if detail.get("op"):
                        props["opcode"] = detail.get("op")
                    item["properties"] = props
                    # include a rule per diagnostic code for SARIF consumers
                    code_id = f"atlispcc.{detail.get('code')}"
                    if code_id not in seen_rule_ids:
                        seen_rule_ids.add(code_id)
                        rules.append(
                            {
                                "id": code_id,
                                "name": str(detail.get("code")),
                                "shortDescription": {"text": str(detail.get("code"))},
                                "defaultConfiguration": {"level": level},
                            }
                        )
                    item["ruleId"] = code_id
                sarif_results.append(item)
    return {
        "version": "2.1.0",
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "atlispcc",
                        "version": _package_version(),
                        "informationUri": "https://atlisp.cn",
                        "rules": rules,
                    }
                },
                "results": sarif_results,
            }
        ],
    }


def run_check(
    paths: List[str],
    json_out: bool = False,
    sarif: bool = False,
    strict: bool = False,
    report_path: str = "",
    encoding: str = "ansi",
    command: str = "check",
) -> int:
    """CLI 入口：检查所有输入，输出报告并返回退出码。

    退出码：0 通过，1 存在致命校验问题（或 ``--strict`` 下有 warning），
    2 用法/IO 错误（文件不存在、不支持的扩展名、读取失败）。
    """
    results = [check_file(path, encoding=encoding) for path in paths]
    n_errors = sum(len(r["errors"]) for r in results)
    n_warnings = sum(len(r["warnings"]) for r in results)
    ok = all(r["ok"] for r in results) and not (strict and n_warnings)
    usage_io_error = any(r.get("io_error") or r.get("usage_error") for r in results)
    n_files_ok = sum(1 for r in results if r["ok"])
    summary: Dict[str, int] = {
        "files": len(results),
        "ok": n_files_ok,
        "failed": len(results) - n_files_ok,
        "errors": n_errors,
        "warnings": n_warnings,
    }
    report = {
        "tool": "atlispcc",
        "command": command,
        "ok": ok,
        "summary": summary,
        "files": results,
    }

    if sarif:
        output_text = json.dumps(_sarif(results), indent=2, ensure_ascii=False)
    elif json_out:
        output_text = json.dumps(report, indent=2, ensure_ascii=False)
    else:
        output_text = ""
        for res in results:
            status = "OK" if res["ok"] else "FAIL"
            extra = ""
            info = res.get("info") or {}
            if res["kind"] in ("fas", "lsp") and "nsyms" in info:
                extra = f" (nsyms={info['nsyms']}, seg0={info.get('seg0_bytes', 0)})"
            print(f"[{status}] {res['path']} [{res['kind']}]{extra}")
            for msg in res["errors"]:
                print(f"  error: {msg}")
            for msg in res["warnings"]:
                print(f"  warning: {msg}")
        print(f"Summary: {summary['ok']}/{summary['files']} files OK, " f"{n_errors} error(s), {n_warnings} warning(s)")

    if output_text:
        print(output_text)
    if report_path:
        with open(report_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2, ensure_ascii=False))
    if usage_io_error:
        return 2
    return 0 if ok else 1
