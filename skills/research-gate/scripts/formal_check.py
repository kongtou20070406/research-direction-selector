"""Unified 4-layer formal verification CLI facade (`solve` vs `paper` modes).

Layer 1: PyTorch invariants (`torch_guard.py`)
Layer 2: Z3 / SymPy symbolic checks (`symbolic_checks.py`)
Layer 3: Lean 4 sorry/axiom scanner + AST code_ref binding (`symbolic_checks.py`)
Layer 4: Hardware/kernel Roofline delegated directly to companion `proofline` CLI (0 duplication).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import symbolic_checks  # noqa: E402
import torch_guard  # noqa: E402


def _run_proofline_hardware(hardware: str, py_module: Path | None) -> dict:
    exe = shutil.which("proofline")
    if not exe:
        return {"ok": True, "skipped": True, "note": "proofline CLI not installed; install companion for Layer 4 Roofline."}
    cmd = [exe, "check", "--hardware", hardware]
    if py_module:
        cmd.extend(["--module", str(py_module)])
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90, check=False)
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": (proc.stdout or "").strip()[:800],
        "stderr": (proc.stderr or "").strip()[:800],
    }


def run_formal_gate(
    *,
    mode: str = "solve",
    py_modules: list[Path] | None = None,
    z3_checks: list[Path] | None = None,
    lean_files: list[Path] | None = None,
    code_refs: list[str] | None = None,
    hardware: str = "",
    run_lean_compiler: bool = False,
    root: Path | None = None,
) -> dict:
    report: dict = {"mode": mode, "ok": True, "layers": {}, "errors": [], "warnings": []}

    if py_modules:
        l1 = [torch_guard.run_module_invariants(p) for p in py_modules]
        report["layers"]["pytorch"] = l1
        for item in l1:
            if not item["ok"]:
                report["errors"].extend(item.get("errors") or [f"PyTorch check failed: {item['module']}"])

    if z3_checks:
        l2 = [symbolic_checks.run_z3_check(p) for p in z3_checks]
        report["layers"]["z3"] = l2
        for item in l2:
            if not item["ok"]:
                report["errors"].append(f"Z3 failed ({item['script']}): {item.get('error') or item.get('stderr')}")

    if lean_files:
        l3 = [symbolic_checks.verify_lean_file(p, mode=mode, run_compiler=run_lean_compiler) for p in lean_files]
        report["layers"]["lean"] = l3
        for item in l3:
            report["errors"].extend(item.get("errors") or [])
            report["warnings"].extend(item.get("warnings") or [])

    if code_refs:
        cr = symbolic_checks.verify_code_refs(code_refs, root=root)
        report["layers"]["code_refs"] = cr
        report["errors"].extend(cr.get("errors") or [])

    if hardware:
        l4 = _run_proofline_hardware(hardware, py_modules[0] if py_modules else None)
        report["layers"]["proofline"] = l4
        if not l4["ok"]:
            report["errors"].append(f"Proofline Layer 4 failed: {l4.get('stderr') or l4.get('stdout')}")

    report["ok"] = not report["errors"]
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="4-layer formal verification gate (`solve` vs `paper`).")
    ap.add_argument("--mode", choices=("solve", "paper"), default="solve")
    ap.add_argument("--py-module", action="append", type=Path, default=[])
    ap.add_argument("--z3-check", action="append", type=Path, default=[])
    ap.add_argument("--lean", action="append", type=Path, default=[])
    ap.add_argument("--code-ref", action="append", default=[])
    ap.add_argument("--hardware", default="")
    ap.add_argument("--strict", action="store_true", help="Invoke Lean compiler in addition to static bypass scan")
    ap.add_argument("--root", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    rep = run_formal_gate(
        mode=args.mode,
        py_modules=args.py_module,
        z3_checks=args.z3_check,
        lean_files=args.lean,
        code_refs=args.code_ref,
        hardware=args.hardware,
        run_lean_compiler=bool(args.strict or args.mode == "paper"),
        root=args.root,
    )
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"FORMAL_CHECK [{rep['mode']}] {'PASS' if rep['ok'] else 'FAIL'} errors={len(rep['errors'])} warnings={len(rep['warnings'])}")
        for e in rep["errors"]:
            print(f"  - ERROR: {e}")
        for w in rep["warnings"]:
            print(f"  - WARN: {w}")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
