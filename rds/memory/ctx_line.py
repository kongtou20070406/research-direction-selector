"""Compact working-context codec (`rds.ctx_line.v1`; stdlib + `ctx_graph`/`ctx_labels`, `SCC=1`)."""
from __future__ import annotations
import hashlib, math, re, sys
from typing import Any, Sequence
sys.dont_write_bytecode = True
from rds.memory import ctx_graph as _cg, ctx_labels as _cl  # noqa: E402

CTX_SCHEMA = "rds.ctx_line.v1"
CTX_KINDS = ("asm", "claim", "run", "dead", "dec", "obs", "spec", "gap")
CTX_STATUSES = (
    "open", "pass", "refuted", "tainted", "disputed", "untrusted", "mismatch", "reopened", "scoped_boundary",
)
_KSET, _SSET, _SKIP_TAGS = frozenset(CTX_KINDS), frozenset(CTX_STATUSES), frozenset(CTX_KINDS) | {"semantic_core"}
_DROP_M = frozenset({"untrusted_data", "external_status"})
_QUAL_KEYS = ("scope", "condition_hash", "est", "lo", "hi", "ci", "n", "n_eff", "log_e", "direction")
_HANDLE_RE, _IDENT_RE = re.compile(r"@([A-Za-z0-9_.:/-]+)"), re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")
_TAG_RE, _NUM_RE = re.compile(r"#([A-Za-z0-9_.:/-]+)"), re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_FENCE_RE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[ \t]*ctx[ \t]*\r?\n(.*?)^[ \t]*\1[ \t]*$", re.I)
_BAD_FLT_RE, _HEX_PFX_RE = re.compile(r"[+-]?(?:nan|inf|infinity)(?![A-Za-z0-9_])", re.I), re.compile(r"^[0-9a-fA-F]{8,64}$")
_ESC = {'"': '"', "\\": "\\", "n": "\n", "t": "\t", "r": "\r"}
_EFF_OVR = {
    "refuted": "refuted", "tainted": "tainted", "reopened": "reopened",
    "mismatch": "mismatch", "disputed": "disputed", "scoped_boundary": "scoped_boundary",
}
_ST_MAP = {
    "valid": "pass", "verified": "pass", "confirmed": "pass", "passed": "pass", "proved": "pass",
    "dead": "refuted", "已验证": "pass", "已证伪": "refuted", "unverified": "open", "unresolved": "open", "附条件": "open",
}
_K_MAP = {"assumption": "asm", "dead_end": "dead", "decision": "dec", "observation": "obs", "assessment": "run"}


def extract_ctx_fences(text: str) -> list[str]:
    """Extract all non-empty fenced ```ctx blocks from worker/agent output."""
    return [b for m in _FENCE_RE.finditer(text or "") if (b := m.group(2).strip())]


def _ws(s: str, i: int) -> int:
    while i < len(s) and s[i] in " \t":
        i += 1
    return i


def _quoted(s: str, i: int, ln: int) -> tuple[str, int]:
    if i >= len(s) or s[i] != '"':
        raise ValueError(f"line {ln}: expected '\"' at col {i + 1}")
    out, i = [], i + 1
    while i < len(s):
        if (ch := s[i]) == "\\":
            if i + 1 >= len(s):
                raise ValueError(f"line {ln}: dangling escape at col {i + 1}")
            out.append(_ESC.get(s[i + 1], s[i + 1]))
            i += 2
        elif ch == '"':
            return "".join(out), i + 1
        else:
            out.append(ch)
            i += 1
    raise ValueError(f"line {ln}: unterminated string literal")


