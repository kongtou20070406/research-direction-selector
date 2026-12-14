"""Pure-stdlib local stdio MCP server (`rds-swarm`) exposing 12 explicit user-triggered swarm tools."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_swarm  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "rds-swarm", "version": "8.28.6"}

_STR = {"type": "string"}
_BOOL = {"type": "boolean"}
_STRS = {"type": "array", "items": _STR}
_MODE = {"type": "string", "enum": ["inherit", "share", "branch"]}


def _schema(required: list[str], props: dict[str, Any], *, one_of: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "required": required, "properties": props, "additionalProperties": False}
    if one_of:
        out["oneOf"] = one_of
    return out


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "swarm_init",
        "description": "Initialize an explicit user-triggered RDS Swarm backed by SQLite WAL and pi workers.",
        "inputSchema": _schema(
            ["title"],
            {
                "title": _STR, "project_root": _STR, "model": _STR, "workspace_mode": _MODE,
                "base_ref": _STR, "max_parallel": {"type": "integer", "minimum": 1},
                "max_workers": {"type": "integer", "minimum": 1}, "timeout_sec": {"type": "integer", "minimum": 1},
                "verify_cmd": _STR, "request_id": _STR,
            },
        ),
    },
    {
        "name": "swarm_add",
        "description": "Add one or more wave-1 (or --from) workers to a swarm.",
        "inputSchema": _schema(
            ["swarm_id", "name"],
            {
                "swarm_id": _STR, "name": _STR, "n": {"type": "integer", "minimum": 1},
                "brief": _STR, "tasks": _STRS, "from": _STRS, "write": _BOOL,
                "model": _STR, "workspace_mode": _MODE, "verify_cmd": _STR,
                "timeout_sec": {"type": "integer", "minimum": 1}, "request_id": _STR, "project_root": _STR,
            },
            one_of=[{"required": ["brief"]}, {"required": ["tasks"]}],
        ),
    },
    {
        "name": "swarm_expand",
        "description": "Expand a next-wave branch from verified done parent worker(s), injecting parent gists, patches, and active tombstones.",
        "inputSchema": _schema(
            ["swarm_id", "name", "from"],
            {
                "swarm_id": _STR, "name": _STR, "from": _STRS, "n": {"type": "integer", "minimum": 1},
                "brief": _STR, "tasks": _STRS, "write": _BOOL, "allow_unverified": _BOOL,
                "model": _STR, "workspace_mode": _MODE, "verify_cmd": _STR,
                "timeout_sec": {"type": "integer", "minimum": 1}, "request_id": _STR, "project_root": _STR,
            },
            one_of=[{"required": ["brief"]}, {"required": ["tasks"]}],
        ),
    },
    {
        "name": "swarm_status",
        "description": "Reap dead supervisors and return compact swarm status, counts, tombstones, and worker projections.",
        "inputSchema": _schema(["swarm_id"], {"swarm_id": _STR, "wave": {"type": "integer", "minimum": 1}, "request_id": _STR, "project_root": _STR}),
    },
    {
        "name": "swarm_board",
        "description": "Read cursor-paginated shared board posts for a swarm.",
        "inputSchema": _schema(["swarm_id"], {"swarm_id": _STR, "after": {"type": "integer", "minimum": 0}, "limit": {"type": "integer", "minimum": 1, "maximum": 100}, "request_id": _STR, "project_root": _STR}),
    },
    {
        "name": "swarm_post",
        "description": "Post a message to the swarm board; @mentioning a done worker wakes it once into waiting.",
        "inputSchema": _schema(["swarm_id", "body"], {"swarm_id": _STR, "author": _STR, "body": _STR, "artifacts": _STRS, "request_id": _STR, "project_root": _STR}),
    },
    {
        "name": "swarm_prune",
        "description": "Terminate and prune a branch, recording an active tombstone (reason + evidence) injected into all future workers.",
        "inputSchema": _schema(["swarm_id", "worker", "reason", "evidence"], {"swarm_id": _STR, "worker": _STR, "reason": _STR, "evidence": _STR, "do_not_retry": _BOOL, "cleanup": _BOOL, "request_id": _STR, "project_root": _STR}),
    },
    {
        "name": "swarm_kill",
        "description": "Cancel and kill an active worker (child process tree first, then supervisor).",
        "inputSchema": _schema(["swarm_id", "worker"], {"swarm_id": _STR, "worker": _STR, "reason": _STR, "request_id": _STR, "project_root": _STR}),
    },
    {
        "name": "swarm_verify",
        "description": "Run or re-run the trusted local verifier command on a worker without altering its done/failed state.",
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
        if t == "array" and (not isinstance(v, list) or not all(isinstance(x, str) for x in v)):
            raise _InvalidToolArgError(f"invalid string array parameter: {k}")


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
    if cmd == "init":
        return rds_swarm.swarm_init(
            title=args["title"], project_root=args.get("project_root"), model=args.get("model", ""),
            workspace_mode=args.get("workspace_mode", "branch"), base_ref=args.get("base_ref", ""),
            max_parallel=args.get("max_parallel", 4), max_workers=args.get("max_workers", 32),
            timeout_sec=args.get("timeout_sec", 300), verify_cmd=args.get("verify_cmd", ""),
            request_id=args.get("request_id", ""), db_path=db_path,
        )
    sid = args["swarm_id"]
    if cmd in ("add", "expand"):
        fn = rds_swarm.swarm_expand if cmd == "expand" else rds_swarm.swarm_add
        kw: dict[str, Any] = dict(
            name=args["name"], n=args.get("n"), brief=args.get("brief", ""), tasks=args.get("tasks"),
            from_workers=args.get("from"), write=bool(args.get("write", False)),
            model=args.get("model", ""), workspace_mode=args.get("workspace_mode", ""),
            verify_cmd=args.get("verify_cmd", ""), timeout_sec=args.get("timeout_sec"),
            request_id=args.get("request_id", ""), project_root=args.get("project_root"),
            db_path=db_path, sync=sync, runner=runner,
        )
        if cmd == "expand":
            kw["allow_unverified"] = bool(args.get("allow_unverified", False))
        return fn(sid, **kw)
    if cmd == "status":
        return rds_swarm.swarm_status(sid, wave=args.get("wave"), project_root=args.get("project_root"), db_path=db_path)
    if cmd == "board":
        return rds_swarm.swarm_board(sid, after=args.get("after", 0), limit=args.get("limit", 50), project_root=args.get("project_root"), db_path=db_path)
    if cmd == "post":
        return rds_swarm.swarm_post(sid, body=args["body"], author=args.get("author", "coordinator"), artifacts=args.get("artifacts"), project_root=args.get("project_root"), db_path=db_path, sync=sync, runner=runner)
    if cmd == "prune":
        return rds_swarm.swarm_prune(sid, worker=args["worker"], reason=args["reason"], evidence=args["evidence"], do_not_retry=bool(args.get("do_not_retry", True)), cleanup=bool(args.get("cleanup", False)), project_root=args.get("project_root"), db_path=db_path)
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
    line = stream.readline()
    if not line:
        return None, False
    stripped = line.strip()
    if not stripped:
        return None, True
    if stripped.lower().startswith(b"content-length:"):
        length = int(stripped.split(b":", 1)[1].strip())
        while True:
            hdr = stream.readline()
            if not hdr or hdr in (b"\r\n", b"\n"):
                break
        body = stream.read(length)
        return (json.loads(body.decode("utf-8")) if body else None), True
    return json.loads(stripped.decode("utf-8")), False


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
