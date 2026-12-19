"""Workspace-level dependency graph + shared incremental build (``atlispcc build``).

Discovers ``pkg.lsp`` packages below a workspace directory (typically the
``packages/`` monorepo), parses package dependencies (``:REQUIRED`` /
``:DEPENDS-ON``) and ``(require 'ns:*)`` library references, builds a dependency
graph (packages + referenced lib namespaces under ``lib/src``) and compiles all
sources with one shared hash-based cache.
"""

from __future__ import annotations

import json
import os
import shutil
from collections import deque
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from compiler.batch import compile_one

__all__ = ["build_workspace", "run_build"]


def _read_text(path: str) -> str:
    from core.fas_core import decode_source_text

    with open(path, "rb") as handle:
        return decode_source_text(handle.read())


def _discover_packages(root: str) -> List[str]:
    root = os.path.abspath(root)
    candidates: List[str] = []
    # allow pointing at a repository root that contains packages/
    search_root = root
    if not os.path.isfile(os.path.join(root, "pkg.lsp")) and os.path.isdir(os.path.join(root, "packages")):
        sub = os.path.join(root, "packages")
        if any(os.path.isfile(os.path.join(sub, d, "pkg.lsp")) for d in os.listdir(sub)):
            search_root = sub
    if os.path.isfile(os.path.join(search_root, "pkg.lsp")):
        return [search_root]
    try:
        names = sorted(os.listdir(search_root))
    except OSError:
        return []
    for name in names:
        d = os.path.join(search_root, name)
        if os.path.isdir(d) and os.path.isfile(os.path.join(d, "pkg.lsp")):
            candidates.append(d)
    return candidates


def _lib_root_for(workspace: str, explicit: str) -> Optional[str]:
    candidates: List[str] = []
    if explicit:
        candidates.append(explicit)
    env = os.environ.get("ATLISP_LIB_ROOT", "")
    if env:
        candidates.append(env)
    root = os.path.abspath(workspace)
    for base in (root, os.path.dirname(root), os.path.dirname(os.path.dirname(root))):
        candidates.append(os.path.join(base, "lib", "src"))
        candidates.append(os.path.join(base, "src"))
    for cand in candidates:
        if cand and os.path.isdir(cand):
            return os.path.abspath(cand)
    return None


def _scan_lib_namespaces(pkg_dir: str, sources: List[str]) -> List[str]:
    from compiler.bundle_cmd import parse_requires

    ns_set: List[str] = []
    for src in sources:
        if not os.path.isfile(src):
            continue
        try:
            refs = parse_requires(_read_text(src))
        except Exception:
            refs = []
        for ns, _name in refs:
            if ns and ns not in ns_set:
                ns_set.append(ns)
    return ns_set


def _resolve_pkg_dir(name: str, pkg_map: Dict[str, str], pkg_dirs: Dict[str, str]) -> Optional[str]:
    if name in pkg_map:
        return pkg_map[name]
    if name in pkg_dirs:
        return pkg_dirs[name]
    # path-like or suffix match
    if os.path.isdir(name):
        for d in pkg_dirs.values():
            if os.path.abspath(d) == os.path.abspath(name):
                return d
    return None


