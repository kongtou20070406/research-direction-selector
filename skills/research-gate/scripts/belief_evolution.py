"""Non-destructive typed belief evolution and 4-column anti-fossilization handoff verifier."""

from __future__ import annotations

import argparse, contextlib, ctypes, datetime as dt, difflib, hashlib, json, os, posixpath, re, secrets, socket, stat, sys, tempfile, time
from pathlib import Path

sys.dont_write_bytecode = True

VALID_RELATIONS = ("replaces", "supplements", "confirms", "challenges")
EVIDENCE_REQUIRED_RELATIONS = ("replaces", "confirms", "challenges")
HANDOFF_COLUMNS = ("verified_facts", "agent_inferences", "open_conflicts", "unverified_criteria")
LEGACY_STATUS_MAP = {"proved": "confirmed", "done": "confirmed", "pass": "confirmed", "supported": "confirmed", "partial": "unproven", "fail": "falsified", "refuted": "falsified", "parked": "retired"}
_HOST = socket.gethostname()
_EXT_PAT = "json|jsonl|md|txt|csv|tsv|py|tex|pdf|log|yaml|yml|toml|ini|cfg|sh|ps1|pt|pth|ckpt|npz|npy|png|svg|html|xml|cpp|hpp|cu|rs|js|ts|mjs|lean|sha256"
_PSEG = r"[^\s<>()\[\]'\x22`,;:!?|（），。；：！？”“‘’/\\]"
_FSEG = r"[^\s<>()\[\]'\x22`,;:!?|（），。；：！？”“‘’/\\.]"
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_URL_RE = re.compile(r"https?://[^\s<>()\[\]'\x22`,;]+", re.I)
_FILE_URI_RE = re.compile(r"file:///([^\s<>()\[\]'\x22`,;]+)", re.I)
_ARXIV_URL_RE = re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5}(?:v\d+)?)(?:\.pdf)?", re.I)
_REF_PATTERNS = (
    (re.compile(r"\b(arxiv):(\d{4}\.\d{4,5}(?:v\d+)?)\b", re.I), "arxiv", False),
    (re.compile(r"\b(doi):(10\.\d{4,9}/[^\s<>()\[\]'\x22`,;]+)", re.I), "doi", False),
    (re.compile(r"\b(sha256|commit|git)[:=] ?([0-9a-f]{7,64})\b", re.I), "id", False),
    (re.compile(r"\b(run_id)[:=] ?([A-Za-z0-9][A-Za-z0-9._/@-]*)\b", re.I), "id", True),
    (re.compile(r"\b(obelisk|session|uuid|run):([A-Za-z0-9][A-Za-z0-9._/@:-]*)\b", re.I), "ref", True),
)
_BARE_UUID_RE = re.compile(r"\b([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b", re.I)
_FILE_PTR_RE = re.compile(
    rf"(?<![\w./\\-])(?:(?:[A-Za-z]:[\\/]|(?:\.\.?[\\/])+|/|{_PSEG}+[\\/])(?:{_PSEG}+[\\/])*{_FSEG}+(?:\.{_FSEG}+)*\.(?:{_EXT_PAT})"
    rf"|{_FSEG}+(?:\.{_FSEG}+)*\.(?:{_EXT_PAT}))(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)?(?![\w/-]|\.\w)",
    re.I,
)
_LINE_SUFFIX_RE = re.compile(r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)$", re.I)
_LOCKED_RE = re.compile(r"\bLOCKED(?:\s+DESIGN)?\b|已锁定|锁定设计|锁死设计", re.I)
_NEG_OP_RE = re.compile(r"\b(?:not|no|never|cannot|can't|won't|wouldn't|shouldn't|couldn't|doesn't|don't|didn't|isn't|aren't|wasn't|weren't|without)\b|没有|不能|不会|并不|并非|并未|不|未|非|无", re.I)
_NEG_PRED_RE = re.compile(r"\b(?:fails?|failed|failing|false|refuted|falsified)\b|失败|证伪", re.I)
_PLACEHOLDER_ITEM_RE = re.compile(r"^(?:none|n/a|null|tbd|\(none\)|无|暂无|—|-|\s)*$", re.I)
_PLACEHOLDER_VALS = frozenset({"none", "null", "n/a", "tbd", "todo", "unknown", "missing", "pending"})
_STOPWORDS = frozenset("the a an is are was were be been being of in on to for with by at from that this it as and or see per via ref confirmed verified locked design".split())
_HEADING_ALIASES = (
    ("verified_facts", ("verified facts", "已验证事实")),
    ("agent_inferences", ("agent inferences", "unverified inferences", "未验证推断", "agent 推断", "agent推断")),
    ("open_conflicts", ("open conflicts", "未解冲突", "未解决冲突")),
    ("unverified_criteria", ("unverified acceptance criteria", "unverified criteria", "未验证验收标准", "未验标准")),
)
_JSON_KEY_ALIASES = {
    "verified_facts": ("verified_facts",), "agent_inferences": ("agent_inferences", "unverified_inferences"),
    "open_conflicts": ("open_conflicts",), "unverified_criteria": ("unverified_criteria", "unverified_acceptance_criteria"),
}


