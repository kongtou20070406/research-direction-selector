"""Canonical `.rds/state.json` (`rds.state.v1`), default-deny `StateBroker`, promotion-only slots, SessionPins & sessions (`rds.kernel.state`)."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import json
import os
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

# ---------------------------------------------------------------------------
# Tri-state epistemic enums & cross-package acyclic port contracts (I4)
# ---------------------------------------------------------------------------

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


class DomainStatus(TypedDict):
    domain: str
    state: str
    summary: str
    counters: dict[str, int]
    evidence_refs: list[str]
    observed_at: str


class ArtifactReceipt(TypedDict):
    schema: str
    artifact_path: str
    artifact_sha256: str
    genre: str
    passed: bool
    errors: list[str]
    warnings: list[str]
    issued_by: str
    issued_at: str


def validate_artifact_receipt(
    rec: Any,
    *,
    expected_path: Path | str | None = None,
    expected_sha256: str | None = None,
    verify_file: bool = True,
) -> tuple[bool, str]:
    """Validate an `ArtifactReceipt` mapping without `isinstance(..., TypedDict)` (P0-8)."""
    if not isinstance(rec, Mapping):
        return False, f"INVALID_RECEIPT_TYPE:{type(rec).__name__}"
    if "passed" in rec:
        ok_flag = rec.get("passed") is True
    elif "ok" in rec:
        ok_flag = rec.get("ok") is True
    else:
        return False, "RECEIPT_MISSING_PASS_STATUS"
    if not ok_flag:
        return False, "RECEIPT_NOT_PASSED"
    apath = str(rec.get("artifact_path") or "").strip()
    asha = str(rec.get("artifact_sha256") or "").strip().lower()
    issuer = str(rec.get("issued_by") or "").strip()
    if not apath or not asha or not issuer:
        return False, "RECEIPT_MISSING_REQUIRED_FIELDS"
    if expected_path is not None:
        try:
            if Path(apath).resolve() != Path(expected_path).resolve():
                return False, "RECEIPT_PATH_MISMATCH"
        except OSError:
            if apath != str(expected_path):
                return False, "RECEIPT_PATH_MISMATCH"
    if expected_sha256 is not None and asha != str(expected_sha256).strip().lower():
        return False, "RECEIPT_SHA_MISMATCH"
    if verify_file:
        p = Path(apath)
        if not p.is_file():
            return False, "RECEIPT_FILE_NOT_FOUND"
        if fs.sha256_file(p).lower() != asha:
            return False, "RECEIPT_FILE_SHA_MISMATCH"
    return True, "OK"


class SimulationReceipt(TypedDict):
    schema: str
    ok: bool
    episodes_passed: int
    episodes_total: int
    unsr_current: float
    classic_false_positives: int
    fpr_classic: float
    adversarial_caught: int
    adversarial_total: int
    card_max_lines: int
    autonomy_accuracy: float
    issued_at: str


class DomainRegistrar:
    """Inversion-of-control registry letting higher domains register CLI/status handlers without cycles."""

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
                out[dom] = {
                    "domain": dom, "state": "UNKNOWN", "summary": f"provider error: {exc}",
                    "counters": {}, "evidence_refs": [], "observed_at": fs.utc_now(),
                }
        return out


DEFAULT_REGISTRAR = DomainRegistrar()

# ---------------------------------------------------------------------------
# Default-deny authority matrix & StateBroker (Invariant I4)
# ---------------------------------------------------------------------------

VALID_PRINCIPALS = frozenset({
    "human", "intent_adapter", "worker", "runner", "deterministic_verifier",
    "research_controller", "document_compiler", "reviewer", "grant_service",
    "improver_controller", "state_broker",
})

ALLOWED_AUTHORITY_MATRIX: dict[tuple[str, str], frozenset[str]] = {
    ("human", "HumanIntent"): frozenset({"originate"}),
    ("human", "HumanDecision"): frozenset({"originate"}),
    ("intent_adapter", "Intent"): frozenset({"append"}),
    ("intent_adapter", "SideQuestProposal"): frozenset({"append"}),
    ("worker", "Candidate"): frozenset({"propose"}),
    ("worker", "Observation"): frozenset({"propose"}),
    ("worker", "Draft"): frozenset({"propose"}),
    ("runner", "ExecutionReceipt"): frozenset({"append"}),
    ("runner", "RawResult"): frozenset({"append"}),
    ("deterministic_verifier", "Evidence"): frozenset({"issue"}),
    ("deterministic_verifier", "GoalReceipt"): frozenset({"issue"}),
    ("deterministic_verifier", "ScientificAssessment"): frozenset({"issue"}),
    ("research_controller", "Track"): frozenset({"transition"}),
    ("research_controller", "Slot"): frozenset({"transition"}),
    ("research_controller", "BeliefEdge"): frozenset({"append"}),
    ("research_controller", "Tombstone"): frozenset({"append"}),
    ("document_compiler", "TopologicalFactSheet"): frozenset({"derive"}),
    ("document_compiler", "PaperBasis"): frozenset({"derive"}),
    ("document_compiler", "Artifact"): frozenset({"compile", "issue"}),
    ("document_compiler", "ArtifactReceipt"): frozenset({"compile", "issue"}),
    ("reviewer", "ReviewReceipt"): frozenset({"issue"}),
    ("grant_service", "HumanGrant"): frozenset({"issue", "revoke"}),
    ("improver_controller", "ImproverCandidate"): frozenset({"propose"}),
    ("improver_controller", "ImproverVersion"): frozenset({"activate", "rollback"}),
    ("state_broker", "Event"): frozenset({"append"}),
    ("state_broker", "Snapshot"): frozenset({"materialize"}),
    ("state_broker", "Lease"): frozenset({"issue", "renew", "expire"}),
}

_BROKER_SECRET = secrets.token_bytes(32)
_ISSUER_KEY = secrets.token_hex(32)
_PRIVILEGED_PRINCIPALS = frozenset({
    "deterministic_verifier", "grant_service", "state_broker", "human",
    "research_controller", "document_compiler", "improver_controller",
})
_EVIDENCE_RECORD_KINDS = frozenset({"Evidence", "GoalReceipt", "ScientificAssessment"})


@dataclass(frozen=True)
class CapabilityToken:
    principal: str
    project_id: str
    issued_at: float
    expires_at: float
    signature: str
    nonce: str


def _sign_capability(principal: str, project_id: str, issued_at: float, expires_at: float, nonce: str) -> str:
    msg = f"{principal}|{project_id}|{issued_at:.6f}|{expires_at:.6f}|{nonce}".encode("utf-8")
    return hmac.new(_BROKER_SECRET, msg, hashlib.sha256).hexdigest()


def _is_unverified_hint_payload(payload: Any) -> bool:
    if isinstance(payload, str):
        return "UNVERIFIED_HINT" in payload.upper()
    if isinstance(payload, Mapping):
        if payload.get("unverified") is True or str(payload.get("source_kind") or "").lower() in ("trace_hint", "unverified_hint"):
            return True
        for k in ("trust_label", "epistemic_tag", "tag", "kind", "status", "source", "origin", "label"):
            if "UNVERIFIED_HINT" in str(payload.get(k) or "").upper():
                return True
        return any(_is_unverified_hint_payload(v) for v in payload.values())
    if isinstance(payload, (list, tuple, set, frozenset)):
        return any(_is_unverified_hint_payload(v) for v in payload)
    return False


def issue_capability(
    principal: str, project_id: str = "*", *, ttl_sec: float = 3600.0, issuer_key: str | None = None,
) -> CapabilityToken | None:
    """Issue a process-signed capability token; privileged principals require trusted broker issuer_key."""
    if principal not in VALID_PRINCIPALS:
        return None
    if principal in _PRIVILEGED_PRINCIPALS:
        if not (isinstance(issuer_key, str) and hmac.compare_digest(issuer_key, _ISSUER_KEY)):
            raise PermissionError(f"PRIVILEGED_PRINCIPAL_REQUIRES_BROKER: {principal!r}")
    now = time.time()
    exp = now + max(1.0, float(ttl_sec))
    nonce = secrets.token_hex(8)
    sig = _sign_capability(principal, project_id, now, exp, nonce)
    return CapabilityToken(principal=principal, project_id=project_id, issued_at=now, expires_at=exp, signature=sig, nonce=nonce)


_ACTOR_ACTION_ALLOW: dict[tuple[str, str], bool] = {
    ("human", "explicit_switch"): True,
    ("human", "grant_paper_basis"): True,
    ("verifier", "record_evidence"): True,
    ("verifier", "record_review_receipt"): True,
    ("doc_compiler", "write_paper_basis"): True,
    ("solve", "append_anonymous_probe"): True,
    ("solve", "record_tombstone"): True,
}


def authorize_mutation(actor: str, action: str) -> bool:
    """Default-deny state_broker `(actor, action)` gate (returns False for all unlisted pairs)."""
    return bool(_ACTOR_ACTION_ALLOW.get((str(actor or "").strip(), str(action or "").strip()), False))


check_state_broker = authorize_mutation


def check_authority(
    capability: CapabilityToken | None,
    record_kind: str,
    operation: str,
    *,
    payload: dict[str, Any] | None = None,
    project_id: str | None = None,
    now_ts: float | None = None,
) -> tuple[bool, str]:
    """Evaluate default-deny `(principal, record_kind, operation)` authorization with zero disk writes."""
    if not isinstance(capability, CapabilityToken):
        return False, "MISSING_CAPABILITY"
    if capability.principal not in VALID_PRINCIPALS:
        return False, f"UNKNOWN_PRINCIPAL:{capability.principal}"
    expected_sig = _sign_capability(
        capability.principal, capability.project_id, capability.issued_at, capability.expires_at, capability.nonce
    )
    if not hmac.compare_digest(capability.signature, expected_sig):
        return False, "FORGED_CAPABILITY_SIGNATURE"
    cur_t = time.time() if now_ts is None else float(now_ts)
    if cur_t > capability.expires_at:
        return False, "EXPIRED_CAPABILITY"
    if project_id and capability.project_id not in ("*", project_id):
        return False, f"PROJECT_SCOPE_MISMATCH:{capability.project_id}!={project_id}"
    if isinstance(payload, dict) and payload.get("principal") not in (None, "", capability.principal):
        return False, f"FORGED_PRINCIPAL_IN_PAYLOAD:{payload.get('principal')!r}"
    if str(record_kind) in _EVIDENCE_RECORD_KINDS and _is_unverified_hint_payload(payload):
        return False, "DENIED_UNVERIFIED_HINT_AS_EVIDENCE"
    allowed = ALLOWED_AUTHORITY_MATRIX.get((capability.principal, str(record_kind)))
    if not allowed or str(operation) not in allowed:
        return False, f"DENIED:{capability.principal}:{record_kind}:{operation}"
    return True, "ALLOWED"


class StateBroker:
    """Single authorized append/materialize broker enforcing default-deny authority and atomic CAS revisions."""

    def __init__(self, project_root: Path) -> None:
        self.project_root = Path(project_root).resolve()

    def events_file(self) -> Path:
        return self.project_root / ".rds" / "events.jsonl"

    def issue_trusted(
        self, principal: str, *, project_id: str | None = None, ttl_sec: float = 300.0,
        broker_secret: bytes | None = None,
    ) -> CapabilityToken:
        if not (isinstance(broker_secret, (bytes, bytearray)) and hmac.compare_digest(bytes(broker_secret), _BROKER_SECRET)):
            raise PermissionError("TRUSTED_ISSUANCE_REQUIRES_BROKER_SECRET")
        pid = project_id or str(load_state(self.project_root).get("project_id") or "*")
        tok = issue_capability(principal, pid, ttl_sec=ttl_sec, issuer_key=_ISSUER_KEY)
        if tok is None:
            raise PermissionError(f"UNKNOWN_PRINCIPAL: {principal!r}")
        return tok

    def commit_event(
        self,
        capability: CapabilityToken | None,
        *,
        record_kind: str,
        operation: str,
        payload: dict[str, Any],
        event_id: str | None = None,
        expected_revision: int | None = None,
        verifier_receipt: str | Mapping[str, Any] | None = None,
        lease_id: str | None = None,
        fencing_token: int | None = None,
    ) -> dict[str, Any]:
        """Validate capability & CAS atomically under project lock; denied calls never mutate disk."""
        if str(record_kind) in _EVIDENCE_RECORD_KINDS:
            if isinstance(verifier_receipt, Mapping):
                vr_ok, vr_reason = validate_artifact_receipt(verifier_receipt, verify_file=False)
                if not vr_ok:
                    return {"ok": False, "code": f"INVALID_VERIFIER_RECEIPT:{vr_reason}", "denied": True}
            elif not str(verifier_receipt or "").strip():
                return {"ok": False, "code": "MISSING_VERIFIER_RECEIPT", "denied": True}

        sp = state_path(self.project_root)
        ev_path = self.events_file()
        eid = (event_id or f"ev_{uuid_hex(10)}").strip()
        with fs.program_lock(sp):
            st = load_state(self.project_root)
            ok, reason = check_authority(
                capability, record_kind, operation, payload=payload, project_id=st.get("project_id")
            )
            if not ok:
                return {"ok": False, "code": reason, "denied": True}
            assert capability is not None
            cur_rev = int(st["state_rev"])
            if expected_revision is not None and int(expected_revision) != cur_rev:
                return {"ok": False, "code": f"CAS_MISMATCH:{expected_revision}!={cur_rev}", "denied": True}
            p_sha = fs.sha256_json(payload)
            existing = fs.read_jsonl(ev_path)
            for prev in existing:
                if prev.get("event_id") == eid:
                    if prev.get("payload_sha256") == p_sha:
                        return {"ok": True, "idempotent": True, "event": prev, "state_rev": cur_rev}
                    return {"ok": False, "code": f"EVENT_ID_PAYLOAD_CONFLICT:{eid}", "denied": True}
            prev_sha = str(existing[-1].get("event_sha256") or "") if existing else None
            new_rev = cur_rev + 1
            ev_rec: dict[str, Any] = {
                "event_id": eid,
                "event_type": f"{record_kind}.{operation}",
                "schema_version": 1,
                "principal_id": capability.principal,
                "record_kind": record_kind,
                "operation": operation,
                "project_id": st["project_id"],
                "track_id": str((st.get("active_main_track") or {}).get("track_id") or ""),
                "expected_revision": cur_rev,
                "new_revision": new_rev,
                "payload_sha256": p_sha,
                "previous_sha256": prev_sha,
                "verifier_receipt": verifier_receipt if isinstance(verifier_receipt, str) else (dict(verifier_receipt) if isinstance(verifier_receipt, Mapping) else None),
                "lease_id": lease_id,
                "fencing_token": fencing_token,
                "timestamp": fs.utc_now(),
            }
            ev_rec["event_sha256"] = fs.sha256_json(ev_rec)
            fs.append_jsonl(ev_path, ev_rec, fsync=True)
            st["state_rev"] = new_rev
            st["revision"] = new_rev
            st["event_head_sha256"] = ev_rec["event_sha256"]
            _save_state_locked(self.project_root, st, bump_rev=False)
            return {"ok": True, "idempotent": False, "event": ev_rec, "state_rev": new_rev}


def uuid_hex(n: int = 8) -> str:
    return secrets.token_hex(max(2, n // 2))[:n]


# ---------------------------------------------------------------------------
# Canonical `.rds/state.json` (`rds.state.v1`) & Promotion-Only Slots (I2)
# ---------------------------------------------------------------------------

_RAW_SLUG_RE = re.compile(r"^[a-z0-9]+_[a-z0-9_]+$")
_VERSION_CHAIN_RE = re.compile(r"^v\d+(?:\.\d+)*[a-z]?$", re.I)
_SLOT_SYMBOLS = {"champion": "★", "baseline": "☆", "challenger": "△"}


def state_path(project_root: Path) -> Path:
    return Path(project_root).resolve() / ".rds" / "state.json"


def _default_state(root: Path) -> dict[str, Any]:
    proj, now = root.name, fs.utc_now()
    slug, uprof = workspace.infer_domain_slug(root), workspace.infer_universal_profile(root)
    return {
        "schema": "rds.state.v1", "project_id": proj, "domain_slug": slug,
        "profile": uprof, "mode": "solve" if uprof == "research" else uprof,
        "state_rev": 0, "revision": 0, "event_head_sha256": None,
        "active_main_track": {
            "track_id": "trk_default", "title": f"{proj} main track", "objective": f"{proj} main track",
            "goal_ref": "GOAL.md" if (root / "GOAL.md").is_file() else "", "success_criterion": "",
            "round_id": 1, "started_at": now,
        },
        "side_quests": [], "slots": {"champion": None, "baseline": None, "challengers": []},
        "anonymous_probes": [], "tombstones": [], "belief_edges": [], "evidence_refs": [],
        "domain_status": {}, "last_handoff_id": None, "updated_at": now,
    }


def _normalize_slots(raw_slots: Any) -> dict[str, Any]:
    s = raw_slots if isinstance(raw_slots, dict) else {}
    ch = s.get("challengers")
    return {
        "champion": s.get("champion") if isinstance(s.get("champion"), dict) else None,
        "baseline": s.get("baseline") if isinstance(s.get("baseline"), dict) else None,
        "challengers": [c for c in (ch if isinstance(ch, list) else []) if isinstance(c, dict)][:2],
    }


def validate_state(st: dict[str, Any]) -> list[str]:
    """Deterministically validate `rds.state.v1` invariants (I2)."""
    errs: list[str] = []
    if st.get("schema") != "rds.state.v1":
        errs.append(f"invalid schema: {st.get('schema')!r}")
    eff_prof = str(st.get("profile") or st.get("mode") or "")
    if eff_prof not in VALID_PROFILES:
        errs.append(f"invalid profile: {eff_prof!r}")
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
        v = slots.get(k_name)
        if v is not None:
            if not isinstance(v, dict):
                errs.append(f"slot {k_name} must be dict or None")
            else:
                slot_pairs.append((k_name, glyph, v))
    for ch in challs:
        if not isinstance(ch, dict):
            errs.append("challenger slot must be dict")
        else:
            slot_pairs.append(("challenger", "△", ch))
    if len(slot_pairs) > 4:
        errs.append(f"active named slots exceed 4 ({len(slot_pairs)})")
    seen_names: set[str] = set()
    seen_mids: set[str] = set()
    for expected_tier, expected_glyph, item in slot_pairs:
        if item.get("slot") not in (None, "", expected_glyph):
            errs.append(f"slot {expected_tier} glyph {item.get('slot')!r} != {expected_glyph!r}")
        if item.get("tier") not in (None, "", expected_tier):
            errs.append(f"slot {expected_tier} tier {item.get('tier')!r} != {expected_tier!r}")
        mid = str(item.get("machine_id") or "").strip()
        if not mid:
            errs.append(f"slot {expected_tier} missing machine_id")
        elif mid in seen_mids:
            errs.append(f"duplicate active slot machine_id: {mid!r}")
        else:
            seen_mids.add(mid)
        hn = str(item.get("human_name") or item.get("public_name") or "").strip()
        if not hn:
            errs.append(f"slot {mid!r} missing human_name")
        elif _RAW_SLUG_RE.match(hn) or _VERSION_CHAIN_RE.match(hn):
            errs.append(f"slot human_name {hn!r} looks like raw script slug or version chain")
        elif hn.lower() in seen_names:
            errs.append(f"duplicate active slot human_name: {hn!r}")
        else:
            seen_names.add(hn.lower())
    for ev in (st.get("evidence_refs") or []):
        if _is_unverified_hint_payload(ev):
            errs.append("evidence_refs must not contain UNVERIFIED_HINT")
    for pr in (st.get("anonymous_probes") or []):
        if isinstance(pr, dict) and ("human_name" in pr or pr.get("display_name") not in (None, "")):
            errs.append(f"anonymous probe {pr.get('run_id')!r} must not carry human_name/display_name")
    for tb in (st.get("tombstones") or []):
        if isinstance(tb, dict):
            mc = str(tb.get("mechanism_class") or "").strip()
            if not mc or (_RAW_SLUG_RE.match(mc) and any(mc.startswith(p) for p in ("exp", "run", "job", "ckpt", "arm"))):
                errs.append(f"tombstone mechanism_class {mc!r} must be mechanism class, not run slug")
    return errs


def load_state(target: Path | None = None) -> dict[str, Any]:
    """Load `.rds/state.json` (returning a normalized `rds.state.v1` view even if uninitialized)."""
    root = workspace.find_project_root(target)
    sp = state_path(root)
    raw = fs.read_json_safe(sp, reject_links=True) if sp.is_file() else None
    base = _default_state(root)
    if not isinstance(raw, dict):
        return base
    merged = {**base, **raw}
    merged["schema"] = "rds.state.v1"
    merged["slots"] = _normalize_slots(raw.get("slots") or raw.get("promoted_slots"))
    merged["promoted_slots"] = merged["slots"]
    rev = int(raw.get("state_rev", raw.get("revision", 0)) or 0)
    ev_p = root / ".rds" / "events.jsonl"
    if ev_p.is_file():
        evs = fs.read_jsonl(ev_p)
        if evs:
            tail = evs[-1]
            ev_rev = int(tail.get("new_revision") or (int(tail.get("expected_revision") or 0) + 1) or 0)
            if ev_rev > rev:
                rev = ev_rev
                merged["event_head_sha256"] = tail.get("event_sha256")
    merged["state_rev"] = rev
    merged["revision"] = rev
    if not str(merged.get("domain_slug") or "").strip():
        merged["domain_slug"] = workspace.infer_domain_slug(root)
    return merged


def _save_state_locked(root: Path, st: dict[str, Any], *, bump_rev: bool = True) -> dict[str, Any]:
    if not str(st.get("profile") or "").strip() and str(st.get("mode") or "") in VALID_PROFILES:
        st["profile"] = str(st["mode"])
    errs = validate_state(st)
    if errs:
        raise ValueError("INVALID_RDS_STATE: " + "; ".join(errs))
    rev = int(st.get("state_rev", st.get("revision", 0)) or 0) + (1 if bump_rev else 0)
    st["state_rev"] = rev
    st["revision"] = rev
    st["promoted_slots"] = st["slots"]
    st["updated_at"] = fs.utc_now()
    fs.atomic_write_json(state_path(root), st, indent=2, fsync=True)
    return st


def save_state(
    target: Path | None,
    st: dict[str, Any],
    *,
    expected_revision: int | None = None,
    capability: CapabilityToken | None = None,
) -> dict[str, Any]:
    """Validate, enforce CAS & broker authority on existing state, and atomically persist `.rds/state.json`."""
    root = workspace.find_project_root(target)
    sp = state_path(root)
    with fs.program_lock(sp):
        payload = dict(st)
        if sp.is_file():
            prev = load_state(root)
            cur_rev = int(prev.get("state_rev") or 0)
            if expected_revision is not None and int(expected_revision) != cur_rev:
                raise ValueError(f"CAS_MISMATCH:{expected_revision}!={cur_rev}")
            prev_tid = str((prev.get("active_main_track") or {}).get("track_id") or "")
            next_tid = str((payload.get("active_main_track") or {}).get("track_id") or "")
            pid = prev.get("project_id")
            if prev_tid and next_tid != prev_tid:
                if not check_authority(capability, "HumanIntent", "originate", project_id=pid)[0]:
                    raise PermissionError("TRACK_SWITCH_REQUIRES_HUMAN_INTENT")
            if _normalize_slots(prev.get("slots")) != _normalize_slots(payload.get("slots")):
                if not any(check_authority(capability, k, op, project_id=pid)[0] for k, op in (("Slot", "transition"), ("Snapshot", "materialize"))):
                    raise PermissionError("SLOT_MUTATION_REQUIRES_BROKER_AUTHORIZATION")
            if list(prev.get("evidence_refs") or []) != list(payload.get("evidence_refs") or []):
                if not any(check_authority(capability, k, op, project_id=pid)[0] for k, op in (("Evidence", "issue"), ("Snapshot", "materialize"))):
                    raise PermissionError("EVIDENCE_MUTATION_REQUIRES_BROKER_AUTHORIZATION")
            payload["state_rev"] = cur_rev
            payload["revision"] = cur_rev
        elif expected_revision is not None and int(expected_revision) != 0:
            raise ValueError(f"CAS_MISMATCH:{expected_revision}!=0")
        return _save_state_locked(root, payload, bump_rev=True)


def register_anonymous_probe(
    target: Path | None,
    *,
    run_id: str,
    parent_id: str | None = None,
    config_diff: str | dict[str, Any],
    human_delta_phrase: str = "",
    metric_delta: str = "",
    receipt_ref: str = "",
    round_id: int | None = None,
    human_name: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record a default-anonymous fast probe (forbidding `human_name`/`display_name`)."""
    if human_name is not None or (isinstance(extra, dict) and ("human_name" in extra or extra.get("display_name") not in (None, ""))):
        raise ValueError("ANONYMOUS_PROBE_FORBIDS_HUMAN_NAME: probes stay anonymous until promoted")
    rid = str(run_id or "").strip()
    if not rid:
        raise ValueError("run_id must be non-empty")
    root = workspace.find_project_root(target)
    sp = state_path(root)
    with fs.program_lock(sp):
        st = load_state(root)
        cur_round = int(round_id if round_id is not None else (st["active_main_track"].get("round_id") or 1))
        probes = [p for p in st["anonymous_probes"] if isinstance(p, dict) and p.get("run_id") != rid]
        ephemeral = f"#{sum(1 for p in probes if p.get('round_id') == cur_round) + 1}"
        rec: dict[str, Any] = {
            "run_id": rid, "ephemeral_tag": ephemeral, "round_id": cur_round,
            "parent_id": parent_id or ((st["slots"].get("champion") or {}).get("machine_id")),
            "config_diff": config_diff,
            "human_delta_phrase": str(human_delta_phrase or (config_diff if isinstance(config_diff, str) else "")).strip()[:120],
            "metric_delta": str(metric_delta or "").strip()[:120],
            "receipt_ref": str(receipt_ref or "").strip(),
            "status": "evaluated" if metric_delta else "recorded",
        }
        probes.append(rec)
        st["anonymous_probes"] = probes[-32:]
        _save_state_locked(root, st)
        return rec