def build_workspace(
    workspace: str,
    outdir: str = "",
    opt_level: int = 0,
    encoding: str = "ansi",
    verify: bool = True,
    incremental: bool = False,
    cache_dir: str = "",
    jobs: int = 1,
    clean: bool = False,
    dry_run: bool = False,
    include_lib: bool = True,
    lib_root: str = "",
    date=None,
    salt=None,
) -> Dict[str, Any]:
    from compiler.project_cmd import parse_pkg_manifest

    workspace_abs = os.path.abspath(workspace)
    outdir_abs = os.path.abspath(outdir) if outdir else os.path.join(workspace_abs, "_build")
    cache_base = os.path.abspath(cache_dir) if cache_dir else os.path.join(outdir_abs, ".atlispcc-cache")
    report: Dict[str, Any] = {
        "tool": "atlispcc",
        "command": "build --workspace",
        "workspace": workspace_abs,
        "outdir": outdir_abs,
        "options": {
            "opt_level": opt_level,
            "encoding": encoding,
            "verify": verify,
            "incremental": incremental,
            "cache_dir": cache_base,
            "jobs": jobs,
            "include_lib": include_lib,
            "date": date or "",
            "salt": salt or "",
            "clean": clean,
        },
        "ok": False,
        "errors": [],
        "warnings": [],
        "graph": {"nodes": [], "edges": [], "order": [], "cycles": []},
        "packages": [],
        "lib": {"namespaces": [], "files": []},
        "files": [],
        "summary": {"total": 0, "ok": 0, "error": 0, "missing": 0, "skipped": 0, "cached": 0},
    }
    if clean:
        for path in (cache_base,):
            if os.path.isdir(path):
                try:
                    shutil.rmtree(path)
                except OSError as exc:
                    report["warnings"].append(f"clean failed: {path}: {exc}")
        if os.path.isdir(outdir_abs) and os.path.abspath(outdir_abs) != os.path.abspath(workspace_abs):
            try:
                shutil.rmtree(outdir_abs)
            except OSError as exc:
                report["warnings"].append(f"clean failed: {outdir_abs}: {exc}")
        os.makedirs(outdir_abs, exist_ok=True)

    pkg_dirs_list = _discover_packages(workspace_abs)
    if not pkg_dirs_list:
        report["errors"].append(f"no pkg.lsp packages found under {workspace_abs}")
        return report

    # Parse manifests
    packages: Dict[str, Dict[str, Any]] = {}
    pkg_by_name: Dict[str, str] = {}
    pkg_by_dir: Dict[str, str] = {}
    for d in pkg_dirs_list:
        pkg_path = os.path.join(d, "pkg.lsp")
        try:
            manifest = parse_pkg_manifest(_read_text(pkg_path))
        except Exception as exc:  # noqa: BLE001
            report["warnings"].append(f"failed to parse {pkg_path}: {exc}")
            manifest = {"name": os.path.basename(d), "files": [], "required": []}
        name = manifest.get("name") or os.path.basename(d.rstrip(os.sep))
        # unique id when two dirs share a manifest name
        if name in packages:
            name = f"{name}@{os.path.basename(d)}"
        sources: List[str] = []
        from compiler.bundle_cmd import _classify_entry

        for entry in manifest.get("files", []):
            kind, path = _classify_entry(entry, d)
            if kind == "source":
                sources.append(path)
        ns_refs = _scan_lib_namespaces(d, sources)
        packages[name] = {
            "name": name,
            "dir": d,
            "pkg": pkg_path,
            "sources": sources,
            "required": list(manifest.get("required", [])),
            "lib_namespaces": ns_refs,
            "dependencies": [],
        }
        pkg_by_name[name] = d
        pkg_by_dir[os.path.basename(d.rstrip(os.sep))] = d
        pkg_by_name.setdefault(os.path.basename(d.rstrip(os.sep)), name)

    # Resolve package dependencies
    for name, pkg in packages.items():
        edges = []
        for req in pkg["required"]:
            dep_dir = _resolve_pkg_dir(req, pkg_by_name, pkg_by_dir)
            if dep_dir is None:
                report["warnings"].append(f"package {name}: dependency not found: {req}")
                continue
            dep_name = None
            for n2, p2 in packages.items():
                if os.path.abspath(p2["dir"]) == os.path.abspath(dep_dir):
                    dep_name = n2
                    break
            if dep_name is None:
                report["warnings"].append(f"package {name}: dependency directory without manifest: {req}")
                continue
            edges.append(dep_name)
            report["graph"]["edges"].append({"from": f"pkg:{name}", "to": f"pkg:{dep_name}", "kind": "package"})
        pkg["dependencies"] = edges

    # Resolve library namespaces
    lib_root_dir = _lib_root_for(workspace_abs, lib_root)
    lib_sources: Dict[str, List[str]] = {}
    if include_lib and lib_root_dir and os.path.isdir(lib_root_dir):
        for name, pkg in packages.items():
            for ns in pkg["lib_namespaces"]:
                ns_dir = os.path.join(lib_root_dir, ns)
                files: List[str] = []
                if os.path.isdir(ns_dir):
                    for fn in sorted(os.listdir(ns_dir)):
                        if fn.lower().endswith(".lsp"):
                            files.append(os.path.join(ns_dir, fn))
                elif os.path.isfile(ns_dir + ".lsp"):
                    files.append(ns_dir + ".lsp")
                if files:
                    lib_sources.setdefault(ns, files)
                    report["graph"]["edges"].append({"from": f"pkg:{name}", "to": f"lib:{ns}", "kind": "lib"})
                else:
                    report["warnings"].append(f"package {name}: library namespace not found: {ns}")
        # lib -> lib dependencies inside referenced namespaces
        visited_lib: Set[str] = set()
        queue = deque(lib_sources.keys())
        while queue:
            ns = queue.popleft()
            files = lib_sources.get(ns, [])
            for fn in files:
                try:
                    from compiler.bundle_cmd import parse_requires

                    refs = parse_requires(_read_text(fn))
                except Exception:
                    refs = []
                for dep_ns, _what in refs:
                    if dep_ns == ns:
                        continue
                    dep_dir = os.path.join(lib_root_dir, dep_ns)
                    if os.path.isdir(dep_dir) and dep_ns not in lib_sources:
                        dep_files = [
                            os.path.join(dep_dir, f) for f in sorted(os.listdir(dep_dir)) if f.lower().endswith(".lsp")
                        ]
                        if dep_files:
                            lib_sources[dep_ns] = dep_files
                            queue.append(dep_ns)
                    report["graph"]["edges"].append({"from": f"lib:{ns}", "to": f"lib:{dep_ns}", "kind": "lib"})

    # Nodes
    for name, pkg in packages.items():
        report["graph"]["nodes"].append(
            {
                "id": f"pkg:{name}",
                "kind": "package",
                "name": name,
                "dir": pkg["dir"],
                "sources": pkg["sources"],
                "dependencies": [f"pkg:{d}" for d in pkg["dependencies"]],
            }
        )
    for ns, files in sorted(lib_sources.items()):
        report["graph"]["nodes"].append({"id": f"lib:{ns}", "kind": "lib", "name": ns, "sources": files})
        report["lib"]["namespaces"].append(ns)
        report["lib"]["files"].extend(files)

    # Topological order (packages first; cycles reported and broken deterministically)
    order: List[str] = []
    temp: Set[str] = set()
    perm: Set[str] = set()
    cycles: List[List[str]] = []

    def visit(name: str, stack: List[str]) -> None:
        if name in perm:
            return
        if name in temp:
            try:
                idx = stack.index(name)
                cyc = stack[idx:] + [name]
                if cyc not in cycles:
                    cycles.append(cyc)
            except ValueError:
                cycles.append([name, name])
            return
        temp.add(name)
        stack.append(name)
        for dep in packages[name]["dependencies"]:
            if dep in packages:
                visit(dep, stack)
        stack.pop()
        temp.discard(name)
        perm.add(name)
        order.append(name)

    for name in sorted(packages):
        visit(name, [])
    report["graph"]["order"] = [f"pkg:{n}" for n in order] + [f"lib:{n}" for n in sorted(lib_sources)]
    report["graph"]["cycles"] = cycles
    for cyc in cycles:
        report["errors"].append("dependency cycle: " + " -> ".join(cyc))

    # Compile (dry-run aware), shared cache directory
    if not dry_run:
        os.makedirs(outdir_abs, exist_ok=True)
    compile_entries: List[Tuple[str, str, str]] = []  # (label, source, target_dir)
    for name in order:
        pkg = packages[name]
        target_dir = os.path.join(outdir_abs, name)
        for src in pkg["sources"]:
            compile_entries.append((f"{name}/{os.path.splitext(os.path.basename(src))[0]}", src, target_dir))
    for ns in sorted(lib_sources):
        target_dir = os.path.join(outdir_abs, "lib", ns)
        for src in lib_sources[ns]:
            compile_entries.append((f"lib/{ns}/{os.path.splitext(os.path.basename(src))[0]}", src, target_dir))

    def _compile_entry(item: Tuple[str, str, str]) -> Dict[str, Any]:
        label, src, target_dir = item
        if dry_run:
            return {
                "entry": label,
                "source": src,
                "output": os.path.join(target_dir, os.path.splitext(os.path.basename(src))[0] + ".fas"),
                "status": "would-compile",
                "bytes": 0,
                "elapsed_ms": 0,
            }
        return compile_one(
            label,
            src,
            target_dir,
            opt_level=opt_level,
            encoding=encoding,
            verify=verify,
            dry_run=False,
            date=date,
            salt=salt,
            incremental=incremental,
            cache_dir=cache_base,
        )

    records: List[Dict[str, Any]] = []
    if not dry_run and jobs and jobs > 1 and len(compile_entries) > 1:
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
            records = list(pool.map(_compile_entry, compile_entries))
    else:
        records = [_compile_entry(item) for item in compile_entries]
    report["files"] = records
    summary = report["summary"]
    summary["total"] = len(records)
    for rec in records:
        status = str(rec.get("status"))
        if status == "would-compile":
            summary["skipped"] += 1
        elif status in summary:
            summary[status] += 1
        if rec.get("cached"):
            summary["cached"] += 1
    # package view
    for name in order:
        pkg = packages[name]
        report["packages"].append(
            {
                "name": name,
                "dir": pkg["dir"],
                "sources": pkg["sources"],
                "dependencies": pkg["dependencies"],
                "lib_namespaces": pkg["lib_namespaces"],
            }
        )
    report["ok"] = not report["errors"] and summary["error"] == 0 and summary["missing"] == 0
    return report