class _LockConflictError(RuntimeError):
    pass


def _norm_status(raw: object) -> str:
    st = str(raw or "open").strip().lower()
    return LEGACY_STATUS_MAP.get(st, st)


def _truthy(val: object) -> bool:
    return bool(val) if isinstance(val, (bool, int, float)) else str(val or "").strip().lower() not in ("", "0", "false", "no", "none", "null")


def _is_degraded(obj: dict) -> bool:
    return _truthy(obj.get("degraded_fallback")) or bool(str(obj.get("degraded_from") or "").strip())


def _is_reparse_or_symlink(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or (os.name == "nt" and bool(getattr(st, "st_file_attributes", 0) & 0x400))


def _pid_alive(pid: int) -> bool:
    if pid <= 0: return False
    if os.name == "nt":
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes, k32.OpenProcess.restype = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32], ctypes.c_void_p
        k32.GetExitCodeProcess.argtypes, k32.GetExitCodeProcess.restype = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)], ctypes.c_int
        k32.CloseHandle.argtypes, k32.CloseHandle.restype = [ctypes.c_void_p], ctypes.c_int
        h = k32.OpenProcess(0x1000, 0, int(pid))
        if not h: return ctypes.get_last_error() == 5
        try:
            code = ctypes.c_uint32(0)
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
        finally: k32.CloseHandle(h)
    try: os.kill(pid, 0); return True
    except ProcessLookupError: return False
    except PermissionError: return True


def _try_recover_stale_lock(lock_path: Path, stale_sec: float) -> bool:
    try:
        st1 = os.lstat(lock_path)
        if _is_reparse_or_symlink(st1) or not stat.S_ISREG(st1.st_mode) or st1.st_size > 4096: return False
        raw = lock_path.read_bytes()
    except OSError: return False
    age = time.time() - st1.st_mtime
    try: info = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError): info = None
    if not isinstance(info, dict):
        if age <= max(stale_sec, 30.0): return False
    else:
        h_pid, h_host = info.get("pid"), str(info.get("host") or "")
        if h_host != _HOST or not isinstance(h_pid, int) or _pid_alive(h_pid) or age <= stale_sec: return False
    try:
        st2 = os.lstat(lock_path)
        if (st2.st_dev, st2.st_ino) != (st1.st_dev, st1.st_ino) or lock_path.read_bytes() != raw: return False
        os.unlink(lock_path)
        return True
    except OSError: return False


@contextlib.contextmanager
def _program_lock(path: Path, *, stale_sec: float = 30.0, wait_sec: float = 1.5):
    lock_path = path.with_name(f".{path.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    blob = (json.dumps({"pid": os.getpid(), "host": _HOST, "ts": time.time(), "token": secrets.token_hex(12)}) + "\n").encode("utf-8")
    deadline = time.monotonic() + max(0.0, float(wait_sec))
    my_id: tuple[int, int] | None = None
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    while True:
        try:
            fd = os.open(str(lock_path), flags, 0o600)
            try:
                os.write(fd, blob); os.fsync(fd)
                fst = os.fstat(fd)
                my_id = (fst.st_dev, fst.st_ino)
            finally: os.close(fd)
            break
        except FileExistsError:
            if _try_recover_stale_lock(lock_path, stale_sec): continue
            if time.monotonic() >= deadline:
                raise _LockConflictError(f"concurrent writer lock conflict on {lock_path}")
            time.sleep(0.015)
    try: yield
    finally:
        if my_id is not None:
            try:
                cur_st = os.lstat(lock_path)
                if (cur_st.st_dev, cur_st.st_ino) == my_id and lock_path.read_bytes() == blob:
                    os.unlink(lock_path)
            except OSError: pass


def _safe_read_json(path: Path, *, max_bytes: int = 2 * 1024 * 1024) -> dict | None:
    try:
        st = os.lstat(path)
        if _is_reparse_or_symlink(st) or not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes: return None
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError, RecursionError): return None


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(blob); fh.flush(); os.fsync(fh.fileno())
        for attempt in range(4):
            try: os.replace(tmp_path, path); return
            except PermissionError:
                if attempt == 3: raise
                time.sleep(0.02 * (attempt + 1))
    except BaseException:
        tmp_path.unlink(missing_ok=True); raise