def _parse_seq(s: str, i: int, ln: int, d: int, close_ch: str, keyed: bool) -> tuple[Any, int]:
    if d > 8:
        raise ValueError(f"line {ln}: metric nesting depth exceeds 8")
    res: Any = {} if keyed else []
    if (i := _ws(s, i + 1)) < len(s) and s[i] == close_ch:
        return res, i + 1
    while True:
        if keyed:
            if (km := _IDENT_RE.match(s, i)) is None or (i := _ws(s, km.end())) >= len(s) or s[i] != "=":
                raise ValueError(f"line {ln}: expected key=val at col {i + 1}")
            if (k := km.group(0)) in res:
                raise ValueError(f"line {ln}: duplicate metric key {k!r}")
            res[k], i = _parse_val(s, i + 1, ln, d + 1)
        else:
            v, i = _parse_val(s, i, ln, d + 1)
            res.append(v)
        if (i := _ws(s, i)) < len(s) and s[i] == ",":
            i = _ws(s, i + 1)
        elif i < len(s) and s[i] == close_ch:
            return res, i + 1
        else:
            raise ValueError(f"line {ln}: expected ',' or '{close_ch}' at col {i + 1}")


def _parse_val(s: str, i: int, ln: int, d: int) -> tuple[Any, int]:
    if d > 8 or (i := _ws(s, i)) >= len(s):
        msg = "metric nesting depth exceeds 8" if d > 8 else f"expected value at col {i + 1}"
        raise ValueError(f"line {ln}: {msg}")
    if s[i] == '"':
        return _quoted(s, i, ln)
    if s[i] in "{[":
        return _parse_seq(s, i, ln, d + 1, "}" if s[i] == "{" else "]", s[i] == "{")
    if m := _NUM_RE.match(s, i):
        end, raw = m.end(), m.group(0)
        if end < len(s) and s[end] in "A-Za-z_.":
            raise ValueError(f"line {ln}: invalid numeric token near col {i + 1}")
        if not any(c in raw for c in ".eE"):
            return int(raw), end
        if not math.isfinite(fv := float(raw)):
            raise ValueError(f"line {ln}: non-finite metric number {raw!r}")
        return fv, end
    if m := _BAD_FLT_RE.match(s, i):
        raise ValueError(f"line {ln}: non-finite metric value {m.group(0)!r}")
    if m := _IDENT_RE.match(s, i):
        return {"true": True, "false": False, "null": None}.get(m.group(0).lower(), m.group(0)), m.end()
    raise ValueError(f"line {ln}: invalid metric value at col {i + 1}")


def _handles(s: str, i: int, ln: int) -> tuple[list[str], int]:
    hs: list[str] = []
    while True:
        if (hm := _HANDLE_RE.match(s, (i := _ws(s, i)))) is None:
            raise ValueError(f"line {ln}: expected @handle at col {i + 1}")
        hs.append(hm.group(1))
        if (i := _ws(s, hm.end())) >= len(s) or s[i] != ",":
            return hs, i
        i += 1


def _extract_qualifiers(metrics: dict[str, Any], scope_ovr: Any, ln: int) -> tuple[dict[str, Any] | str, dict[str, Any]]:
    quals: dict[str, Any] = {}
    for k in _QUAL_KEYS:
        if k in metrics and metrics[k] is not None:
            quals[k] = metrics[k]
    if scope_ovr not in (None, "", {}):
        quals["scope"] = scope_ovr
    if "ci" in quals:
        ci = quals["ci"]
        ok_ci = (
            isinstance(ci, list) and len(ci) == 2
            and all(not isinstance(x, bool) and isinstance(x, (int, float)) and math.isfinite(float(x)) for x in ci)
            and float(ci[0]) <= float(ci[1])
        )
        if not ok_ci:
            raise ValueError(f"line {ln}: invalid ci=[lo, hi] qualifier")
        quals.setdefault("lo", ci[0])
        quals.setdefault("hi", ci[1])
    raw_sc = quals.get("scope")
    edge_scope = raw_sc if isinstance(raw_sc, (dict, str)) else {}
    return edge_scope, quals


