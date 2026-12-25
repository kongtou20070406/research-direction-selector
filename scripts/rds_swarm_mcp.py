"""Pure-stdlib local stdio MCP server (`rds-swarm`) exposing 17 explicit RLM coroutine & multi-harness swarm tools."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_harness  # noqa: E402
import rds_swarm  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "rds-swarm", "version": "9.7.4"}
MAX_MESSAGE_BYTES = 8 * 1024 * 1024

_STR = {"type": "string"}
_BOOL = {"type": "boolean"}
_STRS = {"type": "array", "items": _STR}
_REFS = {"type": "array", "items": {"oneOf": [_STR, {"type": "object"}]}}
_MODE = {"type": "string", "enum": ["inherit", "share", "branch"]}
_HARNESS = {"type": "string", "enum": list(rds_harness.VALID_HARNESS_OPTS)}


def _schema(required: list[str], props: dict[str, Any], *, one_of: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "required": required, "properties": props, "additionalProperties": False}
    if one_of:
        out["oneOf"] = one_of
    return out


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "swarm_init",
        "description": "Initialize an explicit user-triggered RDS Swarm backed by SQLite WAL and pluggable CLI harnesses.",
        "inputSchema": _schema(
            ["title"],
            {
                "title": _STR, "project_root": _STR, "model": _STR, "harness": _HARNESS, "workspace_mode": _MODE,
                "base_ref": _STR, "max_parallel": {"type": "integer", "minimum": 1},
                "max_workers": {"type": "integer", "minimum": 1}, "max_depth": {"type": "integer", "minimum": 1},
                "token_budget": {"type": "integer", "minimum": 0},
                "global_token_budget": {"type": "integer", "minimum": 0},
                "timeout_sec": {"type": "integer", "minimum": 1},
                "verify_cmd": _STR, "request_id": _STR,
            },
        ),
    },
    {
        "name": "swarm_add",
        "description": "Add one or more wave-1 (or --from) coroutines to a swarm with optional multi-harness routing and lossless context_refs.",
        "inputSchema": _schema(
            ["swarm_id", "name"],
            {
                "swarm_id": _STR, "name": _STR, "n": {"type": "integer", "minimum": 1},
                "brief": _STR, "tasks": _STRS, "from": _STRS, "write": _BOOL,
                "harness": _HARNESS, "model": _STR, "workspace_mode": _MODE, "verify_cmd": _STR,
                "context_refs": _REFS, "token_budget": {"type": "integer", "minimum": 0},
                "max_depth": {"type": "integer", "minimum": 1}, "suspend": _BOOL,
                "auto_rework": {"type": "integer", "minimum": 0, "maximum": 10},
                "timeout_sec": {"type": "integer", "minimum": 1}, "request_id": _STR, "project_root": _STR,
            },
            one_of=[{"required": ["brief"]}, {"required": ["tasks"]}],
        ),
    },
    {
        "name": "swarm_expand",
        "description": "Expand a next-wave branch from verified done/suspended parent worker(s), injecting lossless context_refs, patches, and active tombstones.",
        "inputSchema": _schema(
            ["swarm_id", "name", "from"],
            {
                "swarm_id": _STR, "name": _STR, "from": _STRS, "n": {"type": "integer", "minimum": 1},
                "brief": _STR, "tasks": _STRS, "write": _BOOL, "allow_unverified": _BOOL,
                "harness": _HARNESS, "model": _STR, "workspace_mode": _MODE, "verify_cmd": _STR,
                "context_refs": _REFS, "token_budget": {"type": "integer", "minimum": 0},
                "max_depth": {"type": "integer", "minimum": 1}, "suspend": _BOOL,
                "auto_rework": {"type": "integer", "minimum": 0, "maximum": 10},
                "timeout_sec": {"type": "integer", "minimum": 1}, "request_id": _STR, "project_root": _STR,
            },
            one_of=[{"required": ["brief"]}, {"required": ["tasks"]}],
        ),
    },
    {
        "name": "swarm_call",
        "description": "RLM recursive child coroutine call (depth < max_depth) inheriting parent token budget, workspace isolation, and lossless context_refs.",
        "inputSchema": _schema(
            ["swarm_id", "parent_worker", "name", "brief"],
            {
                "swarm_id": _STR, "parent_worker": _STR, "name": _STR, "brief": _STR,
                "harness": _HARNESS, "model": _STR, "workspace_mode": _MODE, "write": _BOOL,
                "suspend": _BOOL, "context_refs": _REFS, "token_budget": {"type": "integer", "minimum": 0},
                "max_depth": {"type": "integer", "minimum": 1}, "verify_cmd": _STR,
                "auto_rework": {"type": "integer", "minimum": 0, "maximum": 10},
                "timeout_sec": {"type": "integer", "minimum": 1}, "request_id": _STR, "project_root": _STR,
            },
        ),
    },
    {
        "name": "swarm_resume",
        "description": "Wake a suspended or done coroutine in-place via native harness session ID, injecting follow-up message and lossless context_refs.",
        "inputSchema": _schema(
            ["swarm_id", "worker", "message"],
            {
                "swarm_id": _STR, "worker": _STR, "message": _STR, "context_refs": _REFS,
                "suspend": _BOOL, "write": _BOOL, "verify_cmd": _STR,
                "auto_rework": {"type": "integer", "minimum": 0, "maximum": 10},
                "timeout_sec": {"type": "integer", "minimum": 1}, "request_id": _STR, "project_root": _STR,
            },
        ),
    },
    {
        "name": "swarm_a2a",
        "description": "Point-to-point agent-to-agent message delivery with lossless context_refs (never broadcasts to global board).",
        "inputSchema": _schema(
            ["swarm_id", "to_worker", "message"],
            {
                "swarm_id": _STR, "from_worker": _STR, "to_worker": _STR, "message": _STR,
                "context_refs": _REFS, "wake": _BOOL, "request_id": _STR, "project_root": _STR,
            },
        ),
    },
    {
        "name": "swarm_harnesses",
        "description": "Probe installed local harness CLIs (pi, codex, claude, gemini), versions, probe latencies, and role recommendations.",
        "inputSchema": _schema([], {"include_version": _BOOL, "timeout": {"type": "integer", "minimum": 1}}),
    },
    {
        "name": "swarm_status",
        "description": "Reap dead supervisors and return compact swarm status, counts, tombstones, and worker projections.",
        "inputSchema": _schema(["swarm_id"], {"swarm_id": _STR, "wave": {"type": "integer", "minimum": 1}, "request_id": _STR, "project_root": _STR}),
    },
    {
        "name": "swarm_health",
        "description": "Headless health & budget guard: reap dead PIDs, detect stalled workers, and enforce global_token_budget circuit breaker.",
        "inputSchema": _schema(
            ["swarm_id"],
            {
                "swarm_id": _STR, "stall_sec": {"type": "integer", "minimum": 1},
                "auto_trip_budget": _BOOL, "request_id": _STR, "project_root": _STR,
            },
        ),
    },
    {
        "name": "swarm_board",
        "description": "Read cursor-paginated shared board posts for a swarm.",
        "inputSchema": _schema(
            ["swarm_id"],
            {
                "swarm_id": _STR,
                "after": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "request_id": _STR,
                "project_root": _STR,
            },
        ),
    },
    {
        "name": "swarm_post",
        "description": "Post a message to the swarm board; @mentioning a done or suspended worker wakes it once into waiting.",
        "inputSchema": _schema(
            ["swarm_id", "body"],
            {"swarm_id": _STR, "author": _STR, "body": _STR, "artifacts": _STRS, "request_id": _STR, "project_root": _STR},
        ),
    },
    {
        "name": "swarm_prune",
        "description": "Terminate and prune a branch, recording an active tombstone (reason + evidence) injected into all future workers.",
        "inputSchema": _schema(
            ["swarm_id", "worker", "reason", "evidence"],
            {
                "swarm_id": _STR, "worker": _STR, "reason": _STR, "evidence": _STR,
                "do_not_retry": _BOOL, "cleanup": _BOOL, "request_id": _STR, "project_root": _STR,
            },
        ),
    },
    {
        "name": "swarm_kill",
        "description": "Cancel and kill an active worker (child process tree first, then supervisor).",
        "inputSchema": _schema(["swarm_id", "worker"], {"swarm_id": _STR, "worker": _STR, "reason": _STR, "request_id": _STR, "project_root": _STR}),
    },
    {
        "name": "swarm_verify",
        "description": "Run or re-run the trusted local verifier command on a worker without altering its done/suspended/failed state.",
        "inputSchema": _schema(["swarm_id", "worker"], {"swarm_id": _STR, "worker": _STR, "cmd": _STR, "request_id": _STR, "project_root": _STR}),
    },
    {
        "name": "swarm_summary",
        "description": "Return a compact synthesis of wave winners, pruned tombstones, and verifier metrics.",
        "inputSchema": _schema(["swarm_id"], {"swarm_id": _STR, "request_id": _STR, "project_root": _STR}),
    },
    {
        "name": "swarm_model",
        "description": "Read or update the swarm default worker model.",
        "inputSchema": _schema(["swarm_id"], {"swarm_id": _STR, "model": _STR, "request_id": _STR, "project_root": _STR}),
    },
    {
        "name": "swarm_finalize",
        "description": "Finalize a swarm and optionally archive and remove branch/share worktrees.",
        "inputSchema": _schema(["swarm_id"], {"swarm_id": _STR, "cleanup": _BOOL, "request_id": _STR, "project_root": _STR}),
    },
]
_SPEC_MAP = {s["name"]: s for s in TOOL_SPECS}


class _InvalidToolArgError(ValueError):
    """Sanitized validation error never echoing raw untrusted input."""


def _validate_args(name: str, args: dict[str, Any]) -> None:
    spec = _SPEC_MAP[name]["inputSchema"]
    allowed = set(spec["properties"].keys())
    unknown = set(args.keys()) - allowed
    if unknown:
        raise _InvalidToolArgError(f"unknown argument(s): {', '.join(sorted(unknown))}")
    for req in spec.get("required") or ():
        if req not in args or args[req] is None or (isinstance(args[req], str) and not args[req].strip()):
            raise _InvalidToolArgError(f"missing required parameter: {req}")
    for k, v in args.items():
        if v is None:
            continue
        ps = spec["properties"][k]
        t = ps.get("type")
        if t == "integer" and (isinstance(v, bool) or not isinstance(v, int)):
            raise _InvalidToolArgError(f"invalid integer parameter: {k}")
        if t == "boolean" and not isinstance(v, bool):
            raise _InvalidToolArgError(f"invalid boolean parameter: {k}")
        if t == "string" and not isinstance(v, str):
            raise _InvalidToolArgError(f"invalid string parameter: {k}")
        if t == "array":
            if not isinstance(v, list):
                raise _InvalidToolArgError(f"invalid array parameter: {k}")
            items = ps.get("items") or {}
            if items.get("type") == "string" and not all(isinstance(x, str) for x in v):
                raise _InvalidToolArgError(f"invalid string array parameter: {k}")
            if "oneOf" in items and not all(isinstance(x, (str, dict)) for x in v):
                raise _InvalidToolArgError(f"invalid context_refs array parameter: {k}")
        if "minimum" in ps and isinstance(v, (int, float)) and not isinstance(v, bool) and v < ps["minimum"]:
            raise _InvalidToolArgError(f"parameter below minimum: {k}")
        if "maximum" in ps and isinstance(v, (int, float)) and not isinstance(v, bool) and v > ps["maximum"]:
            raise _InvalidToolArgError(f"parameter above maximum: {k}")
        if "enum" in ps and v not in ps["enum"]:
            raise _InvalidToolArgError(f"invalid enum parameter: {k}")
    one_of = spec.get("oneOf")
    if isinstance(one_of, list) and one_of:
        matched = False
        for branch in one_of:
            reqs = branch.get("required") or ()
            if reqs and all(
                (r in args and args[r] is not None and (not isinstance(args[r], str) or bool(args[r].strip())) and (not isinstance(args[r], list) or bool(args[r])))
                for r in reqs
            ):
                matched = True
                break
        if not matched:
            raise _InvalidToolArgError("missing required oneOf parameter")


def dispatch_tool(
    name: str,
    arguments: dict[str, Any] | None,
    *,
    db_path: Path | None = None,
    runner=None,
    sync: bool = False,
) -> dict[str, Any]:
    if name not in _SPEC_MAP:
        return {"ok": False, "error_code": "UNKNOWN_TOOL", "error": "unknown tool"}
    if arguments is not None and not isinstance(arguments, dict):
        raise _InvalidToolArgError("arguments must be an object")
    args = dict(arguments or {})
    _validate_args(name, args)
    cmd = name.removeprefix("swarm_")
    if cmd == "harnesses":
        return rds_swarm.swarm_harnesses(include_version=bool(args.get("include_version", True)), timeout=float(args.get("timeout", 4.0)))
    if cmd == "init":
        return rds_swarm.swarm_init(
            title=args["title"], project_root=args.get("project_root"), model=args.get("model", ""),
            harness=args.get("harness", "pi"), workspace_mode=args.get("workspace_mode", "branch"),
            base_ref=args.get("base_ref", ""), max_parallel=args.get("max_parallel", 4),
            max_workers=args.get("max_workers", 32), max_depth=args.get("max_depth", 3),
            token_budget=args.get("token_budget", 0),
            global_token_budget=args.get("global_token_budget", 0),
            timeout_sec=args.get("timeout_sec", 300),
            verify_cmd=args.get("verify_cmd", ""), request_id=args.get("request_id", ""), db_path=db_path,
        )
    sid = args["swarm_id"]
    if cmd in ("add", "expand"):
        fn = rds_swarm.swarm_expand if cmd == "expand" else rds_swarm.swarm_add
        kw: dict[str, Any] = dict(
            name=args["name"], n=args.get("n"), brief=args.get("brief", ""), tasks=args.get("tasks"),
            from_workers=args.get("from"), write=bool(args.get("write", False)),
            harness=args.get("harness", ""), model=args.get("model", ""), workspace_mode=args.get("workspace_mode", ""),
            verify_cmd=args.get("verify_cmd", ""), context_refs=args.get("context_refs"),
            token_budget=args.get("token_budget"), max_depth=args.get("max_depth"),
            suspend=bool(args.get("suspend", False)), auto_rework=int(args.get("auto_rework", 0)),
            timeout_sec=args.get("timeout_sec"), request_id=args.get("request_id", ""),
            project_root=args.get("project_root"), db_path=db_path, sync=sync, runner=runner,
        )
        if cmd == "expand":
            kw["allow_unverified"] = bool(args.get("allow_unverified", False))
        return fn(sid, **kw)
    if cmd == "call":
        return rds_swarm.swarm_call(
            sid, parent_worker=args["parent_worker"], name=args["name"], brief=args["brief"],
            harness=args.get("harness", ""), model=args.get("model", ""), workspace_mode=args.get("workspace_mode", ""),
            write=bool(args.get("write", False)), suspend=bool(args.get("suspend", True)),
            context_refs=args.get("context_refs"), token_budget=args.get("token_budget"), max_depth=args.get("max_depth"),
            verify_cmd=args.get("verify_cmd", ""), auto_rework=int(args.get("auto_rework", 0)),
            timeout_sec=args.get("timeout_sec"), request_id=args.get("request_id", ""),
            project_root=args.get("project_root"), db_path=db_path, sync=sync, runner=runner,
        )
    if cmd == "resume":
        return rds_swarm.swarm_resume(
            sid, worker=args["worker"], message=args["message"], context_refs=args.get("context_refs"),
            suspend=args.get("suspend"), write=args.get("write"), verify_cmd=args.get("verify_cmd", ""),
            auto_rework=args.get("auto_rework"), timeout_sec=args.get("timeout_sec"),
            request_id=args.get("request_id", ""), project_root=args.get("project_root"), db_path=db_path, sync=sync, runner=runner,
        )
    if cmd == "a2a":
        return rds_swarm.swarm_a2a(
            sid, to_worker=args["to_worker"], message=args["message"], from_worker=args.get("from_worker", "coordinator"),
            context_refs=args.get("context_refs"), wake=bool(args.get("wake", True)),
            request_id=args.get("request_id", ""), project_root=args.get("project_root"), db_path=db_path, sync=sync, runner=runner,
        )
    if cmd == "status":
        return rds_swarm.swarm_status(sid, wave=args.get("wave"), project_root=args.get("project_root"), db_path=db_path)
    if cmd == "health":
        return rds_swarm.swarm_health(
            sid, stall_sec=args.get("stall_sec", 180), auto_trip_budget=bool(args.get("auto_trip_budget", True)),
            project_root=args.get("project_root"), db_path=db_path,
        )
    if cmd == "board":
        return rds_swarm.swarm_board(sid, after=args.get("after", 0), limit=args.get("limit", 50), project_root=args.get("project_root"), db_path=db_path)
    if cmd == "post":
        return rds_swarm.swarm_post(
            sid, body=args["body"], author=args.get("author", "coordinator"), artifacts=args.get("artifacts"),
            project_root=args.get("project_root"), db_path=db_path, sync=sync, runner=runner,
        )
    if cmd == "prune":
        return rds_swarm.swarm_prune(
            sid, worker=args["worker"], reason=args["reason"], evidence=args["evidence"],
            do_not_retry=bool(args.get("do_not_retry", True)), cleanup=bool(args.get("cleanup", False)),
            project_root=args.get("project_root"), db_path=db_path,
        )
    if cmd == "kill":
        return rds_swarm.swarm_kill(sid, worker=args["worker"], reason=args.get("reason", "killed"), project_root=args.get("project_root"), db_path=db_path)
    if cmd == "verify":
        return rds_swarm.swarm_verify(sid, worker=args["worker"], cmd=args.get("cmd", ""), project_root=args.get("project_root"), db_path=db_path)
    if cmd == "summary":
        return rds_swarm.swarm_summary(sid, project_root=args.get("project_root"), db_path=db_path)
    if cmd == "model":
        return rds_swarm.swarm_model(sid, model=args.get("model", ""), project_root=args.get("project_root"), db_path=db_path)
    if cmd == "finalize":
        return rds_swarm.swarm_finalize(sid, cleanup=bool(args.get("cleanup", False)), project_root=args.get("project_root"), db_path=db_path)
    return {"ok": False, "error_code": "UNKNOWN_TOOL", "error": "unknown tool"}


def handle_jsonrpc_message(msg: Any, *, db_path: Path | None = None, runner=None, sync: bool = False) -> dict[str, Any] | None:
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method = str(msg.get("method") or "")
    req_id = msg.get("id")
    if "id" not in msg:
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_SPECS}}
    if method == "tools/call":
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        tname = str(params.get("name") or "")
        targs = params.get("arguments")
        try:
            payload = dispatch_tool(tname, targs, db_path=db_path, runner=runner, sync=sync)
            is_err = not bool(payload.get("ok", False))
        except _InvalidToolArgError as exc:
            payload = {"ok": False, "error_code": "INVALID_ARGUMENT", "error": str(exc)[:120]}
            is_err = True
        except Exception:
            payload = {"ok": False, "error_code": "INTERNAL_ERROR", "error": "internal swarm tool error"}
            is_err = True
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                "structuredContent": payload,
                "isError": is_err,
            },
        }
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "Method not found"}}


def _read_message(stream) -> tuple[dict[str, Any] | None, bool]:
    line = stream.readline(MAX_MESSAGE_BYTES + 1)
    if not line:
        return None, False
    if len(line) > MAX_MESSAGE_BYTES:
        raise ValueError("MCP message exceeds MAX_MESSAGE_BYTES")
    stripped = line.strip()
    if not stripped:
        return None, True
    if stripped.startswith((b"{", b"[")) or b":" not in stripped:
        return json.loads(stripped.decode("utf-8")), False

    length: int | None = None
    hdr_line = line
    for _ in range(64):
        s_hdr = hdr_line.strip()
        if not s_hdr:
            break
        if b":" not in s_hdr:
            raise ValueError("malformed MCP header line")
        key, val = s_hdr.split(b":", 1)
        if key.strip().lower() == b"content-length":
            length = int(val.strip())
        hdr_line = stream.readline(8192)
        if not hdr_line or hdr_line in (b"\r\n", b"\n"):
            break
    if length is None or length < 0 or length > MAX_MESSAGE_BYTES:
        raise ValueError("missing or invalid Content-Length")
    chunks: list[bytes] = []
    remaining = length
    while remaining > 0:
        part = stream.read(remaining)
        if not part:
            break
        chunks.append(part)
        remaining -= len(part)
    body = b"".join(chunks)
    return (json.loads(body.decode("utf-8")) if body else None), True


def _write_message(stream, msg: dict[str, Any], *, framed: bool) -> None:
    raw = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    stream.write((f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw) if framed else (raw + b"\n"))
    stream.flush()


def serve_stdio(*, db_path: Path | None = None, runner=None, sync: bool = False) -> int:
    in_b, out_b = sys.stdin.buffer, sys.stdout.buffer
    while True:
        try:
            msg, framed = _read_message(in_b)
        except Exception as exc:
            print(f"[rds-swarm-mcp] parse error: {exc}", file=sys.stderr)
            continue
        if msg is None:
            if not framed:
                break
            continue
        try:
            resp = handle_jsonrpc_message(msg, db_path=db_path, runner=runner, sync=sync)
        except Exception as exc:
            print(f"[rds-swarm-mcp] handler error: {type(exc).__name__}", file=sys.stderr)
            resp = {"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None, "error": {"code": -32603, "message": "Internal error"}}
        if resp is not None:
            _write_message(out_b, resp, framed=framed)
    return 0


def main(argv: list[str] | None = None) -> int:
    if argv and any(tok in ("-h", "--help") for tok in argv):
        print("rds-swarm stdio MCP server (reads JSON-RPC 2.0 on stdin, writes exclusively to stdout).", file=sys.stderr)
        return 0
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
