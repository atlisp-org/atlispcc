#!/usr/bin/env python3
"""@lisp packages 全量 CAD golden 字节对拍（seg0 + seg1 + nsyms）。

用法:
  python scripts/packages_compare.py --src ../packages --golden tests/cad/packages_golden --json
  python scripts/packages_compare.py --src ../packages --golden tests/cad/packages_golden --limit 10

golden 目录布局：`<golden>/<相对 packages 的路径去 .lsp>.fas`
（例：`packages/at-text/text.lsp` → `<golden>/at-text/text.fas`）。
CAD golden 不在版本库时，未匹配项计入 `missing_golden`，不会报错。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def compare_pair(ours_path: str, golden_path: str) -> dict:
    from decompiler.fas4_decompiler import Fas4Parser
    from compiler.diff_cmd import diff_files

    try:
        ours = Fas4Parser().parse(ours_path)
        gold = Fas4Parser().parse(golden_path)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    same = ours.nsyms == gold.nsyms and ours.bytecode == gold.bytecode and ours.sec2_data == gold.sec2_data
    res = {"ok": same, "nsyms_ours": ours.nsyms, "nsyms_golden": gold.nsyms}
    if not same:
        d = diff_files(ours_path, golden_path)
        res["seg0_first_diff"] = d.get("seg0", {}).get("first_diff")
        res["seg1_first_diff"] = d.get("seg1", {}).get("first_diff")
        res["differences"] = d.get("differences", [])[:8]
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description="packages CAD golden byte-identity comparison")
    ap.add_argument("--src", default=os.path.join(ROOT, "..", "packages"))
    ap.add_argument("--golden", default="tests/cad/packages_golden")
    ap.add_argument("--encoding", default="gbk")
    ap.add_argument("--opt", type=int, default=0, choices=[0, 1, 2, 3])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--report", default="", help="write JSON report path")
    args = ap.parse_args()

    from compiler.compile_cmd import cmd_compile

    src_root = os.path.abspath(args.src)
    golden_root = os.path.abspath(args.golden)
    sources = []
    for dirpath, dirnames, filenames in os.walk(src_root):
        dirnames.sort()
        for fn in sorted(filenames):
            if fn.lower().endswith(".lsp"):
                sources.append(os.path.join(dirpath, fn))
    if args.limit:
        sources = sources[: args.limit]
    tmpdir = tempfile.mkdtemp(prefix="atlispcc_pkg_golden_")
    results = []
    try:
        for src in sources:
            rel = os.path.relpath(src, src_root)
            golden = os.path.join(golden_root, os.path.splitext(rel)[0] + ".fas")
            item = {"source": src, "rel": rel, "golden": golden, "status": "missing_golden"}
            if not os.path.isfile(golden):
                results.append(item)
                continue
            ours = os.path.join(tmpdir, os.path.splitext(rel)[0].replace(os.sep, "__") + ".fas")
            os.makedirs(os.path.dirname(ours), exist_ok=True)
            try:
                import contextlib
                import io

                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    cmd_compile(src, ours, opt_level=args.opt, encoding=args.encoding, verify=False)
                cmp = compare_pair(ours, golden)
                item.update(cmp)
                item["status"] = "identical" if cmp.get("ok") else "diff"
            except Exception as exc:  # noqa: BLE001
                item["status"] = "error"
                item["error"] = f"{type(exc).__name__}: {exc}"
            results.append(item)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    summary = {
        "total": len(results),
        "identical": sum(1 for r in results if r["status"] == "identical"),
        "diff": sum(1 for r in results if r["status"] == "diff"),
        "error": sum(1 for r in results if r["status"] == "error"),
        "missing_golden": sum(1 for r in results if r["status"] == "missing_golden"),
    }
    payload = {"tool": "atlispcc", "command": "packages-compare", "summary": summary, "results": results}
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(
            f"Packages golden: identical={summary['identical']} diff={summary['diff']} "
            f"error={summary['error']} missing_golden={summary['missing_golden']} total={summary['total']}"
        )
        for r in results:
            if r["status"] in ("diff", "error"):
                print(f"[{r['status']}] {r['rel']}: {r.get('differences') or r.get('error')}")
    return 0 if summary["diff"] == 0 and summary["error"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