def _print_text(report: Dict[str, Any]) -> None:
    print(
        f"Workspace: {report['workspace']} -> {report['outdir']} "
        f"({len(report['packages'])} packages, {len(report['lib']['namespaces'])} lib namespaces)"
    )
    if report["graph"]["order"]:
        print("Order: " + " ".join(report["graph"]["order"]))
    for node in report["graph"]["nodes"]:
        if node["kind"] == "package":
            deps = ", ".join(node.get("dependencies", []))
            print(f"  pkg:{node['name']} ({len(node['sources'])} files)" + (f" -> {deps}" if deps else ""))
        else:
            print(f"  lib:{node['name']} ({len(node['sources'])} files)")
    for rec in report["files"]:
        status = rec["status"]
        if status == "ok":
            tag = "cache" if rec.get("cached") else "ok"
            print(f"[{tag:<7}] {rec['entry']} -> {rec['output']} ({rec.get('bytes', 0)} bytes)")
        elif status == "would-compile":
            print(f"[dry-run] {rec['entry']} ({rec['source']})")
        else:
            print(f"[{status:<7}] {rec['entry']}: {rec.get('error', '')}")
    for w in report["warnings"]:
        print(f"warning: {w}")
    for e in report["errors"]:
        print(f"error: {e}")
    s = report["summary"]
    print(
        f"Summary: {s['total']} total, {s['ok']} ok, {s['cached']} cached, "
        f"{s['error']} error, {s['missing']} missing, {s['skipped']} skipped"
    )


def run_build(
    workspace: str,
    outdir: str = "",
    opt_level: int = 0,
    encoding: str = "ansi",
    verify: bool = True,
    incremental: bool = False,
    cache_dir: str = "",
    jobs: int = 1,
    clean: bool = False,
    dry_run: bool = False,
    include_lib: bool = True,
    lib_root: str = "",
    json_out: bool = False,
    report_path: str = "",
    date=None,
    salt=None,
) -> int:
    report = build_workspace(
        workspace,
        outdir=outdir,
        opt_level=opt_level,
        encoding=encoding,
        verify=verify,
        incremental=incremental,
        cache_dir=cache_dir,
        jobs=jobs,
        clean=clean,
        dry_run=dry_run,
        include_lib=include_lib,
        lib_root=lib_root,
        date=date,
        salt=salt,
    )
    if report_path:
        with open(report_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2, ensure_ascii=False))
    if json_out:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        _print_text(report)
    return 0 if report.get("ok") else 1