record_anonymous_probe = register_anonymous_probe


def promote_slot(
    target: Path | None,
    *,
    tier: Literal["champion", "baseline", "challenger"],
    machine_id: str,
    human_name: str,
    evidence_ref: str,
    promotion_receipt: str = "",
    aliases: list[str] | tuple[str, ...] = (),
    run_id: str = "",
) -> dict[str, Any]:
    """Promote a verified candidate into one of the `<=4` active slots with atomic auto-eviction."""
    t = str(tier or "").strip().lower()
    if t not in _SLOT_SYMBOLS:
        raise ValueError(f"invalid slot tier {tier!r} (expected champion|baseline|challenger)")
    mid = str(machine_id or "").strip()
    hname = " ".join(str(human_name or "").split()).strip()
    eref = str(evidence_ref or "").strip()
    if not mid or not hname or not eref:
        raise ValueError("machine_id, human_name, and evidence_ref are required for promotion")
    if _RAW_SLUG_RE.match(hname) or _VERSION_CHAIN_RE.match(hname):
        raise ValueError(f"PROMOTION_NAME_REJECTED: {hname!r} looks like a raw script slug or version chain")

    root = workspace.find_project_root(target)
    sp = state_path(root)
    archive_path = root / ".rds" / "archive" / "slots_history.jsonl"
    now = fs.utc_now()
    entry: dict[str, Any] = {
        "slot": _SLOT_SYMBOLS[t], "tier": t, "machine_id": mid, "variant_id": mid,
        "human_name": hname, "public_name": hname,
        "aliases": [str(a).strip() for a in aliases if str(a).strip()],
        "run_id": str(run_id or mid), "evidence_ref": eref,
        "promotion_receipt": str(promotion_receipt or eref), "promoted_at": now,
    }
    with fs.program_lock(sp):
        st = load_state(root)
        slots = _normalize_slots(st.get("slots"))
        before_items: dict[str, dict[str, Any]] = {
            str(s["machine_id"]): dict(s)
            for s in (slots.get("champion"), slots.get("baseline"), *slots["challengers"])
            if isinstance(s, dict) and s.get("machine_id")
        }
        slots["challengers"] = [c for c in slots["challengers"] if c.get("machine_id") != mid]
        reason = "evicted_by_new_champion"
        if t == "champion":
            old_champ = slots.get("champion")
            if old_champ is not None and old_champ.get("machine_id") != mid:
                slots["baseline"] = {**old_champ, "slot": "☆", "tier": "baseline", "demoted_at": now}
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
        after_ids = {
            str(s["machine_id"])
            for s in (slots.get("champion"), slots.get("baseline"), *slots["challengers"])
            if isinstance(s, dict) and s.get("machine_id")
        }
        archived = [rec for bid, rec in before_items.items() if bid not in after_ids]
        for ev in archived:
            fs.append_jsonl(archive_path, {**ev, "archived_at": now, "reason": reason})
        st["slots"] = slots
        _save_state_locked(root, st)
        return {"ok": True, "promoted": entry, "archived_count": len(archived), "state_rev": st["state_rev"]}


