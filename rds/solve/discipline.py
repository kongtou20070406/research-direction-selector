"""Zero-token mechanical engineering & epistemic discipline primitives (Levers 1-3).

Pure stdlib + `rds.kernel.{fs,workspace}` (`SCC=1`, Py3.11 AST clean, 0 `.pyc`).
Levers: (1) Pain Gauge & Anti-Crutch Diff Gate, (2) 2-Strike Patch Lockout,
(2b) Zero-History Hostile Adversary Packet, (3) Falsification Plan + Destroyer Slot.
"""

from __future__ import annotations

import argparse, json, math, re, subprocess, sys
from collections import Counter
from pathlib import Path
from typing import Any, Sequence

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs, workspace as _ws

STRIKE_SCHEMA, ADVERSARY_SCHEMA = "rds.strike_lock.v1", "rds.adversary_packet.v1"
FALSIFY_SCHEMA, CONSOLIDATE_SCHEMA = "rds.falsification_plan.v1", "rds.failure_consolidation.v1"
VALID_ATTEMPT_KINDS = frozenset({"local_patch", "counterexample_refutation", "structural_inversion"})

_ADR_PR_RE = re.compile(r"\b(?:ADR-\d+|PR#\d+)\b", re.I)
_FLOOR_ANCHOR_RE = re.compile(r"FLOOR_RATIO\s*<=\s*([0-9]+(?:\.[0-9]+)?)", re.I)
_CACHE_RE = re.compile(r"\b(?:lru_cache|functools\.cache|cached_property|[A-Za-z0-9_]*_CACHE\d*)\b")
_EXCEPT_START_RE = re.compile(r"^\s*except\b")
_EXCEPT_BROAD_HDR_RE = re.compile(r"^\s*except(?:\s*(?:\(([^)]*)\)|([A-Za-z0-9_.]+))(?:\s+as\s+\w+)?)?\s*:")
_SILENT_BODY_RE = re.compile(r"^\s*(?:pass|continue|return(?:\s+(?:None|\{\}|\[\]|\"\"|''))?)\s*$")
_SUPPRESS_RE = re.compile(r"\b(?:contextlib\.)?suppress\s*\(\s*(?:Exception|BaseException)?\s*\)")
_FALLBACK_RE = re.compile(r"\b(?:silent_fallback|use_fallback|fallback_to_|fallback\s*=(?!=))", re.I)
_CAP_TIMEOUT_RE = re.compile(r"(?:\b(?:timeout|max_items|cap|max_results)\s*=(?!=)|\[:\s*\d+\s*\])")
_PATCH_FLAG_RE = re.compile(r"\b(?:use|enable|legacy)_[a-z0-9_]+\b")
_HUNK_FULL_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")
_SAFE_TGT_RE = re.compile(r"^[A-Za-z0-9_.:/-]+$")
_SKIP_EXTS = frozenset({".md", ".txt", ".rst", ".json", ".yml", ".yaml", ".toml", ".lock", ".cfg", ".ini"})


def _req_finite(val: Any, name: str, *, positive: bool = False, non_negative: bool = False) -> float:
    if isinstance(val, bool) or val is None or not isinstance(val, (int, float)):
        raise ValueError(f"INVALID_NUMERIC:{name}:{val!r}")
    fv = float(val)
    if not math.isfinite(fv): raise ValueError(f"NON_FINITE_NUMERIC:{name}:{val!r}")
    if positive and fv <= 0.0: raise ValueError(f"NON_POSITIVE_NUMERIC:{name}:{val!r}")
    if non_negative and fv < 0.0: raise ValueError(f"NEGATIVE_NUMERIC:{name}:{val!r}")
    return fv


def _is_test_or_noncode(rel: str) -> bool:
    norm = rel.replace("\\", "/").lstrip("/")
    if not norm or norm == "/dev/null": return True
    parts = [p.lower() for p in Path(norm).parts]
    fname = parts[-1] if parts else ""
    if Path(fname).suffix.lower() in _SKIP_EXTS: return True
    return any(pt in ("tests", "test") for pt in parts[:-1]) or fname.startswith("test_") or fname.endswith("_test.py")


def _split_code_and_comment(line: str) -> tuple[str, str]:
    out, in_q, esc = [], "", False
    for idx, ch in enumerate(line):
        if esc: esc = False; continue
        if ch == "\\" and in_q: esc = True; continue
        if in_q:
            if ch == in_q: out.append(ch); in_q = ""
        elif ch in ("'", '"'): out.append(ch); in_q = ch
        elif ch == "#": return "".join(out), line[idx:]
        else: out.append(ch)
    return "".join(out), ""


