"""Validate a research program's north star, propositions, claims, and papers.
Track amendments without changing existing results or their anchors.
Provide a plain-text report and contributor-scoped JSON exports.
"""

import sys

sys.dont_write_bytecode = True

import argparse
import importlib.util
import json
import re
import shlex
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date
from functools import cache
from graphlib import CycleError, TopologicalSorter
from pathlib import Path


SCHEMA = "research-program/v1"
PROPOSITION_STATUSES = ("open", "partial", "supported", "refuted", "retired")
CLAIM_STATUSES = ("proposed", "supported", "refuted", "retracted")
INACTIVE_PAPER_STATUSES = ("merged", "abandoned")
RELEASED_PAPER_STATUSES = ("submitted", "accepted", "published")
PAPER_STATUSES = ("planned", "drafting", *RELEASED_PAPER_STATUSES, *INACTIVE_PAPER_STATUSES)
ROUTE_STATUSES = ("proposed", "active", "paused", "retired", "merged")


def load(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _index(items, kind, errors):
    by_id = {}
    for item in items:
        item_id = item["id"]
        if item_id in by_id:
            errors.append(f"duplicate {kind} id {item_id}")
        else:
            by_id[item_id] = item
    return by_id


def _validate_enum(item, field, allowed, errors):
    value = item.get(field)
    if value not in allowed:
        errors.append(f"{item['id']}: invalid {field} {value!r}")


def _validate_refs(owner, field, refs, index, errors):
    for ref in refs:
        if ref not in index:
            errors.append(f"{owner}: {field} references unknown id {ref!r}")


_ANCHOR_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+.-]*:\S+$")
_LEAN_TOKEN_RE = re.compile(r'"(?:\\.|[^"\\])*"|--[^\n]*|/-')
_LEAN_COMMENT_RE = re.compile(r"/-|-/")
_LEAN_DECL_RE = re.compile(r"\b(?:theorem|lemma)\s+[A-Za-z_][\w'.]*")
_LEAN_AXIOM_RE = re.compile(r"\baxiom\s+([A-Za-z_][\w'.]*)")
_LEAN_BYPASS_RE = re.compile(
    r"\b(sorry|sorryAx|admit|native_decide)\b"
    r"|@\[\s*(implemented_by|extern)\b[^\]]*\]"
    r"|\b(unsafe)\s+(?:def|theorem|lemma|abbrev)\b"
)
EVIDENCE_GRADES = ("solve", "paper")