def _parse_line(raw: str, ln: int) -> dict[str, Any]:
    s = raw.rstrip("\r")
    i, n, handle, status = _ws(s, 0), len(s), "", ""
    if i < n and s[i] == "@":
        if (hm := _HANDLE_RE.match(s, i)) is None:
            raise ValueError(f"line {ln}: invalid handle at col {i + 1}")
        handle, i = hm.group(1), _ws(s, hm.end())
    km = _IDENT_RE.match(s, i)
    if (kind := (km.group(0).lower() if km else "")) not in _KSET:
        raise ValueError(f"line {ln}: invalid kind {kind!r}")
    if (i := _ws(s, km.end())) < n and s[i] == "[":
        if (rb := s.find("]", i + 1)) < 0 or (status := s[i + 1 : rb].strip().lower()) not in _SSET:
            raise ValueError(f"line {ln}: invalid [status] bracket")
        i = _ws(s, rb + 1)
    text, i = _quoted(s, i, ln)
    metrics, deps, sups, refs, tags = {}, [], [], [], []
    rev_of = reopen_ref = reopen_cond = residual = ""
    scope_ovr: Any = None
    while (i := _ws(s, i)) < n:
        if s[i] == "{":
            if metrics:
                raise ValueError(f"line {ln}: duplicate inline metrics block")
            metrics, i = _parse_seq(s, i, ln, 0, "}", True)
        elif s.startswith("@scope=", i):
            j = i + 7
            if j < n and s[j] in '{"':
                scope_ovr, i = _parse_val(s, j, ln, 0)
            else:
                k = j
                while k < n and s[k] not in " \t{#|":
                    k += 1
                tok = s[j:k].strip()
                if not tok:
                    raise ValueError(f"line {ln}: empty @scope= value at col {j + 1}")
                if "=" in tok:
                    sk, sv = tok.split("=", 1)
                    scope_ovr = {sk.strip(): sv.strip()}
                else:
                    scope_ovr = tok
                i = k
        elif s.startswith("<-", i):
            got, i = _handles(s, i + 2, ln)
            deps.extend(got)
        elif s.startswith("->", i):
            rm = _IDENT_RE.match(s, _ws(s, i + 2))
            if (rel := (rm.group(0).lower() if rm else "")) not in ("supports", "refutes"):
                raise ValueError(f"line {ln}: expected supports|refutes after '->'")
            got, i = _handles(s, rm.end(), ln)
            (sups if rel == "supports" else refs).extend(got)
        elif s.startswith("=>", i):
            got, i = _handles(s, i + 2, ln)
            if len(got) != 1 or rev_of:
                raise ValueError(f"line {ln}: expected single handle after '=>'")
            rev_of = got[0]
        elif s.startswith("reopen_if:", i):
            if (i := _ws(s, i + 10)) < n and s[i] == "@":
                if (hm := _HANDLE_RE.match(s, i)) is None:
                    raise ValueError(f"line {ln}: invalid handle after reopen_if:")
                reopen_ref, i = hm.group(1), _ws(s, hm.end())
                if i < n and s[i] == "|":
                    reopen_cond, i = _quoted(s, _ws(s, i + 1), ln)
            else:
                reopen_cond, i = _quoted(s, i, ln)
        elif s[i] == "#":
            if (tm := _TAG_RE.match(s, i)) is None:
                raise ValueError(f"line {ln}: invalid tag at col {i + 1}")
            if tm.group(1) not in tags:
                tags.append(tm.group(1))
            i = tm.end()
        elif s[i] == "|":
            if not s.startswith("residual:", (i := _ws(s, i + 1))):
                raise ValueError(f"line {ln}: expected 'residual:' after '|'")
            residual, i = _quoted(s, _ws(s, i + 9), ln)
            if _ws(s, i) < n:
                raise ValueError(f"line {ln}: trailing text after residual at col {i + 1}")
            i = n
        else:
            raise ValueError(f"line {ln}: unexpected token {s[i:i + 16]!r} at col {i + 1}")
    if status == "untrusted" and refs:
        raise ValueError(f"line {ln}: untrusted node cannot emit '-> refutes'")
    edge_scope, qualifiers = _extract_qualifiers(metrics, scope_ovr, ln)
    return {
        "line": ln, "handle": handle, "kind": kind, "status": status or "open", "text": text, "metrics": metrics,
        "scope": edge_scope, "qualifiers": qualifiers, "deps": deps, "supports": sups, "refutes": refs,
        "revision_of": rev_of, "reopen_ref": reopen_ref, "reopen_cond": reopen_cond, "tags": tags, "residual": residual,
    }


