"""批量编译：逐文件编译 + 结构化记录（``project`` / ``.prj`` / ``.prv`` 共用）。

单个文件失败不抛出，记录到返回的文件列表与汇总计数里，由调用方决定退出码。
"""

from __future__ import annotations

import contextlib
import concurrent.futures
import hashlib
import io
import json
import os
import time
from typing import Dict, List, Sequence, Tuple

__all__ = ["compile_batch", "compile_one"]


def _file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _compiler_version() -> str:
    try:
        from importlib.metadata import version

        return version("atlispcc")
    except Exception:  # noqa: BLE001
        try:
            import compiler as _c

            _ = _c
        except Exception:
            pass
        return "0.3.1+source"


def _cache_key(
    src: str,
    opt_level: int,
    encoding: str,
    verify: bool,
    date,
    salt,
) -> str:
    payload = json.dumps(
        {
            "tool": "atlispcc",
            "version": 2,
            "compiler_version": _compiler_version(),
            "src_sha256": _file_sha256(src),
            "opt_level": opt_level,
            "encoding": encoding,
            "verify": verify,
            "date": date or "",
            "salt": salt or "",
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _cache_file(target_dir: str, cache_dir: str, src: str) -> str:
    base = cache_dir or os.path.join(target_dir or os.path.dirname(src), ".atlispcc-cache")
    stem = os.path.splitext(os.path.basename(src))[0]
    src_hash = hashlib.sha1(os.path.abspath(src).encode("utf-8")).hexdigest()[:10]
    return os.path.join(base, f"{stem}-{src_hash}.json")


def compile_one(
    label: str,
    src: str,
    target_dir: str = "",
    opt_level: int = 0,
    encoding: str = "ansi",
    verify: bool = True,
    dry_run: bool = False,
    date=None,
    salt=None,
    incremental: bool = False,
    cache_dir: str = "",
) -> Dict[str, object]:
    """编译单个源文件，返回记录（缺失/失败都记录在 ``status`` 里，不抛异常）。"""
    from compiler.compile_cmd import cmd_compile

    name = os.path.splitext(os.path.basename(src))[0]
    outdir = target_dir or os.path.dirname(src)
    target = os.path.join(outdir, name + ".fas")
    record: Dict[str, object] = {
        "entry": label,
        "source": src,
        "output": target,
        "status": "pending",
        "bytes": 0,
        "elapsed_ms": 0,
    }

    if not os.path.isfile(src):
        record["status"] = "missing"
        return record
    if dry_run:
        record["status"] = "would-compile"
        return record
    try:
        os.makedirs(outdir, exist_ok=True)
    except OSError:
        pass

    started = time.time()
    cache_path = _cache_file(target_dir, cache_dir, src) if incremental else ""
    key = ""
    if incremental:
        try:
            key = _cache_key(src, opt_level, encoding, verify, date, salt)
            if os.path.isfile(cache_path) and os.path.isfile(target):
                with open(cache_path, encoding="utf-8") as handle:
                    entry = json.load(handle)
                if (
                    entry.get("key") == key
                    and entry.get("output") == os.path.abspath(target)
                    and entry.get("output_sha256") == _file_sha256(target)
                ):
                    record["status"] = "ok"
                    record["cached"] = True
                    record["bytes"] = os.path.getsize(target)
                    record["elapsed_ms"] = 0
                    return record
        except Exception:  # noqa: BLE001 - corrupt cache falls back to compile
            pass

    stdout_buf, stderr_buf = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            cmd_compile(
                src,
                target,
                opt_level=opt_level,
                encoding=encoding,
                verify=verify,
                date=date,
                salt=salt,
            )
        if not os.path.isfile(target):
            raise RuntimeError("compiler reported success but output file is missing")
        record["status"] = "ok"
        record["bytes"] = os.path.getsize(target)
        record["cached"] = False
        if incremental:
            try:
                os.makedirs(os.path.dirname(cache_path), exist_ok=True)
                with open(cache_path, "w", encoding="utf-8") as handle:
                    json.dump(
                        {
                            "key": key,
                            "source": os.path.abspath(src),
                            "output": os.path.abspath(target),
                            "output_sha256": _file_sha256(target),
                        },
                        handle,
                        indent=2,
                    )
            except OSError:
                pass
    except SystemExit as exc:
        record["status"] = "error"
        record["error"] = f"compiler exited with code {exc.code}"
    except Exception as exc:  # noqa: BLE001 - per-file failure must not abort
        record["status"] = "error"
        record["error"] = str(exc)
    finally:
        record["elapsed_ms"] = int((time.time() - started) * 1000)
        log = (stdout_buf.getvalue() + stderr_buf.getvalue()).strip()
        if log:
            record["log"] = log[-4000:]
    return record


def compile_batch(
    entries: Sequence[Tuple[str, str]],
    target_dir: str = "",
    opt_level: int = 0,
    encoding: str = "ansi",
    verify: bool = True,
    dry_run: bool = False,
    stop_on_error: bool = False,
    date=None,
    salt=None,
    incremental: bool = False,
    cache_dir: str = "",
    jobs: int = 1,
) -> Tuple[List[Dict[str, object]], Dict[str, int]]:
    """编译 ``(label, source_path)`` 列表到 ``target_dir``。

    返回 ``(files, summary)``：``files`` 每项含 ``entry/source/output/status/
    bytes/elapsed_ms``（失败时另有 ``error`` / ``log``），``summary`` 为
    ``total/ok/error/missing/skipped``。
    """
    files: List[Dict[str, object]] = []
    summary = {"total": 0, "ok": 0, "error": 0, "missing": 0, "skipped": 0}
    if not dry_run and target_dir:
        os.makedirs(target_dir, exist_ok=True)

    def _one(item: Tuple[str, str]) -> Dict[str, object]:
        label, src = item
        return compile_one(
            label,
            src,
            target_dir,
            opt_level=opt_level,
            encoding=encoding,
            verify=verify,
            dry_run=dry_run,
            date=date,
            salt=salt,
            incremental=incremental,
            cache_dir=cache_dir,
        )

    if jobs and jobs > 1 and len(entries) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
            results = list(pool.map(_one, entries))
    else:
        results = [_one(item) for item in entries]

    for record in results:
        summary["total"] += 1
        status = str(record["status"])
        if status == "would-compile":
            summary["skipped"] += 1
        elif status in summary:
            summary[status] += 1
        files.append(record)
        if status == "error" and stop_on_error:
            break
    return files, summary