def _has_valid_anchor(inline_comment: str, prev_comment: str, meas_r: float | None, max_r: float) -> bool:
    text = f"{prev_comment}\n{inline_comment}"
    if _ADR_PR_RE.search(text): return True
    if m := _FLOOR_ANCHOR_RE.search(text):
        bound = float(m.group(1))
        return bool(meas_r is not None and math.isfinite(bound) and bound <= max_r and meas_r <= bound)
    return False


def _extract_strict_diff(diff_text: str) -> tuple[str, list[tuple[str, list[tuple[int, bool, str]]]]]:
    """Extract ONLY valid unified-diff file blocks & exact hunk-counted lines, discarding all narrative."""
    lines, clean_out, hunks, i = (diff_text or "").splitlines(), [], [], 0
    n = len(lines)
    while i < n:
        file_hdr: list[str] = []
        if lines[i].startswith("diff --git "):
            file_hdr.append(lines[i]); i += 1
            while i < n and lines[i].startswith(("index ", "new file ", "deleted file ", "old mode ", "new mode ", "similarity ", "rename ")):
                if not lines[i].startswith("index "): file_hdr.append(lines[i])
                i += 1
        if i + 1 < n and lines[i].startswith("--- ") and lines[i + 1].startswith("+++ "):
            src_h, dst_h = lines[i], lines[i + 1]
            src_p, dst_p = src_h[4:].strip().split("\t", 1)[0], dst_h[4:].strip().split("\t", 1)[0]
            if not (src_p.startswith(("a/", "/dev/null")) and dst_p.startswith(("b/", "/dev/null"))):
                i += 1; continue
            cur_file, i, file_hunk_lines = (dst_p[2:] if dst_p.startswith("b/") else ""), i + 2, []
            while i < n:
                if lines[i].startswith("diff --git ") or (i + 1 < n and lines[i].startswith("--- ") and lines[i + 1].startswith("+++ ")):
                    break
                if not (hm := _HUNK_FULL_RE.match(lines[i])):
                    i += 1; continue
                old_rem = int(hm.group(2)) if hm.group(2) is not None else 1
                new_rem = int(hm.group(4)) if hm.group(4) is not None else 1
                cur_ln, h_raw, post_rows, i = int(hm.group(3)), [hm.group(0)], [], i + 1
                while i < n and (old_rem > 0 or new_rem > 0):
                    hl = lines[i]
                    if not hl or (hl.startswith("--- ") and i + 1 < n and lines[i + 1].startswith("+++ ")): break
                    c0 = hl[0]
                    if c0 == "+" and new_rem > 0:
                        h_raw.append(hl); post_rows.append((cur_ln, True, hl[1:])); cur_ln += 1; new_rem -= 1; i += 1
                    elif c0 == "-" and old_rem > 0:
                        h_raw.append(hl); old_rem -= 1; i += 1
                    elif c0 == " " and old_rem > 0 and new_rem > 0:
                        h_raw.append(hl); post_rows.append((cur_ln, False, hl[1:])); cur_ln += 1; old_rem -= 1; new_rem -= 1; i += 1
                    elif hl.startswith("\\ No newline"):
                        h_raw.append(hl); i += 1
                    else: break
                if len(h_raw) > 1:
                    file_hunk_lines.extend(h_raw)
                    if cur_file and not _is_test_or_noncode(cur_file): hunks.append((cur_file, post_rows))
            if file_hunk_lines: clean_out.extend((*file_hdr, src_h, dst_h, *file_hunk_lines))
        else: i += 1
    return "\n".join(clean_out), hunks


def _is_broad_except_header(hdr: str) -> bool:
    if not (m := _EXCEPT_BROAD_HDR_RE.match(hdr)): return False
    grp, single = m.group(1), m.group(2)
    if grp is None and single is None: return True
    return any(t.strip().split(".")[-1] in ("Exception", "BaseException") for t in (grp.split(",") if grp is not None else [single]))


