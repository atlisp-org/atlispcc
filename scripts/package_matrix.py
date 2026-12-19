#!/usr/bin/env python3
"""@lisp packages 全量兼容性矩阵：编译扫描 + bundle 依赖解析/打包检查。

用法:
  python scripts/package_matrix.py --src ../packages --lib-root ../lib/src --dry-run --json
  python scripts/package_matrix.py --src ../packages --lib-root ../lib/src --bundle --report matrix.json

输出：每个包的依赖解析结果（要求/缺失/函数库命名空间/源码数/资源数/错误/警告），
以及汇总统计；非零错误退出码 1。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main() -> int:
    ap = argparse.ArgumentParser(description="packages compile/bundle compatibility matrix")
    ap.add_argument("--src", default=os.path.join(ROOT, "..", "packages"))
    ap.add_argument("--lib-root", default="")
    ap.add_argument("--dry-run", action="store_true", help="bundle resolve only (no compile/VLX)")
    ap.add_argument("--bundle", action="store_true", help="actually build bundle outputs")
    ap.add_argument("--outdir", default="", help="bundle output directory (with --bundle)")
    ap.add_argument("--check", action="store_true", help="run check_file() on built FAS/VLX outputs")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--report", default="", help="write JSON report path")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    from compiler.bundle_cmd import bundle_project

    src_root = os.path.abspath(args.src)
    lib_root = os.path.abspath(args.lib_root) if args.lib_root else ""
    packages = []
    for name in sorted(os.listdir(src_root)):
        d = os.path.join(src_root, name)
        if os.path.isdir(d) and os.path.isfile(os.path.join(d, "pkg.lsp")):
            packages.append((name, d))
    if args.limit:
        packages = packages[: args.limit]

    results = []
    for name, d in packages:
        out = os.path.join(args.outdir, f"{name}.vlx") if args.outdir else ""
        report = bundle_project(
            d,
            output=out,
            fmt="vlx" if args.bundle else "vlx",
            dry_run=args.dry_run or not args.bundle,
            search_paths=[src_root],
            lib_root=lib_root,
            no_lib=False,
        )
        check_ok = None
        check_errors = []
        outputs = report.get("outputs", {})
        if args.bundle and args.check and not report.get("errors"):
            from compiler.check_cmd import check_file

            check_ok = True
            for key, path in outputs.items():
                if key.endswith("_size") or not path or not os.path.isfile(path):
                    continue
                res = check_file(path)
                if not res.get("ok"):
                    check_ok = False
                    check_errors.extend(res.get("errors", []))
        results.append(
            {
                "package": name,
                "dir": d,
                "ok": not report.get("errors") and (check_ok is not False),
                "check_ok": check_ok,
                "check_errors": check_errors,
                "errors": report.get("errors", []),
                "warnings": report.get("warnings", []),
                "dep_packages": [p["name"] for p in report.get("packages", [])],
                "sources": len(report.get("sources", [])),
                "resources": len(report.get("resources", [])),
                "lib_namespaces": report.get("lib", {}).get("namespaces", []),
                "lib_missing": report.get("lib", {}).get("missing", []),
                "stripped_requires": report.get("stripped_requires", 0),
                "outputs": report.get("outputs", {}),
                "compiled": report.get("compiled"),
            }
        )

    summary = {
        "total": len(results),
        "ok": sum(1 for r in results if r["ok"]),
        "failed": sum(1 for r in results if not r["ok"]),
        "packages_with_missing_lib": sum(1 for r in results if r["lib_missing"]),
        "checked": sum(1 for r in results if r.get("check_ok") is not None),
        "check_failed": sum(1 for r in results if r.get("check_ok") is False),
    }
    payload = {"summary": summary, "results": results}
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(f"Packages: {summary['ok']}/{summary['total']} OK, {summary['failed']} failed")
        for r in results:
            if not r["ok"]:
                print(f"[FAIL] {r['package']}: {r['errors'][:2]}")
        print("Summary:", summary)
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