def _canonical_program_path(path: Path) -> tuple[Path | None, str]:
    try:
        st = os.lstat(path)
        if _is_reparse_or_symlink(st) or not stat.S_ISREG(st.st_mode): return None, f"program.json must be regular non-symlink: {path}"
        if st.st_nlink > 1: return None, f"program.json hardlink alias rejected (st_nlink={st.st_nlink}): {path}"
        canon = path.parent.resolve(strict=True) / path.name
        cst = os.lstat(canon)
        if _is_reparse_or_symlink(cst) or not stat.S_ISREG(cst.st_mode) or cst.st_nlink > 1 or (cst.st_dev, cst.st_ino) != (st.st_dev, st.st_ino):
            return None, f"canonical program.json invalid or aliased: {canon}"
        return canon, ""
    except OSError as exc:
        return None, f"invalid or unreadable program.json: {path} ({exc})"


def _validate_local_file(raw_file_path: str, eff_root: Path) -> tuple[bool, str]:
    """Verify local file pointer is an existing regular non-symlink file strictly inside eff_root via single fstat."""
    try:
        fp = Path(raw_file_path)
        if ".." in fp.parts: return False, "path_traversal"
        cand = fp if fp.is_absolute() else (eff_root / fp)
        if not fp.is_absolute():
            cur = eff_root
            for part in fp.parts:
                if part in ("", "."): continue
                cur = cur / part
                if _is_reparse_or_symlink(os.lstat(cur)): return False, "symlink_or_reparse"
        lst = os.lstat(cand)
        if _is_reparse_or_symlink(lst) or not stat.S_ISREG(lst.st_mode): return False, "non_regular_or_symlink"
        res = cand.resolve(strict=True)
        res.relative_to(eff_root)
        if fp.is_absolute():
            cur = cand.parent
            while cur != cur.parent:
                if _is_reparse_or_symlink(os.lstat(cur)): return False, "symlink_or_reparse"
                if os.path.samefile(cur, eff_root): break
                cur = cur.parent
        fd = os.open(str(cand), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        try: fst, lst2 = os.fstat(fd), os.lstat(cand)
        finally: os.close(fd)
        if _is_reparse_or_symlink(lst2) or not stat.S_ISREG(fst.st_mode): return False, "non_regular_or_symlink"
        if (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino) or (lst2.st_dev, lst2.st_ino) != (lst.st_dev, lst.st_ino):
            return False, "toctou_identity_mismatch"
        return True, (f"inode:{fst.st_dev}:{fst.st_ino}" if fst.st_ino else f"file:{res.as_posix().lower()}")
    except (OSError, ValueError):
        return False, "missing_or_outside_root"


def _norm_file_source(raw_path: str) -> str:
    clean = _LINE_SUFFIX_RE.sub("", raw_path.strip()).replace("\\", "/")
    if len(clean) >= 2 and clean[1] == ":":
        return f"file:{clean[:2].lower()}{posixpath.normpath(clean[2:])}".lower()
    normed = posixpath.normpath(clean)
    return f"file:{normed[2:] if normed.startswith('./') else normed}".lower()


def _extract_evidence_pointers(text: str, *, _allow_md_links: bool = True) -> list[dict]:
    """Extract objective raw evidence pointers (URLs, prefixed IDs, UUIDs, local file paths)."""
    if not text: return []
    work, found = list(text), []
    def _take(s: int, e: int, rec: dict | None = None) -> None:
        if rec is not None: found.append(rec)
        work[s:e] = [" "] * (e - s)

    if _allow_md_links:
        for m in _MD_LINK_RE.finditer("".join(work)):
            inner = _extract_evidence_pointers(m.group(2), _allow_md_links=False)
            if inner: found.extend(inner); _take(m.start(), m.end())
    for m in _FILE_URI_RE.finditer("".join(work)):
        raw, rel = m.group(0).rstrip(".,;:!?)]}"), m.group(1).rstrip(".,;:!?)]}")
        rel = ("/" + rel) if not (len(rel) >= 2 and rel[1] == ":") and not rel.startswith("/") else rel
        _take(m.start(), m.end(), {"raw": raw, "kind": "file", "norm": _norm_file_source(rel), "file_path": _LINE_SUFFIX_RE.sub("", rel)})
    for m in _URL_RE.finditer("".join(work)):
        raw = m.group(0).rstrip(".,;:!?)]}")
        ax = _ARXIV_URL_RE.search(raw)
        norm = f"arxiv:{ax.group(1).lower()}" if ax else f"url:{raw.split('#', 1)[0].rstrip('/').lower()}"
        _take(m.start(), m.end(), {"raw": raw, "kind": "arxiv" if ax else "url", "norm": norm, "file_path": None})
    for pat, kind, check_ph in _REF_PATTERNS:
        for m in pat.finditer("".join(work)):
            scheme = "run_id" if m.group(1).lower() == "run" else m.group(1).lower()
            val = m.group(2).rstrip(".,;:!?)]}")
            rec = {"raw": m.group(0).rstrip(".,;:!?)]}"), "kind": kind, "norm": f"{scheme}:{val.lower()}", "file_path": None} if (not check_ph or (val.lower() not in _PLACEHOLDER_VALS and len(val) >= 2)) else None
            _take(m.start(), m.end(), rec)
    for m in _BARE_UUID_RE.finditer("".join(work)): _take(m.start(), m.end(), {"raw": m.group(0), "kind": "uuid", "norm": f"uuid:{m.group(1).lower()}", "file_path": None})
    for m in _FILE_PTR_RE.finditer("".join(work)): _take(m.start(), m.end(), {"raw": m.group(0), "kind": "file", "norm": _norm_file_source(m.group(0)), "file_path": _LINE_SUFFIX_RE.sub("", m.group(0))})
    return found


def _verify_falsification_receipt(receipt: Path | str | None, tid: str, eff_root: Path) -> tuple[bool, str]:
    if receipt is None: return False, ""
    rpath = Path(receipt)
    robj = _safe_read_json(rpath, max_bytes=256 * 1024)
    if robj is None: return False, f"unreadable receipt: {receipt}"
    if robj.get("ok") is not True or _norm_status(robj.get("status")) != "falsified":
        return False, f"receipt status={robj.get('status')!r}, not verified falsified"
    if _is_degraded(robj) or _truthy(robj.get("unmatched_stabilizers")):
        return False, "receipt is degraded or has unmatched_stabilizers"
    p_val, t_val = str(robj.get("proposition") or "").strip(), str(robj.get("target_id") or "").strip()
    if p_val and t_val and p_val != t_val: return False, f"conflicting receipt targets {p_val!r} != {t_val!r}"
    bound = p_val or t_val
    if not bound:
        sp_raw = str(robj.get("run_spec") or "").strip()
        cand_specs = ([Path(sp_raw)] if Path(sp_raw).is_absolute() else [rpath.parent / sp_raw, eff_root / sp_raw]) if sp_raw else [rpath.parent / "run_spec.sealed.json"]
        for cand in cand_specs:
            sp = (cand / "run_spec.sealed.json") if cand.is_dir() else cand
            sha_p = sp.with_name(sp.name + ".sha256")
            try:
                sp_st, sh_st = os.lstat(sp), os.lstat(sha_p)
                if _is_reparse_or_symlink(sp_st) or _is_reparse_or_symlink(sh_st) or not stat.S_ISREG(sp_st.st_mode) or not stat.S_ISREG(sh_st.st_mode): continue
                blob_txt = sp.read_text(encoding="utf-8")
                if hashlib.sha256(blob_txt.encode("utf-8")).hexdigest() != sha_p.read_text(encoding="utf-8").strip(): continue
                sobj = json.loads(blob_txt)
                if isinstance(sobj, dict) and str(sobj.get("proposition") or "").strip():
                    bound = str(sobj["proposition"]).strip(); break
            except (OSError, ValueError): continue
    if not bound: return False, "receipt unbound (missing proposition/target_id)"
    if bound != tid: return False, f"receipt target {bound!r} != {tid!r}"
    return True, ""


def evolve_proposition(
    program_path: Path | str, from_id: str, to_id: str, relation: str, *,
    evidence: list[str] | tuple[str, ...] | str | None = None, degraded: bool = False,
    unmatched_stabilizers: bool = False, falsification_receipt: Path | str | None = None,
    verified_falsification: bool = False, note: str = "", root: Path | str | None = None,
) -> dict:
    """Append a typed non-destructive belief edge to program.json with locking & anti-poisoning downgrade."""
    path = Path(program_path)
    req_rel = str(relation or "").strip().lower()
    if req_rel not in VALID_RELATIONS:
        return {"ok": False, "code": "INVALID_RELATION", "errors": [f"invalid relation {relation!r}"]}
    fid, tid = str(from_id or "").strip(), str(to_id or "").strip()
    if not fid or not tid or fid == tid:
        code = "SELF_EDGE_NOT_ALLOWED" if fid and fid == tid else "INVALID_PROPOSITION_ID"
        return {"ok": False, "code": code, "errors": [f"invalid endpoints: from_id={fid!r}, to_id={tid!r}"]}
    raw_ev = [str(e).strip() for e in ([evidence] if isinstance(evidence, str) else list(evidence or [])) if str(e or "").strip()]
    all_ptrs = [ptr for item in raw_ev for ptr in _extract_evidence_pointers(item)]
    syntax_keys = {ptr["norm"] for ptr in all_ptrs}
    if req_rel in EVIDENCE_REQUIRED_RELATIONS and not syntax_keys:
        return {"ok": False, "code": "MISSING_EVIDENCE_POINTER", "errors": [f"relation={req_rel!r} requires a raw evidence pointer"]}
    canon_path, canon_err = _canonical_program_path(path)
    if canon_path is None:
        return {"ok": False, "code": "INVALID_PROGRAM", "errors": [canon_err]}
    eff_root = (Path(root) if root is not None else canon_path.parent).expanduser().resolve()

    try:
        with _program_lock(canon_path):
            canon_chk, canon_chk_err = _canonical_program_path(canon_path)
            if canon_chk is None:
                return {"ok": False, "code": "INVALID_PROGRAM", "errors": [canon_chk_err]}
            prog = _safe_read_json(canon_chk)
            if prog is None or not isinstance(prog.get("propositions"), list) or ("belief_edges" in prog and not isinstance(prog["belief_edges"], list)):
                return {"ok": False, "code": "INVALID_PROGRAM", "errors": [f"invalid or unreadable program.json: {canon_chk}"]}
            by_id = {str(p.get("id") or "").strip(): p for p in prog["propositions"] if isinstance(p, dict) and str(p.get("id") or "").strip()}
            if fid not in by_id: return {"ok": False, "code": "UNKNOWN_SOURCE_PROPOSITION", "errors": [f"source proposition not found: {fid}"]}
            if tid not in by_id: return {"ok": False, "code": "UNKNOWN_TARGET_PROPOSITION", "errors": [f"target proposition not found: {tid}"]}

            from_prop, to_prop = by_id[fid], by_id[tid]
            eff_degraded, eff_unmatched = bool(degraded or _is_degraded(from_prop)), bool(unmatched_stabilizers)
            is_confirmed_replace = req_rel == "replaces" and _norm_status(to_prop.get("status")) == "confirmed"
            if is_confirmed_replace:
                source_keys: set[str] = set()
                for ptr in all_ptrs:
                    if ptr["file_path"]:
                        ok_f, key = _validate_local_file(ptr["file_path"], eff_root)
                        if ok_f: source_keys.add(key)
                    else: source_keys.add(ptr["norm"])
            else:
                source_keys = syntax_keys

            receipt_ok, receipt_err = _verify_falsification_receipt(falsification_receipt, tid, eff_root)
            eff_rel, downgraded, reasons = req_rel, False, []
            if is_confirmed_replace:
                if eff_degraded: reasons.append("degraded_run")
                if eff_unmatched: reasons.append("unmatched_stabilizers")
                if len(source_keys) < 2 and not (verified_falsification or receipt_ok):
                    reasons.append(f"evidence_sources<2_without_verified_falsification ({receipt_err})" if receipt_err else "evidence_sources<2_without_verified_falsification")
                if reasons: eff_rel, downgraded = "challenges", True

            now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            edges: list[dict] = prog.setdefault("belief_edges", [])
            existing_ids = {str(e.get("id") or "") for e in edges if isinstance(e, dict)}
            seq = len(edges) + 1
            while f"BE-{seq:04d}" in existing_ids: seq += 1
            edge = {
                "id": f"BE-{seq:04d}", "from_id": fid, "to_id": tid, "relation": eff_rel, "requested_relation": req_rel,
                "downgraded": downgraded, "downgrade_reason": "; ".join(reasons), "evidence": raw_ev,
                "evidence_sources": len(source_keys), "degraded": eff_degraded, "unmatched_stabilizers": eff_unmatched,
                "note": str(note or "").strip(), "created_at": now_iso,
            }
            edges.append(edge)
            if eff_rel == "replaces": to_prop["superseded_by"], to_prop["superseded_at"] = fid, now_iso
            _atomic_write_json(canon_chk, prog)
            return {"ok": True, "program": str(canon_chk), "edge": edge, "downgraded": downgraded, "downgrade_reason": edge["downgrade_reason"], "superseded_target": eff_rel == "replaces"}
    except _LockConflictError as exc:
        return {"ok": False, "code": "LOCK_CONFLICT", "errors": [str(exc)]}


def _match_heading(raw_heading: str) -> str | None:
    s = re.sub(r"^\s*(?:column\s*\d+\s*[:.)-]?|\(?\d+\)?[.):、-]?\s*)", "", raw_heading.strip(), flags=re.I)
    low = re.sub(r"\s+", " ", re.sub(r"\s*[（(][^()（）]*[)）]\s*$", "", s).strip(" :：-—*").lower())
    return next((col for col, aliases in _HEADING_ALIASES if any(low == a or low.startswith(a + ":") or low.startswith(a + " ") for a in aliases)), None)


def _clean_item(raw: str) -> str:
    s = re.sub(r"\s+", " ", raw.strip())
    return "" if _PLACEHOLDER_ITEM_RE.match(s) else s


def parse_handoff(target: Path | str | dict) -> dict:
    """Parse a 4-column anti-fossilization handoff from a dict, JSON file/string, or Markdown file/string."""
    sections: dict[str, list[str]] = {k: [] for k in HANDOFF_COLUMNS}
    present, source = [], "<inline>"
    def _add(col: str | None, raw: str) -> None:
        c = _clean_item(raw)
        if col and c: sections[col].append(c)

    def _from_json(obj: dict) -> dict:
        for col, keys in _JSON_KEY_ALIASES.items():
            key = next((k for k in keys if k in obj), None)
            if key is None: continue
            present.append(col)
            val = obj[key]
            for entry in (val if isinstance(val, list) else ([val] if isinstance(val, str) else [])):
                if isinstance(entry, dict):
                    parts = [str(entry[f]).strip() for f in ("text", "statement", "claim", "fact", "summary", "item", "conflict", "criterion") if isinstance(entry.get(f), str) and entry[f].strip()]
                    for f in ("evidence", "pointers", "pointer", "source", "sources", "ref", "refs"):
                        ev = entry.get(f)
                        parts.extend([ev.strip()] if isinstance(ev, str) and ev.strip() else [str(x).strip() for x in (ev if isinstance(ev, list) else []) if str(x or "").strip()])
                    _add(col, " ".join(parts))
                elif entry is not None: _add(col, str(entry))
        return {**sections, "present_sections": present, "format": "json", "source": source}

    if isinstance(target, dict): return _from_json(target)
    if isinstance(target, Path) or ("\n" not in str(target) and not str(target).lstrip().startswith(("{", "#"))):
        p = Path(target); source, text = str(p), p.read_text(encoding="utf-8-sig")
        is_json = p.suffix.lower() == ".json" or text.lstrip().startswith("{")
    else:
        text, is_json = str(target), str(target).lstrip().startswith("{")
    if is_json:
        obj = json.loads(text)
        if not isinstance(obj, dict): raise ValueError("JSON handoff root must be an object")
        return _from_json(obj)

    cur, in_fence, table_cols = None, False, None
    for line in text.splitlines():
        st = line.strip()
        if st.startswith(("```", "~~~")): in_fence = not in_fence; continue
        if in_fence or not st or st.startswith("<!--") or re.fullmatch(r"[-*_]{3,}", st):
            table_cols = None if not in_fence else table_cols; continue
        hm = re.match(r"^#{1,6}\s+(.+?)\s*#*$", st) or re.match(r"^\*\*([^*]+?)\*\*\s*[:：]?\s*$", st)
        if hm:
            table_cols, cur = None, _match_heading(hm.group(1))
            if cur and cur not in present: present.append(cur)
            continue
        if st.startswith("|") and st.endswith("|"):
            cells = [c.strip() for c in st.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c or "---") for c in cells): continue
            mapped = [_match_heading(c) for c in cells]
            if sum(m is not None for m in mapped) >= 2:
                table_cols = mapped; present.extend(m for m in mapped if m and m not in present)
            elif table_cols:
                for col_name, cell in zip(table_cols, cells): _add(col_name, cell)
            elif cur: _add(cur, " — ".join(x for x in cells if x))
            continue
        table_cols = None
        if cur is None: continue
        bul = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(.*)$", line)
        if bul: _add(cur, bul.group(1))
        elif re.match(r"^\s{2,}\S", line) and sections[cur]: sections[cur][-1] = _clean_item(sections[cur][-1] + " " + st)
        else: _add(cur, st)
    return {**sections, "present_sections": present, "format": "markdown", "source": source}


