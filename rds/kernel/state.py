"""Canonical `.rds/state.json` (`rds.state.v1`), default-deny `StateBroker`, slots & sessions."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal, TypedDict

from . import fs, workspace

sys.dont_write_bytecode = True

ExecutionStatus = Literal["NOT_STARTED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED", "UNKNOWN"]
GoalStatus = Literal["MET", "NOT_MET", "UNKNOWN"]
ScientificSupportStatus = Literal["SUPPORTED", "CONTRADICTED", "INCONCLUSIVE", "UNKNOWN"]
IntentAction = Literal["refine-main", "spawn-side-quest", "read-only-chat", "explicit-switch"]
EXECUTION_STATUSES = frozenset({"NOT_STARTED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED", "UNKNOWN"})
GOAL_STATUSES = frozenset({"MET", "NOT_MET", "UNKNOWN"})
SCIENTIFIC_SUPPORT_STATUSES = frozenset({"SUPPORTED", "CONTRADICTED", "INCONCLUSIVE", "UNKNOWN"})
INTENT_ACTIONS = frozenset({"refine-main", "spawn-side-quest", "read-only-chat", "explicit-switch"})
VALID_PROFILES = frozenset({"research", "paper", "dev", "hybrid"})
VALID_MODES = frozenset({"probe", "solve", "program", "paper", "dev", "research", "hybrid"})

DomainStatus = TypedDict("DomainStatus", {
    "domain": str, "state": str, "summary": str, "counters": dict[str, int], "evidence_refs": list[str], "observed_at": str,
})
ArtifactReceipt = TypedDict("ArtifactReceipt", {
    "schema": str, "artifact_path": str, "artifact_sha256": str, "genre": str, "passed": bool,
    "errors": list[str], "warnings": list[str], "issued_by": str, "issued_at": str,
})
SimulationReceipt = TypedDict("SimulationReceipt", {
    "schema": str, "ok": bool, "episodes_passed": int, "episodes_total": int, "unsr_current": float,
    "classic_false_positives": int, "fpr_classic": float, "adversarial_caught": int, "adversarial_total": int,
    "card_max_lines": int, "autonomy_accuracy": float, "issued_at": str,
})


def validate_artifact_receipt(
    rec: Any, *, expected_path: Path | str | None = None, expected_sha256: str | None = None, verify_file: bool = True,
) -> tuple[bool, str]:
    if not isinstance(rec, Mapping):
        return False, f"INVALID_RECEIPT_TYPE:{type(rec).__name__}"
    ok_flag = (rec.get("passed") is True) if "passed" in rec else ((rec.get("ok") is True) if "ok" in rec else None)
    if ok_flag is None:
        return False, "RECEIPT_MISSING_PASS_STATUS"
    if not ok_flag:
        return False, "RECEIPT_NOT_PASSED"
    apath, asha, issuer = str(rec.get("artifact_path") or "").strip(), str(rec.get("artifact_sha256") or "").strip().lower(), str(rec.get("issued_by") or "").strip()
    if not (apath and asha and issuer):
        return False, "RECEIPT_MISSING_REQUIRED_FIELDS"
    if expected_path is not None:
        try:
            same = Path(apath).resolve() == Path(expected_path).resolve()
        except OSError:
            same = apath == str(expected_path)
        if not same:
            return False, "RECEIPT_PATH_MISMATCH"
    if expected_sha256 is not None and asha != str(expected_sha256).strip().lower():
        return False, "RECEIPT_SHA_MISMATCH"
    if verify_file:
        if not (p := Path(apath)).is_file():
            return False, "RECEIPT_FILE_NOT_FOUND"
        if fs.sha256_file(p).lower() != asha:
            return False, "RECEIPT_FILE_SHA_MISMATCH"
    return True, "OK"


class DomainRegistrar:
    def __init__(self) -> None:
        self._cli_handlers: dict[str, Callable[[list[str]], int]] = {}
        self._status_providers: dict[str, Callable[[Path], DomainStatus]] = {}
        self._hooks: dict[str, Any] = {}

    def register_hook(self, name: str, value: Any) -> None:
        self._hooks[str(name).strip().lower()] = value

    def get_hook(self, name: str, default: Any = None) -> Any:
        return self._hooks.get(str(name).strip().lower(), default)

    def register_cli(self, verb: str, handler: Callable[[list[str]], int]) -> None:
        self._cli_handlers[verb.strip().lower()] = handler

    def resolve_cli(self, verb: str) -> Callable[[list[str]], int] | None:
        return self._cli_handlers.get(verb.strip().lower())

    def registered_verbs(self) -> tuple[str, ...]:
        return tuple(sorted(self._cli_handlers))

    def register_status(self, domain: str, provider: Callable[[Path], DomainStatus]) -> None:
        self._status_providers[domain.strip().lower()] = provider

    def collect_domain_statuses(self, project_root: Path) -> dict[str, DomainStatus]:
        out: dict[str, DomainStatus] = {}
        for dom, fn in sorted(self._status_providers.items()):
            try:
                out[dom] = fn(project_root)
            except Exception as exc:
                out[dom] = {"domain": dom, "state": "UNKNOWN", "summary": f"provider error: {exc}", "counters": {}, "evidence_refs": [], "observed_at": fs.utc_now()}
        return out


DEFAULT_REGISTRAR = DomainRegistrar()
VALID_PRINCIPALS = frozenset({
    "human", "intent_adapter", "worker", "runner", "deterministic_verifier",
    "research_controller", "document_compiler", "reviewer", "grant_service", "improver_controller", "state_broker",
})
_AUTH_SPEC = (
    ("human", ("HumanIntent", "HumanDecision"), ("originate",)),
    ("intent_adapter", ("Intent", "SideQuestProposal"), ("append",)),
    ("worker", ("Candidate", "Observation", "Draft"), ("propose",)),
    ("runner", ("ExecutionReceipt", "RawResult"), ("append",)),
    ("deterministic_verifier", ("Evidence", "GoalReceipt", "ScientificAssessment"), ("issue",)),
    ("research_controller", ("Track", "Slot"), ("transition",)),
    ("research_controller", ("BeliefEdge", "Tombstone"), ("append",)),
    ("document_compiler", ("TopologicalFactSheet", "PaperBasis"), ("derive",)),
    ("document_compiler", ("Artifact", "ArtifactReceipt"), ("compile", "issue")),
    ("reviewer", ("ReviewReceipt",), ("issue",)),
    ("grant_service", ("HumanGrant",), ("issue", "revoke")),
    ("improver_controller", ("ImproverCandidate",), ("propose",)),
    ("improver_controller", ("ImproverVersion",), ("activate", "rollback")),
    ("state_broker", ("Event",), ("append",)),
    ("state_broker", ("Snapshot",), ("materialize",)),
    ("state_broker", ("Lease",), ("issue", "renew", "expire")),
)
ALLOWED_AUTHORITY_MATRIX: dict[tuple[str, str], frozenset[str]] = {(p, k): frozenset(ops) for p, ks, ops in _AUTH_SPEC for k in ks}
_BROKER_SECRET, _ISSUER_KEY = secrets.token_bytes(32), secrets.token_hex(32)
_PRIVILEGED_PRINCIPALS = frozenset({"deterministic_verifier", "grant_service", "state_broker", "human", "research_controller", "document_compiler", "improver_controller"})
_EVIDENCE_RECORD_KINDS = frozenset({"Evidence", "GoalReceipt", "ScientificAssessment"})
_ACTOR_ACTION_ALLOW: dict[tuple[str, str], bool] = {
    ("human", "explicit_switch"): True, ("human", "grant_paper_basis"): True,
    ("verifier", "record_evidence"): True, ("verifier", "record_review_receipt"): True,
    ("doc_compiler", "write_paper_basis"): True, ("solve", "append_anonymous_probe"): True, ("solve", "record_tombstone"): True,
}


@dataclass(frozen=True)
class CapabilityToken:
    principal: str
    project_id: str
    issued_at: float
    expires_at: float
    signature: str
    nonce: str


def _sign_capability(principal: str, project_id: str, issued_at: float, expires_at: float, nonce: str) -> str:
    return hmac.new(_BROKER_SECRET, f"{principal}|{project_id}|{issued_at:.6f}|{expires_at:.6f}|{nonce}".encode("utf-8"), hashlib.sha256).hexdigest()


def _is_unverified_hint_payload(payload: Any) -> bool:
    if isinstance(payload, str):
        return "UNVERIFIED_HINT" in payload.upper()
    if isinstance(payload, Mapping):
        if payload.get("unverified") is True or str(payload.get("source_kind") or "").lower() in ("trace_hint", "unverified_hint"):
            return True
        if any("UNVERIFIED_HINT" in str(payload.get(k) or "").upper() for k in ("trust_label", "epistemic_tag", "tag", "kind", "status", "source", "origin", "label")):
            return True
        return any(_is_unverified_hint_payload(v) for v in payload.values())
    return isinstance(payload, (list, tuple, set, frozenset)) and any(_is_unverified_hint_payload(v) for v in payload)


def issue_capability(principal: str, project_id: str = "*", *, ttl_sec: float = 3600.0, issuer_key: str | None = None) -> CapabilityToken | None:
    if principal not in VALID_PRINCIPALS:
        return None
    if principal in _PRIVILEGED_PRINCIPALS and not (isinstance(issuer_key, str) and hmac.compare_digest(issuer_key, _ISSUER_KEY)):
        raise PermissionError(f"PRIVILEGED_PRINCIPAL_REQUIRES_BROKER: {principal!r}")
    now, nonce = time.time(), secrets.token_hex(8)
    exp = now + max(1.0, float(ttl_sec))
    return CapabilityToken(principal, project_id, now, exp, _sign_capability(principal, project_id, now, exp, nonce), nonce)


def authorize_mutation(actor: str, action: str) -> bool:
    return bool(_ACTOR_ACTION_ALLOW.get((str(actor or "").strip(), str(action or "").strip()), False))


check_state_broker = authorize_mutation


def check_authority(
    capability: CapabilityToken | None, record_kind: str, operation: str, *,
    payload: dict[str, Any] | None = None, project_id: str | None = None, now_ts: float | None = None,
) -> tuple[bool, str]:
    if not isinstance(capability, CapabilityToken):
        return False, "MISSING_CAPABILITY"
    if capability.principal not in VALID_PRINCIPALS:
        return False, f"UNKNOWN_PRINCIPAL:{capability.principal}"
    sig = _sign_capability(capability.principal, capability.project_id, capability.issued_at, capability.expires_at, capability.nonce)
    if not hmac.compare_digest(capability.signature, sig):
        return False, "FORGED_CAPABILITY_SIGNATURE"
    if (time.time() if now_ts is None else float(now_ts)) > capability.expires_at:
        return False, "EXPIRED_CAPABILITY"
    if project_id and capability.project_id not in ("*", project_id):
        return False, f"PROJECT_SCOPE_MISMATCH:{capability.project_id}!={project_id}"
    if isinstance(payload, dict) and payload.get("principal") not in (None, "", capability.principal):
        return False, f"FORGED_PRINCIPAL_IN_PAYLOAD:{payload.get('principal')!r}"
    if str(record_kind) in _EVIDENCE_RECORD_KINDS and _is_unverified_hint_payload(payload):
        return False, "DENIED_UNVERIFIED_HINT_AS_EVIDENCE"
    allowed = ALLOWED_AUTHORITY_MATRIX.get((capability.principal, str(record_kind)))
    return (True, "ALLOWED") if (allowed and str(operation) in allowed) else (False, f"DENIED:{capability.principal}:{record_kind}:{operation}")


class StateBroker:
    def __init__(self, project_root: Path) -> None:
        self.project_root = Path(project_root).resolve()

    def events_file(self) -> Path:
        return self.project_root / ".rds" / "events.jsonl"

    def issue_trusted(self, principal: str, *, project_id: str | None = None, ttl_sec: float = 300.0, broker_secret: bytes | None = None) -> CapabilityToken:
        if not (isinstance(broker_secret, (bytes, bytearray)) and hmac.compare_digest(bytes(broker_secret), _BROKER_SECRET)):
            raise PermissionError("TRUSTED_ISSUANCE_REQUIRES_BROKER_SECRET")
        pid = project_id or str(load_state(self.project_root).get("project_id") or "*")
        if (tok := issue_capability(principal, pid, ttl_sec=ttl_sec, issuer_key=_ISSUER_KEY)) is None:
            raise PermissionError(f"UNKNOWN_PRINCIPAL: {principal!r}")
        return tok

    def commit_event(
        self, capability: CapabilityToken | None, *, record_kind: str, operation: str, payload: dict[str, Any],
        event_id: str | None = None, expected_revision: int | None = None,
        verifier_receipt: str | Mapping[str, Any] | None = None, lease_id: str | None = None, fencing_token: int | None = None,
    ) -> dict[str, Any]:
        if str(record_kind) in _EVIDENCE_RECORD_KINDS:
            if isinstance(verifier_receipt, Mapping):
                vr_ok, vr_reason = validate_artifact_receipt(verifier_receipt, verify_file=False)
                if not vr_ok:
                    return {"ok": False, "code": f"INVALID_VERIFIER_RECEIPT:{vr_reason}", "denied": True}
            elif not str(verifier_receipt or "").strip():
                return {"ok": False, "code": "MISSING_VERIFIER_RECEIPT", "denied": True}
        sp, ev_path, eid = state_path(self.project_root), self.events_file(), (event_id or f"ev_{uuid_hex(10)}").strip()
        with fs.program_lock(sp):
            st = load_state(self.project_root)
            ok, reason = check_authority(capability, record_kind, operation, payload=payload, project_id=st.get("project_id"))
            if not ok:
                return {"ok": False, "code": reason, "denied": True}
            assert capability is not None
            cur_rev = int(st["state_rev"])
            if expected_revision is not None and int(expected_revision) != cur_rev:
                return {"ok": False, "code": f"CAS_MISMATCH:{expected_revision}!={cur_rev}", "denied": True}
            p_sha, existing = fs.sha256_json(payload), fs.read_jsonl(ev_path)
            for prev in existing:
                if prev.get("event_id") == eid:
                    return (
                        {"ok": True, "idempotent": True, "event": prev, "state_rev": cur_rev}
                        if prev.get("payload_sha256") == p_sha
                        else {"ok": False, "code": f"EVENT_ID_PAYLOAD_CONFLICT:{eid}", "denied": True}
                    )
            new_rev = cur_rev + 1
            vr_norm = verifier_receipt if isinstance(verifier_receipt, str) else (dict(verifier_receipt) if isinstance(verifier_receipt, Mapping) else None)
            ev_rec: dict[str, Any] = {
                "event_id": eid, "event_type": f"{record_kind}.{operation}", "schema_version": 1,
                "principal_id": capability.principal, "record_kind": record_kind, "operation": operation,
                "project_id": st["project_id"], "track_id": str((st.get("active_main_track") or {}).get("track_id") or ""),
                "expected_revision": cur_rev, "new_revision": new_rev, "payload_sha256": p_sha,
                "previous_sha256": (str(existing[-1].get("event_sha256") or "") if existing else None),
                "verifier_receipt": vr_norm, "lease_id": lease_id, "fencing_token": fencing_token, "timestamp": fs.utc_now(),
            }
            ev_rec["event_sha256"] = fs.sha256_json(ev_rec)
            fs.append_jsonl(ev_path, ev_rec, fsync=True)
            st["state_rev"], st["revision"], st["event_head_sha256"] = new_rev, new_rev, ev_rec["event_sha256"]
            _save_state_locked(self.project_root, st, bump_rev=False)
            return {"ok": True, "idempotent": False, "event": ev_rec, "state_rev": new_rev}


def uuid_hex(n: int = 8) -> str:
    return secrets.token_hex(max(2, n // 2))[:n]


_RAW_SLUG_RE, _VERSION_CHAIN_RE = re.compile(r"^[a-z0-9]+_[a-z0-9_]+$"), re.compile(r"^v\d+(?:\.\d+)*[a-z]?$", re.I)
_SLOT_SYMBOLS = {"champion": "★", "baseline": "☆", "challenger": "△"}


def state_path(project_root: Path) -> Path:
    return Path(project_root).resolve() / ".rds" / "state.json"


def _default_state(root: Path) -> dict[str, Any]:
    proj, now, slug, uprof = root.name, fs.utc_now(), workspace.infer_domain_slug(root), workspace.infer_universal_profile(root)
    return {
        "schema": "rds.state.v1", "project_id": proj, "domain_slug": slug, "profile": uprof,
        "mode": "solve" if uprof == "research" else uprof, "state_rev": 0, "revision": 0, "event_head_sha256": None,
        "active_main_track": {
            "track_id": "trk_default", "title": f"{proj} main track", "objective": f"{proj} main track",
            "goal_ref": "GOAL.md" if (root / "GOAL.md").is_file() else "", "success_criterion": "", "round_id": 1, "started_at": now,
        },
        "side_quests": [], "slots": {"champion": None, "baseline": None, "challengers": []},
        "anonymous_probes": [], "tombstones": [], "belief_edges": [], "evidence_refs": [],
        "domain_status": {}, "last_handoff_id": None, "updated_at": now,
    }


def _normalize_slots(raw_slots: Any) -> dict[str, Any]:
    s = raw_slots if isinstance(raw_slots, dict) else {}
    return {
        "champion": s.get("champion") if isinstance(s.get("champion"), dict) else None,
        "baseline": s.get("baseline") if isinstance(s.get("baseline"), dict) else None,
        "challengers": [c for c in (s.get("challengers") if isinstance(s.get("challengers"), list) else []) if isinstance(c, dict)][:2],
    }


def _is_raw_run_slug(mc: str) -> bool:
    return bool(_RAW_SLUG_RE.match(mc) and any(mc.startswith(p) for p in ("exp", "run", "job", "ckpt", "arm")))


def validate_state(st: dict[str, Any]) -> list[str]:
    errs: list[str] = []
    if st.get("schema") != "rds.state.v1":
        errs.append(f"invalid schema: {st.get('schema')!r}")
    if (ep := str(st.get("profile") or st.get("mode") or "")) not in VALID_PROFILES:
        errs.append(f"invalid profile: {ep!r}")
    if str(st.get("mode") or "") not in VALID_MODES:
        errs.append(f"invalid mode: {st.get('mode')!r}")
    if not isinstance(st.get("domain_slug"), str) or not st["domain_slug"].strip():
        errs.append("missing or empty domain_slug")
    if not isinstance(st.get("active_main_track"), dict) or not str(st["active_main_track"].get("track_id") or "").strip():
        errs.append("active_main_track must be a single object with track_id")
    slots = st.get("slots") if isinstance(st.get("slots"), dict) else {}
    challs = slots.get("challengers") if isinstance(slots.get("challengers"), list) else []
    if len(challs) > 2:
        errs.append(f"slots.challengers exceeds 2 ({len(challs)})")
    slot_pairs: list[tuple[str, str, dict[str, Any]]] = []
    for k_name, glyph in (("champion", "★"), ("baseline", "☆")):
        if (v := slots.get(k_name)) is not None:
            slot_pairs.append((k_name, glyph, v)) if isinstance(v, dict) else errs.append(f"slot {k_name} must be dict or None")
    for ch in challs:
        slot_pairs.append(("challenger", "△", ch)) if isinstance(ch, dict) else errs.append("challenger slot must be dict")
    if len(slot_pairs) > 4:
        errs.append(f"active named slots exceed 4 ({len(slot_pairs)})")
    seen_names, seen_mids = set(), set()
    for exp_tier, exp_glyph, item in slot_pairs:
        if item.get("slot") not in (None, "", exp_glyph):
            errs.append(f"slot {exp_tier} glyph {item.get('slot')!r} != {exp_glyph!r}")
        if item.get("tier") not in (None, "", exp_tier):
            errs.append(f"slot {exp_tier} tier {item.get('tier')!r} != {exp_tier!r}")
        if not (mid := str(item.get("machine_id") or "").strip()):
            errs.append(f"slot {exp_tier} missing machine_id")
        elif mid in seen_mids:
            errs.append(f"duplicate active slot machine_id: {mid!r}")
        else:
            seen_mids.add(mid)
        if not (hn := str(item.get("human_name") or item.get("public_name") or "").strip()):
            errs.append(f"slot {mid!r} missing human_name")
        elif _RAW_SLUG_RE.match(hn) or _VERSION_CHAIN_RE.match(hn):
            errs.append(f"slot human_name {hn!r} looks like raw script slug or version chain")
        elif hn.lower() in seen_names:
            errs.append(f"duplicate active slot human_name: {hn!r}")
        else:
            seen_names.add(hn.lower())
    if any(_is_unverified_hint_payload(ev) for ev in (st.get("evidence_refs") or [])):
        errs.append("evidence_refs must not contain UNVERIFIED_HINT")
    for pr in (st.get("anonymous_probes") or []):
        if isinstance(pr, dict) and ("human_name" in pr or pr.get("display_name") not in (None, "")):
            errs.append(f"anonymous probe {pr.get('run_id')!r} must not carry human_name/display_name")
    for tb in (st.get("tombstones") or []):
        if isinstance(tb, dict) and (not (mc := str(tb.get("mechanism_class") or "").strip()) or _is_raw_run_slug(mc)):
            errs.append(f"tombstone mechanism_class {mc!r} must be mechanism class, not run slug")
    return errs


def load_state(target: Path | None = None) -> dict[str, Any]:
    root = workspace.find_project_root(target)
    raw = fs.read_json_safe(sp, reject_links=True) if (sp := state_path(root)).is_file() else None
    base = _default_state(root)
    if not isinstance(raw, dict):
        return base
    merged = {**base, **raw, "schema": "rds.state.v1"}
    merged["slots"] = merged["promoted_slots"] = _normalize_slots(raw.get("slots") or raw.get("promoted_slots"))
    rev = int(raw.get("state_rev", raw.get("revision", 0)) or 0)
    if (ev_p := root / ".rds" / "events.jsonl").is_file() and (evs := fs.read_jsonl(ev_p)):
        tail = evs[-1]
        if (ev_rev := int(tail.get("new_revision") or (int(tail.get("expected_revision") or 0) + 1) or 0)) > rev:
            rev, merged["event_head_sha256"] = ev_rev, tail.get("event_sha256")
    merged["state_rev"] = merged["revision"] = rev
    if not str(merged.get("domain_slug") or "").strip():
        merged["domain_slug"] = workspace.infer_domain_slug(root)
    return merged


def _save_state_locked(root: Path, st: dict[str, Any], *, bump_rev: bool = True) -> dict[str, Any]:
    if not str(st.get("profile") or "").strip() and str(st.get("mode") or "") in VALID_PROFILES:
        st["profile"] = str(st["mode"])
    if errs := validate_state(st):
        raise ValueError("INVALID_RDS_STATE: " + "; ".join(errs))
    rev = int(st.get("state_rev", st.get("revision", 0)) or 0) + (1 if bump_rev else 0)
    st["state_rev"], st["revision"], st["promoted_slots"], st["updated_at"] = rev, rev, st["slots"], fs.utc_now()
    fs.atomic_write_json(state_path(root), st, indent=2, fsync=True)
    return st


def save_state(target: Path | None, st: dict[str, Any], *, expected_revision: int | None = None, capability: CapabilityToken | None = None) -> dict[str, Any]:
    root, sp = workspace.find_project_root(target), state_path(workspace.find_project_root(target))
    with fs.program_lock(sp):
        payload = dict(st)
        if sp.is_file():
            prev = load_state(root)
            cur_rev, pid = int(prev.get("state_rev") or 0), prev.get("project_id")
            if expected_revision is not None and int(expected_revision) != cur_rev:
                raise ValueError(f"CAS_MISMATCH:{expected_revision}!={cur_rev}")
            prev_tid, next_tid = str((prev.get("active_main_track") or {}).get("track_id") or ""), str((payload.get("active_main_track") or {}).get("track_id") or "")
            if prev_tid and next_tid != prev_tid and not check_authority(capability, "HumanIntent", "originate", project_id=pid)[0]:
                raise PermissionError("TRACK_SWITCH_REQUIRES_HUMAN_INTENT")
            if _normalize_slots(prev.get("slots")) != _normalize_slots(payload.get("slots")):
                if not any(check_authority(capability, k, op, project_id=pid)[0] for k, op in (("Slot", "transition"), ("Snapshot", "materialize"))):
                    raise PermissionError("SLOT_MUTATION_REQUIRES_BROKER_AUTHORIZATION")
            if list(prev.get("evidence_refs") or []) != list(payload.get("evidence_refs") or []):
                if not any(check_authority(capability, k, op, project_id=pid)[0] for k, op in (("Evidence", "issue"), ("Snapshot", "materialize"))):
                    raise PermissionError("EVIDENCE_MUTATION_REQUIRES_BROKER_AUTHORIZATION")
            payload["state_rev"] = payload["revision"] = cur_rev
        elif expected_revision is not None and int(expected_revision) != 0:
            raise ValueError(f"CAS_MISMATCH:{expected_revision}!=0")
        return _save_state_locked(root, payload, bump_rev=True)


def register_anonymous_probe(
    target: Path | None, *, run_id: str, parent_id: str | None = None, config_diff: str | dict[str, Any],
    human_delta_phrase: str = "", metric_delta: str = "", receipt_ref: str = "",
    round_id: int | None = None, human_name: str | None = None, extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if human_name is not None or (isinstance(extra, dict) and ("human_name" in extra or extra.get("display_name") not in (None, ""))):
        raise ValueError("ANONYMOUS_PROBE_FORBIDS_HUMAN_NAME: probes stay anonymous until promoted")
    if not (rid := str(run_id or "").strip()):
        raise ValueError("run_id must be non-empty")
    root = workspace.find_project_root(target)
    with fs.program_lock(state_path(root)):
        st = load_state(root)
        cur_round = int(round_id if round_id is not None else (st["active_main_track"].get("round_id") or 1))
        probes = [p for p in st["anonymous_probes"] if isinstance(p, dict) and p.get("run_id") != rid]
        rec: dict[str, Any] = {
            "run_id": rid, "ephemeral_tag": f"#{sum(1 for p in probes if p.get('round_id') == cur_round) + 1}", "round_id": cur_round,
            "parent_id": parent_id or ((st["slots"].get("champion") or {}).get("machine_id")), "config_diff": config_diff,
            "human_delta_phrase": str(human_delta_phrase or (config_diff if isinstance(config_diff, str) else "")).strip()[:120],
            "metric_delta": str(metric_delta or "").strip()[:120], "receipt_ref": str(receipt_ref or "").strip(),
            "status": "evaluated" if metric_delta else "recorded",
        }
        st["anonymous_probes"] = [*probes, rec][-32:]
        _save_state_locked(root, st)
        return rec


record_anonymous_probe = register_anonymous_probe


def promote_slot(
    target: Path | None, *, tier: Literal["champion", "baseline", "challenger"], machine_id: str, human_name: str,
    evidence_ref: str, promotion_receipt: str = "", aliases: list[str] | tuple[str, ...] = (), run_id: str = "",
) -> dict[str, Any]:
    if (t := str(tier or "").strip().lower()) not in _SLOT_SYMBOLS:
        raise ValueError(f"invalid slot tier {tier!r} (expected champion|baseline|challenger)")
    mid, hname, eref = str(machine_id or "").strip(), " ".join(str(human_name or "").split()).strip(), str(evidence_ref or "").strip()
    if not (mid and hname and eref):
        raise ValueError("machine_id, human_name, and evidence_ref are required for promotion")
    if _RAW_SLUG_RE.match(hname) or _VERSION_CHAIN_RE.match(hname):
        raise ValueError(f"PROMOTION_NAME_REJECTED: {hname!r} looks like a raw script slug or version chain")
    root, now = workspace.find_project_root(target), fs.utc_now()
    entry: dict[str, Any] = {
        "slot": _SLOT_SYMBOLS[t], "tier": t, "machine_id": mid, "variant_id": mid, "human_name": hname, "public_name": hname,
        "aliases": [str(a).strip() for a in aliases if str(a).strip()], "run_id": str(run_id or mid),
        "evidence_ref": eref, "promotion_receipt": str(promotion_receipt or eref), "promoted_at": now,
    }
    with fs.program_lock(state_path(root)):
        st = load_state(root)
        slots = _normalize_slots(st.get("slots"))
        all_s = lambda sl: (sl.get("champion"), sl.get("baseline"), *sl["challengers"])
        before = {str(s["machine_id"]): dict(s) for s in all_s(slots) if isinstance(s, dict) and s.get("machine_id")}
        slots["challengers"] = [c for c in slots["challengers"] if c.get("machine_id") != mid]
        reason = "evicted_by_new_champion"
        if t == "champion":
            if (old := slots.get("champion")) is not None and old.get("machine_id") != mid:
                slots["baseline"] = {**old, "slot": "☆", "tier": "baseline", "demoted_at": now}
            elif slots.get("baseline") is not None and slots["baseline"].get("machine_id") == mid:
                slots["baseline"] = None
            slots["champion"] = entry
        elif t == "baseline":
            reason = "replaced_baseline"
            if slots.get("champion") is not None and slots["champion"].get("machine_id") == mid:
                slots["champion"] = None
            slots["baseline"] = entry
        else:
            reason = "challenger_slot_cap_2"
            if len(slots["challengers"]) >= 2:
                slots["challengers"].pop(0)
            slots["challengers"].append(entry)
        after_ids = {str(s["machine_id"]) for s in all_s(slots) if isinstance(s, dict) and s.get("machine_id")}
        archived = [rec for bid, rec in before.items() if bid not in after_ids]
        for ev in archived:
            fs.append_jsonl(root / ".rds" / "archive" / "slots_history.jsonl", {**ev, "archived_at": now, "reason": reason})
        st["slots"] = slots
        _save_state_locked(root, st)
        return {"ok": True, "promoted": entry, "archived_count": len(archived), "state_rev": st["state_rev"]}


def record_mechanism_tombstone(
    target: Path | None, *, mechanism_class: str, human_summary: str, evidence_refs: list[str] | tuple[str, ...],
    reopen_if: list[str] | tuple[str, ...] = (), conditions: list[str] | tuple[str, ...] = (), do_not_retry: bool = True,
    hypothesis: str = "", falsified_by: str = "", un_prune_trigger: str = "", tombstone_id: str = "",
) -> dict[str, Any]:
    mc = str(mechanism_class or "").strip().lower()
    if not mc or _is_raw_run_slug(mc):
        raise ValueError(f"TOMBSTONE_REQUIRES_MECHANISM_CLASS: {mechanism_class!r} looks like a raw run slug")
    root, now = workspace.find_project_root(target), fs.utc_now()
    opt = {k: v for k, v in (("hypothesis", hypothesis), ("falsified_by", falsified_by), ("un_prune_trigger", un_prune_trigger), ("id", tombstone_id)) if v}
    with fs.program_lock(state_path(root)):
        st = load_state(root)
        tombs, ev_list = [t for t in st["tombstones"] if isinstance(t, dict)], [str(e).strip() for e in evidence_refs if str(e).strip()]
        if (ex := next((t for t in tombs if t.get("mechanism_class") == mc), None)) is not None:
            merged_ev = sorted(set([*(ex.get("evidence_refs") or []), *ev_list]))
            ex.update(human_summary=str(human_summary or ex.get("human_summary") or "").strip(), evidence_refs=merged_ev, recorded_at=now, **opt)
            if reopen_if:
                ex["reopen_if"] = list(reopen_if)
            rec = ex
        else:
            rec = {
                "slot": "✗", "mechanism_class": mc, "human_summary": str(human_summary or "").strip(),
                "conditions": list(conditions), "evidence_refs": ev_list, "reopen_if": list(reopen_if),
                "do_not_retry": bool(do_not_retry), "recorded_at": now, **opt,
            }
            tombs.append(rec)
        st["tombstones"] = tombs
        _save_state_locked(root, st)
        return rec


record_tombstone = record_mechanism_tombstone


def apply_intent(
    target: Path | None, *, action: IntentAction, title: str = "", objective: str = "", goal_ref: str = "",
    intent_ref: str = "", authorized: bool = False, capability: CapabilityToken | None = None, note: str = "",
) -> dict[str, Any]:
    del authorized
    if (act := str(action or "").strip().lower()) not in INTENT_ACTIONS:
        raise ValueError(f"invalid intent action {action!r}")
    root = workspace.find_project_root(target)
    if act == "read-only-chat":
        return {"ok": True, "action": act, "mutated": False, "active_main_track": load_state(root)["active_main_track"]}
    now = fs.utc_now()
    with fs.program_lock(state_path(root)):
        st = load_state(root)
        if act == "explicit-switch":
            ok_l, code = check_authority(capability, "HumanIntent", "originate", project_id=st.get("project_id"))
            if not ok_l:
                return {"ok": False, "action": act, "mutated": False, "error": "EXPLICIT_SWITCH_REQUIRES_VERIFIED_HUMAN_INTENT", "code": code}
        if not (txt := str(title or objective or "").strip()):
            raise ValueError(f"action={act!r} requires non-empty title/objective")
        if act == "refine-main":
            trk = {**st["active_main_track"], "title": txt, "objective": txt, "round_id": int(st["active_main_track"].get("round_id") or 1) + 1}
            if goal_ref:
                trk["goal_ref"] = goal_ref
            st["active_main_track"] = trk
        else:
            quests, prev, is_sq = [q for q in st["side_quests"] if isinstance(q, dict)], dict(st["active_main_track"]), (act == "spawn-side-quest")
            quests.append({
                "quest_id": f"sq_{len(quests) + 1:03d}", "parent_track_id": prev.get("track_id", ""),
                "title": txt if is_sq else (prev.get("title") or prev.get("objective") or "paused track"),
                "objective": txt if is_sq else (prev.get("objective") or prev.get("title") or ""),
                "status": "parked" if is_sq else "paused", "triage": act, "origin_intent_ref": intent_ref,
                **({"note": note} if is_sq else {}), "created_at": now,
            })
            st["side_quests"] = quests
            if not is_sq:
                st["active_main_track"] = {
                    "track_id": f"trk_{uuid_hex(8)}", "title": txt, "objective": txt, "goal_ref": goal_ref or prev.get("goal_ref", ""),
                    "success_criterion": note, "round_id": 1, "started_at": now, "intent_ref": intent_ref,
                }
        _save_state_locked(root, st)
        return {"ok": True, "action": act, "mutated": True, "state_rev": st["state_rev"], "active_main_track": st["active_main_track"]}


def close_round(target: Path | None, *, round_id: int | None = None) -> dict[str, Any]:
    root = workspace.find_project_root(target)
    arch = root / ".rds" / "archive" / "probes_history.jsonl"
    with fs.program_lock(state_path(root)):
        st = load_state(root)
        cutoff = int(round_id if round_id is not None else (st["active_main_track"].get("round_id") or 1))
        kept, archived = [], []
        for pr in st["anonymous_probes"]:
            if isinstance(pr, dict) and int(pr.get("round_id") or 0) <= cutoff:
                fs.append_jsonl(arch, {**pr, "archived_at": fs.utc_now()})
                archived.append(pr)
            else:
                kept.append(pr)
        st["anonymous_probes"], st["active_main_track"]["round_id"] = kept, cutoff + 1
        _save_state_locked(root, st)
        return {"ok": True, "closed_round": cutoff, "archived": len(archived), "remaining": len(kept)}


def render_active_glossary(st: dict[str, Any], *, max_tombstones: int = 2) -> list[str]:
    slots = _normalize_slots(st.get("slots"))
    s_items = (slots.get("champion"), slots.get("baseline"), *slots.get("challengers", []))
    lines = [f"{i.get('slot', '')} {i.get('human_name')} (= {i.get('machine_id')})" for i in s_items if isinstance(i, dict)]
    if probes := [p for p in (st.get("anonymous_probes") or []) if isinstance(p, dict)]:
        latest = probes[-1]
        md = f" -> {latest['metric_delta']}" if latest.get("metric_delta") else ""
        lines.append(f"Round {latest.get('round_id', 1)} anonymous probes: {len(probes)} (latest: ★ + {latest.get('human_delta_phrase', '')}{md})")
    for tb in [t for t in (st.get("tombstones") or []) if isinstance(t, dict)][:max_tombstones]:
        refs = ", ".join((tb.get("evidence_refs") or [])[:2])
        lines.append(f"✗ {tb.get('mechanism_class')}: {tb.get('human_summary', '')[:90]}" + (f" [{refs}]" if refs else ""))
    return lines


def _sessions_path(repo: Path) -> Path:
    return Path(repo).resolve() / ".rds" / "sessions.json"


def claim_session(
    repo: Path, session_id: str, *, scopes: list[str] | None = None, gpu: str = "",
    note: str = "", project: str = "", task: str = "", owner: str = "",
) -> dict[str, Any]:
    sp = _sessions_path(repo)
    with fs.program_lock(sp):
        data, want, conflicts = (fs.read_json_safe(sp) or {}), {s.replace("\\", "/").strip("/") for s in (scopes or []) if s.strip()}, []
        for sid, rec in data.items():
            if sid == session_id or not isinstance(rec, dict):
                continue
            if overlap := sorted(want & {s.replace("\\", "/").strip("/") for s in (rec.get("scopes") or [])}):
                conflicts.append(f"{sid}: overlap on {overlap}")
            if gpu and rec.get("gpu") == gpu:
                conflicts.append(f"{sid}: GPU {gpu} already claimed")
        if conflicts:
            return {"ok": False, "session": session_id, "conflicts": conflicts}
        rec_out: dict[str, Any] = {
            "scopes": sorted(want), "gpu": gpu, "note": note, "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
            **{k: v for k, v in (("project", project), ("task", task), ("owner", owner)) if v},
        }
        data[session_id] = rec_out
        fs.atomic_write_json(sp, data, indent=2)
        return {"ok": True, "session": session_id, "record": rec_out}


def release_session(repo: Path, session_id: str, *, cascade: bool = False) -> dict[str, Any]:
    sp = _sessions_path(repo)
    with fs.program_lock(sp):
        data, released_ids = fs.read_json_safe(sp) or {}, []
        if session_id in data:
            data.pop(session_id, None)
            released_ids.append(session_id)
        if cascade:
            for cid in sorted(sid for sid, rec in data.items() if sid.startswith(f"{session_id}:") or (isinstance(rec, dict) and rec.get("owner") == session_id)):
                data.pop(cid, None)
                released_ids.append(cid)
        fs.atomic_write_json(sp, data, indent=2)
        return {"ok": True, "session": session_id, "released": bool(released_ids), "released_ids": released_ids}


def list_sessions(repo: Path) -> list[dict[str, Any]]:
    return [{"session": sid, **rec} for sid, rec in sorted((fs.read_json_safe(_sessions_path(repo)) or {}).items()) if isinstance(rec, dict)]


claim, release = claim_session, release_session


def main_session(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds session", description="Parallel session & GPU scope board.")
    ap.add_argument("--repo", type=Path, default=Path("."))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_c = sub.add_parser("claim")
    p_c.add_argument("session_id")
    for fl in ("--project", "--task", "--owner", "--gpu", "--note"):
        p_c.add_argument(fl, default="")
    p_c.add_argument("--scope", action="append", default=[])
    p_r = sub.add_parser("release")
    p_r.add_argument("session_id")
    p_r.add_argument("--cascade", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "list":
        res: dict[str, Any] = {"ok": True, "sessions": list_sessions(args.repo)}
    elif args.cmd == "claim":
        res = claim_session(args.repo, args.session_id, scopes=args.scope, gpu=args.gpu, note=args.note, project=args.project, task=args.task, owner=args.owner)
    else:
        res = release_session(args.repo, args.session_id, cascade=bool(args.cascade))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


main = main_session