def record_mechanism_tombstone(
    target: Path | None,
    *,
    mechanism_class: str,
    human_summary: str,
    evidence_refs: list[str] | tuple[str, ...],
    reopen_if: list[str] | tuple[str, ...] = (),
    conditions: list[str] | tuple[str, ...] = (),
    do_not_retry: bool = True,
    hypothesis: str = "",
    falsified_by: str = "",
    un_prune_trigger: str = "",
    tombstone_id: str = "",
) -> dict[str, Any]:
    """Fold a falsified branch into `.rds/state.json` keyed by mechanism class (`✗`), never run slug."""
    mc = str(mechanism_class or "").strip().lower()
    if not mc or _RAW_SLUG_RE.match(mc) and any(mc.startswith(p) for p in ("exp", "run", "job", "ckpt", "arm")):
        raise ValueError(f"TOMBSTONE_REQUIRES_MECHANISM_CLASS: {mechanism_class!r} looks like a raw run slug")
    root = workspace.find_project_root(target)
    sp = state_path(root)
    now = fs.utc_now()
    with fs.program_lock(sp):
        st = load_state(root)
        tombs = [t for t in st["tombstones"] if isinstance(t, dict)]
        existing = next((t for t in tombs if t.get("mechanism_class") == mc), None)
        ev_list = [str(e).strip() for e in evidence_refs if str(e).strip()]
        opt_fields = {
            "hypothesis": hypothesis, "falsified_by": falsified_by,
            "un_prune_trigger": un_prune_trigger, "id": tombstone_id,
        }
        if existing is not None:
            existing["human_summary"] = str(human_summary or existing.get("human_summary") or "").strip()
            existing["evidence_refs"] = sorted(set([*(existing.get("evidence_refs") or []), *ev_list]))
            if reopen_if:
                existing["reopen_if"] = list(reopen_if)
            for k, v in opt_fields.items():
                if v:
                    existing[k] = v
            existing["recorded_at"] = now
            rec = existing
        else:
            rec = {
                "slot": "✗", "mechanism_class": mc, "human_summary": str(human_summary or "").strip(),
                "conditions": list(conditions), "evidence_refs": ev_list, "reopen_if": list(reopen_if),
                "do_not_retry": bool(do_not_retry), "recorded_at": now,
            }
            for k, v in opt_fields.items():
                if v:
                    rec[k] = v
            tombs.append(rec)
        st["tombstones"] = tombs
        _save_state_locked(root, st)
        return rec