def scan_diff_crutches(diff_text: str, *, measured_ratio: float | None = None, max_floor_ratio: float = 3.0) -> dict[str, Any]:
    """Scan added production lines in a unified diff for 4 mechanical crutch classes."""
    max_r = _req_finite(max_floor_ratio, "max_floor_ratio", positive=True)
    meas_r = _req_finite(measured_ratio, "measured_ratio", positive=True) if measured_ratio is not None else None
    above_floor, findings = (meas_r is None or meas_r > max_r), []
    _, hunks = _extract_strict_diff(diff_text)
    for rel, post_rows in hunks:
        n = len(post_rows)
        for idx, (ln, is_added, raw_body) in enumerate(post_rows):
            if not is_added: continue
            stripped = raw_body.strip()
            if not stripped or stripped.startswith("#"): continue
            code, inline_c = _split_code_and_comment(raw_body)
            if not code.strip(): continue
            prev_c = post_rows[idx - 1][2] if (idx > 0 and post_rows[idx - 1][1] and post_rows[idx - 1][2].strip().startswith("#")) else ""
            anchored = _has_valid_anchor(inline_c, prev_c, meas_r, max_r)
            if above_floor and not anchored and _CACHE_RE.search(code):
                findings.append({"kind": "UNJUSTIFIED_CACHE", "file": rel, "line": ln, "snippet": stripped[:120]})
            if _SUPPRESS_RE.search(code):
                findings.append({"kind": "SILENT_FALLBACK", "file": rel, "line": ln, "snippet": stripped[:120]})
            elif _EXCEPT_START_RE.match(code):
                hdr, end_idx = code, idx
                while ":" not in hdr and end_idx + 1 < min(n, idx + 6):
                    end_idx += 1; hdr += " " + _split_code_and_comment(post_rows[end_idx][2])[0].strip()
                if ":" in hdr and _is_broad_except_header(hdr):
                    tail = hdr.split(":", 1)[1].strip()
                    silent = bool(_SILENT_BODY_RE.match(tail)) if tail else False
                    if not tail:
                        for _nl, _na, nxt_raw in post_rows[end_idx + 1 : min(n, end_idx + 6)]:
                            if nxt_c := _split_code_and_comment(nxt_raw)[0].strip():
                                silent = bool(_SILENT_BODY_RE.match(nxt_c)); break
                    if silent: findings.append({"kind": "SILENT_FALLBACK", "file": rel, "line": ln, "snippet": stripped[:120]})
            elif _FALLBACK_RE.search(code):
                findings.append({"kind": "SILENT_FALLBACK", "file": rel, "line": ln, "snippet": stripped[:120]})
            if above_floor and not anchored and _CAP_TIMEOUT_RE.search(code):
                findings.append({"kind": "ARBITRARY_CAP_OR_TIMEOUT", "file": rel, "line": ln, "snippet": stripped[:120]})
            if _PATCH_FLAG_RE.search(code):
                findings.append({"kind": "PATCH_FLAG_BLOAT", "file": rel, "line": ln, "snippet": stripped[:120]})
    return {"ok": not findings, "verdict": "CLEAN" if not findings else "CRUTCH_DETECTED", "crutch_count": len(findings), "findings": findings, "measured_ratio": meas_r, "max_floor_ratio": max_r}