def _claims_match(fact: str, prev_inference: str) -> bool:
    def _strip_ptrs(txt: str) -> str:
        s = re.sub(r"\(([^)\s]+)\)", lambda m: " " if _extract_evidence_pointers(m.group(1), _allow_md_links=False) else m.group(0), txt)
        for ptr in _extract_evidence_pointers(s):
            s = s.replace(ptr["raw"], " ")
        return s

    def _pol(s: str) -> tuple[int, int]:
        ops, preds = len(_NEG_OP_RE.findall(s)), len(_NEG_PRED_RE.findall(s))
        return ops % 2, (ops + preds) % 2

    sa, sb = _strip_ptrs(fact), _strip_ptrs(prev_inference)
    if _pol(sa) != _pol(sb): return False
    a = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", sa.lower()).strip())
    b = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", sb.lower()).strip())
    if not a or not b: return False
    if a == b: return True
    min_c = min(len(a), len(b))
    if (min_c >= 10 or min(len(re.findall(r"[\u4e00-\u9fff]", a)), len(re.findall(r"[\u4e00-\u9fff]", b))) >= 4) and (a in b or b in a): return True
    toks = [c if len(c) >= 3 else all_t for all_t in (set(re.findall(r"[a-z0-9]+", n)) | set(re.findall(r"[\u4e00-\u9fff]", n)) for n in (a, b)) for c in ({t for t in all_t if t not in _STOPWORDS},)]
    ta, tb = toks[0], toks[1]
    if ta and tb:
        inter = len(ta & tb)
        if (min(len(ta), len(tb)) >= 3 and inter / min(len(ta), len(tb)) >= 0.75) or (2 * inter) / (len(ta) + len(tb)) >= 0.75: return True
    return min_c >= 12 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.75