record_tombstone = record_mechanism_tombstone


def apply_intent(
    target: Path | None, *, action: IntentAction, title: str = "", objective: str = "",
    goal_ref: str = "", intent_ref: str = "", authorized: bool = False,
    capability: CapabilityToken | None = None, note: str = "",
) -> dict[str, Any]:
    """Apply 4-way anti-drift intent triage (`read-only-chat | refine-main | spawn-side-quest | explicit-switch`)."""
    del authorized
    act = str(action or "").strip().lower()
    if act not in INTENT_ACTIONS:
        raise ValueError(f"invalid intent action {action!r}")
    root = workspace.find_project_root(target)
    if act == "read-only-chat":
        st = load_state(root)
        return {"ok": True, "action": act, "mutated": False, "active_main_track": st["active_main_track"]}
    if act == "explicit-switch":
        cur_pid = str(load_state(root).get("project_id") or "")
        ok_cap, cap_reason = check_authority(capability, "HumanIntent", "originate", project_id=cur_pid)
        if not ok_cap:
            return {"ok": False, "action": act, "mutated": False, "error": "EXPLICIT_SWITCH_REQUIRES_VERIFIED_HUMAN_INTENT", "code": cap_reason}

    sp = state_path(root)
    now = fs.utc_now()
    txt = str(title or objective or "").strip()
    if not txt:
        raise ValueError(f"action={act!r} requires non-empty title/objective")
    with fs.program_lock(sp):
        st = load_state(root)
        if act == "explicit-switch":
            ok_locked, lock_reason = check_authority(capability, "HumanIntent", "originate", project_id=st.get("project_id"))
            if not ok_locked:
                return {"ok": False, "action": act, "mutated": False, "error": "EXPLICIT_SWITCH_REQUIRES_VERIFIED_HUMAN_INTENT", "code": lock_reason}
        if act == "refine-main":
            trk = dict(st["active_main_track"])
            trk["title"] = txt
            trk["objective"] = txt
            if goal_ref:
                trk["goal_ref"] = goal_ref
            trk["round_id"] = int(trk.get("round_id") or 1) + 1
            st["active_main_track"] = trk
        elif act == "spawn-side-quest":
            quests = [q for q in st["side_quests"] if isinstance(q, dict)]
            quests.append({
                "quest_id": f"sq_{len(quests) + 1:03d}", "parent_track_id": st["active_main_track"].get("track_id", ""),
                "title": txt, "objective": txt, "status": "parked", "triage": act,
                "origin_intent_ref": intent_ref, "note": note, "created_at": now,
            })
            st["side_quests"] = quests
        else:  # explicit-switch (verified)
            prev = dict(st["active_main_track"])
            quests = [q for q in st["side_quests"] if isinstance(q, dict)]
            quests.append({
                "quest_id": f"sq_{len(quests) + 1:03d}", "parent_track_id": prev.get("track_id", ""),
                "title": prev.get("title") or prev.get("objective") or "paused track",
                "objective": prev.get("objective") or prev.get("title") or "",
                "status": "paused", "triage": "explicit-switch", "origin_intent_ref": intent_ref, "created_at": now,
            })
            st["side_quests"] = quests
            st["active_main_track"] = {
                "track_id": f"trk_{uuid_hex(8)}", "title": txt, "objective": txt,
                "goal_ref": goal_ref or prev.get("goal_ref", ""), "success_criterion": note,
                "round_id": 1, "started_at": now, "intent_ref": intent_ref,
            }
        _save_state_locked(root, st)
        return {"ok": True, "action": act, "mutated": True, "state_rev": st["state_rev"], "active_main_track": st["active_main_track"]}