def evaluate_pain_gauge(
    *, mode: str = "engineering", measured_ms: float | None = None, floor_ms: float | None = None,
    max_floor_ratio: float = 3.0, diff_text: str = "", shortcut_score: float | None = None,
    candidate_score: float | None = None, counterexample_incumbent: float | None = None,
    counterexample_candidate: float | None = None, higher_is_better: bool = True,
    min_shortcut_margin: float = 0.01, min_ce_margin: float = 0.1,
) -> dict[str, Any]:
    """Evaluate physical-floor distance (engineering) or pre-GPU shortcut/counterexample bars (science)."""
    eff_mode = str(mode or "").strip().lower()
    if eff_mode == "engineering":
        meas, flr, max_r = _req_finite(measured_ms, "measured_ms", positive=True), _req_finite(floor_ms, "floor_ms", positive=True), _req_finite(max_floor_ratio, "max_floor_ratio", positive=True)
        raw_ratio = meas / flr
        crutches = scan_diff_crutches(diff_text, measured_ratio=raw_ratio, max_floor_ratio=max_r) if diff_text else {"ok": True, "verdict": "CLEAN", "crutch_count": 0, "findings": [], "measured_ratio": round(raw_ratio, 6), "max_floor_ratio": max_r}
        if crutches["crutch_count"] > 0: ok, verdict = False, ("CRUTCH_BLOCKED_ABOVE_FLOOR" if raw_ratio > max_r else "CRUTCH_BLOCKED")
        elif raw_ratio > max_r: ok, verdict = False, "PAIN_UNFINISHED"
        else: ok, verdict = True, "WITHIN_PHYSICAL_FLOOR"
        return {"ok": ok, "mode": "engineering", "verdict": verdict, "measured_ms": meas, "floor_ms": flr, "measured_ratio": round(raw_ratio, 6), "max_floor_ratio": max_r, "crutches": crutches}
    if eff_mode == "science":
        sc, cand = _req_finite(shortcut_score, "shortcut_score"), _req_finite(candidate_score, "candidate_score")
        ce_inc, ce_cand = _req_finite(counterexample_incumbent, "counterexample_incumbent"), _req_finite(counterexample_candidate, "counterexample_candidate")
        min_sc, min_ce = _req_finite(min_shortcut_margin, "min_shortcut_margin", non_negative=True), _req_finite(min_ce_margin, "min_ce_margin", non_negative=True)
        raw_sc, raw_ce = ((cand - sc) if higher_is_better else (sc - cand)), ((ce_cand - ce_inc) if higher_is_better else (ce_inc - ce_cand))
        if raw_sc < min_sc: ok, verdict = False, "SHORTCUT_NOT_BEATEN"
        elif raw_ce < min_ce: ok, verdict = False, "NO_COUNTEREXAMPLE_SEPARATION"
        else: ok, verdict = True, "READY_FOR_SCALE"
        return {"ok": ok, "mode": "science", "verdict": verdict, "shortcut_margin": round(raw_sc, 6), "min_shortcut_margin": min_sc, "counterexample_margin": round(raw_ce, 6), "min_ce_margin": min_ce, "higher_is_better": bool(higher_is_better)}
    raise ValueError(f"INVALID_PAIN_GAUGE_MODE:{mode!r}")


def _strike_path(project_root: Path) -> Path:
    return Path(project_root).expanduser().resolve() / ".rds" / "strike_lock.json"


def load_strike_state(project_root: Path) -> dict[str, Any]:
    p = _strike_path(project_root)
    if not p.is_file(): return {"schema": STRIKE_SCHEMA, "bottlenecks": {}}
    try: obj = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc: raise ValueError(f"CORRUPT_STRIKE_LOCK:{exc}") from exc
    if not isinstance(obj, dict) or obj.get("schema") != STRIKE_SCHEMA or not isinstance(obj.get("bottlenecks"), dict):
        raise ValueError("CORRUPT_STRIKE_LOCK:invalid_shape")
    for k, rec in obj["bottlenecks"].items():
        if not isinstance(k, str) or not k.strip() or not isinstance(rec, dict):
            raise ValueError("CORRUPT_STRIKE_LOCK:invalid_entry")
        streak, locked, hist = rec.get("streak"), rec.get("locked_out"), rec.get("history")
        if type(streak) is not int or streak < 0 or type(locked) is not bool or locked != (streak >= 2) or not isinstance(hist, list):
            raise ValueError(f"CORRUPT_STRIKE_LOCK:inconsistent_state:{k}")
    return obj


def check_lockout(project_root: Path, bottleneck_id: str | None = None) -> dict[str, Any]:
    bns = load_strike_state(project_root)["bottlenecks"]
    locked_all = sorted(k for k, v in bns.items() if v["locked_out"])
    if bottleneck_id is not None:
        bid = str(bottleneck_id).strip()
        rec = bns.get(bid, {"streak": 0, "locked_out": False})
        locked = bool(rec["locked_out"])
        return {"ok": not locked, "locked_out": locked, "verdict": "LOCAL_PATCH_LOCKED_OUT" if locked else "OPEN", "bottleneck_id": bid, "streak": int(rec["streak"]), "locked_bottlenecks": locked_all}
    return {"ok": not locked_all, "locked_out": bool(locked_all), "verdict": "LOCAL_PATCH_LOCKED_OUT" if locked_all else "OPEN", "locked_bottlenecks": locked_all}