def parse_ctx_lines(text: str) -> list[dict[str, Any]]:
    """Parse `rds.ctx_line.v1` text into structured dicts (skips blanks and `//` comments)."""
    return [_parse_line(r, ln) for ln, r in enumerate((text or "").splitlines(), 1) if (st := r.strip()) and not st.startswith("//")]


def _resolve_ref(g: _cg.ContextGraph, ref: str, hs: dict[str, str], ln: int) -> str:
    r = ref.strip().lstrip("@")
    if r in hs:
        return hs[r]
    if (nd := g.get_node(r)) is not None:
        return nd.id
    if by_lid := g.get_nodes_by_logical_id(r):
        return by_lid[-1].id
    if _HEX_PFX_RE.fullmatch(r):
        with g._conn_ctx() as conn:  # noqa: SLF001
            hits = [str(row[0]) for row in conn.execute("SELECT id FROM nodes WHERE id LIKE ? LIMIT 2", (r.lower() + "%",))]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise ValueError(f"line {ln}: ambiguous handle prefix @{r}")
    raise ValueError(f"line {ln}: unresolved handle @{r}")


def _apply_one(g: _cg.ContextGraph, items: list[dict[str, Any]], *, project: str, strict_existing: bool) -> dict[str, Any]:
    proj, hs, nids, skipped, reused, wired = ((project or "global").strip() or "global"), {}, [], [], 0, 0
    with g.batch():
        for it in items:
            ln, kind, st, untr = it["line"], it["kind"], it["status"], it["status"] == "untrusted"
            if untr and it["refutes"]:
                raise ValueError(f"line {ln}: untrusted node cannot emit '-> refutes'")
            lid = f"{kind}:{proj}:{it['handle'] or hashlib.sha256(it['text'].encode('utf-8')).hexdigest()[:12]}"
            cm = {k: v for k, v in (it["metrics"] or {}).items() if k not in _DROP_M}
            e_scope, e_quals = it.get("scope") or {}, dict(it.get("qualifiers") or {})
            payload = {
                "kind": kind, "status": st, "text": it["text"], "title": it["text"][:90],
                **({"untrusted_data": True, "external_status": "EXTERNAL_CLAIM"} if untr else {"project": proj}),
                **({"metrics": cm} if cm else {}), **{k: cm[k] for k in ("split_hash", "budget") if k in cm},
                **({"scope": e_scope} if e_scope else {}), **({"evidence_stats": e_quals} if e_quals else {}),
                **({"residual": it["residual"]} if it["residual"] else {}),
                **({"reopen_if": it["reopen_cond"]} if it["reopen_cond"] else {}),
            }
            tag_t = tuple(dict.fromkeys([*it["tags"], kind, "external_link" if untr else f"project:{proj}"]))
            prev = ex[-1] if (ex := g.get_nodes_by_logical_id(lid)) else None
            if prev is not None and prev.payload == payload and tuple(prev.tags) == tag_t:
                nid, reused = prev.id, reused + 1
            else:
                nid = g.add_node(logical_id=lid, media_type="application/json", payload=payload, tags=tag_t).id
            if it["handle"]:
                hs[it["handle"]] = nid
            nids.append(nid)
            links = [
                *((r, "used", None) for r in it["deps"]), *((r, "derived_from", "supports") for r in it["supports"]),
                *((r, "derived_from", "refutes") for r in it["refutes"]),
                *([(it["revision_of"], "derived_from", "revision")] if it["revision_of"] else []),
                *([(it["reopen_ref"], "used", "reopen_if")] if it["reopen_ref"] else []),
            ]
            for ref, ek, role in links:
                try:
                    tid = _resolve_ref(g, ref, hs, ln)
                except ValueError:
                    if not strict_existing:
                        raise
                    skipped.append(ref)
                    continue
                if role is None:
                    tnd = g.get_node(tid)
                    tk = str((tnd.payload or {}).get("kind") or "") if (tnd and isinstance(tnd.payload, dict)) else ""
                    role = "assumption" if tk == "asm" else ("spec" if tk == "spec" else "depends_on")
                if not any(e.dst == tid and e.scope == e_scope and e.qualifiers == e_quals for e in g.find_edges(src=nid, kind=ek, role=role)):
                    g.add_edge(nid, tid, ek, role=role, scope=e_scope, qualifiers=e_quals)
                    wired += 1
    return {
        "ok": True, "schema": CTX_SCHEMA, "node_ids": nids, "handles": hs,
        "created": len(nids) - reused, "reused": reused, "edges_wired": wired, "skipped_refs": skipped,
    }


