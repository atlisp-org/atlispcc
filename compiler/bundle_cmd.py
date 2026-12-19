"""``atlispcc bundle``：依赖解析 + 自包含打包（merged .fas / VLX）。

输入可以是一个 ``pkg.lsp`` 包目录（或 ``pkg.lsp`` 文件），也可以是单个
``.lsp`` 文件。对包输入：

1. 解析 ``pkg.lsp`` 的 ``:FILES``、``:REQUIRED`` / ``:DEPENDS-ON``；
2. 递归解析依赖包（同目录 / ``--search-path`` / 常见 ``packages`` 目录），
   按拓扑顺序合并源码；
3. 扫描源码中的 ``(require 'ns:*)`` / ``(require '(ns:* ...))``，从
   ``--lib-root``（默认自动探测 ``../lib/src``）递归收集函数库文件；
4. 合并为单个源文件后编译为 ``.fas``，或按 VRTLIB-1 打包为 ``.vlx``
   （资源文件一并放入容器 / LOAD 清单）；
5. 已解析的 ``(require ...)`` 调用会被中和为 ``nil``（避免独立加载时依赖
   内核的 ``require``）；生成结构化报告（``--json`` / ``--report``）。

入口：:func:`bundle_project` / :func:`run_bundle`。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from core.fas_core import decode_source_text

__all__ = ["bundle_project", "run_bundle", "parse_requires", "neutralize_resolved_requires"]

_SYMBOL_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_@*+-?!/=<>:.%&|")


def _read_text(path: str) -> str:
    with open(path, "rb") as handle:
        return decode_source_text(handle.read())


# ---------------------------------------------------------------------------
# (require ...) 扫描与中和
# ---------------------------------------------------------------------------


def _skip_string(text: str, i: int) -> int:
    """从字符串起始引号位置开始，返回结束引号后的位置。"""
    n = len(text)
    i += 1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == '"':
            return i + 1
        i += 1
    return n


def _find_require_spans(text: str) -> List[Tuple[int, int, List[Tuple[str, str]]]]:
    """返回所有 ``(require ...)`` 调用形式：``(start, end, [(ns, name), ...])``。

    跳过注释、字符串与 ``'`` 开头的引用形式；括号按嵌套配对（含字符串/注释）。
    """
    spans: List[Tuple[int, int, List[Tuple[str, str]]]] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == ";":
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if ch == '"':
            i = _skip_string(text, i)
            continue
        if ch == "(":
            # 检查形如 `(require ...)` 的调用（大小写不敏感）
            k = i + 1
            while k < n and text[k] in " \t\r\n":
                k += 1
            word_start = k
            while k < n and text[k] in _SYMBOL_CHARS:
                k += 1
            word = text[word_start:k]
            if word.lower() == "require" and (k >= n or text[k] not in _SYMBOL_CHARS):
                # 引用形式 `'(require ...)` 跳过
                p = i - 1
                while p >= 0 and text[p] in " \t\r\n":
                    p -= 1
                if p >= 0 and text[p] == "'":
                    i += 1
                    continue
                # 找到配对右括号
                depth = 0
                j = i
                while j < n:
                    c = text[j]
                    if c == ";":
                        e = text.find("\n", j)
                        j = n if e < 0 else e + 1
                        continue
                    if c == '"':
                        j = _skip_string(text, j)
                        continue
                    if c == "(":
                        depth += 1
                    elif c == ")":
                        depth -= 1
                        if depth == 0:
                            j += 1
                            break
                    j += 1
                body = text[i:j]
                refs: List[Tuple[str, str]] = []
                for token in re.findall(r"[^\s'()]+", body):
                    if ":" not in token or token.startswith(":") or token.startswith("'"):
                        continue
                    if "::" in token:
                        continue
                    ns, name = token.split(":", 1)
                    if not ns or not name:
                        continue
                    ref = (ns.rstrip("*"), name)
                    if ref not in refs:
                        refs.append(ref)
                if refs:
                    spans.append((i, j, refs))
                i = j
                continue
        i += 1
    return spans


def parse_requires(text: str) -> List[Tuple[str, str]]:
    """提取源码中所有 ``(require ...)`` 引用的 ``(namespace, name)`` 列表。"""
    refs: List[Tuple[str, str]] = []
    for _start, _end, items in _find_require_spans(text):
        for item in items:
            if item not in refs:
                refs.append(item)
    return refs


def _require_resolved(
    refs: Iterable[Tuple[str, str]], resolved_ns: Set[str], resolved_exact: Set[Tuple[str, str]]
) -> bool:
    items = list(refs)
    if not items:
        return False
    for ns, name in items:
        if name == "*" or name == "":
            if ns not in resolved_ns:
                return False
        else:
            exact_name = name[:-2] if name.endswith(":*") else name
            if (ns, exact_name) not in resolved_exact and ns not in resolved_ns:
                return False
    return True


def neutralize_resolved_requires(
    text: str,
    resolved_ns: Set[str],
    resolved_exact: Set[Tuple[str, str]],
) -> Tuple[str, int]:
    """把已全部解析的 ``(require ...)`` 调用替换为 ``nil``，返回 (新文本, 替换数)。"""
    spans = _find_require_spans(text)
    if not spans:
        return text, 0
    pieces: List[str] = []
    cursor = 0
    count = 0
    for start, end, refs in spans:
        if not _require_resolved(refs, resolved_ns, resolved_exact):
            continue
        pieces.append(text[cursor:start])
        # 保持顶层形式合法（validate 要求顶层为 list；也避免空 progn）
        pieces.append("(progn nil)" + "\n" * text[start:end].count("\n"))
        cursor = end
        count += 1
    if count == 0:
        return text, 0
    pieces.append(text[cursor:])
    return "".join(pieces), count


# ---------------------------------------------------------------------------
# 包 / 依赖解析
# ---------------------------------------------------------------------------


def _resolve_pkg_source(source: str) -> Tuple[str, str, bool]:
    """返回 ``(pkg_lsp_path, package_dir, is_package)``。"""
    path = os.path.abspath(source)
    if os.path.isdir(path):
        pkg = os.path.join(path, "pkg.lsp")
        if os.path.isfile(pkg):
            return pkg, path, True
        # 单目录没有 pkg.lsp：视为源码目录
        return "", path, False
    if os.path.basename(path).lower() == "pkg.lsp" or path.lower().endswith(".pkg.lsp"):
        return path, os.path.dirname(path), True
    if path.lower().endswith(".lsp"):
        return "", os.path.dirname(path), False
    return "", os.path.dirname(path), False


def _classify_entry(entry: str, pkg_dir: str) -> Tuple[str, str]:
    """把 manifest 条目分为 (kind, path)，kind ∈ {'source','resource'}。"""
    ext = os.path.splitext(entry)[1].lower()
    if ext and ext != ".lsp":
        path = entry if os.path.isabs(entry) else os.path.join(pkg_dir, entry)
        return "resource", os.path.normpath(path)
    src = entry if ext == ".lsp" else entry + ".lsp"
    src = src if os.path.isabs(src) else os.path.join(pkg_dir, src)
    return "source", os.path.normpath(src)


def _find_package_dir(name: str, search_roots: List[str], current_dir: str) -> Optional[str]:
    candidates: List[str] = []
    if os.path.isabs(name) or os.path.sep in name or "/" in name:
        candidates.append(name)
    for root in search_roots:
        candidates.append(os.path.join(root, name))
    candidates.append(os.path.join(os.path.dirname(current_dir), name))
    for cand in candidates:
        cand = os.path.abspath(cand)
        if os.path.isfile(os.path.join(cand, "pkg.lsp")):
            return cand
    return None


def _parse_package(pkg_path: str, pkg_dir: str) -> Dict[str, Any]:
    from compiler.project_cmd import parse_pkg_manifest

    manifest = parse_pkg_manifest(_read_text(pkg_path))
    sources: List[str] = []
    resources: List[str] = []
    for entry in manifest["files"]:
        kind, path = _classify_entry(entry, pkg_dir)
        if kind == "source":
            sources.append(path)
        else:
            resources.append(path)
    return {
        "name": manifest["name"] or os.path.basename(pkg_dir.rstrip(os.sep)),
        "dir": pkg_dir,
        "pkg": pkg_path,
        "sources": sources,
        "resources": resources,
        "required": list(manifest.get("required", [])),
    }


def _bundle_info_from_prj(source: str, report: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    from compiler.prj import parse_prj, _collect_sources

    spec = parse_prj(source)
    sources, missing, diagnostics = _collect_sources(spec)
    for msg in diagnostics + list(spec.diagnostics):
        report["warnings"].append(f"prj: {msg}")
    if missing:
        report["errors"].append("prj: missing sources: " + ", ".join(missing))
        return None
    resources: List[str] = []
    from compiler.prj import _resolve, _normalize_entry

    for entry in list(spec.require_list) + list(spec.load_list):
        path = _resolve(spec.base_dir, _normalize_entry(entry))
        if path.lower().endswith(".lsp"):
            continue
        if not os.path.splitext(path)[1]:
            continue
        if os.path.isfile(path) and path not in resources:
            resources.append(path)
        elif not os.path.isfile(path):
            report["warnings"].append(f"prj: resource not found: {path}")
    if not sources:
        report["errors"].append("prj: no Lisp sources found")
        return None
    return {
        "name": spec.display_name,
        "dir": spec.base_dir,
        "pkg": os.path.abspath(source),
        "sources": sources,
        "resources": resources,
        "required": [],
    }


def _bundle_info_from_prv(source: str, report: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    from compiler.prv import parse_prv, _resolve, _normalize
    from compiler.prj import parse_prj, _collect_sources

    spec = parse_prv(source)
    for msg in spec.diagnostics:
        report["warnings"].append(f"prv: {msg}")
    sources: List[str] = []
    resources: List[str] = []
    for kind, entry in spec.load_list:
        path = _resolve(spec.base_dir, _normalize(entry))
        kind = kind.lower()
        if kind == "lsp":
            if os.path.isfile(path):
                if path not in sources:
                    sources.append(path)
            else:
                report["errors"].append(f"prv: :lsp not found: {path}")
        elif kind == "prj":
            if not os.path.isfile(path):
                report["errors"].append(f"prv: :prj not found: {path}")
                continue
            prj = parse_prj(path)
            prj_sources, missing, diagnostics = _collect_sources(prj)
            for msg in diagnostics + list(prj.diagnostics):
                report["warnings"].append(f"prv/{os.path.basename(path)}: {msg}")
            if missing:
                report["errors"].append(f"prv: {os.path.basename(path)} missing sources: " + ", ".join(missing))
            for src in prj_sources:
                if src not in sources:
                    sources.append(src)
        elif kind in ("dcl", "txt", "fas", "dvb"):
            if os.path.isfile(path):
                if path not in resources:
                    resources.append(path)
                if kind == "fas":
                    report["warnings"].append(f"prv: :fas member {entry} bundled as resource (not recompiled)")
            else:
                report["errors"].append(f"prv: :{kind} not found: {path}")
        else:
            report["warnings"].append(f"prv: unsupported load entry :{kind} {entry}")
    for kind, entry in spec.require_list:
        path = _resolve(spec.base_dir, _normalize(entry))
        if os.path.isfile(path):
            if path not in resources:
                resources.append(path)
        else:
            report["errors"].append(f"prv: :{kind} not found: {path}")
    if not sources:
        report["errors"].append("prv: no Lisp sources found")
        return None
    return {
        "name": spec.display_name,
        "dir": spec.base_dir,
        "pkg": os.path.abspath(source),
        "sources": sources,
        "resources": resources,
        "required": [],
    }


def _find_lib_root(explicit: str, package_dirs: List[str], repo_root: str) -> Optional[str]:
    candidates: List[str] = []
    if explicit:
        candidates.append(explicit)
    env = os.environ.get("ATLISP_LIB_ROOT", "")
    if env:
        candidates.append(env)
    for pkg_dir in package_dirs:
        candidates.append(os.path.join(os.path.dirname(pkg_dir), "..", "lib", "src"))
        candidates.append(os.path.join(pkg_dir, "lib", "src"))
    cwd = os.getcwd()
    candidates.extend(
        [
            os.path.join(cwd, "lib", "src"),
            os.path.join(cwd, "..", "lib", "src"),
            os.path.join(repo_root, "..", "lib", "src"),
        ]
    )
    for cand in candidates:
        cand = os.path.abspath(cand)
        if os.path.isdir(cand):
            return cand
    return None


def _resolve_lib(
    refs: List[Tuple[str, str]],
    lib_root: str,
    already_provided: Optional[Set[str]] = None,
) -> Tuple[List[str], Set[str], Set[Tuple[str, str]], List[str]]:
    """递归收集函数库文件，返回 (files, namespaces, exact_refs, missing)。"""
    provided = {str(x).lower() for x in (already_provided or set())}
    files: List[str] = []
    seen: Set[str] = set()
    resolved_ns: Set[str] = set()
    resolved_exact: Set[Tuple[str, str]] = set()
    missing: List[str] = []
    queue: List[Tuple[str, str]] = []
    for ns, name in refs:
        if (ns, name) not in queue:
            queue.append((ns, name))
    idx = 0
    while idx < len(queue):
        ns, name = queue[idx]
        idx += 1
        if ns.lower() in provided:
            resolved_ns.add(ns)
            continue
        ns_dir = os.path.join(lib_root, ns)
        if not os.path.isdir(ns_dir):
            label = f"{ns}:{name}"
            if label not in missing:
                missing.append(label)
            continue
        candidates: List[str] = []
        wildcard = name in ("*", "") or name.endswith(":*")
        if wildcard:
            candidates = sorted(os.path.join(ns_dir, fn) for fn in os.listdir(ns_dir) if fn.lower().endswith(".lsp"))
        else:
            fn = name
            fn = fn if fn.lower().endswith(".lsp") else fn + ".lsp"
            path = os.path.join(ns_dir, fn)
            if os.path.isfile(path):
                candidates = [path]
        if not candidates:
            label = f"{ns}:{name}"
            if label not in missing:
                missing.append(label)
            continue
        if wildcard:
            resolved_ns.add(ns)
        else:
            resolved_exact.add((ns, name))
        for path in candidates:
            path = os.path.abspath(path)
            if path in seen:
                continue
            seen.add(path)
            files.append(path)
            try:
                text = _read_text(path)
            except OSError:
                continue
            for ref in parse_requires(text):
                if ref not in queue:
                    queue.append(ref)
    return files, resolved_ns, resolved_exact, missing


# ---------------------------------------------------------------------------
# Bundling
# ---------------------------------------------------------------------------


def bundle_project(
    source: str,
    output: str = "",
    fmt: str = "auto",
    opt_level: int = 0,
    encoding: str = "ansi",
    verify: bool = True,
    date=None,
    salt=None,
    search_paths: Optional[List[str]] = None,
    lib_root: str = "",
    no_deps: bool = False,
    no_lib: bool = False,
    allow_missing_lib: bool = False,
    dry_run: bool = False,
    keep_source: str = "",
    exports: Optional[List[str]] = None,
    protected: bool = True,
    active_x: bool = True,
    separate_namespace: bool = True,
    incremental: bool = False,
    cache_dir: str = "",
    jobs: int = 1,
    split_dir: str = "",
) -> Dict[str, Any]:
    """解析依赖并打包，返回可 JSON 序列化的报告（单步骤失败不抛出）。"""
    from compiler.project_cmd import parse_pkg_manifest  # noqa: F401 (ensures importable)

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    report: Dict[str, Any] = {
        "tool": "atlispcc",
        "command": "bundle",
        "source": os.path.abspath(source),
        "package": None,
        "format": fmt,
        "outputs": {},
        "options": {
            "opt_level": opt_level,
            "encoding": encoding,
            "verify": verify,
            "lib_root": os.path.abspath(lib_root) if lib_root else "",
            "no_deps": no_deps,
            "no_lib": no_lib,
            "dry_run": dry_run,
            "protected": protected,
            "active_x": active_x,
            "separate_namespace": separate_namespace,
            "incremental": incremental,
            "cache_dir": cache_dir,
            "jobs": jobs,
            "split_dir": os.path.abspath(split_dir) if split_dir else "",
        },
        "packages": [],
        "lib": {"root": "", "namespaces": [], "files": [], "missing": []},
        "sources": [],
        "resources": [],
        "stripped_requires": 0,
        "warnings": [],
        "errors": [],
        "compiled": None,
    }

    if not os.path.exists(source):
        report["errors"].append(f"source not found: {source}")
        return report

    pkg_path, pkg_dir, is_pkg = _resolve_pkg_source(source)
    low_source = source.lower()
    spec_info: Optional[Dict[str, Any]] = None
    if low_source.endswith(".prj") or low_source.endswith(".prv"):
        try:
            if low_source.endswith(".prj"):
                spec_info = _bundle_info_from_prj(source, report)
            else:
                spec_info = _bundle_info_from_prv(source, report)
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"failed to parse {source}: {exc}")
            return report
        if spec_info is None:
            return report

    search_roots: List[str] = [os.path.abspath(p) for p in (search_paths or [])]
    # 常见 packages 目录
    search_roots.extend(
        [
            os.path.join(os.getcwd(), "packages"),
            os.path.join(os.getcwd(), "..", "packages"),
            os.path.join(repo_root, "..", "packages"),
        ]
    )
    if os.path.isdir(pkg_dir):
        search_roots.insert(0, os.path.dirname(pkg_dir.rstrip(os.sep)))

    # ---- 解析入口与依赖包 ----
    if spec_info is not None:
        packages = [spec_info]
        name = spec_info["name"]
        report["package"] = name
    elif is_pkg:
        if not os.path.isfile(pkg_path):
            report["errors"].append(f"pkg.lsp not found: {pkg_path}")
            return report
        try:
            root_info = _parse_package(pkg_path, pkg_dir)
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"failed to parse {pkg_path}: {exc}")
            return report
        report["package"] = root_info["name"]

        ordered: List[Dict[str, Any]] = []
        visiting: List[str] = []
        visited: Dict[str, Dict[str, Any]] = {}
        errors: List[str] = []

        def visit(info: Dict[str, Any], chain: List[str]) -> None:
            key = os.path.abspath(info["dir"])
            if key in visited:
                return
            if info["name"] in chain:
                errors.append("dependency cycle: " + " -> ".join(chain + [info["name"]]))
                return
            if not no_deps:
                for dep in info.get("required", []):
                    dep_dir = _find_package_dir(dep, search_roots, info["dir"])
                    if dep_dir is None:
                        errors.append(
                            f"dependency package not found: {dep} (required by {info['name']}); "
                            "use --search-path DIR or --no-deps"
                        )
                        continue
                    dep_pkg = os.path.join(dep_dir, "pkg.lsp")
                    try:
                        dep_info = _parse_package(dep_pkg, dep_dir)
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"failed to parse {dep_pkg}: {exc}")
                        continue
                    visit(dep_info, chain + [info["name"]])
            visited[key] = info
            ordered.append(info)

        visit(root_info, [])
        report["errors"].extend(errors)
        if errors:
            return report
        packages = ordered
        name = root_info["name"]
    else:
        # 单 .lsp 或源码目录
        if os.path.isdir(source):
            sources = sorted(
                os.path.join(dp, fn)
                for dp, _dn, fns in os.walk(source)
                for fn in fns
                if fn.lower().endswith(".lsp") and fn.lower() != "pkg.lsp"
            )
        else:
            sources = [os.path.abspath(source)]
        if not sources:
            report["errors"].append(f"no .lsp sources found in: {source}")
            return report
        name = os.path.splitext(os.path.basename(sources[0]))[0]
        packages = [
            {
                "name": name,
                "dir": pkg_dir,
                "pkg": "",
                "sources": sources,
                "resources": [],
                "required": [],
            }
        ]
        report["package"] = name

    # ---- 校验源文件/资源 ----
    all_sources: List[str] = []
    all_resources: List[str] = []
    for info in packages:
        for src in info["sources"]:
            if not os.path.isfile(src):
                report["errors"].append(f"source file not found: {src}")
            elif src not in all_sources:
                all_sources.append(src)
        for res in info["resources"]:
            if not os.path.isfile(res):
                report["warnings"].append(f"resource file not found (skipped): {res}")
            elif res not in all_resources:
                all_resources.append(res)
        report["packages"].append(
            {
                "name": info["name"],
                "dir": info["dir"],
                "pkg": info["pkg"],
                "sources": info["sources"],
                "resources": info["resources"],
                "required": info.get("required", []),
            }
        )
    if report["errors"]:
        return report

    # ---- 解析 (require ...) 与函数库 ----
    all_refs: List[Tuple[str, str]] = []
    for src in all_sources:
        for ref in parse_requires(_read_text(src)):
            if ref not in all_refs:
                all_refs.append(ref)
    lib_files: List[str] = []
    resolved_ns: Set[str] = set()
    resolved_exact: Set[Tuple[str, str]] = set()
    if all_refs and not no_lib:
        lib_root_path = _find_lib_root(lib_root, [os.path.dirname(p) for p in all_sources[:1]], repo_root)
        if lib_root_path is None:
            msg = (
                "source uses (require ...) but no lib root found; " "pass --lib-root DIR (e.g. ../lib/src), or --no-lib"
            )
            if allow_missing_lib:
                report["warnings"].append(msg)
            else:
                report["errors"].append(msg)
        else:
            report["lib"]["root"] = lib_root_path
            provided_namespaces = {str(p.get("name", "")).lower() for p in packages if p.get("name")}
            lib_files, resolved_ns, resolved_exact, missing = _resolve_lib(
                all_refs, lib_root_path, already_provided=provided_namespaces
            )
            report["lib"]["namespaces"] = sorted(resolved_ns)
            report["lib"]["missing"] = missing
            if missing:
                msg = "unresolved library references: " + ", ".join(missing)
                report["warnings"].append(msg)
    elif all_refs and no_lib:
        report["warnings"].append("--no-lib: (require ...) calls are kept and remain runtime dependencies")
    report["lib"]["files"] = lib_files
    if report["errors"]:
        return report

    # ---- 合并源码 ----
    merged_chunks: List[str] = []
    for path in lib_files + all_sources:
        text = _read_text(path)
        if not text.endswith("\n"):
            text += "\n"
        merged_chunks.append(f";;; ---- bundled from: {os.path.basename(path)} ----\n{text}\n")
    merged_source = "".join(merged_chunks)
    if resolved_ns or resolved_exact:
        merged_source, stripped = neutralize_resolved_requires(merged_source, resolved_ns, resolved_exact)
        report["stripped_requires"] = stripped

    report["sources"] = lib_files + all_sources
    report["resources"] = all_resources

    # ---- 模块拆分输出（按源文件编译 + manifest，不合并成单个 FAS）----
    if split_dir:
        split_root = os.path.abspath(split_dir)
        result: Dict[str, Any] = {
            "dir": split_root,
            "manifest": os.path.join(split_root, "manifest.json"),
            "modules": [],
            "load_order": [],
            "resources": [],
        }
        pkg_dirs = {p["dir"]: p["name"] for p in packages}
        lib_root_path = report.get("lib", {}).get("root", "") or ""
        rel_map: Dict[str, str] = {}
        entries: List[Tuple[str, str, str]] = []
        for path in lib_files:
            if lib_root_path and os.path.abspath(path).startswith(os.path.abspath(lib_root_path)):
                rel = os.path.relpath(path, lib_root_path)
                rel_out = os.path.join("lib", rel)
            else:
                rel_out = os.path.join("lib", os.path.basename(path))
            entries.append(("lib", path, rel_out))
        for info in packages:
            base_dir = os.path.abspath(info["dir"])
            for path in info["sources"]:
                try:
                    rel = os.path.relpath(path, base_dir)
                except ValueError:
                    rel = os.path.basename(path)
                if rel.startswith(".."):
                    rel = os.path.basename(path)
                entries.append(("package", path, os.path.join(info["name"], rel)))
        used_outs: Set[str] = set()
        for kind, src_path, rel_out in entries:
            out_rel = os.path.splitext(rel_out)[0] + ".fas"
            n = 2
            while out_rel.lower() in used_outs:
                out_rel = os.path.splitext(rel_out)[0] + f"_{n}.fas"
                n += 1
            used_outs.add(out_rel.lower())
            target_path = os.path.join(split_root, out_rel)
            mod = {
                "kind": kind,
                "source": src_path,
                "output": target_path,
                "relative": out_rel,
            }
            result["modules"].append(mod)
            result["load_order"].append(out_rel)
        for res in all_resources:
            dst = os.path.join(split_root, "resources", os.path.basename(res))
            result["resources"].append({"source": res, "output": dst})
        report["outputs"] = {"split_dir": split_root, "manifest": result["manifest"]}
        report["split"] = result
        report["format"] = "split"
        if dry_run:
            report["compiled"] = {"dry_run": True, "split_modules": len(result["modules"])}
            return report
        os.makedirs(split_root, exist_ok=True)
        from compiler.batch import compile_one

        records: List[Dict[str, Any]] = []
        for mod in result["modules"]:
            rec = compile_one(
                mod["relative"],
                mod["source"],
                os.path.dirname(mod["output"]),
                opt_level=opt_level,
                encoding=encoding,
                verify=verify,
                date=date,
                salt=salt,
                incremental=incremental,
                cache_dir=cache_dir,
            )
            records.append(rec)
            if rec.get("status") != "ok":
                report["errors"].append(
                    f"split compile failed: {mod['relative']}: {rec.get('error', rec.get('status'))}"
                )
        for res in result["resources"]:
            try:
                os.makedirs(os.path.dirname(res["output"]), exist_ok=True)
                shutil.copyfile(res["source"], res["output"])
            except OSError as exc:
                report["warnings"].append(f"split resource copy failed: {res['source']}: {exc}")
        manifest = {
            "tool": "atlispcc",
            "package": name,
            "load_order": result["load_order"],
            "modules": result["modules"],
            "resources": result["resources"],
            "compiled": records,
        }
        try:
            os.makedirs(os.path.dirname(result["manifest"]), exist_ok=True)
            with open(result["manifest"], "w", encoding="utf-8") as mf:
                json.dump(manifest, mf, indent=2, ensure_ascii=False)
        except OSError as exc:
            report["errors"].append(f"manifest write failed: {exc}")
        report["compiled"] = {
            "split_modules": len(records),
            "ok": sum(1 for r in records if r.get("status") == "ok"),
            "errors": sum(1 for r in records if r.get("status") != "ok"),
        }
        return report

    # ---- 输出路径与格式 ----
    low_out = output.lower()
    if fmt == "auto":
        if low_out.endswith(".fas"):
            fmt = "fas"
        elif low_out.endswith(".vlx"):
            fmt = "vlx"
        else:
            fmt = "vlx"
    if fmt not in ("vlx", "fas", "both"):
        report["errors"].append(f"unsupported format: {fmt} (expected auto/vlx/fas/both)")
        return report
    report["format"] = fmt

    outputs: Dict[str, str] = {}
    if fmt == "both":
        if output:
            base = output
            for ext in (".fas", ".vlx"):
                if base.lower().endswith(ext):
                    base = base[: -len(ext)]
                    break
        else:
            base = os.path.join(os.getcwd(), name)
        outputs["fas"] = os.path.abspath(base + ".fas")
        outputs["vlx"] = os.path.abspath(base + ".vlx")
    else:
        if output:
            out_path = output
            if not os.path.splitext(out_path)[1]:
                out_path += "." + fmt
        else:
            out_path = os.path.join(os.getcwd(), f"{name}.{fmt}")
        outputs[fmt] = os.path.abspath(out_path)
    report["outputs"] = outputs

    if dry_run:
        report["compiled"] = {"dry_run": True}
        return report

    # ---- 可选增量缓存（按合并源码/资源/选项哈希）----
    cache_root = ""
    cache_key = ""
    cache_entry_dir = ""
    if incremental:
        import hashlib

        digest = hashlib.sha256()
        digest.update(merged_source.encode("utf-8"))
        for res in all_resources:
            try:
                with open(res, "rb") as handle:
                    digest.update(handle.read())
            except OSError:
                digest.update(res.encode("utf-8"))
        digest.update(
            json.dumps(
                {
                    "fmt": fmt,
                    "opt_level": opt_level,
                    "encoding": encoding,
                    "verify": verify,
                    "date": date or "",
                    "salt": salt or "",
                    "protected": protected,
                    "active_x": active_x,
                    "separate_namespace": separate_namespace,
                    "exports": list(exports or []),
                },
                sort_keys=True,
            ).encode("utf-8")
        )
        cache_key = digest.hexdigest()
        cache_root = os.path.abspath(cache_dir) if cache_dir else os.path.join(os.getcwd(), ".atlispcc-cache", "bundle")
        cache_entry_dir = os.path.join(cache_root, cache_key)
        meta_path = os.path.join(cache_entry_dir, "meta.json")
        need_files = []
        if fmt == "fas":
            need_files = ["bundle.fas"]
        elif fmt == "vlx":
            need_files = ["bundle.vlx"]
        else:
            need_files = ["bundle.fas", "bundle.vlx"]
        if os.path.isfile(meta_path) and all(os.path.isfile(os.path.join(cache_entry_dir, f)) for f in need_files):
            try:
                with open(meta_path, encoding="utf-8") as meta_fh:
                    meta = json.load(meta_fh)
                for fname, key in (("bundle.fas", "fas"), ("bundle.vlx", "vlx")):
                    if key in outputs:
                        src_cached = os.path.join(cache_entry_dir, fname)
                        if os.path.isfile(src_cached):
                            os.makedirs(os.path.dirname(outputs[key]) or ".", exist_ok=True)
                            shutil.copyfile(src_cached, outputs[key])
                            if key == "vlx":
                                report["outputs"]["vlx_size"] = os.path.getsize(outputs[key])
                report["compiled"] = dict(meta.get("compiled", {}))
                if "fas" in outputs:
                    report["compiled"]["fas"] = outputs["fas"]
                    report["compiled"]["bytes"] = os.path.getsize(outputs["fas"])
                report["cached"] = True
                report["cache"] = {"key": cache_key, "dir": cache_root, "hit": True}
                return report
            except Exception:  # noqa: BLE001 - corrupt cache falls back to build
                pass

    # ---- 编译与打包 ----
    workdir = tempfile.mkdtemp(prefix="atlispcc_bundle_")
    try:
        if keep_source:
            os.makedirs(os.path.dirname(os.path.abspath(keep_source)), exist_ok=True)
            merged_path = os.path.abspath(keep_source)
        else:
            merged_path = os.path.join(workdir, "merged.lsp")
        with open(merged_path, "w", encoding="utf-8", newline="\n") as merged_fh:
            merged_fh.write(merged_source)

        from compiler.compile_cmd import cmd_compile

        fas_target = outputs.get("fas") or os.path.join(workdir, f"{name}.fas")
        os.makedirs(os.path.dirname(fas_target) or ".", exist_ok=True)
        out_buf, err_buf = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                cmd_compile(
                    merged_path,
                    fas_target,
                    opt_level=opt_level,
                    encoding=encoding,
                    verify=verify,
                    date=date,
                    salt=salt,
                )
        except SystemExit as exc:
            log = (err_buf.getvalue() or out_buf.getvalue()).strip()
            report["errors"].append(f"compile failed (exit {exc.code}): {log[-4000:]}")
            return report
        except Exception as exc:  # noqa: BLE001
            log = (err_buf.getvalue() or out_buf.getvalue()).strip()
            report["errors"].append(f"compile failed: {exc}\n{log[-4000:]}".strip())
            return report

        if not os.path.isfile(fas_target):
            report["errors"].append("compiler reported success but output is missing")
            return report
        _fas_info = _read_fas_info(fas_target)
        report["compiled"] = {
            "fas": fas_target,
            "nsyms": _fas_info.get("nsyms", 0),
            "seg0_bytes": _fas_info.get("seg0_bytes", 0),
            "seg1_bytes": _fas_info.get("seg1_bytes", 0),
            "bytes": os.path.getsize(fas_target),
        }

        if fmt in ("vlx", "both"):
            from compiler.vlx_builder import build_vlx

            vlx_target = outputs["vlx"]
            os.makedirs(os.path.dirname(vlx_target) or ".", exist_ok=True)
            # 资源暂存：同名资源加前缀避免 VLX 重名
            staged_resources: List[str] = []
            used_names: Set[str] = set()
            stage_dir = os.path.join(workdir, "resources")
            if all_resources:
                os.makedirs(stage_dir, exist_ok=True)
            for res in all_resources:
                base = os.path.basename(res)
                if base in used_names:
                    base = f"{len(staged_resources)}_{base}"
                used_names.add(base)
                dst = os.path.join(stage_dir, base)
                shutil.copyfile(res, dst)
                staged_resources.append(dst)
            try:
                build_vlx(
                    [fas_target] + staged_resources,
                    vlx_target,
                    exports=exports or [],
                    protected=protected,
                    active_x=active_x,
                    separate_namespace=separate_namespace,
                    encoding=encoding,
                    date=date,
                    salt=salt,
                )
            except Exception as exc:  # noqa: BLE001
                report["errors"].append(f"VLX build failed: {exc}")
                return report
            report["outputs"]["vlx_size"] = os.path.getsize(vlx_target)
        if incremental and cache_entry_dir:
            try:
                os.makedirs(cache_entry_dir, exist_ok=True)
                for key, fname in (("fas", "bundle.fas"), ("vlx", "bundle.vlx")):
                    target_out = outputs.get(key)
                    if target_out and os.path.isfile(target_out):
                        shutil.copyfile(target_out, os.path.join(cache_entry_dir, fname))
                with open(os.path.join(cache_entry_dir, "meta.json"), "w", encoding="utf-8") as meta_out:
                    json.dump({"compiled": report.get("compiled", {})}, meta_out, indent=2)
                report["cached"] = False
                report["cache"] = {"key": cache_key, "dir": cache_root, "hit": False}
            except OSError:
                pass
        return report
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _read_fas_info(path: str) -> Dict[str, Any]:
    try:
        from core.fas_core import parse_fas4

        fas = parse_fas4(path, decrypt_seg1=False)
        return {
            "nsyms": fas["nsyms"],
            "seg0_bytes": len(fas["bytecode"]),
            "seg1_bytes": len(fas["res_data_encrypted"]),
        }
    except Exception:  # noqa: BLE001
        return {}


def run_bundle(
    source: str,
    output: str = "",
    fmt: str = "auto",
    opt_level: int = 0,
    encoding: str = "ansi",
    verify: bool = True,
    date=None,
    salt=None,
    search_paths: Optional[List[str]] = None,
    lib_root: str = "",
    no_deps: bool = False,
    no_lib: bool = False,
    allow_missing_lib: bool = False,
    dry_run: bool = False,
    keep_source: str = "",
    exports: Optional[List[str]] = None,
    protected: bool = True,
    active_x: bool = True,
    separate_namespace: bool = True,
    json_out: bool = False,
    report_path: str = "",
    incremental: bool = False,
    cache_dir: str = "",
    jobs: int = 1,
    split_dir: str = "",
) -> int:
    """``atlispcc bundle`` CLI 入口。返回退出码（0 成功 / 1 失败）。"""
    report = bundle_project(
        source,
        output=output,
        fmt=fmt,
        opt_level=opt_level,
        encoding=encoding,
        verify=verify,
        date=date,
        salt=salt,
        search_paths=search_paths,
        lib_root=lib_root,
        no_deps=no_deps,
        no_lib=no_lib,
        allow_missing_lib=allow_missing_lib,
        dry_run=dry_run,
        keep_source=keep_source,
        exports=exports,
        protected=protected,
        active_x=active_x,
        separate_namespace=separate_namespace,
        incremental=incremental,
        cache_dir=cache_dir,
        jobs=jobs,
        split_dir=split_dir,
    )
    if report_path:
        with open(report_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2, ensure_ascii=False))
    if json_out:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        pkg = report.get("package") or os.path.basename(report.get("source", ""))
        print(f"Bundle: {pkg}")
        for info in report.get("packages", []):
            req = f" required={','.join(info['required'])}" if info.get("required") else ""
            print(f"  package: {info['name']} ({len(info['sources'])} src, " f"{len(info['resources'])} res){req}")
        lib = report.get("lib", {})
        if lib.get("namespaces"):
            print(f"  lib: {', '.join(lib['namespaces'])} ({len(lib.get('files', []))} files)")
        if report.get("stripped_requires"):
            print(f"  neutralized (require ...) calls: {report['stripped_requires']}")
        for warning in report.get("warnings", []):
            print(f"[warn]  {warning}")
        for error in report.get("errors", []):
            print(f"[error] {error}")
        if not report.get("errors"):
            for key, path in report.get("outputs", {}).items():
                if key.endswith("_size"):
                    continue
                size = os.path.getsize(path) if os.path.isfile(path) else 0
                print(f"Built {path} ({size} bytes)")
            if dry_run:
                print("[dry-run] no files written")
    return 1 if report.get("errors") else 0
