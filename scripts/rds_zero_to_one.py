"""Zero-to-One Structural Lift & Anti-Self-Deception Engine (`rds zero-to-one`).

Distills reusable anti-self-deception kill switches, anti-patching structural lifts,
and thin-spec (`Comparator`) formalization hygiene for autonomous AI research loops.

Epistemic quarantine: external reasoning traces are unreviewed exploratory derivations
with conditional or unclosed steps; RDS reuses ONLY the falsification kill switches and
object-elevation moves below, and NEVER cites unreviewed trace assertions as theorems.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import rds_fs_util  # noqa: E402

EPISTEMIC_BOUNDARY = (
    "[UNVERIFIED TRACE METHODOLOGY — REUSE KILL-SWITCHES & STRUCTURAL LIFTS ONLY; "
    "NEVER CITE UNREVIEWED EXTERNAL TRACE CLAIMS AS PROVED THEOREMS]"
)

KILL_SWITCHES: tuple[dict[str, str], ...] = (
    {
        "id": "PREFLIGHT_SUFFICIENCY",
        "title": "Pre-Flight Sufficiency Gate",
        "trigger": "Before proving a hard technical lemma or building a heavy module.",
        "check": (
            "Assume the sub-lemma/module holds in its strongest form first; verify domain, positivity/monoid structure, "
            "quantifiers, and composition actually close the main target. Abort immediately if a gap remains."
        ),
    },
    {
        "id": "OVER_PROVING_EXTREMIZER_KILL",
        "title": "Over-Proving & Known-Extremizer Kill",
        "trigger": "Whenever an estimate goes through suspiciously easily or beats expected tightness.",
        "check": (
            "Plug in worst known extremizers or known false cases (e.g., Liouville-type pathological inputs, simplex/cube "
            "extremizers, zero-signal or constant-boundary states). If the bound still holds, locate the missing scale/alignment cost."
        ),
    },
    {
        "id": "ADVERSARIAL_CHEATER_REDTEAM",
        "title": "Adversarial Cheater Red-Teaming",
        "trigger": "When designing a loss function, local verifier, projection query, or induction invariant.",
        "check": (
            "Construct a malicious duplicated-input, nonlinear Lipschitz, or cross-query colluding strategy that satisfies "
            "the proxy objective without solving the task; fix the underlying mechanism rather than patching the detector."
        ),
    },
    {
        "id": "ANTI_TAUTOLOGY_PARAMETER_DAG",
        "title": "Anti-Tautology & Acyclic Parameter Order Lock",
        "trigger": "When reformulating an objective, bootstrapping constants, or truncating grids.",
        "check": (
            "Verify the new formulation adds genuine geometric/algebraic constraints rather than restating the problem, and "
            "write an explicit acyclic parameter DAG (`external constants -> small parameter -> scale limit`) with zero bootstrap circularity."
        ),
    },
    {
        "id": "TINY_CONCRETE_COUNTEREXAMPLE",
        "title": "Tiny Concrete Counterexample Probe",
        "trigger": "Before committing to any general structural lemma or multi-page derivation.",
        "check": (
            "Stress-test on minimal CPU/FP64 instances (`2x2`/`4x4` zero-diagonal matrices, 3D skewed cones, checkerboard kernels, "
            "small finite groups, degenerate boundaries) to kill false lemmas in seconds."
        ),
    },
    {
        "id": "QUANTIFIER_MEASURE_NONCOMM_LOCK",
        "title": "Quantifier, Background Measure & Non-Commutative Order Lock",
        "trigger": "Whenever conditioning on partial randomness, taking multi-limits, or composing operators.",
        "check": (
            "Distinguish conditional first-moment identities from full path laws, keep reference background measures fixed under "
            "perturbations, lock uniform vs pointwise quantifiers, and expand non-commutative products (`T_b T_a = T_{ba}`) explicitly."
        ),
    },
    {
        "id": "STRUCTURE_PRESERVING_BOUND_AUDIT",
        "title": "Forbidden Structure-Destroying Bound Audit",
        "trigger": "Before applying triangle inequalities, coordinate rounding, inverse flows, or infinite-sum exchanges.",
        "check": (
            "Ensure bounding keeps signed cancellation factors inside integrals, preserves unitary/group equivariance "
            "(ban coordinate-dependent rounding), uses adjoints instead of ill-posed inverse diffusions, and proves local preimage finiteness."
        ),
    },
)

STRUCTURAL_LIFTS: tuple[dict[str, str], ...] = (
    {
        "id": "ROLE_AND_BUDGET_DECOUPLING",
        "title": "Role & Warm/Cold DAG Decoupling",
        "when_stuck": "Single state/weight space mixes conflicting duties or recursive error squares (`H_{j+1} ~ H_j^2`).",
        "move": (
            "Split stabilization/cutoff from signed cancellation (or operator `End(V)` from operand `V`; internal precision "
            "from output width) across disjoint channels or a one-way layered DAG so multiplicative blowups become additive."
        ),
    },
    {
        "id": "ANISOTROPIC_UNITRIANGULAR_SCALING",
        "title": "Anisotropic Scaling & Unitriangular (`det=1`) Truncation",
        "when_stuck": "Isotropic boxes or uniform cutoffs lose dimension counts across mismatched coordinate scales.",
        "move": (
            "Fix scale weights before taking limits; replace symmetric hypercubes with weighted simplices and coordinatewise "
            "truncations that act unitriangularly (`det=1`) on the jet/feature matrix."
        ),
    },
    {
        "id": "SHIFT_CANCELLATION_AND_AVERAGING",
        "title": "Index/Depth Shift Cancellation + Martingale Averaging",
        "when_stuck": "Exact structural matching divides by vanishing gap denominators.",
        "move": (
            "Shift internal recursion/branching depth by 1 so fresh decay factors cancel singular denominators exactly, "
            "then average across depth using bounded martingale square increments to absorb the 1-step shift."
        ),
    },
    {
        "id": "COMBINE_BEFORE_BOUNDING_EVENT_COUNT",
        "title": "Combine Before Bounding + Discrete Event Counting",
        "when_stuck": "Termwise absolute-value bounds lose a critical power factor or moving cutoffs break uniform moduli.",
        "move": (
            "Merge transport and force/gradient kernels via conservation laws or integration by parts before taking absolute values, "
            "and replace brittle uniform moduli with discrete large-deflection event counts."
        ),
    },
    {
        "id": "NONCOMMUTATIVE_GENERATING_CHARGE_LIFT",
        "title": "Non-Commutative Matrix / Charge-Grading / Stability-Polynomial Lift",
        "when_stuck": "Scalar bounds or nonlinear cross-terms swamp weak target signals.",
        "move": (
            "Lift scalars to Loewner-order matrix Riccati equations, stability-preserving generating polynomials (for negative dependence), "
            "or symmetry charge gradings (`k - |m| >= d`) that algebraically forbid higher-order nonlinear cross-terms on the extremal ray."
        ),
    },
    {
        "id": "ABUNDANCE_AMPLIFICATION_AND_SPECTRAL_LENS",
        "title": "Union Randomization, Spectral Cutoff Amplifier & Grid Lens",
        "when_stuck": "Witness fibers are exponentially rare, perturbations blow up norms, or auxiliary ports accumulate.",
        "move": (
            "Boost rare fibers to constant abundance via union randomization, accumulate small bounded-generator flows via "
            "spectral-cutoff pseudoinverses, or amortize auxiliary ports over a grid so transverse offsets become second-order `O(g^2/R)`."
        ),
    },
    {
        "id": "DIRECTION_FLIP_AND_CLASS_ENLARGEMENT",
        "title": "Proof-to-Counterexample Flip, Dual Subspace Jump & Class Enlargement",
        "when_stuck": "Multiple independent proof tools hit the same boundary-inflow barrier or local reductions break graph geometry.",
        "move": (
            "Flip from proving to constructing a counterexample exploiting domain degeneracy (e.g., char-p zero degree), jump from "
            "primal polytope paths to scale-invariant orthogonal dual subspaces `C x C^perp`, or enlarge the induction class."
        ),
    },
)

_SPEC_FILE_RE = re.compile(r"(?:^|/)(?:specs?/|challenges?/|(?:spec|challenge)(?:[_-][^/]+)?\.lean$)", re.I)
_LEAN_ESCAPE_RE = re.compile(
    r"\b(?:sorry|sorryAx|admit|axiom|unsafe|opaque|partial|native_decide)\b|@\[[^\]]*\b(?:implemented_by|extern)\b"
)


def strip_lean_comments(src: str) -> tuple[str, bool]:
    """Strip Lean 4 `--` and nested `/- ... -/` comments and mask string/char literals; return `(clean, unclosed_block)`."""
    out: list[str] = []
    i, n, depth = 0, len(src), 0
    in_str = False
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if depth == 0 and not in_str and ch == "'" and i + 2 < n:
            if src[i + 1] == "\\" and i + 3 < n and src[i + 3] == "'":
                out.append("    ")
                i += 4
                continue
            if src[i + 2] == "'":
                out.append("   ")
                i += 3
                continue
        if depth == 0 and ch == '"':
            bs = 0
            k = i - 1
            while k >= 0 and src[k] == "\\":
                bs += 1
                k -= 1
            if bs % 2 == 0:
                in_str = not in_str
                out.append('"')
                i += 1
                continue
        if in_str:
            out.append("\n" if ch == "\n" else " ")
            i += 1
        elif ch == "/" and nxt == "-":
            depth += 1
            out.append("  ")
            i += 2
        elif depth > 0 and ch == "-" and nxt == "/":
            depth -= 1
            out.append("  ")
            i += 2
        elif depth == 0 and ch == "-" and nxt == "-":
            while i < n and src[i] != "\n":
                i += 1
        else:
            out.append("\n" if ch == "\n" else (" " if depth > 0 else ch))
            i += 1
    return "".join(out), (depth > 0)


def audit_comparator_spec_separation(target: Path) -> dict[str, Any]:
    """Audit Lean 4 directories for thin `Comparator` Spec/Proof separation and zero escape hatches in Spec files."""
    import rds_human_doc as _rhd

    _rhd.assert_no_symlink_or_reparse(target)
    p = Path(target).expanduser().resolve()
    if not p.exists():
        return {
            "ok": False, "error": "target_not_found", "lean_file_count": 0,
            "spec_files": [], "proof_files": [], "separated": False, "spec_escapes": [], "bloated_specs": [],
        }
    lean_files: list[Path] = []
    single_file_mode = p.is_file()
    if single_file_mode and p.suffix.lower() == ".lean":
        lean_files = [p]
        base = p.parent
    elif p.is_dir():
        base = p
        for root_s, dirs, files in os.walk(p, followlinks=False):
            cur = Path(root_s)
            kept_d: list[str] = []
            for d in sorted(dirs):
                if d.startswith(".") or d in {".lake", "build", "__pycache__", "node_modules"}:
                    continue
                dp = cur / d
                try:
                    dst = os.lstat(dp)
                except OSError:
                    continue
                if not dp.is_symlink() and not rds_fs_util.stat_is_reparse_or_link(dst, str(dp)):
                    kept_d.append(d)
            dirs[:] = kept_d
            for fn in sorted(files):
                if not fn.lower().endswith(".lean"):
                    continue
                cand = cur / fn
                try:
                    fst = os.lstat(cand)
                except OSError:
                    continue
                if not cand.is_symlink() and not rds_fs_util.stat_is_reparse_or_link(fst, str(cand)):
                    lean_files.append(cand)
    else:
        base = p

    if not lean_files:
        return {
            "ok": False, "error": "no_lean_files_found", "lean_file_count": 0,
            "spec_files": [], "proof_files": [], "separated": False, "spec_escapes": [], "bloated_specs": [],
        }

    spec_files: list[str] = []
    proof_files: list[str] = []
    proof_sources: list[str] = []
    spec_escapes: list[dict[str, Any]] = []
    bloated_specs: list[str] = []
    for lf in lean_files:
        rel = lf.relative_to(base).as_posix() if not single_file_mode else lf.name
        clean, unclosed_blk = strip_lean_comments(lf.read_text(encoding="utf-8-sig", errors="replace"))
        n_lines = len([ln for ln in clean.splitlines() if ln.strip()])
        if _SPEC_FILE_RE.search(rel):
            spec_files.append(rel)
            if n_lines > 220:
                bloated_specs.append(f"{rel} ({n_lines} non-empty lines > 220 thin-spec cap)")
            hits = sorted(set(_LEAN_ESCAPE_RE.findall(clean)))
            if unclosed_blk:
                hits.append("unclosed_block_comment")
            if hits:
                spec_escapes.append({"file": rel, "escapes": hits})
        else:
            proof_files.append(rel)
            proof_sources.append(clean)

    if single_file_mode:
        separated = len(spec_files) == 1
        linked = separated
    else:
        separated = len(spec_files) > 0 and len(proof_files) > 0
        spec_stems = {Path(sf).stem for sf in spec_files}
        joined_proofs = "\n".join(proof_sources)
        linked = separated and any(
            re.search(rf"\bimport\s+[^\n]*\b{re.escape(st)}\b", joined_proofs) for st in spec_stems
        )
    ok = (len(spec_escapes) == 0) and separated and linked and (len(bloated_specs) == 0)
    return {
        "ok": ok,
        "lean_file_count": len(lean_files),
        "spec_files": spec_files,
        "proof_files": proof_files,
        "separated": separated,
        "proof_imports_spec": linked,
        "spec_escapes": spec_escapes,
        "bloated_specs": bloated_specs,
    }


def build_stall_pivot_pack(reason: str = "", *, drift_signals: list[str] | None = None) -> dict[str, Any]:
    """Build compact automatic `0-to-1` pivot payload injected into `rds status --ai` and `rds decide` on stalls."""
    return {
        "triggered": True,
        "reason": reason or "stall_or_upstream_drift",
        "epistemic_boundary": EPISTEMIC_BOUNDARY,
        "mandatory_preflight": KILL_SWITCHES[0]["check"],
        "kill_switches": [f"{k['id']}: {k['title']}" for k in KILL_SWITCHES],
        "anti_patching_lifts": [f"{s['id']}: {s['move']}" for s in STRUCTURAL_LIFTS],
        "drift_signals": list(drift_signals or [])[:3],
    }


def inject_status_pivot_if_stalled(
    stall_info: dict[str, Any] | None,
    session_pins_info: dict[str, Any] | None,
    advisories: list[str],
    *,
    is_tool_repo: bool = False,
) -> dict[str, Any] | None:
    """Attach automatic `0-to-1` pivot guidance to `rds status` whenever stalls or patch accumulation fire."""
    if is_tool_repo:
        return None
    stalled = bool((stall_info or {}).get("flagged") or (stall_info or {}).get("boomerang"))
    consec_fail = int((session_pins_info or {}).get("consecutive_failures") or 0)
    patch_adv = any("ADVISOR_RECOMMENDED" in a for a in advisories)
    if not (stalled or consec_fail >= 2 or patch_adv):
        return None
    reason = (
        f"tuning_stall:{(stall_info or {}).get('family', 'active')}"
        if stalled
        else (f"consecutive_failures:{consec_fail}" if consec_fail >= 2 else "patch_accumulation")
    )
    if len(advisories) < 4:
        advisories.append(
            "ZERO_TO_ONE_PIVOT: stall/patchwork detected — run pre-flight sufficiency check, "
            "7 kill switches & 7 structural lifts (`rds zero-to-one`) instead of stacking patches"
        )
    return build_stall_pivot_pack(reason)


def format_audit_rubric(mode: str = "theory") -> str:
    """Compact 0-to-1 kill-switch & structural-lift rubric embedded into `/lakatos` and `/unify` blind prompts."""
    ks = "; ".join(f"({i}) {k['id']}: {k['check']}" for i, k in enumerate(KILL_SWITCHES, 1))
    lifts = "; ".join(f"({i}) {s['id']}: {s['title']} — {s['move']}" for i, s in enumerate(STRUCTURAL_LIFTS, 1))
    hdr = "0-TO-1 OBJECT-ELEVATION & ANTI-SELF-DECEPTION RUBRIC" if mode == "theory" else "0-TO-1 ANTI-PATCHING & MECHANISM-LIFT RUBRIC"
    return (
        f"{hdr} {EPISTEMIC_BOUNDARY}:\n"
        f"- Mandatory 7 Self-Audit Kill Switches: {ks}\n"
        f"- 7 Anti-Patching Structural Lifts (prefer over local patches when stuck >=2 rounds): {lifts}"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds zero-to-one", description="Zero-to-One structural lifts, 7 kill switches & Comparator spec audit.")
    ap.add_argument("--mode", choices=("all", "theory", "method", "stall"), default="all")
    ap.add_argument("--check-specs", type=Path, default=None, help="Audit Lean directory for thin Comparator Spec/Proof separation")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.check_specs is not None:
        res = audit_comparator_spec_separation(args.check_specs)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    payload: dict[str, Any] = {
        "epistemic_boundary": EPISTEMIC_BOUNDARY,
        "kill_switches": list(KILL_SWITCHES),
        "structural_lifts": list(STRUCTURAL_LIFTS),
    }
    if args.mode in ("theory", "method"):
        payload["rubric"] = format_audit_rubric(args.mode)
    elif args.mode == "stall":
        payload = build_stall_pivot_pack("manual_query")

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_audit_rubric("theory" if args.mode != "method" else "method"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