def close_round(target: Path | None, *, round_id: int | None = None) -> dict[str, Any]:
    """Archive expired round anonymous probes to `.rds/archive/probes_history.jsonl`."""
    root = workspace.find_project_root(target)
    sp = state_path(root)
    arch = root / ".rds" / "archive" / "probes_history.jsonl"
    with fs.program_lock(sp):
        st = load_state(root)
        cutoff = int(round_id if round_id is not None else (st["active_main_track"].get("round_id") or 1))
        kept, archived = [], []
        for pr in st["anonymous_probes"]:
            if isinstance(pr, dict) and int(pr.get("round_id") or 0) <= cutoff:
                fs.append_jsonl(arch, {**pr, "archived_at": fs.utc_now()})
                archived.append(pr)
            else:
                kept.append(pr)
        st["anonymous_probes"] = kept
        st["active_main_track"]["round_id"] = cutoff + 1
        _save_state_locked(root, st)
        return {"ok": True, "closed_round": cutoff, "archived": len(archived), "remaining": len(kept)}


def project_entity_label(st: dict[str, Any], ref_id: str, *, include_symbol: bool = True) -> str | None:
    """Resolve a `machine_id`, alias, or probe `run_id` into its human-readable slot or relative delta label."""
    needle = str(ref_id or "").strip()
    if not needle:
        return None
    slots = _normalize_slots(st.get("slots"))
    for item in (slots.get("champion"), slots.get("baseline"), *slots.get("challengers", [])):
        if not isinstance(item, dict):
            continue
        aliases = {str(a).lower() for a in (item.get("aliases") or [])}
        if needle == item.get("machine_id") or needle.lower() in aliases or needle == item.get("run_id"):
            sym = item.get("slot") or ""
            hn = str(item.get("human_name") or item.get("public_name") or needle)
            return f"{sym} {hn}".strip() if include_symbol else hn
    champ_name = str((slots.get("champion") or {}).get("human_name") or "mainline")
    for pr in (st.get("anonymous_probes") or []):
        if isinstance(pr, dict) and pr.get("run_id") == needle:
            diff = str(pr.get("human_delta_phrase") or pr.get("config_diff") or "probe")
            return f"★ {champ_name} + {diff}" if include_symbol else f"{champ_name} + {diff}"
    return None


