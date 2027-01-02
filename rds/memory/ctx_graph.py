"""Flat immutable content-addressed Scientific Context Graph (Option A substrate).

Design invariants:
- ZERO first-class vs second-class storage hierarchy: raw bytes, byte spans, diffs, anomalies,
  intuitions, observations, propositions, assumptions, assessments, and decisions are equal immutable
  `Node` records keyed by SHA-256.
- 100% permissive at capture; strict semantic requirements are enforced lazily by derived lenses.
- Append-only JSONL (`nodes.jsonl`, `edges.jsonl`, `snapshots.jsonl`) + lossless `blobs/` +
  rebuildable SQLite/FTS5 projection (`graph.sqlite`). Pure stdlib + SQLite.

PROV-consistent directed edge conventions (`VALID_EDGE_KINDS`):
- `used` / `generated` / `associated`: `src=activity_id`, `dst=entity_id|agent_entity_id`
- `derived_from`: `src=derived_entity_id`, `dst=source_entity_id`
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402
from rds.memory import ctx_index as _cidx  # noqa: E402

SCHEMA_VERSION = "rds.ctx_graph.v1"
VALID_EDGE_KINDS = frozenset({"used", "generated", "associated", "derived_from"})
BLOBS_DIR, NODES_FILE, EDGES_FILE = "blobs", "nodes.jsonl", "edges.jsonl"
SNAPSHOTS_FILE, SQLITE_FILE = "snapshots.jsonl", "graph.sqlite"
_BLOB_REF_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u3400-\u9fff]{2,}")


def _utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
def _dump(obj: Any, *, compact: bool = False) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":") if compact else None, allow_nan=True, default=str)
def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
def _parse_blob_ref(blob_ref: str) -> str:
    if not (m := _BLOB_REF_RE.fullmatch(str(blob_ref or "").strip())):
        raise ValueError(f"INVALID_BLOB_REF:{blob_ref!r}")
    return m.group(1)

def _norm_span(span: Sequence[int] | None) -> tuple[int, int] | None:
    if span is None:
        return None
    if len(span) != 2:
        raise ValueError(f"INVALID_SPAN:{span!r}")
    start, end = int(span[0]), int(span[1])
    if start < 0 or end < start:
        raise ValueError(f"INVALID_SPAN_BOUNDS:{start}:{end}")
    return (start, end)

@dataclass(frozen=True)
class Node:
    id: str
    logical_id: str
    valid_time: str
    recorded_at: str
    media_type: str
    payload: Any
    blob_ref: str = ""
    tags: tuple[str, ...] = ()
    span: tuple[int, int] | None = None
    attrs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "tags": list(self.tags), "span": list(self.span) if self.span is not None else None}

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]
    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)

    @classmethod
    def from_dict(cls, obj: dict[str, Any]) -> Node:
        sp = obj.get("span")
        span = (int(sp[0]), int(sp[1])) if isinstance(sp, (list, tuple)) and len(sp) == 2 else None
        return cls(
            id=str(obj["id"]), logical_id=str(obj.get("logical_id") or ""),
            valid_time=str(obj.get("valid_time") or ""), recorded_at=str(obj.get("recorded_at") or ""),
            media_type=str(obj.get("media_type") or "application/json"), payload=obj.get("payload"),
            blob_ref=str(obj.get("blob_ref") or ""), tags=tuple(str(t) for t in (obj.get("tags") or ())),
            span=span, attrs=dict(obj["attrs"]) if isinstance(obj.get("attrs"), dict) else {},
        )

@dataclass(frozen=True)
class Edge:
    id: str; src: str; dst: str; kind: str; role: str = ""
    scope: dict[str, Any] | str = field(default_factory=dict)
    revision: int | str = 1; recorded_at: str = ""
    qualifiers: dict[str, Any] = field(default_factory=dict)
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]
    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)

    @classmethod
    def from_dict(cls, obj: dict[str, Any]) -> Edge:
        raw_scope = obj.get("scope")
        return cls(
            id=str(obj["id"]), src=str(obj["src"]), dst=str(obj["dst"]), kind=str(obj["kind"]),
            role=str(obj.get("role") or ""), scope=raw_scope if isinstance(raw_scope, (dict, str)) else {},
            revision=obj.get("revision", 1), recorded_at=str(obj.get("recorded_at") or ""),
            qualifiers=dict(obj["qualifiers"]) if isinstance(obj.get("qualifiers"), dict) else {},
        )


def _node_id(rec: dict[str, Any]) -> str:
    keys = ("logical_id", "valid_time", "recorded_at", "media_type", "payload", "blob_ref", "tags", "span", "attrs")
    return _sha256(_dump({k: rec[k] for k in keys}, compact=True).encode("utf-8"))
def _edge_id(rec: dict[str, Any]) -> str:
    keys = ("src", "dst", "kind", "role", "scope", "revision", "recorded_at", "qualifiers")
    return _sha256(_dump({k: rec[k] for k in keys}, compact=True).encode("utf-8"))


_FTS_TEXT_KEYS = ("title", "name", "text", "statement", "summary", "claim", "finding", "mechanism", "obstruction", "operator", "operation", "subject", "project", "repo", "kind", "path", "uri")
_FTS_EXCLUDED_KEYS = frozenset({"meta", "results", "raw", "blob", "blobs", "metrics", "timings", "quote", "verbatim_quote", "notes", "rationale", "action", "assumptions", *_FTS_TEXT_KEYS})


def _search_text(node: Node) -> str:
    """Build compact FTS5 search document (never dumps bulk raw JSON blobs)."""
    parts: list[str] = [x for x in (node.logical_id, " ".join(node.tags)) if x]
    p = node.payload
    if isinstance(p, dict):
        hit = False
        for keys, cap in ((_FTS_TEXT_KEYS, 400), (("quote", "verbatim_quote"), 200), (("notes", "rationale", "action"), 300)):
            for k in keys:
                if isinstance(v := p.get(k), str) and (s := v[:cap].strip()):
                    parts.append(s)
                    hit = True
        if isinstance(asms := p.get("assumptions"), list):
            if a_txt := " ".join(str(x).strip() for x in asms if isinstance(x, str) and x.strip())[:300]:
                parts.append(a_txt)
                hit = True
        if not hit:
            rem = 600
            for k, v in sorted(p.items(), key=lambda kv: str(kv[0])):
                if str(k).lower() not in _FTS_EXCLUDED_KEYS and isinstance(v, str) and rem > 0 and (s := v[: min(240, rem)].strip()):
                    parts.append(s)
                    rem -= len(s)
    elif isinstance(p, str) and (s := p[:500].strip()):
        parts.append(s)
    if isinstance(node.attrs, dict):
        for ak in ("project", "repo", "kind", "status", "extractor"):
            if isinstance(av := node.attrs.get(ak), str) and (s := av[:120].strip()):
                parts.append(s)
    return " ".join(parts)


def _append_jsonl(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(_dump(obj) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    for raw in text.split("\n"):
        line = raw.rstrip("\r")
        if line.strip() and isinstance(obj := json.loads(line), dict):
            out.append(obj)
    return out


def _restore_jsonl_size(path: Path, pre_size: int | None, existed: bool) -> None:
    if pre_size is None:
        return
    with contextlib.suppress(OSError):
        if existed and path.exists() and path.stat().st_size != pre_size:
            with path.open("r+b") as fh:
                fh.truncate(pre_size)
                fh.flush()
                with contextlib.suppress(OSError):
                    os.fsync(fh.fileno())
        elif not existed and path.exists():
            path.unlink()


def _check_blob_span(graph: ContextGraph, nid: str, nobj: dict[str, Any], blob_lens: dict[str, int]) -> None:
    raw_sp, bref = nobj.get("span"), str(nobj.get("blob_ref") or "")
    if raw_sp is None:
        return
    sp = _norm_span(raw_sp)
    if not bref:
        raise ValueError(f"SNAPSHOT_SPAN_WITHOUT_BLOB:{nid}")
    if bref not in blob_lens:
        blob_lens[bref] = len(graph.restore_blob(bref))
    if sp is not None and sp[1] > blob_lens[bref]:
        raise ValueError(f"SNAPSHOT_SPAN_OUT_OF_RANGE:{nid}:{sp[0]}:{sp[1]}>{blob_lens[bref]}")


_NODE_IDX_COLS = ("logical_id", "valid_time", "recorded_at", "media_type", "blob_ref")
_EDGE_IDX_COLS = ("src", "dst", "kind", "role", "recorded_at")


def _idx_sql(table: str) -> str:
    cols = (*_NODE_IDX_COLS, "tags_json", "span_json") if table == "nodes" else _EDGE_IDX_COLS
    return ", ".join(("id", *cols, "raw_json"))


def _verify_row_hash(table: str, row_id: str, raw_json: str, idx_vals: Sequence[Any] = ()) -> dict[str, Any]:
    try:
        obj = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"SQLITE_{table.upper()}_CORRUPT_JSON:{row_id}:{exc}") from exc
    if not isinstance(obj, dict) or str(obj.get("id") or "") != row_id:
        raise ValueError(f"SQLITE_{table.upper()}_ID_MISMATCH:{row_id}")
    if (_node_id(obj) if table == "nodes" else _edge_id(obj)) != row_id:
        raise ValueError(f"SQLITE_{table.upper()}_HASH_MISMATCH:{row_id}")
    if idx_vals:
        cols = _NODE_IDX_COLS if table == "nodes" else _EDGE_IDX_COLS
        for i, col in enumerate(cols):
            if str(idx_vals[i]) != str(obj.get(col) or ""):
                raise ValueError(f"SQLITE_INDEX_MISMATCH:{table}:{row_id}:{col}")
        if table == "nodes" and len(idx_vals) >= len(cols) + 2:
            try:
                if json.loads(idx_vals[-2]) != list(obj.get("tags") or []) or json.loads(idx_vals[-1]) != obj.get("span"):
                    raise ValueError(f"SQLITE_INDEX_MISMATCH:nodes:{row_id}:tags_or_span")
            except json.JSONDecodeError as exc:
                raise ValueError(f"SQLITE_INDEX_MISMATCH:nodes:{row_id}:tags_or_span") from exc
    return obj


def _upstream_neighbors(conn: sqlite3.Connection, cur: str, e_cut: int | None) -> list[str]:
    cut_sql, tail = (" AND seq <= ?", (e_cut,)) if e_cut is not None else ("", ())
    return (
        [r[0] for r in conn.execute(f"SELECT dst FROM edges WHERE src = ? AND kind = 'derived_from'{cut_sql}", (cur, *tail))]
        + [r[0] for r in conn.execute(f"SELECT src FROM edges WHERE dst = ? AND kind = 'generated'{cut_sql}", (cur, *tail))]
        + [r[0] for r in conn.execute(f"SELECT dst FROM edges WHERE src = ? AND kind = 'used' AND role IN ('input','data','evidence','confirmation','calibration',''){cut_sql}", (cur, *tail))]
    )


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS nodes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, logical_id TEXT NOT NULL,
    valid_time TEXT NOT NULL, recorded_at TEXT NOT NULL, media_type TEXT NOT NULL,
    blob_ref TEXT NOT NULL, tags_json TEXT NOT NULL, span_json TEXT NOT NULL, raw_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_nodes_logical ON nodes(logical_id);
CREATE INDEX IF NOT EXISTS idx_nodes_blob ON nodes(blob_ref);
CREATE TABLE IF NOT EXISTS edges (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, src TEXT NOT NULL,
    dst TEXT NOT NULL, kind TEXT NOT NULL, role TEXT NOT NULL, recorded_at TEXT NOT NULL, raw_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src, kind, role);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst, kind, role);
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id TEXT PRIMARY KEY, label TEXT NOT NULL, node_seq INTEGER NOT NULL,
    edge_seq INTEGER NOT NULL, recorded_at TEXT NOT NULL, raw_json TEXT NOT NULL
);
"""