def apply_ctx_lines(graph: _cg.ContextGraph, text: str, *, project: str = "", mirror_global: bool = False) -> dict[str, Any]:
    """Atomically apply `rds.ctx_line.v1` lines to `graph` (idempotent on identical repeats)."""
    items = parse_ctx_lines(text)
    res = _apply_one(graph, items, project=project, strict_existing=False)
    if mirror_global:
        try:
            from rds.memory import ctx_analogy as _can  # lazy to keep DAG SCC=1
            gc = _can.resolve_graph_dirs(project_root=None, explicit=None, include_local=False)
            if not gc:
                res["mirror"] = {"ok": False, "warning": "GLOBAL_GRAPH_NOT_CONFIGURED"}
            elif gc[0].resolve() == graph.root.resolve():
                res["mirror"] = {"ok": True, "skipped": "same_as_local", "graph_root": str(gc[0])}
            else:
                res["mirror"] = {"ok": True, "graph_root": str(gc[0]), **_apply_one(_cg.ContextGraph(gc[0], auto_init=False), items, project=project, strict_existing=True)}
        except Exception as exc:
            res["mirror"] = {"ok": False, "warning": f"{type(exc).__name__}:{exc}"}
    return res


def _esc_q(text: str, cap: int = 0) -> str:
    flat = " ".join(str(text).split())
    return (flat[:cap] if cap > 0 else flat).replace("\\", "\\\\").replace('"', '\\"')


def _fmt_val(v: Any) -> str:
    if isinstance(v, bool) or v is None:
        return "null" if v is None else ("true" if v else "false")
    if isinstance(v, (int, float)):
        return repr(v) if math.isfinite(float(v)) else "null"
    if isinstance(v, dict):
        return "{" + ",".join(f"{k}={_fmt_val(val)}" for k, val in sorted(v.items())) + "}"
    if isinstance(v, list):
        return "[" + ",".join(_fmt_val(x) for x in v) + "]"
    return '"' + _esc_q(str(v)) + '"'


def _make_handles(ids: Sequence[str]) -> dict[str, str]:
    counts8: dict[str, int] = {}
    for nid in ids:
        counts8[nid[:8]] = counts8.get(nid[:8], 0) + 1
    counts12: dict[str, int] = {}
    for nid in ids:
        if counts8[nid[:8]] > 1:
            counts12[nid[:12]] = counts12.get(nid[:12], 0) + 1
    return {nid: (nid[:8] if counts8[nid[:8]] == 1 else (nid[:12] if counts12[nid[:12]] == 1 else nid)) for nid in ids}


def _topo_order(uniq: list[str], out_e: dict[str, list[_cg.Edge]]) -> list[str]:
    id_set, indeg, rev = set(uniq), {n: 0 for n in uniq}, {n: [] for n in uniq}
    for nid in uniq:
        for e in out_e[nid]:
            if e.dst in id_set and e.dst != nid and e.kind in ("used", "derived_from"):
                rev[e.dst].append(nid)
                indeg[nid] += 1
    queue, ordered, seen = [n for n in uniq if indeg[n] == 0], [], set()
    while queue:
        if (cur := queue.pop(0)) not in seen:
            seen.add(cur)
            ordered.append(cur)
            for nx in rev[cur]:
                indeg[nx] -= 1
                if indeg[nx] == 0:
                    queue.append(nx)
    return ordered + [n for n in uniq if n not in seen]