def check_handoff_fossilization(
    current: Path | str | dict, *, previous: Path | str | dict | None = None,
    root: Path | str | None = None, program_path: Path | str | None = None,
) -> dict:
    """Deterministically verify verified_facts grounding, file existence, and inference anti-fossilization."""
    def _fail(code: str, msg: str) -> dict:
        return {"ok": False, "defects": [{"code": code, "item": "", "message": msg}], "defect_codes": [code], "errors": [f"{code}: {msg}"], "advisories": [], "counts": {}, "sections": {}}
    try: cur = parse_handoff(current)
    except (OSError, ValueError) as exc: return _fail("INVALID_HANDOFF", str(exc))
    eff_root = Path(root).expanduser().resolve() if root is not None else None
    prev, prev_all_ptrs = None, set()
    if previous is not None:
        try: prev = parse_handoff(previous)
        except (OSError, ValueError) as exc: return _fail("INVALID_PREVIOUS_HANDOFF", str(exc))
        for col in HANDOFF_COLUMNS:
            for it in prev[col]:
                for p in _extract_evidence_pointers(it):
                    prev_all_ptrs.add(p["norm"])
                    if eff_root is not None and p["file_path"]:
                        ok_p, p_key = _validate_local_file(p["file_path"], eff_root)
                        if ok_p: prev_all_ptrs.add(p_key)

    defects: list[dict] = []
    def _defect(code: str, item: str, message: str, **extra: str) -> None:
        defects.append({"code": code, "item": item, "message": message, **extra})

    missing_cols = [c for c in HANDOFF_COLUMNS if c not in cur["present_sections"]]
    if missing_cols:
        _defect("MISSING_HANDOFF_SECTIONS", cur["source"], f"handoff missing required 4-column section(s): {', '.join(missing_cols)}")

    for item in cur["verified_facts"]:
        ptrs, is_locked, valid_norms = _extract_evidence_pointers(item), bool(_LOCKED_RE.search(item)), set()
        if not ptrs:
            _defect("UNGROUNDED_VERIFIED_FACT", item, f"verified_fact lacks raw evidence pointer: {item[:120]}")
            if is_locked: _defect("UNGROUNDED_LOCKED_CLAIM", item, f"LOCKED claim lacks raw evidence pointer: {item[:120]}")
        else:
            for ptr in ptrs:
                if eff_root is not None and ptr["file_path"]:
                    ok_f, key_or_reason = _validate_local_file(ptr["file_path"], eff_root)
                    if not ok_f:
                        _defect("DANGLING_EVIDENCE_POINTER", item, f"evidence file invalid ({key_or_reason}): {ptr['raw']}", pointer=ptr["raw"])
                    else:
                        valid_norms.add(key_or_reason)
                else:
                    valid_norms.add(ptr["norm"])
            if is_locked and not valid_norms: _defect("UNGROUNDED_LOCKED_CLAIM", item, f"LOCKED claim has no existing evidence pointer: {item[:120]}")
        if prev is not None:
            for prev_inf in prev["agent_inferences"]:
                if _claims_match(item, prev_inf):
                    if not (valid_norms - prev_all_ptrs): _defect("INFERENCE_FOSSILIZED", item, f"previous agent_inference promoted without new evidence: {item[:120]}", previous_inference=prev_inf)
                    break

    advisories = [f"OPEN_CONFLICT: {c}" for c in cur["open_conflicts"]]
    if program_path is not None:
        prog = _safe_read_json(Path(program_path))
        if prog is None: advisories.append(f"PROGRAM_UNREADABLE: cannot inspect belief_edges in {program_path}")
        else:
            edges = [e for e in (prog.get("belief_edges") or []) if isinstance(e, dict)]
            props = {str(p.get("id") or ""): p for p in (prog.get("propositions") or []) if isinstance(p, dict)}
            replaced = {(str(e.get("from_id") or ""), str(e.get("to_id") or "")) for e in edges if e.get("relation") == "replaces"}
            for e in edges:
                fid, tid = str(e.get("from_id") or ""), str(e.get("to_id") or "")
                if e.get("relation") == "challenges" and (fid, tid) not in replaced and str((props.get(tid) or {}).get("superseded_by") or "") != fid:
                    advisories.append(f"ACTIVE_CHALLENGE: {fid} challenges {tid} ({str(e.get('downgrade_reason') or e.get('note') or 'unresolved').strip()})")
    return {
        "ok": not defects, "defects": defects, "defect_codes": sorted({d["code"] for d in defects}),
        "errors": [f"{d['code']}: {d['message']}" for d in defects], "advisories": advisories,
        "counts": {k: len(cur[k]) for k in HANDOFF_COLUMNS}, "sections": {k: cur[k] for k in HANDOFF_COLUMNS},
    }


