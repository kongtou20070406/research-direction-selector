"""Unified research program, 3-angle decomposition, SHA-256 handoff archive, and prior-art check."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

_VALID_STATUSES = {"open", "active", "proved", "falsified", "blocked", "retired", "done"}
_PRIOR_ART_RE = re.compile(r"prior\s*art|arXiv:\d{4}\.\d{4,5}|https?://|先行工作|文献|相关工作", re.I)


def load(path: Path) -> dict:
    """Load program.json cleanly (compatibility API for draft_cards / program_claims)."""
    obj = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return obj if isinstance(obj, dict) else {}


def review(prog: dict, *, today: str = "") -> dict:
    """Summarize open ready leaves in program.json (compatibility API for draft_cards)."""
    del today
    props = [p for p in (prog.get("propositions") or []) if isinstance(p, dict)]
    by_id = {str(p.get("id") or ""): p for p in props if p.get("id")}
    parents = {str(p.get("parent") or "") for p in props if p.get("parent")}
    ready: list[str] = []
    for pid, pr in by_id.items():
        st = str(pr.get("status") or "open").lower()
        if st not in ("open", "active") or pid in parents:
            continue
        deps = [str(d) for d in (pr.get("depends_on") or [])]
        if all(str((by_id.get(d) or {}).get("status") or "").lower() in ("proved", "done") for d in deps):
            ready.append(pid)
    return {"ready_leaves": ready, "total_propositions": len(by_id)}


def propose_claim(
    prog: dict, cid: str, statement: str, proposition: str, evidence: list[str], source: str, root: Path | None = None,
) -> tuple[str, str, dict]:
    """Append a proposed claim to program.json dict without mutating caller's dict."""
    del root
    new = json.loads(json.dumps(prog))
    claims = new.setdefault("claims", [])
    if any(isinstance(c, dict) and str(c.get("id") or "") == cid for c in claims):
        return "exists", f"{cid} already recorded", new
    target = (proposition or "").strip()
    inferred = False
    if not target:
        focus = new.get("focus")
        if isinstance(focus, list) and len(focus) == 1 and isinstance(focus[0], str):
            target, inferred = focus[0], True
        elif isinstance(focus, str) and focus.strip():
            target, inferred = focus.strip(), True
    if not target:
        return "needs_proposition", "no proposition or single focus specified", new
    entry: dict = {"id": cid, "statement": statement, "proposition": target, "evidence": list(evidence), "source": source, "status": "proposed"}
    if inferred:
        entry["proposition_inferred_from"] = "focus"
    claims.append(entry)
    return "added", f"{cid} -> {target}", new


def check_program(path: Path, *, root: Path | None = None) -> dict:
    """Validate program.json north star, proposition IDs, statuses, dependency DAG, and evidence refs."""
    if not path.is_file():
        return {"ok": False, "errors": [f"program file not found: {path}"]}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        return {"ok": False, "errors": [f"invalid JSON in {path}: {exc}"]}
    if not isinstance(data, dict):
        return {"ok": False, "errors": ["program.json root must be a JSON object"]}

    errors: list[str] = []
    if not str(data.get("north_star") or data.get("goal") or "").strip():
        errors.append("missing non-empty `north_star` (or `goal`)")
    props = data.get("propositions") or []
    if not isinstance(props, list):
        return {"ok": False, "errors": ["`propositions` must be a list"]}

    ids: set[str] = set()
    deps: dict[str, list[str]] = {}
    for idx, pr in enumerate(props):
        if not isinstance(pr, dict):
            errors.append(f"propositions[{idx}] must be an object")
            continue
        pid = str(pr.get("id") or "").strip()
        if not pid:
            errors.append(f"propositions[{idx}] missing `id`")
            continue
        if pid in ids:
            errors.append(f"duplicate proposition id: {pid}")
        ids.add(pid)
        st = str(pr.get("status") or "open").lower()
        if st not in _VALID_STATUSES:
            errors.append(f"{pid}: invalid status {st!r}")
        if st in ("proved", "falsified") and not (pr.get("evidence") or pr.get("result")):
            errors.append(f"{pid}: status={st} requires non-empty `evidence` or `result`")
        deps[pid] = [str(d) for d in (pr.get("depends_on") or [])]

    # Cycle & dangling dependency check
    for pid, dlist in deps.items():
        for d in dlist:
            if d not in ids:
                errors.append(f"{pid}: unknown depends_on target {d!r}")
    visiting: set[str] = set()
    visited: set[str] = set()

    def _dfs(node: str) -> None:
        if node in visiting:
            errors.append(f"dependency cycle involving {node}")
            return
        if node in visited:
            return
        visiting.add(node)
        for nxt in deps.get(node, []):
            if nxt in deps:
                _dfs(nxt)
        visiting.remove(node)
        visited.add(node)

    for pid in sorted(deps):
        _dfs(pid)

    return {"ok": not errors, "propositions": len(ids), "errors": errors}