def record_attempt(
    project_root: Path, *, bottleneck_id: str, attempt_kind: str, resolved: bool = False,
    summary: str = "", refutes_node_id: str = "", witness_ref: str = "",
    inverted_assumption: str = "", orthogonal_alternative: str = "",
) -> dict[str, Any]:
    """Enforce stateful 2-strike local-patch lockout; unlock ONLY via refutation or structural inversion."""
    bid, kind = str(bottleneck_id or "").strip(), str(attempt_kind or "").strip().lower()
    if not bid: raise ValueError("MISSING_BOTTLENECK_ID")
    if kind not in VALID_ATTEMPT_KINDS: raise ValueError(f"INVALID_ATTEMPT_KIND:{kind!r}")
    st = load_strike_state(project_root)
    rec = st["bottlenecks"].setdefault(bid, {"streak": 0, "locked_out": False, "history": []})
    hist, ts = rec["history"], _fs.utc_now()
    if kind == "local_patch":
        if rec["locked_out"]:
            hist.append({"ts": ts, "kind": kind, "resolved": bool(resolved), "blocked": True, "summary": str(summary or "")[:200]})
            _fs.atomic_write_json(_strike_path(project_root), st)
            return {"ok": False, "locked_out": True, "verdict": "LOCAL_PATCH_LOCKED_OUT", "bottleneck_id": bid, "streak": rec["streak"], "required_unlock": "counterexample_refutation | structural_inversion"}
        if resolved: rec["streak"], rec["locked_out"], verdict, ok = 0, False, "RESOLVED", True
        else:
            rec["streak"] += 1; rec["locked_out"] = rec["streak"] >= 2
            ok, verdict = (not rec["locked_out"]), ("LOCAL_PATCH_LOCKED_OUT" if rec["locked_out"] else "STRIKE_RECORDED")
        hist.append({"ts": ts, "kind": kind, "resolved": bool(resolved), "streak": rec["streak"], "summary": str(summary or "")[:200]})
        _fs.atomic_write_json(_strike_path(project_root), st)
        return {"ok": ok, "locked_out": rec["locked_out"], "verdict": verdict, "bottleneck_id": bid, "streak": rec["streak"]}
    if kind == "counterexample_refutation":
        ref_id, wit, summ = str(refutes_node_id or "").strip(), str(witness_ref or "").strip(), str(summary or "").strip()
        if not ((ref_id or wit) and summ): raise ValueError("UNLOCK_REQUIRES_COUNTEREXAMPLE_REFUTATION")
        if " ".join(summ.split()).casefold() in {" ".join(ref_id.split()).casefold(), " ".join(wit.split()).casefold()}:
            raise ValueError("UNLOCK_SUMMARY_MUST_EXPLAIN_REFUTATION")
        rec["streak"], rec["locked_out"] = 0, False
        hist.append({"ts": ts, "kind": kind, "refutes_node_id": ref_id, "witness_ref": wit, "summary": summ[:200]})
        _fs.atomic_write_json(_strike_path(project_root), st)
        return {"ok": True, "locked_out": False, "verdict": "UNLOCKED_BY_REFUTATION", "bottleneck_id": bid, "streak": 0}
    inv, alt = str(inverted_assumption or "").strip(), str(orthogonal_alternative or "").strip()
    if not (inv and alt): raise ValueError("UNLOCK_REQUIRES_STRUCTURAL_INVERSION")
    if " ".join(inv.split()).casefold() == " ".join(alt.split()).casefold(): raise ValueError("UNLOCK_INVERSION_MUST_DIFFER")
    rec["streak"], rec["locked_out"] = 0, False
    hist.append({"ts": ts, "kind": kind, "inverted_assumption": inv[:200], "orthogonal_alternative": alt[:200], "summary": str(summary or "")[:200]})
    _fs.atomic_write_json(_strike_path(project_root), st)
    return {"ok": True, "locked_out": False, "verdict": "UNLOCKED_BY_INVERSION", "bottleneck_id": bid, "streak": 0}