def render_handoff_template(
    *, verified_facts: list[str] | None = None, agent_inferences: list[str] | None = None,
    open_conflicts: list[str] | None = None, unverified_criteria: list[str] | None = None,
    next_step: str = "", as_json: bool = False,
) -> str:
    """Render a 4-column anti-fossilization handoff template (Markdown or JSON)."""
    payload = {"verified_facts": list(verified_facts or []), "agent_inferences": list(agent_inferences or []), "open_conflicts": list(open_conflicts or []), "unverified_criteria": list(unverified_criteria or [])}
    if as_json:
        if next_step.strip(): payload["next_step"] = next_step.strip()
        return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    out = ["# Session Handoff", ""]
    for title, key in (("Verified Facts", "verified_facts"), ("Agent Inferences", "agent_inferences"), ("Open Conflicts", "open_conflicts"), ("Unverified Criteria", "unverified_criteria")):
        out.extend([f"## {title}", *([f"- {it}" for it in payload[key]] or ["- (none)"]), ""])
    if next_step.strip(): out.extend(["## Exact Next Step", f"- {next_step.strip()}", ""])
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Non-destructive belief evolution & 4-column anti-fossilization handoff check.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_ev = sub.add_parser("evolve", help="Record a typed belief edge in program.json.")
    p_ev.add_argument("program_json", type=Path)
    for flag, kw in (("--from-id", {"required": True}), ("--to-id", {"required": True}), ("--relation", {"required": True, "choices": VALID_RELATIONS}), ("--evidence", {"action": "append", "default": []}), ("--degraded", {"action": "store_true"}), ("--unmatched-stabilizers", {"action": "store_true"}), ("--falsification-receipt", {"type": Path, "default": None}), ("--verified-falsification", {"action": "store_true"}), ("--root", {"type": Path, "default": None}), ("--note", {"default": ""}), ("--json", {"action": "store_true"})):
        p_ev.add_argument(flag, **kw)
    p_hc = sub.add_parser("handoff-check", help="Verify 4-column handoff pointers and anti-fossilization.")
    p_hc.add_argument("target", type=Path)
    for flag, kw in (("--prev", {"type": Path, "default": None}), ("--root", {"type": Path, "default": None}), ("--program", {"type": Path, "default": None}), ("--json", {"action": "store_true"})):
        p_hc.add_argument(flag, **kw)
    args = ap.parse_args(argv)
    res = evolve_proposition(args.program_json, args.from_id, args.to_id, args.relation, evidence=args.evidence, degraded=args.degraded, unmatched_stabilizers=args.unmatched_stabilizers, falsification_receipt=args.falsification_receipt, verified_falsification=args.verified_falsification, note=args.note, root=args.root) if args.cmd == "evolve" else check_handoff_fossilization(args.target, previous=args.prev, root=args.root, program_path=args.program)
    if args.json: print(json.dumps(res, ensure_ascii=False, indent=2))
    elif res.get("ok"):
        if args.cmd == "evolve":
            ed = res["edge"]
            suf = f" (downgraded: {ed['downgrade_reason']})" if ed["downgraded"] else ""
            print(f"OK {ed['id']}: {ed['from_id']} --{ed['relation']}--> {ed['to_id']} [sources={ed['evidence_sources']}]{suf}")
        else:
            c = res["counts"]
            print(f"OK handoff: facts={c['verified_facts']} inferences={c['agent_inferences']} conflicts={c['open_conflicts']} criteria={c['unverified_criteria']}")
            for adv in res.get("advisories") or []: print(f"ADVISORY {adv}")
    else:
        for err in res.get("errors") or [res.get("code") or "FAILED"]: print(f"ERROR {err}")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