def decompose_proposition(path: Path, prop_id: str, out_dir: Path) -> dict:
    """Emit a 3-angle falsification decomposition packet (mechanism, shortcut, alternative) for a stalled proposition."""
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    prop = next((p for p in (data.get("propositions") or []) if isinstance(p, dict) and str(p.get("id")) == prop_id), None)
    if prop is None:
        raise ValueError(f"proposition {prop_id!r} not found in {path}")
    out_dir.mkdir(parents=True, exist_ok=True)
    angles = [
        ("01_mechanism.md", "Angle 1: Minimal Load-Bearing Mechanism", "Strip to 1 scalar / 1 equation; test zero-residual or ablation collapse in <=5 min."),
        ("02_shortcut.md", "Angle 2: Confounder & Proxy Audit", "Check whether evaluation metric, data leakage, or optimization shortcut drives the effect."),
        ("03_alternative.md", "Angle 3: Rival Hypothesis & Simplest Baseline", "Test the strongest competing explanation under matched FLOPs/parameters/seed."),
    ]
    files = []
    for fn, title, prompt in angles:
        p = out_dir / fn
        p.write_text(
            f"# {title} ({prop_id})\n\n"
            f"- Target: {prop.get('title') or prop.get('statement') or prop.get('claim') or ''}\n"
            f"- Status: {prop.get('status', 'open')}\n"
            f"- Prompt: {prompt}\n",
            encoding="utf-8",
        )
        files.append(str(p))
    return {"ok": True, "id": prop_id, "out_dir": str(out_dir), "files": files}


def freeze_handoff(plan_path: Path, out_path: Path) -> dict:
    """Freeze a JSON plan/handoff with deterministic SHA-256 checksums of referenced files."""
    raw = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    base = plan_path.parent
    checksums: dict[str, str] = {}
    for rel in (raw.get("files") or raw.get("artifacts") or []):
        p = Path(rel) if Path(rel).is_absolute() else (base / rel)
        if p.is_file():
            checksums[str(rel)] = hashlib.sha256(p.read_bytes()).hexdigest()
    frozen = {**raw, "_frozen_sha256": checksums}
    blob = json.dumps(frozen, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    frozen["_bundle_sha256"] = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(frozen, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "out": str(out_path), "files_hashed": len(checksums), "bundle_sha256": frozen["_bundle_sha256"]}


def verify_handoff(frozen_path: Path) -> dict:
    data = json.loads(frozen_path.read_text(encoding="utf-8-sig"))
    base = frozen_path.parent
    errors: list[str] = []
    for rel, expected in (data.get("_frozen_sha256") or {}).items():
        p = Path(rel) if Path(rel).is_absolute() else (base / rel)
        if not p.is_file():
            errors.append(f"missing frozen file: {rel}")
            continue
        actual = hashlib.sha256(p.read_bytes()).hexdigest()
        if actual != expected:
            errors.append(f"sha256 drift in {rel}")
    return {"ok": not errors, "errors": errors}


def check_prior_art(card_path: Path) -> dict:
    """Verify an experiment card records prior-art / literature evidence before burning GPU."""
    if not card_path.is_file():
        return {"ok": False, "errors": [f"card not found: {card_path}"]}
    txt = card_path.read_text(encoding="utf-8-sig", errors="replace")
    hits = _PRIOR_ART_RE.findall(txt)
    ok = len(hits) >= 1 and len(txt.strip()) >= 80
    return {"ok": ok, "hits": len(hits), "errors": [] if ok else [f"No prior-art / citation evidence found in {card_path.name}"]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Unified program validator, decomposer, handoff bundler, and prior-art check.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_chk = sub.add_parser("check")
    p_chk.add_argument("program", type=Path)
    p_chk.add_argument("--root", type=Path, default=None)
    p_dec = sub.add_parser("decompose")
    p_dec.add_argument("program", type=Path)
    p_dec.add_argument("--id", required=True)
    p_dec.add_argument("--out-dir", type=Path, required=True)
    p_frz = sub.add_parser("freeze")
    p_frz.add_argument("plan", type=Path)
    p_frz.add_argument("--out", type=Path, required=True)
    p_ver = sub.add_parser("verify")
    p_ver.add_argument("frozen", type=Path)
    p_pa = sub.add_parser("prior-art")
    p_pa.add_argument("card", type=Path)
    args = ap.parse_args(argv)

    if args.cmd == "check":
        res = check_program(args.program, root=args.root)
    elif args.cmd == "decompose":
        res = decompose_proposition(args.program, args.id, args.out_dir)
    elif args.cmd == "freeze":
        res = freeze_handoff(args.plan, args.out)
    elif args.cmd == "verify":
        res = verify_handoff(args.frozen)
    else:
        res = check_prior_art(args.card)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
