"""Offline tests for engine semantic spot-check (FAS VM backend + source scan)."""

import importlib.util
import json
import os
import sys

sys.path.insert(0, ".")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_probe():
    path = os.path.join(ROOT, "scripts", "engine_semantic_probe.py")
    spec = importlib.util.spec_from_file_location("atlispcc_engine_semantic_probe", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_semantic_probe_vm_backend_all_pass():
    probe = _load_probe()
    report = probe.run_probes(backend="vm")
    assert report["available"] is True
    assert report["backend"] == "vm"
    assert report["summary"]["failed"] == 0, report["probes"]
    assert report["summary"]["total"] >= 10
    assert report["summary"]["passed"] == report["summary"]["total"]
    names = {p["name"] for p in report["probes"]}
    assert "star-error-handler-uncaught" in names
    assert "catch-all-user-error-and-unwind" in names
    assert "vl-string-translate-and-search" in names
    assert "wcmatch-wildcards-and-classes" in names


def test_semantic_probe_scans_fake_packages_and_lib(tmp_path):
    probe = _load_probe()
    packages = tmp_path / "packages"
    lib = tmp_path / "lib" / "src"
    (packages / "demo").mkdir(parents=True)
    lib.mkdir(parents=True)
    (packages / "demo" / "a.lsp").write_text(
        '(defun demo-url-p (u) (wcmatch (strcase u) "HTTP://*,HTTPS://*"))\n'
        '(setq x (vl-catch-all-apply \'vl-string-translate \'("`" "" "a`b")))\n',
        encoding="utf-8",
    )
    (lib / "util.lsp").write_text(
        "(defun *error* (m) (princ m))\n"
        '(defun clean (s) (vl-string-translate "`;" "" s))\n'
        '(setq p (vl-string-position 32 "a b"))\n',
        encoding="utf-8",
    )
    report = probe.scan_roots([str(packages), str(lib)])
    assert [r["exists"] for r in report] == [True, True]
    assert report[0]["files"] == 1 and report[0]["hit_files"] == 1
    assert report[1]["files"] == 1 and report[1]["hit_files"] == 1
    assert report[0]["hits"]["wcmatch"] == 1
    assert report[0]["hits"]["vl-catch-all-apply"] == 1
    assert report[1]["hits"]["vl-string-translate"] == 1
    assert report[1]["hits"]["vl-string-position"] == 1
    assert report[1]["hits"]["*error*"] == 1
    assert report[0]["files_with_hits"] == ["demo/a.lsp"]
    assert report[1]["files_with_hits"] == ["util.lsp"]

    # Missing roots are reported, not fatal.
    missing = probe.scan_roots([str(tmp_path / "nope")])
    assert missing[0]["exists"] is False and missing[0]["files"] == 0

    out = tmp_path / "reports" / "probe.json"
    rc = probe.main(
        [
            "--backend",
            "vm",
            "--root",
            str(packages),
            "--root",
            str(lib),
            "--json",
            "--report",
            str(out),
        ]
    )
    assert rc == 0
    assert out.is_file()
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["summary"]["failed"] == 0
    assert saved["sources"][0]["hits"]["wcmatch"] == 1


def test_semantic_probe_text_output_and_failure(monkeypatch, capsys):
    probe = _load_probe()
    rc = probe.main(["--backend", "vm", "--root", os.path.join(ROOT, "does-not-exist")])
    assert rc == 0
    text = capsys.readouterr().out
    assert "engine semantic probe (vm):" in text
    assert "not found" in text

    # Inject a failing probe and ensure exit code 1.
    monkeypatch.setattr(
        probe,
        "PROBES",
        [{"name": "forced-fail", "source": "(assert nil)\n", "kind": "pass"}],
    )
    rc = probe.main(["--backend", "vm", "--root", os.path.join(ROOT, "does-not-exist")])
    assert rc == 1
    assert "[FAIL] forced-fail" in capsys.readouterr().out