def render_active_glossary(st: dict[str, Any], *, max_tombstones: int = 2) -> list[str]:
    """Render compact <=4-slot active entity glossary lines for SessionStart wake and `rds status`."""
    slots = _normalize_slots(st.get("slots"))
    lines: list[str] = []
    for item in (slots.get("champion"), slots.get("baseline"), *slots.get("challengers", [])):
        if isinstance(item, dict):
            lines.append(f"{item.get('slot', '')} {item.get('human_name')} (= {item.get('machine_id')})")
    probes = [p for p in (st.get("anonymous_probes") or []) if isinstance(p, dict)]
    if probes:
        latest = probes[-1]
        rd = latest.get("round_id", 1)
        lines.append(
            f"Round {rd} anonymous probes: {len(probes)} "
            f"(latest: ★ + {latest.get('human_delta_phrase', '')}"
            + (f" -> {latest['metric_delta']}" if latest.get("metric_delta") else "")
            + ")"
        )
    for tb in [t for t in (st.get("tombstones") or []) if isinstance(t, dict)][:max_tombstones]:
        refs = ", ".join((tb.get("evidence_refs") or [])[:2])
        lines.append(f"✗ {tb.get('mechanism_class')}: {tb.get('human_summary', '')[:90]}" + (f" [{refs}]" if refs else ""))
    return lines


