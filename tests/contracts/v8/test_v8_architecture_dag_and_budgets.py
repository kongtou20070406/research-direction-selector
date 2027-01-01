"""Architecture DAG, LOC ratchet, module-cap, and dead-module contract gates for RDS v8."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CACHE_NAMES = {"__pycache__", ".pytest_cache", ".hypothesis"}

BASELINE_PRODUCTION_LOC = 72_560
MODULE_HARD_CAP = 1_000
RESEARCH_GATE_LOC_CAP = 6_800

ALLOWED_PACKAGE_DEPS: dict[str, frozenset[str]] = {
    "kernel": frozenset({"kernel"}),
    "memory": frozenset({"memory", "kernel"}),
    "compute": frozenset({"compute", "kernel"}),
    "solve": frozenset({"solve", "memory", "compute", "kernel"}),
    "doc": frozenset({"doc", "solve", "kernel"}),
}


def _tarjan_max_scc(graph: dict[str, set[str]]) -> tuple[int, list[list[str]]]:
    index_counter = [0]
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    sccs: list[list[str]] = []

    def strongconnect(node: str) -> None:
        indices[node] = lowlinks[node] = index_counter[0]
        index_counter[0] += 1
        stack.append(node)
        on_stack.add(node)
        for nxt in sorted(graph.get(node, ())):
            if nxt not in graph:
                continue
            if nxt not in indices:
                strongconnect(nxt)
                lowlinks[node] = min(lowlinks[node], lowlinks[nxt])
            elif nxt in on_stack:
                lowlinks[node] = min(lowlinks[node], indices[nxt])
        if lowlinks[node] == indices[node]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == node:
                    break
            sccs.append(sorted(comp))

    for v in sorted(graph):
        if v not in indices:
            strongconnect(v)
    cyclic = [c for c in sccs if len(c) > 1]
    return (max((len(c) for c in sccs), default=0), cyclic)


def _extract_rds_imports(py_path: Path, mod_name: str) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8-sig"), filename=str(py_path))
    imports: set[str] = set()
    pkg_parts = mod_name.split(".")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "rds" or alias.name.startswith(("rds.", "extras", "scripts", "skills")):
                    imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = pkg_parts[: len(pkg_parts) - node.level + 1]
                target = ".".join(base + ([node.module] if node.module else []))
                if target.startswith("rds"):
                    imports.add(target)
                    for alias in node.names:
                        if alias.name != "*":
                            imports.add(f"{target}.{alias.name}")
            elif node.module and node.module.startswith(("rds", "extras", "scripts", "skills")):
                imports.add(node.module)
                for alias in node.names:
                    if alias.name != "*":
                        imports.add(f"{node.module}.{alias.name}")
    return imports


def _build_rds_graphs(root: Path) -> tuple[dict[str, set[str]], dict[str, set[str]], list[str]]:
    rds_dir = root / "rds"
    mod_files: dict[str, Path] = {}
    for py in sorted(rds_dir.rglob("*.py")):
        if any(pt in CACHE_NAMES for pt in py.parts):
            continue
        rel = py.relative_to(root).with_suffix("")
        parts = list(rel.parts)
        mod = ".".join(parts[:-1]) if parts[-1] == "__init__" else ".".join(parts)
        mod_files[mod] = py

    mod_graph: dict[str, set[str]] = {m: set() for m in mod_files}
    pkg_graph: dict[str, set[str]] = {p: set() for p in ALLOWED_PACKAGE_DEPS}
    layer_violations: list[str] = []

    for mod, py in sorted(mod_files.items()):
        parts = mod.split(".")
        src_pkg = parts[1] if len(parts) >= 2 and parts[1] in ALLOWED_PACKAGE_DEPS else None
        for imp in _extract_rds_imports(py, mod):
            if imp.startswith(("extras", "scripts", "skills")):
                layer_violations.append(f"{mod} imports forbidden legacy tree: {imp}")
                continue
            # Match longest known module name
            cand = imp
            while cand and cand not in mod_files and "." in cand:
                cand = cand.rsplit(".", 1)[0]
            if cand in mod_files and cand != mod:
                mod_graph[mod].add(cand)
            imp_parts = imp.split(".")
            dst_pkg = imp_parts[1] if len(imp_parts) >= 2 and imp_parts[1] in ALLOWED_PACKAGE_DEPS else None
            if src_pkg and dst_pkg and dst_pkg != src_pkg:
                pkg_graph[src_pkg].add(dst_pkg)
                if dst_pkg not in ALLOWED_PACKAGE_DEPS[src_pkg]:
                    layer_violations.append(f"forbidden package edge {src_pkg} -> {dst_pkg} (from {mod} -> {imp})")
    return mod_graph, pkg_graph, layer_violations


def _total_production_python_loc(root: Path) -> tuple[int, list[str]]:
    total = 0
    over_cap: list[str] = []
    scan_roots = [root / "rds", root / "scripts", root / "extras"]
    skills_dir = root / "skills"
    if skills_dir.is_dir():
        for sdir in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
            scan_roots.append(sdir)
    seen: set[Path] = set()
    for base in scan_roots:
        if not base.is_dir():
            continue
        for py in sorted(base.rglob("*.py")):
            if py in seen or any(pt in CACHE_NAMES for pt in py.parts):
                continue
            seen.add(py)
            n = len(py.read_text(encoding="utf-8-sig", errors="replace").splitlines())
            total += n
            if n > MODULE_HARD_CAP:
                over_cap.append(f"{py.relative_to(root).as_posix()}: {n}L > {MODULE_HARD_CAP}L")
    return total, over_cap


def test_scc_detector_catches_synthetic_cycle() -> None:
    assert _tarjan_max_scc({"a": {"b"}, "b": {"c"}, "c": set()}) == (1, [])
    mx, cyc = _tarjan_max_scc({"a": {"b"}, "b": {"a"}, "c": {"a"}})
    assert mx == 2 and cyc == [["a", "b"]]


def test_rds_module_and_package_dag_strictly_acyclic() -> None:
    assert (ROOT / "rds").is_dir(), "rds/ package directory not yet created"
    mod_graph, pkg_graph, layer_violations = _build_rds_graphs(ROOT)
    assert len(mod_graph) > 0, "rds/ contains zero Python modules"
    assert layer_violations == [], "Layer violations:\n" + "\n".join(layer_violations)

    pkg_max, pkg_cycles = _tarjan_max_scc(pkg_graph)
    assert pkg_max == 1, f"Package SCC cycle detected (max={pkg_max}): {pkg_cycles}"

    mod_max, mod_cycles = _tarjan_max_scc(mod_graph)
    assert mod_max == 1, f"Module SCC cycle detected (max={mod_max}): {mod_cycles}"


def test_production_loc_ratchet_module_caps_and_research_gate_cap() -> None:
    total_loc, over_cap = _total_production_python_loc(ROOT)
    assert over_cap == [], f"Modules exceeding {MODULE_HARD_CAP}L:\n" + "\n".join(over_cap)
    assert total_loc < BASELINE_PRODUCTION_LOC, (
        f"Production Python LOC {total_loc} must shrink strictly below baseline {BASELINE_PRODUCTION_LOC}"
    )

    spec = importlib.util.spec_from_file_location("test_doc_hygiene", ROOT / "tests" / "test_doc_hygiene.py")
    assert spec and spec.loader
    tdh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tdh)
    rg_errs = [e for e in tdh.check_skill_total_loc_budget(ROOT) if "research-gate" in e]
    assert rg_errs == [], f"RESEARCH_GATE_LOC_CAP ({RESEARCH_GATE_LOC_CAP}L) breach: {rg_errs}"


def _extract_literal_dynamic_rds_imports(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8-sig"), filename=str(py_path))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            val = node.args[0].value
            if not isinstance(val, str) or not val.startswith("rds."):
                continue
            fn = node.func
            is_dyn = (
                (isinstance(fn, ast.Name) and fn.id in ("__import__", "import_module"))
                or (isinstance(fn, ast.Attribute) and fn.attr == "import_module")
            )
            if is_dyn:
                imports.add(val)
    return imports


def test_combined_static_and_dynamic_dag_strictly_acyclic() -> None:
    """NEW-P1-1: Combined static + literal dynamic package DAG strictly acyclic & downward-only (excl. cli.py root)."""
    allowed_dynamic_pkg_deps: dict[str, frozenset[str]] = {
        "kernel": frozenset({"kernel"}),
        "memory": frozenset({"memory", "kernel"}),
        "compute": frozenset({"compute", "kernel"}),
        "solve": frozenset({"solve", "memory", "compute", "kernel"}),
        "doc": frozenset({"doc", "solve", "memory", "compute", "kernel"}),
    }
    rds_dir = ROOT / "rds"
    mod_files: dict[str, Path] = {}
    for py in sorted(rds_dir.rglob("*.py")):
        if any(pt in CACHE_NAMES for pt in py.parts):
            continue
        parts = list(py.relative_to(ROOT).with_suffix("").parts)
        mod = ".".join(parts[:-1]) if parts[-1] == "__init__" else ".".join(parts)
        mod_files[mod] = py

    pkg_graph: dict[str, set[str]] = {p: set() for p in allowed_dynamic_pkg_deps}
    upward_violations: list[str] = []
    for mod, py in sorted(mod_files.items()):
        parts = mod.split(".")
        src_pkg = parts[1] if len(parts) >= 2 and parts[1] in allowed_dynamic_pkg_deps else None
        imps = _extract_rds_imports(py, mod)
        if mod != "rds.kernel.cli":
            imps |= _extract_literal_dynamic_rds_imports(py)
        for imp in imps:
            if not imp.startswith("rds"):
                continue
            imp_parts = imp.split(".")
            dst_pkg = imp_parts[1] if len(imp_parts) >= 2 and imp_parts[1] in allowed_dynamic_pkg_deps else None
            if src_pkg and dst_pkg and dst_pkg != src_pkg:
                pkg_graph[src_pkg].add(dst_pkg)
                if dst_pkg not in allowed_dynamic_pkg_deps[src_pkg]:
                    upward_violations.append(f"{mod} -> {imp} ({src_pkg} -> {dst_pkg})")

    assert upward_violations == [], "Upward static/dynamic package edges:\n" + "\n".join(upward_violations)
    pkg_max, pkg_cycles = _tarjan_max_scc(pkg_graph)
    assert pkg_max == 1, f"Combined static+dynamic package SCC cycle (max={pkg_max}): {pkg_cycles}"


def test_zero_dead_modules_in_rds() -> None:
    assert (ROOT / "rds").is_dir(), "rds/ package directory not yet created"
    spec = importlib.util.spec_from_file_location(
        "test_workflow_wiring_and_dead_branches",
        ROOT / "tests" / "test_workflow_wiring_and_dead_branches.py",
    )
    assert spec and spec.loader
    tw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tw)
    dead = [p for p in tw._scan_dead_modules(ROOT) if p.startswith("rds/")]
    assert dead == [], f"Dead modules found inside rds/: {dead}"