class ContextGraph:
    """Flat immutable content-addressed graph with append-only JSONL logs and rebuildable SQLite/FTS5."""

    def __init__(self, root: Path | str, *, auto_init: bool = True, read_only: bool = False) -> None:
        self.root = Path(root).expanduser().resolve()
        self.blobs_dir, self.nodes_path = self.root / BLOBS_DIR, self.root / NODES_FILE
        self.edges_path, self.snapshots_path = self.root / EDGES_FILE, self.root / SNAPSHOTS_FILE
        self.sqlite_path, self._lock, self._has_fts5 = self.root / SQLITE_FILE, threading.RLock(), False
        self._read_only = bool(read_only)
        self._ro_conn: sqlite3.Connection | None = None
        self._ro_mem_conn: sqlite3.Connection | None = None
        self._batch_depth = 0
        self._batch_conn: sqlite3.Connection | None = None
        self._batch_node_buf: list[dict[str, Any]] = []
        self._batch_edge_buf: list[dict[str, Any]] = []
        if auto_init and not self._read_only:
            self.init()

    def close(self) -> None:
        for attr in ("_ro_conn", "_ro_mem_conn"):
            conn = getattr(self, attr, None)
            if conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    conn.close()
                setattr(self, attr, None)

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.close()

    @contextlib.contextmanager
    def batch(self):
        """Defer JSONL fsync and SQLite commit until outermost exit (OS-locked, savepoint/rollback on error)."""
        with self._lock, contextlib.ExitStack() as stack:
            is_outer, entered, conn, sp_name = self._batch_depth == 0, False, self._batch_conn, ""
            node_mark = edge_mark = 0
            pre_sizes: dict[Path, tuple[int | None, bool]] = {}
            try:
                if is_outer:
                    stack.enter_context(_fs.program_lock(self.root / ".graph_writer"))
                    conn = self._connect()
                    self._ensure_schema(conn)
                    if not conn.in_transaction: conn.execute("BEGIN")
                    self._batch_conn, self._batch_node_buf, self._batch_edge_buf = conn, [], []
                else:
                    assert conn is not None
                    sp_name = f"_rds_b{self._batch_depth}"
                    node_mark, edge_mark = len(self._batch_node_buf), len(self._batch_edge_buf)
                    conn.execute(f"SAVEPOINT {sp_name}")
                self._batch_depth, entered = self._batch_depth + 1, True
                yield self
                if is_outer and conn is not None:
                    for buf, path in ((self._batch_node_buf, self.nodes_path), (self._batch_edge_buf, self.edges_path)):
                        ex = path.exists()
                        pre_sizes[path] = (path.stat().st_size if ex else 0, ex)
                        if buf:
                            path.parent.mkdir(parents=True, exist_ok=True)
                            with path.open("a", encoding="utf-8", newline="\n") as fh:
                                fh.write("".join(_dump(o) + "\n" for o in buf)); fh.flush(); os.fsync(fh.fileno())
                    _cidx.sync_tms_on_commit(conn, self._batch_node_buf, self._batch_edge_buf,
                                             nodes_path=self.nodes_path, edges_path=self.edges_path)
                    conn.commit()
                elif sp_name and conn is not None:
                    conn.execute(f"RELEASE {sp_name}")
            except BaseException:
                if is_outer:
                    for path, (sz, ex) in pre_sizes.items(): _restore_jsonl_size(path, sz, ex)
                    if conn is not None:
                        with contextlib.suppress(sqlite3.Error): conn.rollback()
                elif sp_name and conn is not None:
                    with contextlib.suppress(sqlite3.Error): conn.execute(f"ROLLBACK TO {sp_name}"); conn.execute(f"RELEASE {sp_name}")
                    del self._batch_node_buf[node_mark:], self._batch_edge_buf[edge_mark:]
                raise
            finally:
                if entered: self._batch_depth -= 1
                if is_outer:
                    if conn is not None:
                        with contextlib.suppress(sqlite3.Error): conn.close()
                    self._batch_conn, self._batch_node_buf, self._batch_edge_buf = None, [], []

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.sqlite_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(_SCHEMA_SQL)
        _cidx.ensure_index_schema(conn)
        try:
            conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(id UNINDEXED, text, tokenize='unicode61')")
            self._has_fts5 = True
        except sqlite3.OperationalError:
            self._has_fts5 = False

    def _insert_node(self, conn: sqlite3.Connection, node: Node, *, ignore: bool = False) -> None:
        verb, nd_dict = ("INSERT OR IGNORE" if ignore else "INSERT"), node.to_dict()
        vals = (node.id, node.logical_id, node.valid_time, node.recorded_at, node.media_type, node.blob_ref,
                json.dumps(list(node.tags), ensure_ascii=False), json.dumps(list(node.span) if node.span is not None else None), _dump(nd_dict))
        cur = conn.execute(f"{verb} INTO nodes(id,logical_id,valid_time,recorded_at,media_type,blob_ref,tags_json,span_json,raw_json) VALUES (?,?,?,?,?,?,?,?,?)", vals)
        if ignore and cur.rowcount == 0:
            return
        if self._has_fts5:
            conn.execute("INSERT INTO nodes_fts(id, text) VALUES (?, ?)", (node.id, _search_text(node)))
        _cidx.insert_derived_node(conn, int(cur.lastrowid), nd_dict)

    def _insert_edge(self, conn: sqlite3.Connection, edge: Edge, *, ignore: bool = False) -> None:
        verb = "INSERT OR IGNORE" if ignore else "INSERT"
        conn.execute(f"{verb} INTO edges(id, src, dst, kind, role, recorded_at, raw_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (edge.id, edge.src, edge.dst, edge.kind, edge.role, edge.recorded_at, _dump(edge.to_dict())))

    def init(self) -> dict[str, Any]:
        with self._lock:
            self.blobs_dir.mkdir(parents=True, exist_ok=True)
            for p in (self.nodes_path, self.edges_path, self.snapshots_path):
                if not p.exists():
                    p.write_text("", encoding="utf-8", newline="\n")
            with self._conn_ctx() as conn:
                conn.commit()
        return {"schema": SCHEMA_VERSION, "root": str(self.root), "fts5": self._has_fts5}

    def _blob_path(self, hex_digest: str) -> Path:
        return self.blobs_dir / hex_digest[:2] / hex_digest

    def store_blob(self, data: bytes) -> str:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError(f"store_blob expects bytes-like object, got {type(data).__name__}")
        raw = bytes(data)
        digest = _sha256(raw)
        target = self._blob_path(digest)
        with self._lock:
            if target.is_file():
                if _sha256(target.read_bytes()) != digest:
                    raise ValueError(f"BLOB_CORRUPT_ON_DISK:sha256:{digest}")
                return f"sha256:{digest}"
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".blob_", suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(raw)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_name, target)
            except BaseException:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
                raise
        return f"sha256:{digest}"

    def restore_blob(self, blob_ref: str, *, span: Sequence[int] | None = None) -> bytes:
        digest = _parse_blob_ref(blob_ref)
        target = self._blob_path(digest)
        if not target.is_file():
            raise FileNotFoundError(f"BLOB_NOT_FOUND:{blob_ref}")
        raw = target.read_bytes()
        if _sha256(raw) != digest:
            raise ValueError(f"BLOB_CORRUPT:{blob_ref}")
        norm = _norm_span(span)
        if norm is not None:
            if norm[1] > len(raw):
                raise ValueError(f"SPAN_OUT_OF_RANGE:{norm[0]}:{norm[1]}>{len(raw)}")
            return raw[norm[0] : norm[1]]
        return raw

    def _write_record(self, table: str, item: Node | Edge, buf: list[dict[str, Any]], path: Path, insert_fn) -> None:
        del path
        with self._lock:
            if self._batch_conn is None:
                with self.batch():
                    tgt = self._batch_node_buf if table == "nodes" else self._batch_edge_buf
                    self._write_record(table, item, tgt, self.nodes_path, insert_fn)
                return
            if self._batch_conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (item.id,)).fetchone() is None:
                buf.append(item.to_dict())
                insert_fn(self._batch_conn, item)

    def add_node(
        self, *, logical_id: str = "", valid_time: str = "", recorded_at: str | None = None,
        media_type: str = "application/json", payload: Any = None, raw_bytes: bytes | None = None,
        blob_ref: str = "", tags: Sequence[str] = (), span: Sequence[int] | None = None,
        attrs: dict[str, Any] | None = None,
    ) -> Node:
        eff_blob = str(blob_ref or "").strip()
        if raw_bytes is not None:
            stored = self.store_blob(raw_bytes)
            if eff_blob and eff_blob != stored:
                raise ValueError(f"BLOB_REF_MISMATCH:{eff_blob}!={stored}")
            eff_blob = stored
        elif eff_blob:
            _parse_blob_ref(eff_blob)
        norm_sp = _norm_span(span)
        rec = {
            "logical_id": str(logical_id or ""), "valid_time": str(valid_time or ""),
            "recorded_at": str(recorded_at) if recorded_at is not None else _utc_now(),
            "media_type": str(media_type or "application/json"), "payload": payload, "blob_ref": eff_blob,
            "tags": [str(t) for t in tags], "span": list(norm_sp) if norm_sp is not None else None,
            "attrs": dict(attrs) if isinstance(attrs, dict) else {},
        }
        rec["id"] = _node_id(rec)
        node = Node.from_dict(rec)
        self._write_record("nodes", node, self._batch_node_buf, self.nodes_path, self._insert_node)
        return node

    def add_edge(
        self, src: str, dst: str, kind: str, *, role: str = "",
        scope: dict[str, Any] | str | None = None, revision: int | str = 1,
        recorded_at: str | None = None, qualifiers: dict[str, Any] | None = None,
    ) -> Edge:
        k = str(kind or "").strip()
        if k not in VALID_EDGE_KINDS:
            raise ValueError(f"INVALID_EDGE_KIND:{k!r} (expected one of {sorted(VALID_EDGE_KINDS)})")
        rec = {
            "src": str(src), "dst": str(dst), "kind": k, "role": str(role or ""),
            "scope": {} if scope is None else (scope if isinstance(scope, (dict, str)) else {}),
            "revision": revision, "recorded_at": str(recorded_at) if recorded_at is not None else _utc_now(),
            "qualifiers": dict(qualifiers) if isinstance(qualifiers, dict) else {},
        }
        rec["id"] = _edge_id(rec)
        edge = Edge.from_dict(rec)
        self._write_record("edges", edge, self._batch_edge_buf, self.edges_path, self._insert_edge)
        return edge

    def reextract_node(
        self, source_node_id: str, *, payload: Any, logical_id: str | None = None, valid_time: str = "",
        media_type: str = "application/json", extractor: str = "", tags: Sequence[str] = (),
        span: Sequence[int] | None = None, raw_bytes: bytes | None = None, role: str = "reextraction",
        scope: dict[str, Any] | str | None = None, attrs: dict[str, Any] | None = None,
    ) -> tuple[Node, Edge]:
        src_node = self.get_node(source_node_id)
        if src_node is None:
            raise KeyError(f"SOURCE_NODE_NOT_FOUND:{source_node_id}")
        new_node = self.add_node(
            logical_id=logical_id if logical_id is not None else src_node.logical_id,
            valid_time=valid_time or src_node.valid_time, media_type=media_type, payload=payload,
            raw_bytes=raw_bytes, blob_ref="" if raw_bytes is not None else src_node.blob_ref, tags=tags,
            span=span if span is not None else (src_node.span if raw_bytes is None else None),
            attrs={**(attrs or {}), **({"extractor": extractor} if extractor else {})},
        )
        edge = self.add_edge(new_node.id, source_node_id, "derived_from", role=role, scope=scope,
                             qualifiers={"extractor": extractor} if extractor else {})
        return new_node, edge

    def pin_snapshot(self, label: str = "", *, recorded_at: str | None = None) -> dict[str, Any]:
        with self._lock:
            if self._batch_depth > 0 or self._batch_conn is not None:
                raise RuntimeError("CANNOT_PIN_SNAPSHOT_IN_BATCH")
            with _fs.program_lock(self.root / ".graph_writer"), self._conn_ctx() as conn:
                n_seq, n_cnt = map(int, conn.execute("SELECT COALESCE(MAX(seq),0), COUNT(*) FROM nodes").fetchone())
                e_seq, e_cnt = map(int, conn.execute("SELECT COALESCE(MAX(seq),0), COUNT(*) FROM edges").fetchone())
                n_ids = [r[0] for r in conn.execute("SELECT id FROM nodes WHERE seq <= ? ORDER BY seq", (n_seq,))]
                e_ids = [r[0] for r in conn.execute("SELECT id FROM edges WHERE seq <= ? ORDER BY seq", (e_seq,))]
                core = {
                    "label": str(label or ""), "node_seq": n_seq, "edge_seq": e_seq,
                    "node_count": n_cnt, "edge_count": e_cnt,
                    "nodes_digest": _sha256("\n".join(n_ids).encode("utf-8")),
                    "edges_digest": _sha256("\n".join(e_ids).encode("utf-8")),
                    "recorded_at": str(recorded_at) if recorded_at is not None else _utc_now(),
                }
                snap_id = f"snap_{_sha256(_dump(core, compact=True).encode('utf-8'))[:16]}"
                snap = {"snapshot_id": snap_id, "schema": SCHEMA_VERSION, **core}
                if conn.execute("SELECT 1 FROM snapshots WHERE snapshot_id = ?", (snap_id,)).fetchone() is None:
                    _append_jsonl(self.snapshots_path, snap)
                    conn.execute(
                        "INSERT INTO snapshots(snapshot_id, label, node_seq, edge_seq, recorded_at, raw_json) VALUES (?, ?, ?, ?, ?, ?)",
                        (snap_id, snap["label"], n_seq, e_seq, snap["recorded_at"], _dump(snap)),
                    )
                    conn.commit()
                return snap

    def load_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        sid = str(snapshot_id or "").strip()
        if not sid:
            return None
        with self._conn_ctx() as conn:
            row = conn.execute("SELECT raw_json FROM snapshots WHERE snapshot_id = ?", (sid,)).fetchone()
            return json.loads(row[0]) if row is not None else None

    def _verify_snapshot_rows(self, n_rows, e_rows) -> None:
        n_id_set, blob_lens = {r[0] for r in n_rows}, {}
        for r in n_rows:
            _check_blob_span(self, r[0], _verify_row_hash("nodes", r[0], r[-1], r[1:-1]), blob_lens)
        for r in e_rows:
            eobj = _verify_row_hash("edges", r[0], r[-1], r[1:-1])
            if str(eobj.get("src") or "") not in n_id_set or str(eobj.get("dst") or "") not in n_id_set:
                raise ValueError(f"SNAPSHOT_DANGLING_EDGE:{r[0]}")

    def _snapshot_cut(self, snapshot: str | dict[str, Any] | None) -> tuple[int | None, int | None]:
        if not snapshot:
            return None, None
        _snap_fields = ("label", "node_seq", "edge_seq", "node_count", "edge_count", "nodes_digest", "edges_digest", "recorded_at")
        if isinstance(snapshot, dict):
            obj = snapshot
            core = {k: obj[k] for k in _snap_fields if k in obj}
            if obj.get("snapshot_id") != f"snap_{_sha256(_dump(core, compact=True).encode('utf-8'))[:16]}":
                raise ValueError(f"SNAPSHOT_HASH_MISMATCH:{obj.get('snapshot_id')}")
            recorded = self.load_snapshot(str(obj.get("snapshot_id") or ""))
            if recorded is None:
                raise ValueError(f"SNAPSHOT_UNKNOWN_IN_GRAPH:{obj.get('snapshot_id')}")
            if any(recorded.get(k) != obj.get(k) for k in _snap_fields):
                raise ValueError(f"SNAPSHOT_HASH_MISMATCH:{obj.get('snapshot_id')}")
        else:
            obj = self.load_snapshot(str(snapshot))
            if obj is None:
                raise KeyError(f"SNAPSHOT_NOT_FOUND:{snapshot!r}")
            core = {k: obj[k] for k in _snap_fields if k in obj}
            if obj.get("snapshot_id") != f"snap_{_sha256(_dump(core, compact=True).encode('utf-8'))[:16]}":
                raise ValueError(f"SNAPSHOT_HASH_MISMATCH:{obj.get('snapshot_id')}")
        n_seq, e_seq = int(obj["node_seq"]), int(obj["edge_seq"])
        with self._conn_ctx() as conn:
            n_rows = conn.execute(f"SELECT {_idx_sql('nodes')} FROM nodes WHERE seq <= ? ORDER BY seq", (n_seq,)).fetchall()
            e_rows = conn.execute(f"SELECT {_idx_sql('edges')} FROM edges WHERE seq <= ? ORDER BY seq", (e_seq,)).fetchall()
        for lbl, rows, cnt_k, dig_k in (("nodes", n_rows, "node_count", "nodes_digest"), ("edges", e_rows, "edge_count", "edges_digest")):
            ids = [r[0] for r in rows]
            if len(ids) != int(obj[cnt_k]) or _sha256("\n".join(ids).encode("utf-8")) != obj[dig_k]:
                raise ValueError(f"SNAPSHOT_DIGEST_MISMATCH:{lbl}:{obj.get('snapshot_id')}")
        self._verify_snapshot_rows(n_rows, e_rows)
        return n_seq, e_seq

    def rebuild_sqlite(self) -> dict[str, Any]:
        with self._lock:
            if self._batch_depth > 0 or self._batch_conn is not None:
                raise RuntimeError("CANNOT_REBUILD_INSIDE_BATCH")
            with _fs.program_lock(self.root / ".graph_writer"), self._conn_ctx() as conn:
                try:
                    if not conn.in_transaction:
                        conn.execute("BEGIN")
                    for stbl in ("nodes_fts", "nodes_fts_data", "nodes_fts_idx", "nodes_fts_content", "nodes_fts_docsize", "nodes_fts_config"):
                        conn.execute(f"DROP TABLE IF EXISTS {stbl}")
                    try:
                        conn.execute("CREATE VIRTUAL TABLE nodes_fts USING fts5(id UNINDEXED, text, tokenize='unicode61')")
                        self._has_fts5 = True
                    except sqlite3.OperationalError as exc:
                        if "no such module" not in str(exc).lower():
                            raise
                        self._has_fts5 = False
                    for tbl in ("nodes", "edges", "snapshots", "node_meta", "node_families"):
                        conn.execute(f"DELETE FROM {tbl}")
                    conn.execute("DELETE FROM sqlite_sequence")
                    nodes, edges, snaps = _read_jsonl(self.nodes_path), _read_jsonl(self.edges_path), _read_jsonl(self.snapshots_path)
                    for obj in nodes:
                        self._insert_node(conn, Node.from_dict(obj), ignore=True)
                    for obj in edges:
                        self._insert_edge(conn, Edge.from_dict(obj), ignore=True)
                    for sn in snaps:
                        vals = (sn["snapshot_id"], str(sn.get("label") or ""), int(sn["node_seq"]), int(sn["edge_seq"]), str(sn.get("recorded_at") or ""), _dump(sn))
                        conn.execute("INSERT OR IGNORE INTO snapshots(snapshot_id,label,node_seq,edge_seq,recorded_at,raw_json) VALUES (?,?,?,?,?,?)", vals)
                    _cidx.recompute_all_tms(conn, nodes_path=self.nodes_path, edges_path=self.edges_path)
                    if self._has_fts5:
                        conn.execute("INSERT INTO nodes_fts(nodes_fts) VALUES('integrity-check')")
                    conn.execute("PRAGMA optimize")
                    conn.commit()
                except BaseException:
                    with contextlib.suppress(sqlite3.Error):
                        conn.rollback()
                    raise
                fams_cnt = int(conn.execute("SELECT COUNT(*) FROM node_families").fetchone()[0])
                vacuum_ok, vacuum_warning = True, ""
                try:
                    conn.execute("VACUUM")
                except sqlite3.OperationalError as exc:
                    vacuum_ok, vacuum_warning = False, str(exc)
                return {"nodes": len(nodes), "edges": len(edges), "snapshots": len(snaps), "node_families": fams_cnt, "vacuum_ok": vacuum_ok, "vacuum_warning": vacuum_warning}

    def rebuild_index(self) -> dict[str, Any]:
        return self.rebuild_sqlite()

    def snapshot_cut(self, snapshot: str | dict[str, Any] | None = None) -> tuple[int | None, int | None]:
        return self._snapshot_cut(snapshot)

    def has_indexed_projection(self) -> bool:
        with self._conn_ctx() as conn:
            return _cidx.has_current_index(conn, nodes_path=self.nodes_path, edges_path=self.edges_path)

    def effective_state_map(self, node_ids: Sequence[str] | None = None, *, snapshot: str | dict[str, Any] | None = None) -> dict[str, tuple[str, str]]:
        n_cut, e_cut = self._snapshot_cut(snapshot)
        with self._conn_ctx() as conn:
            return _cidx.fetch_effective_states(conn, node_ids, n_cut=n_cut, e_cut=e_cut)

    def get_nodes_by_ids(self, node_ids: Sequence[str], *, snapshot: str | dict[str, Any] | None = None) -> dict[str, Node]:
        """Batch-fetch & hash-verify specific nodes by ID in chunked SQL `IN (...)` queries."""
        uniq = list(dict.fromkeys(str(i).strip() for i in node_ids if str(i).strip()))
        if not uniq:
            return {}
        n_cut, _ = self._snapshot_cut(snapshot)
        cut_sql, tail = (" AND seq <= ?", (n_cut,)) if n_cut is not None else ("", ())
        out: dict[str, Node] = {}
        with self._conn_ctx() as conn:
            for start in range(0, len(uniq), 500):
                chunk = uniq[start : start + 500]
                ph = ",".join("?" for _ in chunk)
                sql = f"SELECT {_idx_sql('nodes')} FROM nodes WHERE id IN ({ph}){cut_sql}"
                for r in conn.execute(sql, (*chunk, *tail)):
                    out[str(r[0])] = Node.from_dict(_verify_row_hash("nodes", r[0], r[-1], r[1:-1]))
        return out

    def _connect_readonly(self) -> tuple[sqlite3.Connection, bool]:
        if self.sqlite_path.is_file():
            if self._ro_conn is not None:
                return self._ro_conn, False
            uri = self.sqlite_path.as_uri()
            try:
                conn = sqlite3.connect(f"{uri}?mode=ro", uri=True, timeout=5.0)
                conn.row_factory = sqlite3.Row
                self._has_fts5 = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nodes_fts'").fetchone() is not None
                self._ro_conn = conn
                return conn, False
            except sqlite3.OperationalError:
                conn = sqlite3.connect(f"{uri}?mode=ro&immutable=1", uri=True, timeout=5.0)
                conn.row_factory = sqlite3.Row
                self._has_fts5 = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nodes_fts'").fetchone() is not None
                self._ro_conn = conn
                return conn, False
        if self._ro_mem_conn is None:
            mem = sqlite3.connect(":memory:")
            mem.row_factory = sqlite3.Row
            self._ensure_schema(mem)
            for obj in _read_jsonl(self.nodes_path):
                self._insert_node(mem, Node.from_dict(obj), ignore=True)
            for obj in _read_jsonl(self.edges_path):
                self._insert_edge(mem, Edge.from_dict(obj), ignore=True)
            for sn in _read_jsonl(self.snapshots_path):
                vals = (sn["snapshot_id"], str(sn.get("label") or ""), int(sn["node_seq"]), int(sn["edge_seq"]), str(sn.get("recorded_at") or ""), _dump(sn))
                mem.execute("INSERT OR IGNORE INTO snapshots(snapshot_id,label,node_seq,edge_seq,recorded_at,raw_json) VALUES (?,?,?,?,?,?)", vals)
            _cidx.recompute_all_tms(mem)
            mem.commit()
            self._ro_mem_conn = mem
        return self._ro_mem_conn, False

    def _conn_ctx(self):
        @contextlib.contextmanager
        def _cm():
            if self._batch_conn is not None:
                yield self._batch_conn
                return
            if self._read_only:
                conn, should_close = self._connect_readonly()
                try:
                    yield conn
                finally:
                    if should_close:
                        conn.close()
                return
            conn = self._connect()
            try:
                self._ensure_schema(conn)
                yield conn
            finally:
                conn.close()

        return _cm()

    def _query(self, table: str, filters: dict[str, Any], limit: int | None, cut: int | None) -> list[dict[str, Any]]:
        clauses = (["seq <= ?"] if cut is not None else []) + [f"{k} = ?" for k, v in filters.items() if v]
        params: list[Any] = ([cut] if cut is not None else []) + [str(v) for v in filters.values() if v]
        lim_sql = ""
        if limit is not None:
            lim_sql = " LIMIT ?"
            params.append(max(1, int(limit)))
        sql = f"SELECT {_idx_sql(table)} FROM {table}{' WHERE ' + ' AND '.join(clauses) if clauses else ''} ORDER BY seq{lim_sql}"
        with self._conn_ctx() as conn:
            return [_verify_row_hash(table, r[0], r[-1], r[1:-1]) for r in conn.execute(sql, params)]

    def get_node(self, node_id: str, *, snapshot: str | dict[str, Any] | None = None) -> Node | None:
        nid = str(node_id or "").strip()
        if not nid:
            return None
        rows = self._query("nodes", {"id": nid}, 1, self._snapshot_cut(snapshot)[0])
        return Node.from_dict(rows[0]) if rows else None

    def get_nodes_by_logical_id(self, logical_id: str, *, snapshot: str | dict[str, Any] | None = None) -> list[Node]:
        lid = str(logical_id or "").strip()
        if not lid:
            return []
        return self.list_nodes(logical_id=lid, snapshot=snapshot)

    def list_nodes(
        self, *, logical_id: str = "", tag: str = "", media_type: str = "",
        limit: int | None = None, snapshot: str | dict[str, Any] | None = None,
    ) -> list[Node]:
        rows = self._query("nodes", {"logical_id": logical_id, "media_type": media_type}, limit, self._snapshot_cut(snapshot)[0])
        nodes = [Node.from_dict(r) for r in rows]
        return [n for n in nodes if tag in n.tags] if tag else nodes

    def find_edges(
        self, *, src: str = "", dst: str = "", kind: str = "", role: str = "",
        limit: int | None = None, snapshot: str | dict[str, Any] | None = None,
    ) -> list[Edge]:
        rows = self._query("edges", {"src": src, "dst": dst, "kind": kind, "role": role}, limit, self._snapshot_cut(snapshot)[1])
        return [Edge.from_dict(r) for r in rows]

    def search_fts(self, query: str, *, limit: int = 20, snapshot: str | dict[str, Any] | None = None) -> list[Node]:
        q_raw = str(query or "").strip()
        if not q_raw:
            return []
        n_cut = self._snapshot_cut(snapshot)[0]
        lim = max(1, int(limit))
        with self._conn_ctx() as conn:
            tokens = _FTS_TOKEN_RE.findall(q_raw)
            if self._has_fts5:
                if not tokens:
                    return []
                cut_sql = " AND n.seq <= ?" if n_cut is not None else ""
                sql_fts = f"SELECT n.id, n.raw_json FROM nodes_fts f JOIN nodes n ON n.id = f.id WHERE nodes_fts MATCH ?{cut_sql} ORDER BY bm25(nodes_fts) LIMIT ?"
                q_variants = [" AND ".join(f'"{t}"' for t in tokens[:12])]
                if len(tokens) > 1:
                    q_variants.append(" OR ".join(f'"{t}"' for t in tokens[:12]))
                try:
                    for fts_q in q_variants:
                        rows = conn.execute(sql_fts, [fts_q, *([n_cut] if n_cut is not None else []), lim]).fetchall()
                        if rows:
                            return [Node.from_dict(_verify_row_hash("nodes", str(r[0]), r[1])) for r in rows]
                    return []
                except sqlite3.DatabaseError:
                    pass
            q_low = q_raw.lower()
            cut_sql = " WHERE seq <= ?" if n_cut is not None else ""
            tail = (n_cut,) if n_cut is not None else ()
            out: list[Node] = []
            for r in conn.execute(f"SELECT id, raw_json FROM nodes{cut_sql} ORDER BY seq", tail):
                nd = Node.from_dict(_verify_row_hash("nodes", str(r[0]), r[1]))
                if q_low in _search_text(nd).lower():
                    out.append(nd)
                    if len(out) >= lim:
                        break
            return out

    def lineage_ancestors(
        self, node_id: str, *, snapshot: str | dict[str, Any] | None = None,
        include_siblings: bool = True, max_depth: int | None = None,
    ) -> list[str]:
        """Return full transitive upstream closure (`derived_from`, `generated`, `used`) plus optional `logical_id` siblings."""
        return self._traverse_lineage(node_id, snapshot=snapshot, include_siblings=include_siblings, max_depth=max_depth, roots_only=False)

    def lineage_roots(self, node_id: str, *, snapshot: str | dict[str, Any] | None = None, max_depth: int | None = None) -> list[str]:
        """Return upstream root IDs across `derived_from` (`src->dst`) and `generated`/`used` provenance."""
        return self._traverse_lineage(node_id, snapshot=snapshot, include_siblings=False, max_depth=max_depth, roots_only=True)

    def _traverse_lineage(
        self, node_id: str, *, snapshot: str | dict[str, Any] | None, include_siblings: bool, max_depth: int | None, roots_only: bool,
    ) -> list[str]:
        start = str(node_id or "").strip()
        if not start:
            return []
        n_cut, e_cut = self._snapshot_cut(snapshot)
        n_cut_sql, n_tail = (" AND seq <= ?", (n_cut,)) if n_cut is not None else ("", ())
        visited, roots, queue = {start}, set(), deque([(start, 0)])
        with self._conn_ctx() as conn:
            while queue:
                cur, depth = queue.popleft()
                if max_depth is not None and depth >= max_depth:
                    roots.add(cur)
                    continue
                nbrs = _upstream_neighbors(conn, cur, e_cut)
                if include_siblings:
                    nrow = conn.execute(f"SELECT logical_id FROM nodes WHERE id = ?{n_cut_sql}", (cur, *n_tail)).fetchone()
                    if nrow is not None and nrow[0]:
                        nbrs.extend(r[0] for r in conn.execute(f"SELECT id FROM nodes WHERE logical_id = ?{n_cut_sql}", (nrow[0], *n_tail)))
                if not nbrs:
                    roots.add(cur)
                    continue
                for p in dict.fromkeys(nbrs):
                    if p not in visited:
                        visited.add(p)
                        queue.append((p, depth + 1))
        return sorted(roots if roots_only else visited)

    def verify_integrity(self) -> dict[str, Any]:
        errors: list[str] = []
        nodes, edges, snaps = _read_jsonl(self.nodes_path), _read_jsonl(self.edges_path), _read_jsonl(self.snapshots_path)
        node_ids: set[str] = set()
        blob_lens: dict[str, int] = {}
        for obj in nodes:
            nid = str(obj.get("id") or "")
            node_ids.add(nid)
            if _node_id(obj) != nid:
                errors.append(f"NODE_HASH_MISMATCH:{nid}")
            bref = str(obj.get("blob_ref") or "")
            if bref and bref not in blob_lens:
                try:
                    blob_lens[bref] = len(self.restore_blob(bref))
                except (OSError, ValueError, FileNotFoundError) as exc:
                    errors.append(str(exc))
                    blob_lens[bref] = -1
            raw_sp = obj.get("span")
            if raw_sp is not None:
                try:
                    sp = _norm_span(raw_sp)
                    if not bref:
                        errors.append(f"SPAN_WITHOUT_BLOB:{nid}")
                    elif sp is not None and blob_lens.get(bref, -1) >= 0 and sp[1] > blob_lens[bref]:
                        errors.append(f"SPAN_OUT_OF_RANGE:{nid}:{sp[0]}:{sp[1]}>{blob_lens[bref]}")
                except ValueError as exc:
                    errors.append(f"INVALID_SPAN:{nid}:{exc}")
        for obj in edges:
            eid = str(obj.get("id") or "")
            if _edge_id(obj) != eid:
                errors.append(f"EDGE_HASH_MISMATCH:{eid}")
            if str(obj.get("src") or "") not in node_ids:
                errors.append(f"DANGLING_EDGE_SRC:{eid}:{obj.get('src')}")
            if str(obj.get("dst") or "") not in node_ids:
                errors.append(f"DANGLING_EDGE_DST:{eid}:{obj.get('dst')}")
        seq_n_ids = [str(o.get("id") or "") for o in nodes]
        seq_e_ids = [str(o.get("id") or "") for o in edges]
        bad_span_ids = {err.split(":", 1)[1].split(":", 1)[0] for err in errors if err.startswith(("SPAN_", "INVALID_SPAN:"))}
        for sn in snaps:
            sid = str(sn.get("snapshot_id") or "")
            core = {k: sn[k] for k in ("label", "node_seq", "edge_seq", "node_count", "edge_count", "nodes_digest", "edges_digest", "recorded_at") if k in sn}
            if f"snap_{_sha256(_dump(core, compact=True).encode('utf-8'))[:16]}" != sid:
                errors.append(f"SNAPSHOT_HASH_MISMATCH:{sid}")
            ns, es = int(sn.get("node_seq", -1)), int(sn.get("edge_seq", -1))
            if ns < 0 or ns > len(seq_n_ids) or es < 0 or es > len(seq_e_ids):
                errors.append(f"SNAPSHOT_SEQ_OUT_OF_RANGE:{sid}")
                continue
            if ns != int(sn.get("node_count", -1)) or _sha256("\n".join(seq_n_ids[:ns]).encode("utf-8")) != sn.get("nodes_digest"):
                errors.append(f"SNAPSHOT_DIGEST_MISMATCH:nodes:{sid}")
            if es != int(sn.get("edge_count", -1)) or _sha256("\n".join(seq_e_ids[:es]).encode("utf-8")) != sn.get("edges_digest"):
                errors.append(f"SNAPSHOT_DIGEST_MISMATCH:edges:{sid}")
            sn_nset = set(seq_n_ids[:ns])
            for nid in sn_nset & bad_span_ids:
                errors.append(f"SNAPSHOT_SPAN_INVALID:{sid}:{nid}")
            for eobj in edges[:es]:
                if str(eobj.get("src") or "") not in sn_nset or str(eobj.get("dst") or "") not in sn_nset:
                    errors.append(f"SNAPSHOT_DANGLING_EDGE:{sid}:{eobj.get('id')}")
        self._verify_sqlite_projection(nodes, edges, snaps, errors)
        return {
            "ok": not errors, "nodes_checked": len(nodes), "edges_checked": len(edges),
            "blobs_checked": len(blob_lens), "snapshots_checked": len(snaps), "errors": errors,
        }

    def _verify_sqlite_projection(
        self, nodes: list[dict[str, Any]], edges: list[dict[str, Any]], snaps: list[dict[str, Any]], errors: list[str],
    ) -> None:
        if not self.sqlite_path.is_file():
            errors.append("SQLITE_MISSING")
            return
        specs = (
            ("nodes", "NODE", "id", (*_NODE_IDX_COLS, "tags_json", "span_json"), nodes),
            ("edges", "EDGE", "id", _EDGE_IDX_COLS, edges),
            ("snapshots", "SNAPSHOT", "snapshot_id", (), snaps),
        )
        with self._conn_ctx() as conn:
            for tbl, tag, pk, cols, records in specs:
                canon: dict[str, str] = {}
                for o in records:
                    canon.setdefault(str(o.get(pk) or ""), _dump(o))
                col_sql = ", ".join((pk, *cols, "raw_json"))
                seen: set[str] = set()
                for row in conn.execute(f"SELECT {col_sql} FROM {tbl}"):
                    rid = str(row[0])
                    seen.add(rid)
                    if rid not in canon:
                        errors.append(f"SQLITE_EXTRA_{tag}:{rid}")
                        continue
                    try:
                        parsed = json.loads(row[-1]) if tbl == "snapshots" else _verify_row_hash(tbl, rid, row[-1], row[1:-1])
                    except (ValueError, json.JSONDecodeError) as exc:
                        errors.append(str(exc) if tbl != "snapshots" else f"SQLITE_SNAPSHOT_CORRUPT_JSON:{rid}")
                        continue
                    if not isinstance(parsed, dict) or _dump(parsed) != canon[rid]:
                        errors.append(f"SQLITE_{tag}_CONTENT_MISMATCH:{rid}")
                errors.extend(f"SQLITE_MISSING_{tag}:{mid}" for mid in canon.keys() - seen)
            if self._has_fts5:
                fts_canon: dict[str, str] = {}
                for o in nodes:
                    fts_canon.setdefault(str(o.get("id") or ""), _search_text(Node.from_dict(o)))
                fts_seen: set[str] = set()
                try:
                    for rid_raw, txt_raw in conn.execute("SELECT id, text FROM nodes_fts"):
                        rid = str(rid_raw)
                        if rid in fts_seen:
                            errors.append(f"SQLITE_FTS_DUPLICATE:{rid}")
                        elif rid not in fts_canon:
                            errors.append(f"SQLITE_FTS_EXTRA:{rid}")
                        elif not isinstance(txt_raw, str) or txt_raw != fts_canon[rid]:
                            errors.append(f"SQLITE_FTS_TEXT_MISMATCH:{rid}")
                        fts_seen.add(rid)
                    errors.extend(f"SQLITE_FTS_MISSING:{mid}" for mid in fts_canon.keys() - fts_seen)
                    if not self._read_only:
                        conn.execute("INSERT INTO nodes_fts(nodes_fts) VALUES('integrity-check')")
                except sqlite3.DatabaseError as exc:
                    errors.append(f"SQLITE_FTS_INTEGRITY_ERROR:{exc}")
            _cidx.verify_derived_index(conn, nodes, errors, edges=edges)

    def stats(self, *, snapshot: str | dict[str, Any] | None = None) -> dict[str, Any]:
        n_cut, e_cut = self._snapshot_cut(snapshot)
        with self._conn_ctx() as conn:
            if _cidx.has_current_index(conn, nodes_path=self.nodes_path, edges_path=self.edges_path):
                return _cidx.indexed_stats(conn, root=str(self.root), schema=SCHEMA_VERSION, has_fts5=self._has_fts5, n_cut=n_cut, e_cut=e_cut)
        nodes, edges = self.list_nodes(snapshot=snapshot), self.find_edges(snapshot=snapshot)
        by_kind, by_role = {}, {}
        for e in edges:
            by_kind[e.kind] = by_kind.get(e.kind, 0) + 1
            by_role[e.role or "(none)"] = by_role.get(e.role or "(none)", 0) + 1
        return {
            "schema": SCHEMA_VERSION, "root": str(self.root), "node_count": len(nodes), "edge_count": len(edges),
            "unique_blobs": len({n.blob_ref for n in nodes if n.blob_ref}), "fts5_enabled": self._has_fts5,
            "edges_by_kind": by_kind, "edges_by_role": by_role, "edges_missing_role": by_role.get("(none)", 0),
        }