# ---------------------------------------------------------------------------
# Lightweight parallel-session & file-scope lock board (`rds session`)
# ---------------------------------------------------------------------------

def _sessions_path(repo: Path) -> Path:
    return Path(repo).resolve() / ".rds" / "sessions.json"


def claim_session(
    repo: Path, session_id: str, *, scopes: list[str] | None = None,
    gpu: str = "", note: str = "", project: str = "", task: str = "", owner: str = "",
) -> dict[str, Any]:
    sp = _sessions_path(repo)
    with fs.program_lock(sp):
        data = fs.read_json_safe(sp) or {}
        want = {s.replace("\\", "/").strip("/") for s in (scopes or []) if s.strip()}
        conflicts: list[str] = []
        for sid, rec in data.items():
            if sid == session_id or not isinstance(rec, dict):
                continue
            overlap = sorted(want & {s.replace("\\", "/").strip("/") for s in (rec.get("scopes") or [])})
            if overlap:
                conflicts.append(f"{sid}: overlap on {overlap}")
            if gpu and rec.get("gpu") == gpu:
                conflicts.append(f"{sid}: GPU {gpu} already claimed")
        if conflicts:
            return {"ok": False, "session": session_id, "conflicts": conflicts}
        rec_out: dict[str, Any] = {
            "scopes": sorted(want), "gpu": gpu, "note": note,
            "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
        for k, v in (("project", project), ("task", task), ("owner", owner)):
            if v:
                rec_out[k] = v
        data[session_id] = rec_out
        fs.atomic_write_json(sp, data, indent=2)
        return {"ok": True, "session": session_id, "record": rec_out}


def release_session(repo: Path, session_id: str, *, cascade: bool = False) -> dict[str, Any]:
    sp = _sessions_path(repo)
    with fs.program_lock(sp):
        data = fs.read_json_safe(sp) or {}
        released_ids: list[str] = []
        if session_id in data:
            data.pop(session_id, None)
            released_ids.append(session_id)
        if cascade:
            prefix = f"{session_id}:"
            for cid in sorted(
                sid for sid, rec in data.items()
                if sid.startswith(prefix) or (isinstance(rec, dict) and rec.get("owner") == session_id)
            ):
                data.pop(cid, None)
                released_ids.append(cid)
        fs.atomic_write_json(sp, data, indent=2)
        return {"ok": True, "session": session_id, "released": bool(released_ids), "released_ids": released_ids}


def list_sessions(repo: Path) -> list[dict[str, Any]]:
    data = fs.read_json_safe(_sessions_path(repo)) or {}
    return [{"session": sid, **rec} for sid, rec in sorted(data.items()) if isinstance(rec, dict)]


claim = claim_session
release = release_session


def main_session(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds session", description="Lightweight parallel session & GPU scope board.")
    ap.add_argument("--repo", type=Path, default=Path("."))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_c = sub.add_parser("claim")
    p_c.add_argument("session_id")
    for flag in ("--project", "--task", "--owner", "--gpu", "--note"):
        p_c.add_argument(flag, default="")
    p_c.add_argument("--scope", action="append", default=[])
    p_r = sub.add_parser("release")
    p_r.add_argument("session_id")
    p_r.add_argument("--cascade", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "list":
        res: dict[str, Any] = {"ok": True, "sessions": list_sessions(args.repo)}
    elif args.cmd == "claim":
        res = claim_session(
            args.repo, args.session_id, scopes=args.scope, gpu=args.gpu, note=args.note,
            project=args.project, task=args.task, owner=args.owner,
        )
    else:
        res = release_session(args.repo, args.session_id, cascade=bool(args.cascade))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


main = main_session