def build_adversary_packet(
    *, diff_text: str, measured_ratio: float | None = None, floor_spec: str = "", failure_log: str = "", max_floor_ratio: float = 3.0,
) -> dict[str, Any]:
    """Strip all author narrative and assemble a zero-history hostile red-team audit packet."""
    clean_diff, _ = _extract_strict_diff(diff_text)
    crutches = scan_diff_crutches(clean_diff, measured_ratio=measured_ratio, max_floor_ratio=max_floor_ratio)
    fail_tail = [ln.rstrip() for ln in (failure_log or "").splitlines() if ln.strip()][-80:]
    hit_lines = [f"- {f['file']}:{f['line']} [{f['kind']}] {f['snippet']}" for f in crutches["findings"][:40]]
    parts = [
        "ROLE: Zero-history hostile technical adversary. Author intent and narrative have been stripped.",
        "TASK: Hunt for crutches (caches/caps/timeouts/silent fallbacks/patch flags), cheater loopholes, unmeasured assumptions, and distance from physical hardware floor.",
        f"PAIN_GAUGE: measured_ratio={crutches['measured_ratio']} max_floor_ratio={crutches['max_floor_ratio']} floor_spec={str(floor_spec or 'UNSPECIFIED')[:160]}",
        f"CRUTCH_SCAN: verdict={crutches['verdict']} count={crutches['crutch_count']}", *(hit_lines or ["- (none)"]),
        "--- FAILURE_LOG_TAIL (<=80 lines) ---", *(fail_tail or ["(none)"]),
        "--- RAW_DIFF ---", clean_diff or "(empty diff)",
        "--- REQUIRED_OUTPUT ---", "Cite exact file:line defects. End with a single line: `VERDICT: PASS` or `VERDICT: REJECT`.",
    ]
    return {"schema": ADVERSARY_SCHEMA, "measured_ratio": crutches["measured_ratio"], "max_floor_ratio": crutches["max_floor_ratio"], "floor_spec": str(floor_spec or "").strip(), "crutches": crutches, "failure_tail_lines": len(fail_tail), "prompt": "\n".join(parts) + "\n", "rubric_verdicts": ["PASS", "REJECT"]}


def build_falsification_plan(problem: str, hypotheses: Sequence[dict[str, Any]], *, max_branches: int = 6, include_destroyer: bool = True) -> dict[str, Any]:
    """Build parallel mutually-exclusive falsification plan with a mandatory non-negotiable destroyer slot."""
    prob = str(problem or "").strip()
    if not prob: raise ValueError("MISSING_PROBLEM_STATEMENT")
    if not include_destroyer: raise ValueError("DESTROYER_SLOT_REQUIRED")
    if type(max_branches) is not int or max_branches < 2: raise ValueError(f"INVALID_MAX_BRANCHES:{max_branches!r}")
    if not isinstance(hypotheses, Sequence) or isinstance(hypotheses, (str, bytes)): raise ValueError("INVALID_HYPOTHESES_SEQUENCE")
    if len(hypotheses) < 2 or len(hypotheses) > max_branches: raise ValueError(f"HYPOTHESIS_COUNT_OUT_OF_RANGE:{len(hypotheses)} (expected 2..{max_branches})")
    branches, seen_ids = [], set()
    for idx, h in enumerate(hypotheses, 1):
        if not isinstance(h, dict): raise ValueError(f"HYPOTHESIS_NOT_DICT:index={idx}")
        req = {k: str(h.get(k) or "").strip() for k in ("id", "assumption_tested", "falsification_line", "probe_cmd")}
        if missing := [k for k, v in req.items() if not v]: raise ValueError(f"HYPOTHESIS_MISSING_FIELDS:index={idx}:{','.join(missing)}")
        key = req["id"].casefold()
        if key == "destroyer" or key in seen_ids: raise ValueError(f"INVALID_OR_DUPLICATE_HYPOTHESIS_ID:{req['id']!r}")
        seen_ids.add(key); branches.append({"role": "competitor", **req})
    destroyer = {
        "id": "destroyer", "role": "destroyer", "banned_actions": ["optimize_leader", "tune_hyperparameters", "stack_local_patches"],
        "objective": f"Break the leading hypothesis for `{prob[:120]}` via a <=10-line minimal counterexample or impossibility bound and emit a `-> refutes` edge.",
        "assumption_tested": "shared_implicit_premise_of_leading_branch", "falsification_line": "Produces reproducible minimal counterexample or formal impossibility refuting the leader", "required_edge_role": "refutes",
    }
    return {"schema": FALSIFY_SCHEMA, "ok": True, "problem": prob, "hypothesis_count": len(branches), "has_destroyer": True, "branches": [*branches, destroyer], "destroyer": destroyer}