@cache
def _load_formal_check_module():
    fc_path = Path(__file__).resolve().with_name("formal_check.py")
    if not fc_path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("rds_formal_check", fc_path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _strip_lean_comments_and_strings(raw: str) -> tuple[str, int]:
    """Strip Lean string literals, `--` comments, and nested `/- ... -/` block comments."""
    depth = 0
    cursor = 0
    parts: list[str] = []
    while match := (_LEAN_COMMENT_RE if depth else _LEAN_TOKEN_RE).search(raw, cursor):
        segment = raw[cursor : match.start()]
        parts.append(re.sub(r"[^\n]", " ", segment) if depth else segment)
        tok = match.group(0)
        if tok == "/-":
            depth += 1
            parts.append("  ")
        elif tok == "-/" and depth:
            depth -= 1
            parts.append("  ")
        else:
            parts.append(re.sub(r"[^\n]", " ", tok))
        cursor = match.end()
    tail = raw[cursor:]
    parts.append(re.sub(r"[^\n]", " ", tail) if depth else tail)
    return "".join(parts), depth


def _is_path_like_entry(entry: str) -> bool:
    has_drive = len(entry) >= 3 and entry[0].isalpha() and entry[1] == ":" and entry[2] in "/\\"
    return (
        has_drive
        or "/" in entry
        or "\\" in entry
        or entry.lower().endswith((".lean", ".py", ".json", ".md", ".csv", ".tex", ".pdf", ".log", ".txt", ".png"))
    )


def _resolve_under_root(entry: str, root: Path) -> Path | None:
    relative = Path(entry.replace("\\", "/"))
    if relative.anchor:
        return None
    try:
        path = (root / relative).resolve()
        if path.is_relative_to(root) and path.exists():
            return path
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def _validate_evidence(owner, field, entries, root, errors, *, known_ids=()):
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            errors.append(f"{owner}: {field} contains empty evidence entry {entry!r}")
            continue
        has_drive = len(entry) >= 3 and entry[0].isalpha() and entry[1] == ":" and entry[2] in "/\\"
        is_path_like = _is_path_like_entry(entry)
        is_anchor = bool(_ANCHOR_RE.match(entry)) and not has_drive
        if not is_path_like and not is_anchor and entry not in known_ids:
            errors.append(
                f"{owner}: {field} entry {entry!r} must be a relative file path or structured anchor (e.g. ledger:id)"
            )
            continue
        if root is None or is_anchor or not is_path_like:
            continue
        if _resolve_under_root(entry, root) is None:
            errors.append(f"{owner}: {field} path {entry!r} does not exist under {root}")


def _validate_proved_lean_files(
    claim_id: str,
    evidence: list[str],
    root: Path | None,
    errors: list[str],
    warnings: list[str] | None = None,
    *,
    paper_grade: bool = False,
) -> None:
    if root is None:
        return
    fc_mod = _load_formal_check_module()
    for entry in evidence:
        if not isinstance(entry, str) or not entry.lower().endswith(".lean"):
            continue
        resolved = _resolve_under_root(entry, root)
        if resolved is None or not resolved.is_file():
            continue
        if fc_mod is not None and hasattr(fc_mod, "check_lean"):
            res = fc_mod.check_lean(
                resolved,
                mode="paper",
                run_compiler=False,
                reject_trivial_true=paper_grade,
            )
            for err in res.get("errors", []):
                errors.append(f"{claim_id}: proved claim .lean file {entry!r}: {err}")
            if warnings is not None:
                for warn in res.get("warnings", []):
                    warnings.append(f"{claim_id}: {warn}")
            continue
        raw = resolved.read_text(encoding="utf-8-sig", errors="replace")
        cleaned, unclosed = _strip_lean_comments_and_strings(raw)
        if unclosed:
            errors.append(f"{claim_id}: proved claim .lean file {entry!r} has unclosed block comment '/-'")
            continue
        if not _LEAN_DECL_RE.search(cleaned):
            errors.append(f"{claim_id}: proved claim .lean file {entry!r} has no theorem or lemma declaration")
            continue
        bypass = _LEAN_BYPASS_RE.search(cleaned)
        if bypass:
            tok = bypass.group(1) or bypass.group(2) or bypass.group(3) or bypass.group(0)
            errors.append(f"{claim_id}: proved claim .lean file {entry!r} contains unverified construct {tok!r}")
            continue
        ax = _LEAN_AXIOM_RE.search(cleaned)
        if ax:
            errors.append(f"{claim_id}: proved claim .lean file {entry!r} declares user axiom {ax.group(1)!r}")


def _validate_dependencies(propositions, errors):
    graph = {
        item_id: [ref for ref in item.get("depends_on", []) if ref in propositions]
        for item_id, item in propositions.items()
    }
    _validate_acyclic(graph, "dependency", errors)


def _validate_acyclic(graph, relation, errors):
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        errors.append(f"proposition {relation} cycle: " + " -> ".join(exc.args[1]))


def _validate_decomposition(propositions, routes, errors, warnings):
    """Validate parent-child proposition splits.

    Split semantics are conjunctive (AND) within a single route and disjunctive (OR) across routes:
    all children ``(parent=P, route=R)`` must hold to compose ``P`` via ``R``, while alternative
    routes ``R1, R2`` represent independent ways of establishing ``P``.
    """
    graph = {}
    children_by_parent: dict[str, dict[str | None, list[tuple[str, str | None]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for item_id, item in propositions.items():
        if "parent" not in item:
            continue
        parent_id = item["parent"]
        _validate_refs(item_id, "parent", [parent_id], propositions, errors)
        route_id = item.get("route")
        if route_id is None:
            warnings.append(
                f"{item_id}: child of {parent_id} has no route; attach a route so review tracks ready_to_compose/resplit"
            )
        if parent_id in propositions:
            graph[item_id] = [parent_id]
            children_by_parent[parent_id][route_id].append((item_id, item.get("status")))
            if propositions[parent_id].get("tractable"):
                errors.append(f"{parent_id}: tractable proposition may not have child {item_id}")
    _validate_acyclic(graph, "parent", errors)

    for parent_id, by_route in children_by_parent.items():
        parent_status = propositions[parent_id].get("status")
        if parent_status != "supported":
            continue
        any_complete_route = any(
            statuses and all(st == "supported" for _, st in statuses)
            and (rid is None or routes.get(rid, {}).get("status") != "retired")
            for rid, statuses in by_route.items()
        )
        if any_complete_route:
            continue
        for rid, statuses in by_route.items():
            if rid is not None and routes.get(rid, {}).get("status") == "retired":
                continue
            refuted_kids = [cid for cid, st in statuses if st == "refuted"]
            if refuted_kids:
                errors.append(
                    f"{parent_id}: supported proposition contradicts refuted child {refuted_kids[0]} "
                    f"on route {rid or '<unrouted>'} with no fully supported split route"
                )
                break


def _validate_route(route, routes, propositions, errors):
    route_id = route["id"]
    status = route.get("status")
    _validate_enum(route, "status", ROUTE_STATUSES, errors)
    _validate_refs(route_id, "targets", route.get("targets", []), propositions, errors)
    if status == "active":
        kill = route.get("kill") or {}
        if not kill.get("falsifier") or (
            kill.get("budget_gpu_hours") is None and not kill.get("deadline")
        ):
            errors.append(f"{route_id}: active route requires kill.falsifier and a budget_gpu_hours or deadline")
    if status == "retired" and not route.get("retired_reason"):
        errors.append(f"{route_id}: retired route requires retired_reason")
    if status == "merged":
        _validate_refs(route_id, "merged_into", [route.get("merged_into")], routes, errors)


def _effective_evidence_grade(claim: dict) -> str:
    explicit = claim.get("evidence_grade")
    if isinstance(explicit, str) and explicit in EVIDENCE_GRADES:
        return explicit
    if claim.get("strength") == "proved":
        return "paper"
    if any(
        isinstance(e, str) and e.strip().lower().startswith(("stage2:", "paper:"))
        for e in claim.get("evidence", [])
    ):
        return "paper"
    return "ungraded"


def _validate_claim(claim, propositions, root, errors, warnings=None, *, known_ids=()):
    claim_id = claim["id"]
    status = claim.get("status")
    evidence = claim.get("evidence", [])
    refuted_by = claim.get("refuted_by", [])
    _validate_enum(claim, "status", CLAIM_STATUSES, errors)
    _validate_enum(claim, "strength", ("observed", "supported", "proved"), errors)
    if "evidence_grade" in claim and claim["evidence_grade"] is not None:
        _validate_enum(claim, "evidence_grade", EVIDENCE_GRADES, errors)
    _validate_refs(claim_id, "propositions", claim.get("propositions", []), propositions, errors)
    if status == "supported" and not evidence:
        errors.append(f"{claim_id}: supported claim requires evidence")
    if claim.get("strength") == "proved":
        if not any(isinstance(entry, str) and entry.endswith(".lean") for entry in evidence):
            errors.append(f"{claim_id}: proved claim requires .lean evidence")
        else:
            _validate_proved_lean_files(
                claim_id,
                evidence,
                root,
                errors,
                warnings,
                paper_grade=(claim.get("evidence_grade") == "paper"),
            )
    if status == "refuted" and not refuted_by:
        errors.append(f"{claim_id}: refuted claim requires refuted_by")
    _validate_evidence(claim_id, "evidence", evidence, root, errors, known_ids=known_ids)
    _validate_evidence(claim_id, "refuted_by", refuted_by, root, errors, known_ids=known_ids)


def _paper_claims(paper):
    """Claims a paper relies on as true premises or contributions."""
    return [*paper.get("primary_claims", []), *paper.get("background_claims", [])]


def _paper_all_claims(paper):
    """All claims referenced by a paper, including honest negative/refuted findings."""
    return [*_paper_claims(paper), *paper.get("refuted_claims", [])]


def _validate_paper_refs(paper, papers, claims, propositions, contributors, errors):
    paper_id = paper["id"]
    for field, index in (
        ("propositions", propositions),
        ("primary_claims", claims),
        ("background_claims", claims),
        ("refuted_claims", claims),
    ):
        _validate_refs(paper_id, field, paper.get(field, []), index, errors)
    people = (credit.get("who") for credit in paper.get("contributors", []))
    _validate_refs(paper_id, "contributors.who", people, contributors, errors)

    target_id = paper.get("merged_into")
    if paper.get("status") == "merged" or target_id is not None:
        _validate_refs(paper_id, "merged_into", [target_id], papers, errors)
    if paper.get("status") == "merged" and target_id in papers:
        carried = set(_paper_all_claims(papers[target_id]))
        for claim_id in paper.get("primary_claims", []):
            if claim_id not in carried:
                errors.append(f"{paper_id}: merged_into {target_id} is missing primary claim {claim_id}")


def _validate_active_paper(paper, claims, primary_owners, errors, warnings=None):
    paper_id = paper["id"]
    status = paper.get("status")
    for claim_id in dict.fromkeys(_paper_claims(paper)):
        claim_status = claims.get(claim_id, {}).get("status")
        if claim_status in ("refuted", "retracted"):
            errors.append(f"{paper_id}: active paper uses {claim_status} claim {claim_id} (refuted or retracted claims are forbidden)")
    for claim_id in dict.fromkeys(paper.get("refuted_claims", [])):
        claim_status = claims.get(claim_id, {}).get("status")
        if claim_id in claims and claim_status != "refuted":
            errors.append(f"{paper_id}: refuted_claims entry {claim_id} has status {claim_status!r} (expected 'refuted')")

    for claim_id in dict.fromkeys(paper.get("primary_claims", [])):
        owner = primary_owners.setdefault(claim_id, paper_id)
        if owner != paper_id:
            errors.append(f"{claim_id}: primary claim of active papers {owner} and {paper_id}")
        if claim_id in claims:
            claim_obj = claims[claim_id]
            grade = _effective_evidence_grade(claim_obj)
            if status in RELEASED_PAPER_STATUSES:
                if claim_obj.get("status") != "supported":
                    errors.append(f"{paper_id}: {status} paper requires supported primary claim {claim_id}")
                if grade != "paper":
                    errors.append(
                        f"{paper_id}: {status} paper requires evidence_grade='paper' on primary claim {claim_id} (got {grade!r})"
                    )
            elif warnings is not None and grade == "solve":
                warnings.append(
                    f"{paper_id}: drafting paper cites solve-grade primary claim {claim_id}; upgrade to evidence_grade='paper' before submission"
                )


def check(prog, root: Path | None = None) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    if prog.get("schema") != SCHEMA:
        errors.append(f"program {prog.get('program')!r}: invalid schema {prog.get('schema')!r}")

    root = Path(root).resolve() if root is not None else None
    north_star = prog.get("north_star", {})
    current = north_star.get("current")
    versions = _index(north_star.get("versions", []), "north_star version", errors)
    propositions = _index(prog.get("propositions", []), "proposition", errors)
    claims = _index(prog.get("claims", []), "claim", errors)
    papers = _index(prog.get("papers", []), "paper", errors)
    contributors = _index(prog.get("contributors", []), "contributor", errors)
    routes = _index(prog.get("routes", []), "route", errors)
    known_ids = set(claims) | set(propositions) | set(routes)

    _validate_refs("north_star", "current", [current], versions, errors)
    for amendment in north_star.get("amendments", []):
        previous, target = amendment.get("from"), amendment.get("to")
        owner = f"north_star amendment {previous!r} to {target!r}"
        _validate_refs(owner, "from", [previous], versions, errors)
        _validate_refs(owner, "to", [target], versions, errors)
        _validate_evidence(owner, "evidence", amendment.get("evidence", []), root, errors, known_ids=known_ids)

    active_papers = [paper for paper in papers.values() if paper.get("status") not in INACTIVE_PAPER_STATUSES]
    for item in (*propositions.values(), *claims.values(), *papers.values()):
        _validate_refs(item["id"], "anchored_to", [item.get("anchored_to")], versions, errors)
    for item in (*propositions.values(), *claims.values(), *active_papers):
        anchor = item.get("anchored_to")
        if anchor != current:
            warnings.append(f"re-anchor {item['id']}: anchored to {anchor}, current {current}")

    children_by_parent: dict[str, list[dict]] = defaultdict(list)
    for child in propositions.values():
        if "parent" in child:
            children_by_parent[child["parent"]].append(child)

    for item_id, proposition in propositions.items():
        _validate_enum(proposition, "status", PROPOSITION_STATUSES, errors)
        _validate_refs(item_id, "depends_on", proposition.get("depends_on", []), propositions, errors)
        linked_claims = proposition.get("claims", [])
        _validate_refs(item_id, "claims", linked_claims, claims, errors)
        stmt = str(proposition.get("statement") or "")
        if proposition.get("draft") is True or stmt.startswith("[TEMPLATE]"):
            warnings.append(
                f"draft proposition {item_id}: replace template statement and set tractable=true, draft=false once formulated"
            )
        if proposition.get("status") == "supported" and not any(
            claims.get(claim_id, {}).get("status") == "supported" for claim_id in linked_claims
        ):
            errors.append(f"{item_id}: supported proposition requires a supported claim")
        if proposition.get("status") == "refuted" and not (
            any(claims.get(claim_id, {}).get("status") == "refuted" for claim_id in linked_claims)
            or any(child.get("status") == "refuted" for child in children_by_parent.get(item_id, []))
        ):
            errors.append(f"{item_id}: refuted proposition requires a refuted claim or refuted child")
    _validate_dependencies(propositions, errors)
    _validate_decomposition(propositions, routes, errors, warnings)

    for route in routes.values():
        _validate_route(route, routes, propositions, errors)
    for item in (*propositions.values(), *claims.values()):
        if "route" in item:
            _validate_refs(item["id"], "route", [item["route"]], routes, errors)

    for claim in claims.values():
        _validate_claim(claim, propositions, root, errors, warnings, known_ids=known_ids)
    for contributor in contributors.values():
        _validate_enum(contributor, "kind", ("person", "agent"), errors)
        _validate_enum(contributor, "scope", ("internal", "external"), errors)
    for paper in papers.values():
        _validate_enum(paper, "status", PAPER_STATUSES, errors)
        _validate_paper_refs(paper, papers, claims, propositions, contributors, errors)
    primary_owners = {}
    for paper in active_papers:
        _validate_active_paper(paper, claims, primary_owners, errors, warnings)
    return errors, warnings


def amend_north_star(prog, new_id, date, statement, quote, reason, evidence) -> dict:
    amended = deepcopy(prog)
    north_star = amended["north_star"]
    north_star["versions"].append({"id": new_id, "date": date, "statement": statement})
    north_star.setdefault("amendments", []).append({
        "date": date,
        "from": north_star["current"],
        "to": new_id,
        "quote": quote,
        "reason": reason,
        "evidence": deepcopy(evidence),
    })
    north_star["current"] = new_id
    return amended


def export_for(prog, contributor_id) -> dict:
    papers = [
        paper for paper in prog.get("papers", [])
        if any(credit["who"] == contributor_id for credit in paper.get("contributors", []))
    ]
    claim_ids = {claim_id for paper in papers for claim_id in _paper_all_claims(paper)}
    claims = [claim for claim in prog.get("claims", []) if claim["id"] in claim_ids]
    proposition_ids = {item_id for item in papers + claims for item_id in item.get("propositions", [])}
    contributor_ids = {credit["who"] for paper in papers for credit in paper.get("contributors", [])}
    north_star = prog["north_star"]
    current = north_star["current"]
    return deepcopy({
        "schema": prog["schema"],
        "program": prog["program"],
        "north_star": {
            "current": current,
            "versions": [version for version in north_star["versions"] if version["id"] == current],
        },
        "propositions": [item for item in prog.get("propositions", []) if item["id"] in proposition_ids],
        "claims": claims,
        "papers": papers,
        "contributors": [item for item in prog.get("contributors", []) if item["id"] in contributor_ids],
    })


def report(prog) -> str:
    claims = {claim["id"]: claim for claim in prog.get("claims", [])}
    lines = ["Proposition ladder", " | ".join(("ID", "Status", *CLAIM_STATUSES))]
    for proposition in prog.get("propositions", []):
        counts = Counter(
            claims[claim_id].get("status")
            for claim_id in proposition.get("claims", []) if claim_id in claims
        )
        values = (proposition["id"], proposition.get("status"), *(counts[status] for status in CLAIM_STATUSES))
        lines.append(" | ".join(map(str, values)))

    lines.extend(["", "Papers", "ID | Status | Primary claims"])
    for paper in prog.get("papers", []):
        primary = ", ".join(paper.get("primary_claims", []))
        lines.append(f"{paper['id']} | {paper.get('status')} | {primary}")
    _, warnings = check(prog)
    lines.extend(["", f"Warnings: {len(warnings)}"])
    return "\n".join(lines)


def _review_routes(routes, claims, today, stale_days):
    claim_statuses = defaultdict(set)
    for claim in claims:
        claim_statuses[claim.get("route")].add(claim.get("status"))

    agenda = {key: [] for key in ("over_budget", "past_deadline", "stalled", "retire_candidates")}
    for route_id, route in routes.items():
        if route.get("status") != "active":
            continue
        kill = route.get("kill") or {}
        budget = kill.get("budget_gpu_hours")
        deadline = kill.get("deadline")
        last_activity = route.get("last_activity")
        if budget is not None and route.get("spent_gpu_hours", 0) > budget:
            agenda["over_budget"].append(route_id)
        if deadline and today > date.fromisoformat(deadline):
            agenda["past_deadline"].append(route_id)
        if last_activity and (today - date.fromisoformat(last_activity)).days > stale_days:
            agenda["stalled"].append(route_id)
        statuses = claim_statuses[route_id]
        if statuses and statuses <= {"refuted", "retracted"}:
            agenda["retire_candidates"].append(route_id)
    return agenda


def _review_propositions(propositions, routes):
    children = defaultdict(lambda: defaultdict(list))
    for item in propositions.values():
        if "parent" in item:
            children[item["parent"]][item.get("route")].append(item.get("status"))

    attacked = set()
    for route in routes.values():
        status = route.get("status")
        if status in ("active", "paused"):
            attacked.update(route.get("targets", []))

    agenda = {key: [] for key in ("unattacked_rungs", "too_big", "ready_leaves", "ready_to_compose", "resplit")}
    for item_id, item in propositions.items():
        status = item.get("status")
        splits = children.get(item_id, {})
        if status in ("open", "partial"):
            if item.get("tractable"):
                if all(
                    propositions.get(ref, {}).get("status") == "supported"
                    for ref in item.get("depends_on", [])
                ):
                    agenda["ready_leaves"].append(item_id)
            elif not splits:
                agenda["too_big"].append(item_id)
                if item_id not in attacked:
                    agenda["unattacked_rungs"].append(item_id)

        for route_id, statuses in splits.items():
            if route_id is not None and route_id not in routes:
                continue
            route_status = "active" if route_id is None else routes[route_id].get("status")
            if status != "supported" and route_status != "retired" and all(
                child_status == "supported" for child_status in statuses
            ):
                agenda["ready_to_compose"].append(item_id)
            if route_status == "active" and "refuted" in statuses:
                agenda["resplit"].append(item_id)
    return agenda


def _paper_candidates(propositions, claims, papers):
    owned_claims = {
        claim_id for paper in papers if paper.get("status") not in INACTIVE_PAPER_STATUSES
        for claim_id in paper.get("primary_claims", [])
    }
    available_claims = {
        claim["id"]: claim for claim in claims
        if claim.get("status") == "supported" and claim["id"] not in owned_claims
    }
    candidates = {
        item_id for item_id, item in propositions.items()
        if any(claim_id in available_claims for claim_id in item.get("claims", []))
    }
    candidates.update(
        item_id for claim in available_claims.values()
        for item_id in claim.get("propositions", []) if item_id in propositions
    )
    return candidates


def _north_star_review_due(north_star, today):
    current = north_star.get("current")
    current_date = next(
        (version.get("date") for version in north_star.get("versions", []) if version["id"] == current),
        None,
    )
    dates = [date.fromisoformat(value) for value in (current_date, north_star.get("last_review")) if value]
    return bool(dates) and (today - max(dates)).days > north_star.get("review_every_days", 90)


def review(prog, today: str, stale_days: int = 14) -> dict:
    """Build an agenda from route activity, evidence, and proposition splits."""
    review_date = date.fromisoformat(today)
    routes = {route["id"]: route for route in prog.get("routes", [])}
    propositions = {item["id"]: item for item in prog.get("propositions", [])}
    claims = prog.get("claims", [])
    agenda = _review_routes(routes, claims, review_date, stale_days)
    agenda.update(_review_propositions(propositions, routes))
    agenda["paper_candidates"] = _paper_candidates(propositions, claims, prog.get("papers", []))
    result = {key: sorted(set(ids)) for key, ids in agenda.items()}
    result["north_star_review_due"] = _north_star_review_due(prog.get("north_star", {}), review_date)
    _, warnings = check(prog)
    result["reanchor"] = [warning for warning in warnings if warning.startswith("re-anchor")]
    return result


def route_new(prog, route_id, question, targets, falsifier, opened, deadline=None, budget_gpu_hours=None) -> dict:
    """Return a copy of the program with one proposed route appended."""
    result = deepcopy(prog)
    kill = {"falsifier": falsifier}
    if deadline is not None:
        kill["deadline"] = deadline
    if budget_gpu_hours is not None:
        kill["budget_gpu_hours"] = budget_gpu_hours
    result.setdefault("routes", []).append({
        "id": route_id,
        "question": question,
        "targets": list(targets),
        "status": "proposed",
        "opened": opened,
        "last_activity": opened,
        "kill": kill,
        "cards": [],
    })
    return result


def propose_claim(
    prog,
    claim_id,
    statement,
    proposition,
    evidence,
    source,
    root: Path | None = None,
    *,
    evidence_grade: str | None = None,
):
    """Add a ``status: proposed`` claim, e.g. from a closed experiment card. Returns (state, detail, program).

    state is ``added``, ``exists`` (same id or same source), ``needs_proposition`` or ``invalid``; only
    ``added`` returns a changed program. When ``proposition`` is not in the program and the focus has
    exactly one active node, that node is used and the claim records ``proposition_inferred_from:
    "focus"`` so a person confirms it; with no focus or several active nodes nothing is guessed.
    Missing evidence files are dropped (when ``root`` is given); the result must pass ``check``.
    """
    claims = prog.get("claims", [])
    if any(c.get("id") == claim_id or (source and c.get("source") == source) for c in claims):
        return "exists", claim_id, prog
    props = {p["id"] for p in prog.get("propositions", [])}
    claim = {"id": claim_id, "statement": statement, "strength": "observed", "status": "proposed"}
    if evidence_grade is not None:
        claim["evidence_grade"] = evidence_grade
    if proposition not in props:
        active = [a for a in (prog.get("focus") or {}).get("active") or [] if a in props]
        if len(active) != 1:
            hint = f"focus has {len(active)} active nodes ({', '.join(active) or 'none'})"
            return "needs_proposition", f"{proposition!r} is not a proposition and {hint}; name one", prog
        proposition = active[0]
        claim["proposition_inferred_from"] = "focus"
    if root is not None:
        evidence = [e for e in evidence if (Path(root) / e).exists()]
    claim.update(evidence=list(evidence), propositions=[proposition],
                 anchored_to=(prog.get("north_star") or {}).get("current"))
    if source:
        claim["source"] = source
    new = deepcopy(prog)
    new.setdefault("claims", []).append(claim)
    errors, _ = check(new, root)
    if errors:
        return "invalid", "; ".join(errors[:3]), prog
    return "added", claim_id, new


def _safe_token(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw).strip())
    return cleaned.strip("._-") or "prop"


def _quote_arg(val: str) -> str:
    return shlex.quote(val) if any(ch in val for ch in (" ", "\t", '"', "'")) else val


def _build_angle_brief(
    *,
    angle_num: int,
    title: str,
    prop_id: str,
    statement: str,
    north_star_id: str,
    north_star_statement: str,
    depends_on_info: list[dict],
    prior_supported: list[dict],
    failed_evidence: list[dict],
    linked_routes: list[dict],
    instructions: list[str],
    deliverable_spec: list[str],
) -> str:
    lines = [
        f"# Semi-Open Formal Attack ({angle_num}/3): {title}",
        "",
        "- **Epistemological Mode**: `solve` (Internal Truth-Seeking — Convincing to Ourselves, 0 GPU)",
        f"- **Target Proposition (`{prop_id}`)**: {statement}",
        f"- **North Star (`{north_star_id}`)**: {north_star_statement or '(not stated)'}",
        "- ** Sandbox & Role**: `independent-reviewer` (`--sandbox read-only`, raw evidence only — no conclusion hints)",
        "",
        "## Context & Raw Evidence",
    ]
    if depends_on_info:
        lines.append("### Prerequisites (`depends_on`)")
        for dep in depends_on_info:
            lines.append(f"- `{dep['id']}` [{dep['status']}]: {dep['statement']}")
    else:
        lines.append("- Prerequisites: none")
    if prior_supported:
        lines.append("### Supported Prior Claims")
        for cl in prior_supported:
            lines.append(f"- `{cl['id']}` ({cl['strength']}): {cl['statement']} — evidence: `{', '.join(cl['evidence'])}`")
    if failed_evidence:
        lines.append("### Refuted / Partial / Unsettled Observations (Raw — Do Not Assume Prior Conclusion)")
        for cl in failed_evidence:
            ref = f", refuted_by: `{', '.join(cl['refuted_by'])}`" if cl.get("refuted_by") else ""
            lines.append(f"- `{cl['id']}` [{cl['status']}]: {cl['statement']} (evidence: `{', '.join(cl['evidence'])}`{ref})")
    if linked_routes:
        lines.append("### Prior / Active Attack Routes")
        for rt in linked_routes:
            extra = f" | retired_reason: {rt['retired_reason']}" if rt.get("retired_reason") else ""
            lines.append(f"- `{rt['id']}` [{rt['status']}]: {rt['question']} (falsifier: {rt['falsifier'] or 'none'}{extra})")
    lines.extend(["", "## Analytical Assignment (Zero GPU, Decidable Verification)"])
    for idx, item in enumerate(instructions, 1):
        lines.append(f"{idx}. {item}")
    lines.extend([
        "",
        "## Required Deliverable (Convincing to Ourselves — Zero Peer-Review Ceremony)",
        "Do NOT propose multi-seed benchmark sweeps, external baseline zoos, or manuscript framing.",
    ])
    for item in deliverable_spec:
        lines.append(f"- {item}")
    return "\n".join(lines) + "\n"


def decompose(
    prog: dict,
    prop_id: str,
    *,
    out_dir: str | Path | None = None,
    repo_root: str | Path | None = None,
    opened: str | None = None,
    child_statements: dict[str, str] | None = None,
) -> dict:
    """Inspect a stalled/non-tractable proposition and generate a 3-angle Semi-Open Formal Attack Pack."""
    propositions = {p["id"]: p for p in prog.get("propositions", [])}
    if prop_id not in propositions:
        avail = ", ".join(sorted(propositions)) or "none"
        raise ValueError(f"unknown proposition id {prop_id!r} (available: {avail})")

    prop = propositions[prop_id]
    status = prop.get("status", "open")
    tractable = bool(prop.get("tractable", False))
    statement = prop.get("statement", "")
    north_star = prog.get("north_star") or {}
    current_star = north_star.get("current", "")
    anchor = prop.get("anchored_to") or current_star
    star_statement = next(
        (v.get("statement", "") for v in north_star.get("versions", []) if v.get("id") == current_star),
        "",
    )

    existing_children = [p for p in prog.get("propositions", []) if p.get("parent") == prop_id]
    depends_on_info = [
        {
            "id": dep_id,
            "status": propositions.get(dep_id, {}).get("status", "unknown"),
            "statement": propositions.get(dep_id, {}).get("statement", ""),
        }
        for dep_id in prop.get("depends_on", [])
    ]
    unsatisfied_deps = [d["id"] for d in depends_on_info if d["status"] != "supported"]

    linked_claim_ids = set(prop.get("claims", []))
    prior_supported: list[dict] = []
    failed_evidence: list[dict] = []
    for cl in prog.get("claims", []):
        if cl["id"] not in linked_claim_ids and prop_id not in cl.get("propositions", []):
            continue
        c_status = cl.get("status", "proposed")
        if c_status == "supported":
            prior_supported.append({
                "id": cl["id"],
                "statement": cl.get("statement", ""),
                "strength": cl.get("strength", "observed"),
                "evidence": list(cl.get("evidence", [])),
            })
        else:
            failed_evidence.append({
                "id": cl["id"],
                "statement": cl.get("statement", ""),
                "status": c_status,
                "evidence": list(cl.get("evidence", [])),
                "refuted_by": list(cl.get("refuted_by", [])),
            })

    routes_by_id = {r["id"]: r for r in prog.get("routes", [])}
    linked_routes = [
        {
            "id": r["id"],
            "status": r.get("status", ""),
            "question": r.get("question", ""),
            "falsifier": (r.get("kill") or {}).get("falsifier", ""),
            "retired_reason": r.get("retired_reason", ""),
        }
        for r in routes_by_id.values()
        if prop_id in r.get("targets", [])
    ]

    notes: list[str] = []
    if tractable:
        notes.append(
            f"{prop_id} is marked tractable=true; demote parent tractable=false before attaching child rungs so check() passes."
        )
    if status in ("supported", "retired"):
        notes.append(f"{prop_id} already has status={status!r}; decomposition is advisory only.")
    if unsatisfied_deps:
        notes.append(f"Prerequisites not yet supported: {', '.join(unsatisfied_deps)}.")
    if existing_children:
        notes.append(f"Existing child rungs ({', '.join(c['id'] for c in existing_children)}); proposing fresh split route.")

    explicit_kids = dict(child_statements or {})
    if explicit_kids:
        for cid in explicit_kids:
            if cid in propositions:
                raise ValueError(f"child proposition id {cid!r} already exists in program")
        child_ids = list(explicit_kids.keys())
        while len(child_ids) < 2:
            idx = 1
            while f"{prop_id}.{idx}" in propositions or f"{prop_id}.{idx}" in child_ids:
                idx += 1
            child_ids.append(f"{prop_id}.{idx}")
    else:
        child_ids = []
        idx = 1
        while len(child_ids) < 2:
            cand = f"{prop_id}.{idx}"
            if cand not in propositions:
                child_ids.append(cand)
            idx += 1
    child1_id, child2_id = child_ids[0], child_ids[1]

    safe_id = _safe_token(prop_id)
    base_route_id = f"R-decomp-{safe_id}"
    route_id = base_route_id
    r_suffix = 2
    while route_id in routes_by_id:
        route_id = f"{base_route_id}-{r_suffix}"
        r_suffix += 1

    opened_date = opened or str(date.today())
    with_route_prog = route_new(
        prog,
        route_id=route_id,
        question=f"Decompose {prop_id} into composable sub-propositions {', '.join(child_ids)}",
        targets=[prop_id],
        falsifier=f"{child1_id} fails its 5-minute CPU falsifier or ({' AND '.join(child_ids)}) fails to imply {prop_id}",
        opened=opened_date,
        budget_gpu_hours=0.0,
    )
    proposed_route = deepcopy(with_route_prog["routes"][-1])
    proposed_route["status"] = "active"
    proposed_children: list[dict] = []
    for pos, cid in enumerate(child_ids):
        authored = explicit_kids.get(cid, "").strip()
        is_authored = bool(authored) and not authored.startswith("[TEMPLATE]")
        default_stmt = (
            f"[TEMPLATE] Specify weakened core invariant for {prop_id} in minimal noiseless/1-step regime ({statement})"
            if pos == 0
            else f"[TEMPLATE] Specify composition bridge from {child_ids[pos - 1]} to full {prop_id}"
        )
        child_entry: dict = {
            "id": cid,
            "statement": authored if authored else default_stmt,
            "parent": prop_id,
            "route": route_id,
            "anchored_to": anchor,
            "depends_on": list(prop.get("depends_on", [])) if pos == 0 else [child_ids[pos - 1]],
            "status": "open",
            "claims": [],
            "tractable": is_authored,
        }
        if not is_authored:
            child_entry["draft"] = True
        proposed_children.append(child_entry)

    resolved_out = Path(out_dir) if out_dir is not None else Path(f"scratch/decompose_{safe_id}")
    repo_arg = Path(repo_root).as_posix() if repo_root is not None else "."

    angle_specs = [
        (
            1,
            "counterexample_premise_search",
            "Minimal Counterexample & Necessary Premise Search",
            [
                f"Enumerate every explicit and implicit premise behind `{prop_id}` ({statement}).",
                "Drop one premise at a time and test whether the target invariant breaks using Z3 (`z3.Solver` negation check via `skills/research-gate/scripts/formal_check.py --mode solve` / `prove_unsat`) or a `<=10`-line pure-Python/NumPy/SymPy script.",
                "Identify the exact minimal set of necessary premises without which an explicit counterexample exists.",
            ],
            [
                "Runnable `<=10`-line Python or Z3 script (`<5s` CPU, 0 GPU) printing either an explicit counterexample witness `(input, violated_bound)` or `z3.unsat`.",
                "Minimal necessary premise table (premise dropped -> explicit witness or `unsat` survival).",
            ],
        ),
        (
            2,
            "weakened_subproposition_split",
            "Weakened Intermediate Sub-Proposition Split",
            [
                f"Apply '大拆小、小合大': split `{prop_id}` into two decidable, composable sub-propositions `{child1_id}` and `{child2_id}` under route `{route_id}` (conjunctive AND within route).",
                f"Make `{child1_id}` the weakest non-trivial special case (e.g., linear/noiseless/1-step/oracle boundary) that isolates the load-bearing invariant.",
                f"Make `{child2_id}` (`depends_on: ['{child1_id}']`) the exact bridge step so `{child1_id} AND {child2_id} => {prop_id}`.",
            ],
            [
                f"Crisp mathematical/mechanistic statements for `{child1_id}` and `{child2_id}` ready to paste into `program.json`.",
                "For each child, one `<=5`-minute 0-GPU CPU falsification test (`Hypothesis` property check or minimal controlled with-vs-without toy probe) plus the composition proof sketch.",
            ],
        ),
        (
            3,
            "competing_bottleneck_diagnosis",
            "Competing Bottleneck Diagnosis (Proofline / Representation / Optimization)",
            [
                f"Formulate `>=2` mutually exclusive root-cause hypotheses for why `{prop_id}` is non-tractable or stalled.",
                "Separate hardware/system execution bottlenecks (`Proofline` 0-GPU Roofline `compute` vs. `memory` vs. `serial` latency/VRAM floor) from mathematical bottlenecks (representation rank/capacity vs. optimization/gradient conditioning vs. causal observability).",
                "Design one decisive 0-GPU CPU/Proofline probe where Hypothesis A and Hypothesis B predict opposite observable signs.",
            ],
            [
                "2x2 discrimination table (`Hypothesis` x `Observable Probe Outcome` -> `Next Action`).",
                "Exact `<30s` 0-GPU diagnostic probe command or snippet (`Proofline` profile or `reference/` gradient/jacobian probe).",
            ],
        ),
    ]

    angles: list[dict] = []
    for num, slug, title, instructions, deliv in angle_specs:
        task_id = f"decomp-{safe_id}-{num}-{slug.split('_', 1)[0]}"
        brief_path = resolved_out / f"{safe_id}_angle{num}_{slug}.md"
        report_path = resolved_out / f"{safe_id}_angle{num}_{slug}_report.md"
        brief_posix = brief_path.as_posix()
        report_posix = report_path.as_posix()
        brief_md = _build_angle_brief(
            angle_num=num,
            title=title,
            prop_id=prop_id,
            statement=statement,
            north_star_id=current_star,
            north_star_statement=star_statement,
            depends_on_info=depends_on_info,
            prior_supported=prior_supported,
            failed_evidence=failed_evidence,
            linked_routes=linked_routes,
            instructions=instructions,
            deliverable_spec=deliv,
        )
        dispatch_argv = [
            "--repo",
            repo_arg,
            "--task-id",
            task_id,
            "--allow",
            "program.json",
            "--model",
            "independent-reviewer",
            "--sandbox",
            "read-only",
            "--prompt-file",
            brief_posix,
            "--out-report",
            report_posix,
        ]
        dispatch_cmd = "python scripts/dispatch_gpt.py " + " ".join(_quote_arg(a) for a in dispatch_argv)
        angles.append({
            "index": num,
            "id": slug,
            "title": title,
            "task_id": task_id,
            "model": "independent-reviewer",
            "sandbox": "read-only",
            "brief_file": brief_posix,
            "report_file": report_posix,
            "dispatch_argv": dispatch_argv,
            "dispatch_cmd": dispatch_cmd,
            "brief_markdown": brief_md,
        })

    pack = {
        "ok": True,
        "epistemic_mode": "solve",
        "program": prog.get("program", ""),
        "proposition_id": prop_id,
        "statement": statement,
        "parent_semantics": "AND within a single route (all children on route R must hold to compose P); OR across distinct routes targeting P.",
        "readiness": {
            "decomposable": status in ("open", "partial"),
            "status": status,
            "tractable": tractable,
            "can_attach_children_directly": status in ("open", "partial") and not tractable,
            "requires_tractable_demotion": tractable,
            "already_settled": status in ("supported", "refuted", "retired"),
            "unsatisfied_dependencies": unsatisfied_deps,
            "existing_children": [c["id"] for c in existing_children],
            "notes": notes,
        },
        "prior_supported": prior_supported,
        "failed_evidence": failed_evidence,
        "suggested_split": {
            "parent_patch": {"id": prop_id, "tractable": False} if tractable else {},
            "proposed_route": proposed_route,
            "proposed_children": proposed_children,
        },
        "angles": angles,
    }

    if out_dir is not None:
        resolved_out.mkdir(parents=True, exist_ok=True)
        for angle in angles:
            Path(angle["brief_file"]).write_text(angle["brief_markdown"], encoding="utf-8", newline="\n")
        readme_lines = [
            f"# Semi-Open Formal Attack Pack: `{prop_id}` (`solve` mode)",
            "",
            f"- **Statement**: {statement}",
            f"- **Suggested Split Route**: `{route_id}` -> `{child1_id}`, `{child2_id}` (AND within route, OR across routes)",
            "",
            "## Parallel Read-Only `independent-reviewer` Commands (0 GPU)",
            "",
            "```bash",
            *(a["dispatch_cmd"] for a in angles),
            "```",
        ]
        (resolved_out / "README.md").write_text("\n".join(readme_lines) + "\n", encoding="utf-8", newline="\n")
        serializable = deepcopy(pack)
        for a in serializable["angles"]:
            a.pop("brief_markdown", None)
        (resolved_out / "attack_pack.json").write_text(
            json.dumps(serializable, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    return pack


def apply_decomposition(prog: dict, pack: dict) -> dict:
    """Return a copy of ``prog`` with ``pack['suggested_split']`` applied (demoting parent tractable if needed)."""
    updated = deepcopy(prog)
    prop_id = pack["proposition_id"]
    split = pack["suggested_split"]
    for item in updated.get("propositions", []):
        if item["id"] == prop_id and item.get("tractable"):
            item["tractable"] = False
    updated.setdefault("routes", []).append(deepcopy(split["proposed_route"]))
    updated.setdefault("propositions", []).extend(deepcopy(split["proposed_children"]))
    return updated


def _format_decompose_summary(pack: dict) -> str:
    split = pack["suggested_split"]
    route = split["proposed_route"]
    kids = ", ".join(c["id"] for c in split["proposed_children"])
    lines = [
        f"DECOMPOSE {pack['proposition_id']} [mode={pack['epistemic_mode']}, status={pack['readiness']['status']}]",
        f"Statement: {pack['statement']}",
        f"Suggested route: {route['id']} -> children: {kids} (AND within route, OR across routes)",
    ]
    for note in pack["readiness"]["notes"]:
        lines.append(f"Note: {note}")
    lines.append("Parallel 3-angle read-only independent-reviewer attack:")
    for angle in pack["angles"]:
        lines.append(f"  [{angle['index']}] {angle['title']}: {angle['dispatch_cmd']}")
    return "\n".join(lines)


def _agenda_markdown(agenda):
    lines = ["# Review agenda"]
    for section, entries in agenda.items():
        if entries:
            lines.extend(["", f"## {section}", ""])
            if entries is True:
                lines.append("- Due")
            else:
                lines.extend(f"- {entry}" for entry in entries)
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Manage a research program JSON file.")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("check", "report", "export", "amend"):
        subparser = commands.add_parser(command)
        subparser.add_argument("path", type=Path)
        if command == "check":
            subparser.add_argument("--root", type=Path)
        if command in ("export", "amend"):
            subparser.add_argument("--out", type=Path, required=True)
        if command == "export":
            subparser.add_argument("--for", dest="contributor_id", required=True)
        if command == "amend":
            for field in ("id", "date", "statement", "quote", "reason"):
                subparser.add_argument(f"--{field}", required=True)
            subparser.add_argument("--evidence", nargs="*", action="extend", default=[])

    review_parser = commands.add_parser("review")
    review_parser.add_argument("path", type=Path)
    review_parser.add_argument("--today", required=True)
    review_parser.add_argument("--stale-days", type=int, default=14)
    review_parser.add_argument("--out", type=Path)
    review_parser.add_argument("--md", type=Path)

    route_parser = commands.add_parser("route-new")
    route_parser.add_argument("path", type=Path)
    for field in ("id", "question", "falsifier", "opened"):
        route_parser.add_argument(f"--{field}", required=True)
    route_parser.add_argument("--targets", nargs="+", required=True)
    route_parser.add_argument("--deadline")
    route_parser.add_argument("--budget-gpu-hours", type=float)
    route_parser.add_argument("--out", type=Path, required=True)

    claim_parser = commands.add_parser("claim-propose", help="add a status: proposed claim (e.g. from a closed card)")
    claim_parser.add_argument("path", type=Path)
    for field in ("id", "statement", "proposition"):
        claim_parser.add_argument(f"--{field}", required=True)
    claim_parser.add_argument("--evidence", nargs="*", default=[])
    claim_parser.add_argument("--evidence-grade", choices=EVIDENCE_GRADES, default=None)
    claim_parser.add_argument("--source", default="")
    claim_parser.add_argument("--root", type=Path, help="project root for evidence paths (default: the file's folder)")
    claim_parser.add_argument("--out", type=Path, help="default: overwrite PATH")

    decomp_parser = commands.add_parser(
        "decompose",
        help="generate a 3-angle semi-open formal attack pack for an open/stalled proposition",
    )
    decomp_parser.add_argument("path", type=Path)
    decomp_parser.add_argument("--id", required=True, help="proposition id to decompose")
    decomp_parser.add_argument("--out-dir", type=Path, default=None, help="directory to write markdown briefs + JSON pack")
    decomp_parser.add_argument("--repo", type=Path, default=None, help="project repo root for dispatch_gpt.py commands")
    decomp_parser.add_argument(
        "--child",
        action="append",
        default=[],
        metavar="ID=STATEMENT",
        help="Lead/reviewer-authored child statement (marks child tractable=true; otherwise draft=true, tractable=false)",
    )
    decomp_parser.add_argument("--apply", action="store_true", help="append proposed route and child rungs into program JSON")
    decomp_parser.add_argument("--out", type=Path, default=None, help="output program JSON path when --apply is used")
    decomp_parser.add_argument("--json", action="store_true", help="print machine-readable JSON pack to stdout")

    args = parser.parse_args(argv)
    prog = load(args.path)
    if args.command == "decompose":
        try:
            parsed_children: dict[str, str] = {}
            for spec_str in args.child:
                if "=" not in spec_str:
                    raise ValueError(f"expected --child ID=STATEMENT, got {spec_str!r}")
                cid, cstmt = spec_str.split("=", 1)
                cid, cstmt = cid.strip(), cstmt.strip()
                if not cid or not cstmt:
                    raise ValueError(f"empty child id or statement in {spec_str!r}")
                parsed_children[cid] = cstmt
            pack = decompose(
                prog,
                args.id,
                out_dir=args.out_dir,
                repo_root=args.repo,
                child_statements=parsed_children or None,
            )
        except ValueError as exc:
            if args.json:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
            else:
                print(f"ERROR: {exc}")
            return 1
        if args.apply:
            updated = apply_decomposition(prog, pack)
            errors, _ = check(updated)
            if errors:
                print(f"ERROR: decomposed program invalid: {'; '.join(errors[:3])}")
                return 1
            dest = args.out or args.path
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            tmp.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
            tmp.replace(dest)
            pack["applied_to"] = str(dest)
        if args.json:
            out_pack = deepcopy(pack)
            if args.out_dir is not None:
                for a in out_pack["angles"]:
                    a.pop("brief_markdown", None)
            print(json.dumps(out_pack, ensure_ascii=False, indent=2))
        else:
            print(_format_decompose_summary(pack))
        return 0
    if args.command == "claim-propose":
        state, detail, new = propose_claim(
            prog,
            args.id,
            args.statement,
            args.proposition,
            args.evidence,
            args.source,
            args.root or args.path.parent,
            evidence_grade=args.evidence_grade,
        )
        if state == "added":
            out = args.out or args.path
            tmp = out.with_suffix(out.suffix + ".tmp")
            tmp.write_text(json.dumps(new, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
            tmp.replace(out)
        print(f"CLAIM {state} {detail}")
        return 0 if state in ("added", "exists") else 1
    if args.command == "check":
        errors, warnings = check(prog, args.root)
        if args.root is None and args.path.parent.is_dir():
            root_errs, _ = check(prog, args.path.parent)
            extra = [e for e in root_errs if e not in errors]
            warnings.extend(f"unverified without --root: {e}" for e in extra)
        for error in errors:
            print(f"ERROR: {error}")
        for warning in warnings:
            print(f"WARNING: {warning}")
        return int(bool(errors))
    if args.command == "report":
        print(report(prog))
        return 0
    if args.command == "export":
        result = export_for(prog, args.contributor_id)
    elif args.command == "amend":
        result = amend_north_star(prog, args.id, args.date, args.statement, args.quote, args.reason, args.evidence)
    elif args.command == "route-new":
        result = route_new(
            prog, args.id, args.question, args.targets, args.falsifier, args.opened,
            deadline=args.deadline, budget_gpu_hours=args.budget_gpu_hours,
        )
    else:
        result = review(prog, args.today, args.stale_days)
        if args.md:
            args.md.write_text(_agenda_markdown(result), encoding="utf-8")
        if args.md and not args.out:
            return 0
    output = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        args.out.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