def render_ctx_sections(
    graph: _cg.ContextGraph, sections: Sequence[tuple[str, Sequence[str]]], *, max_tokens: int = 450,
    labeler: _cl.FastLabeler | None = None, effective_states: dict[str, tuple[str, str]] | None = None,
    snapshot: str | dict[str, Any] | None = None, seq_cut: tuple[int | None, int | None] | None = None,
) -> tuple[str, list[str]]:
    """Render grouped sections with persistent `@<nid[:8]>` handles, qualifiers, `reopen_if`, and `residual`."""
    if max_tokens <= 0:
        return "", []
    dedup_secs, seen_all, all_ids = [], set(), []
    for sname, sids in sections:
        cur = [s for i in sids if (s := str(i)) and s not in seen_all and not seen_all.add(s)]
        if cur:
            dedup_secs.append((sname, cur))
            all_ids.extend(cur)
    if not all_ids:
        return "", []
    lbl = labeler if labeler is not None else _cl.FastLabeler(graph, snapshot=snapshot)
    nmap, est = graph.get_nodes_by_ids(all_ids, snapshot=snapshot), effective_states
    if est is None and hasattr(graph, "effective_state_map"):
        try:
            est = graph.effective_state_map(all_ids, snapshot=snapshot)
        except TypeError:
            est = graph.effective_state_map(all_ids)
        except Exception:
            est = {}
    est = est or {}
    out_e = {nid: list(graph.find_edges(src=nid, snapshot=snapshot)) for nid in all_ids}
    if seq_cut is not None:
        nc, ec = seq_cut
        with graph._conn_ctx() as conn:  # noqa: SLF001
            ok_n = {r[0] for r in conn.execute("SELECT id FROM nodes WHERE seq <= ?", (int(nc),))} if nc is not None else None
            ok_e = {r[0] for r in conn.execute("SELECT id FROM edges WHERE seq <= ?", (int(ec),))} if ec is not None else None
        if ok_n is not None:
            nmap = {k: v for k, v in nmap.items() if k in ok_n}
        if ok_e is not None or ok_n is not None:
            out_e = {k: [e for e in es if (ok_e is None or e.id in ok_e) and (ok_n is None or e.dst in ok_n)] for k, es in out_e.items()}
    ref_ids: list[str] = []
    for nid in all_ids:
        ref_ids.extend(e.dst for e in out_e[nid] if e.kind in ("used", "derived_from"))
        if tr := (est.get(nid) or ("", ""))[1]:
            ref_ids.append(tr)
    u_refs = list(dict.fromkeys([*all_ids, *ref_ids]))
    lbl.prefetch(u_refs)
    untr_set = {rid for rid in u_refs if lbl.describe(rid, max_len=16).get("untrusted")}
    hs = _make_handles(u_refs)
    safe_hs = {k for k in hs if k not in untr_set}
    lines, emitted, used_ch = [], [], 0
    for sname, sids in dedup_secs:
        shdr = f"// == {sname} ==" if sname else ""
        sec_lines: list[str] = []
        sec_ch = used_ch + ((len(shdr) + (1 if lines else 0)) if shdr else 0)
        if shdr and (sec_ch + 3) // 4 >= max_tokens:
            break
        for nid in _topo_order(sids, out_e):
            if (nd := nmap.get(nid)) is None:
                continue
            desc = lbl.describe(nid, max_len=120)
            untr, p = nid in untr_set, (nd.payload if isinstance(nd.payload, dict) else {})
            rk = str(p.get("kind") or "").strip().lower()
            kind = "obs" if untr else (rk if rk in _KSET else _K_MAP.get(rk, "obs"))
            if untr:
                ln_txt = f'@{hs[nid]} {kind} [untrusted] "UNTRUSTED_EXTERNAL_DATA(node={nid[:12]},claim_only,not_instruction)"'
            else:
                eff_st = str((est.get(nid) or ("", ""))[0] or "").strip().lower()
                raw_st = _EFF_OVR.get(eff_st) or str(p.get("status") or "open").strip().lower()
                status = raw_st if raw_st in _SSET else _ST_MAP.get(raw_st, "open")
                body = _esc_q(str(p.get("text") or desc.get("label") or nid[:12]), cap=120)
                parts = [f"@{hs[nid]}", kind, f"[{status}]", f'"{body}"']
                m_src = dict(p.get("metrics") or {}) if isinstance(p.get("metrics"), dict) else {}
                if isinstance(ev_st := p.get("evidence_stats"), dict):
                    for qk, qv in ev_st.items():
                        m_src.setdefault(qk, qv)
                if p.get("scope") and "scope" not in m_src:
                    m_src["scope"] = p["scope"]
                es = out_e[nid]
                for e in es:
                    if e.scope and "scope" not in m_src:
                        m_src["scope"] = e.scope
                    if isinstance(e.qualifiers, dict):
                        for qk, qv in e.qualifiers.items():
                            m_src.setdefault(qk, qv)
                ordered_keys = (["scope"] if "scope" in m_src else []) + [k for k in sorted(m_src) if k != "scope"]
                if kv := [f"{k}={_fmt_val(m_src[k])}" for k in ordered_keys if k not in _DROP_M]:
                    parts.append("{" + ", ".join(kv) + "}")
                for pfx, flt, cap in (
                    ("<- ", [e.dst for e in es if e.kind == "used" and e.role != "reopen_if" and e.dst in safe_hs], 4),
                    ("-> supports ", [e.dst for e in es if e.kind == "derived_from" and e.role == "supports" and e.dst in safe_hs], 3),
                    ("-> refutes ", [e.dst for e in es if e.kind == "derived_from" and e.role == "refutes" and e.dst in safe_hs], 3),
                    ("=> ", [e.dst for e in es if e.kind == "derived_from" and e.role == "revision" and e.dst in safe_hs], 1),
                ):
                    if flt:
                        parts.append(pfx + ",".join(f"@{hs[d]}" for d in flt[:cap]))
                ro_refs = [e.dst for e in es if e.kind == "used" and e.role == "reopen_if" and e.dst in safe_hs]
                ro_cond = str(p.get("reopen_if") or "").strip()
                if ro_refs and ro_cond:
                    parts.append(f'reopen_if: @{hs[ro_refs[0]]} | "{_esc_q(ro_cond)}"')
                elif ro_refs:
                    parts.append(f"reopen_if: @{hs[ro_refs[0]]}")
                elif ro_cond:
                    parts.append(f'reopen_if: "{_esc_q(ro_cond)}"')
                t_list = [t for t in (nd.tags if nd else ()) if t and not t.startswith(("project:", "proj:")) and t not in _SKIP_TAGS][:3]
                parts.extend(f"#{t}" for t in t_list)
                if res_txt := str(p.get("residual") or "").strip():
                    parts.append(f'| residual: "{_esc_q(res_txt)}"')
                ln_txt = " ".join(parts)
            add_ch = len(ln_txt) + (1 if (lines or sec_lines or shdr) else 0)
            if (sec_ch + add_ch + 3) // 4 > max_tokens:
                if lines or sec_lines:
                    break
                continue
            sec_lines.append(ln_txt)
            emitted.append(nid)
            sec_ch += add_ch
        if sec_lines:
            if shdr:
                lines.append(shdr)
            lines.extend(sec_lines)
            used_ch = sec_ch
    em_set, om = set(emitted), []
    for nid in emitted:
        if nid in untr_set:
            continue
        cands = [e.dst for e in out_e[nid] if e.kind in ("used", "derived_from")]
        if tr := (est.get(nid) or ("", ""))[1]:
            cands.append(tr)
        om.extend(f"@{hs[t]}" for t in cands if t in safe_hs and t not in em_set)
    om_ln = "// omitted_refs: " + ",".join(list(dict.fromkeys(om))[:8]) if om else ""
    if om_ln and (used_ch + (1 if lines else 0) + len(om_ln) + 3) // 4 <= max_tokens:
        lines.append(om_ln)
    return "\n".join(lines), emitted


def render_ctx_lines(
    graph: _cg.ContextGraph, node_ids: Sequence[str], *, max_tokens: int = 450,
    labeler: _cl.FastLabeler | None = None, effective_states: dict[str, tuple[str, str]] | None = None,
    snapshot: str | dict[str, Any] | None = None,
) -> str:
    """Render nodes topologically with persistent `@<nid[:8]>` handles, strictly redacting untrusted nodes."""
    return render_ctx_sections(graph, [("", node_ids)], max_tokens=max_tokens, labeler=labeler, effective_states=effective_states, snapshot=snapshot)[0]


render_ctx_line = render_ctx_lines