def consolidate_failures(results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Deterministic failure consolidator emitting obstruction clusters, next assumption to invert & `ctx_line` `refutes`."""
    if not isinstance(results, Sequence) or isinstance(results, (str, bytes)): raise ValueError("INVALID_FALSIFICATION_RESULTS")
    rows = []
    for r in results:
        if not isinstance(r, dict) or type(r.get("survived")) is not bool: raise ValueError("INVALID_FALSIFICATION_RESULTS")
        rows.append(r)
    survivors, failures = [r for r in rows if r["survived"]], [r for r in rows if not r["survived"]]
    cls_counts = Counter(str(r.get("failure_class") or "unclassified").strip() or "unclassified" for r in failures)
    asm_counts = Counter(str(r.get("assumption_tested") or "").strip() for r in failures if str(r.get("assumption_tested") or "").strip())
    shared_obs = sorted(cls_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if cls_counts else ""
    next_inv = sorted(asm_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if asm_counts else ""
    ctx_lns = []
    for idx, f in enumerate(failures, 1):
        fid = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(f.get("id") or f"fail_{idx}")).strip("_") or f"fail_{idx}"
        fcls = str(f.get("failure_class") or "failed").strip()
        q_msg = json.dumps(" ".join(f"{fcls}: {str(f.get('summary') or f.get('assumption_tested') or fcls)}".split())[:140], ensure_ascii=False)
        raw_t = str(f.get("target_id") or f.get("node_id") or "").strip().lstrip("@")
        if raw_t and not _SAFE_TGT_RE.fullmatch(raw_t): raise ValueError(f"INVALID_TARGET_ID:{raw_t!r}")
        ctx_lns.append(f"@r_{idx}_{fid} run [pass] {q_msg} -> refutes @{raw_t}" if raw_t else f"@d_{idx}_{fid} dead [refuted] {q_msg}")
    return {
        "schema": CONSOLIDATE_SCHEMA, "ok": True, "total": len(rows), "survivor_count": len(survivors), "failure_count": len(failures),
        "survival_rate": round(len(survivors) / len(rows), 4) if rows else 0.0, "shared_obstruction": shared_obs,
        "failure_clusters": dict(sorted(cls_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "assumption_frequencies": dict(sorted(asm_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "next_assumption_to_invert": next_inv, "ctx_lines": "\n".join(ctx_lns),
    }


def collect_repo_diff(repo: Path, *, diff_file: Path | None = None) -> str:
    if diff_file is not None: return diff_file.expanduser().read_text(encoding="utf-8-sig", errors="replace")
    r, parts = Path(repo).expanduser().resolve(), []
    for cmd in (["git", "-C", str(r), "diff", "HEAD"], ["git", "-C", str(r), "diff"]):
        pr = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        if pr.returncode == 0 and pr.stdout.strip(): parts.append(pr.stdout.rstrip()); break
    ls = subprocess.run(["git", "-C", str(r), "ls-files", "--others", "--exclude-standard", "-z"], capture_output=True, check=False)
    if ls.returncode == 0 and ls.stdout:
        for raw_rel in ls.stdout.split(b"\0"):
            if not raw_rel: continue
            rel = raw_rel.decode("utf-8", errors="replace").replace("\\", "/")
            fp = r / rel
            if not fp.is_file() or fp.stat().st_size > 262_144: continue
            raw_b = fp.read_bytes()
            if b"\x00" in raw_b: continue
            if txt_lns := raw_b.decode("utf-8-sig", errors="replace").splitlines():
                parts.append("\n".join([f"diff --git a/{rel} b/{rel}", "new file mode 100644", "--- /dev/null", f"+++ b/{rel}", f"@@ -0,0 +1,{len(txt_lns)} @@", *(f"+{l}" for l in txt_lns)]))
    return "\n".join(parts)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds solve <pain-gauge|strike|adversary|falsify>", description="Mechanical discipline primitives.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp_pg = sub.add_parser("pain-gauge")
    for fl, kw in (("--mode", {"choices": ("engineering", "science"), "default": "engineering"}), ("--measured-ms", {"type": float, "default": None}), ("--floor-ms", {"type": float, "default": None}), ("--max-floor-ratio", {"type": float, "default": 3.0}), ("--diff-file", {"type": Path, "default": None}), ("--shortcut-score", {"type": float, "default": None}), ("--candidate-score", {"type": float, "default": None}), ("--ce-incumbent", {"type": float, "default": None}), ("--ce-candidate", {"type": float, "default": None}), ("--lower-is-better", {"action": "store_true"}), ("--json", {"action": "store_true"})):
        sp_pg.add_argument(fl, **kw)
    sp_st = sub.add_parser("strike")
    for fl, kw in (("--repo", {"type": Path, "default": None}), ("--bottleneck", {"default": ""}), ("--kind", {"choices": sorted(VALID_ATTEMPT_KINDS), "default": ""}), ("--resolved", {"action": "store_true"}), ("--summary", {"default": ""}), ("--refutes", {"default": ""}), ("--witness", {"default": ""}), ("--inverted-assumption", {"default": ""}), ("--orthogonal-alternative", {"default": ""}), ("--json", {"action": "store_true"})):
        sp_st.add_argument(fl, **kw)
    sp_ad = sub.add_parser("adversary")
    for fl, kw in (("--repo", {"type": Path, "default": None}), ("--diff-file", {"type": Path, "default": None}), ("--measured-ms", {"type": float, "default": None}), ("--floor-ms", {"type": float, "default": None}), ("--max-floor-ratio", {"type": float, "default": 3.0}), ("--floor-spec", {"default": ""}), ("--failure-log", {"type": Path, "default": None}), ("--dispatch", {"action": "store_true"}), ("--model", {"default": ""}), ("--dry-run", {"action": "store_true"}), ("--json", {"action": "store_true"})):
        sp_ad.add_argument(fl, **kw)
    sp_fa = sub.add_parser("falsify")
    for fl, kw in (("--problem", {"default": ""}), ("--hypotheses-json", {"type": Path, "default": None}), ("--consolidate-json", {"type": Path, "default": None}), ("--json", {"action": "store_true"})):
        sp_fa.add_argument(fl, **kw)
    try: args = ap.parse_args(argv)
    except SystemExit as exc: return int(exc.code or 0)
    try:
        if args.cmd == "pain-gauge":
            diff_txt = args.diff_file.expanduser().read_text(encoding="utf-8-sig", errors="replace") if args.diff_file else ""
            res = evaluate_pain_gauge(mode=args.mode, measured_ms=args.measured_ms, floor_ms=args.floor_ms, max_floor_ratio=args.max_floor_ratio, diff_text=diff_txt, shortcut_score=args.shortcut_score, candidate_score=args.candidate_score, counterexample_incumbent=args.ce_incumbent, counterexample_candidate=args.ce_candidate, higher_is_better=not args.lower_is_better)
        elif args.cmd == "strike":
            root = Path(_ws.discover_workspace(args.repo)["project_root"])
            res = check_lockout(root, args.bottleneck or None) if not args.kind else record_attempt(root, bottleneck_id=args.bottleneck, attempt_kind=args.kind, resolved=bool(args.resolved), summary=args.summary, refutes_node_id=args.refutes, witness_ref=args.witness, inverted_assumption=args.inverted_assumption, orthogonal_alternative=args.orthogonal_alternative)
        elif args.cmd == "adversary":
            root = Path(_ws.discover_workspace(args.repo)["project_root"])
            diff_txt = collect_repo_diff(root, diff_file=args.diff_file)
            if (args.measured_ms is None) != (args.floor_ms is None): raise ValueError("ADVERSARY_REQUIRES_BOTH_MEASURED_AND_FLOOR_MS")
            ratio = (_req_finite(args.measured_ms, "measured_ms", positive=True) / _req_finite(args.floor_ms, "floor_ms", positive=True)) if args.measured_ms is not None else None
            flog = args.failure_log.expanduser().read_text(encoding="utf-8-sig", errors="replace") if args.failure_log else ""
            res = build_adversary_packet(diff_text=diff_txt, measured_ratio=ratio, floor_spec=args.floor_spec, failure_log=flog, max_floor_ratio=args.max_floor_ratio)
            if args.dispatch and not args.dry_run:
                from rds.compute import dispatch as _disp
                res["dispatch"] = _disp.dispatch_worker(repo=root, task_id="adversary-audit", prompt=res["prompt"], model=args.model, sandbox="read-only", pure_reasoning=True)
                res["ok"] = res["dispatch"].get("ok") is True
            else: res.setdefault("ok", True)
        else:
            res = consolidate_failures(json.loads(args.consolidate_json.expanduser().read_text(encoding="utf-8-sig"))) if args.consolidate_json is not None else build_falsification_plan(args.problem, json.loads(args.hypotheses_json.expanduser().read_text(encoding="utf-8-sig")) if args.hypotheses_json else [])
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2) if (args.json or args.cmd != "adversary" or args.dispatch) else res["prompt"])
    return 0 if res.get("ok", True) else 1
