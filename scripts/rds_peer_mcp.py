"""Pure-stdlib local stdio MCP server (`rds-peer`) exposing 6 async multi-turn peer dialogue tools.

Protocol discipline:
- stdout carries ONLY valid JSON-RPC 2.0 frames (supports both Content-Length and newline-delimited framing).
- All diagnostics go strictly to stderr; errors are sanitized with zero stack traces or secret leakage.
- All model dispatches run asynchronously in `rds_peer_worker` so stdio calls never block for 240-600s.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import rds_peer  # noqa: E402
import rds_swarm_mcp  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "rds-peer", "version": "1.0.0"}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "peer_start",
        "description": "Start a project-isolated multi-turn peer dialogue thread and dispatch turn 1 asynchronously.",
        "inputSchema": {
            "type": "object",
            "required": ["question"],
            "properties": {
                "project_root": {"type": "string", "description": "Project directory (Git or non-Git)."},
                "model": {"type": "string", "description": "Target model or role (e.g. auto:review, independent-reviewer)."},
                "purpose": {"type": "string", "enum": ["discuss", "challenge", "independent"], "default": "challenge"},
                "mode": {"type": "string", "enum": ["pure", "read-only", "independent"], "default": "pure"},
                "question": {"type": "string"},
                "constraints": {"type": "array", "items": {"type": "string"}},
                "context": {"type": "array", "description": "Inline {name, text} dicts or file paths."},
                "request_id": {"type": "string", "description": "Caller idempotency key."},
                "limits": {"type": "object", "properties": {"max_turns": {"type": "integer"}, "wall_seconds": {"type": "integer"}}},
            },
        },
    },
    {
        "name": "peer_reply",
        "description": "Continue an open peer thread at expected_revision and dispatch the next turn asynchronously.",
        "inputSchema": {
            "type": "object",
            "required": ["thread_id", "question"],
            "properties": {
                "thread_id": {"type": "string"},
                "project_root": {"type": "string"},
                "question": {"type": "string"},
                "expected_revision": {"type": "integer"},
                "purpose": {"type": "string", "enum": ["discuss", "challenge", "independent"]},
                "mode": {"type": "string", "enum": ["pure", "read-only", "independent"]},
                "context": {"type": "array"},
                "request_id": {"type": "string"},
                "wall_seconds": {"type": "integer"},
            },
        },
    },
    {
        "name": "peer_handoff",
        "description": "Hand off a thread to another model family with a structured rds.peer.handoff.v1 packet, or fork an independent branch.",
        "inputSchema": {
            "type": "object",
            "required": ["thread_id", "target_model"],
            "properties": {
                "thread_id": {"type": "string"},
                "project_root": {"type": "string"},
                "target_model": {"type": "string"},
                "question": {"type": "string"},
                "purpose": {"type": "string", "enum": ["discuss", "challenge", "independent"], "default": "challenge"},
                "mode": {"type": "string", "enum": ["pure", "read-only", "independent"], "default": "pure"},
                "independent_fork": {"type": "boolean", "default": False},
                "request_id": {"type": "string"},
                "wall_seconds": {"type": "integer"},
            },
        },
    },
    {
        "name": "peer_status",
        "description": "Non-blocking status query returning current state, structured reply, stagnation warning, and incremental events.",
        "inputSchema": {
            "type": "object",
            "required": ["thread_id"],
            "properties": {
                "thread_id": {"type": "string"},
                "project_root": {"type": "string"},
                "request_id": {"type": "string"},
                "after_event": {"type": "integer", "default": 0},
            },
        },
    },
    {
        "name": "peer_cancel",
        "description": "Cancel an active queued or running turn without closing the peer thread.",
        "inputSchema": {
            "type": "object",
            "required": ["thread_id"],
            "properties": {
                "thread_id": {"type": "string"},
                "project_root": {"type": "string"},
                "request_id": {"type": "string"},
            },
        },
    },
    {
        "name": "peer_close",
        "description": "Close a peer thread, cancel any in-flight turn, and return the final structured handoff summary.",
        "inputSchema": {
            "type": "object",
            "required": ["thread_id"],
            "properties": {"thread_id": {"type": "string"}, "project_root": {"type": "string"}},
        },
    },
]


class _InvalidToolArgError(ValueError):
    """Sanitized parameter-validation error whose message never echoes untrusted caller input."""


def _parse_int_arg(name: str, val: Any, default: int) -> int:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        raise _InvalidToolArgError(f"invalid integer parameter: {name}")
    try:
        return int(val)
    except (TypeError, ValueError) as exc:
        raise _InvalidToolArgError(f"invalid integer parameter: {name}") from exc


def dispatch_tool(
    name: str,
    arguments: dict[str, Any] | None,
    *,
    db_path: Path | None = None,
    runner=None,
) -> dict[str, Any]:
    if name.startswith("swarm_"):
        try:
            return rds_swarm_mcp.dispatch_tool(name, arguments, db_path=db_path, runner=runner)
        except rds_swarm_mcp._InvalidToolArgError as exc:
            raise _InvalidToolArgError(str(exc)) from exc
    args = arguments if isinstance(arguments, dict) else {}
    limits = args.get("limits") if isinstance(args.get("limits"), dict) else {}
    if name == "peer_start":
        return rds_peer.peer_start(
            project_root=args.get("project_root"),
            question=str(args.get("question") or ""),
            model=str(args.get("model") or ""),
            purpose=str(args.get("purpose") or "challenge"),
            mode=str(args.get("mode") or "pure"),
            constraints=args.get("constraints") if isinstance(args.get("constraints"), list) else None,
            context=args.get("context") if isinstance(args.get("context"), list) else None,
            max_turns=_parse_int_arg("max_turns", limits.get("max_turns") if limits.get("max_turns") is not None else args.get("max_turns"), rds_peer.DEFAULT_MAX_TURNS),
            wall_seconds=_parse_int_arg("wall_seconds", limits.get("wall_seconds") if limits.get("wall_seconds") is not None else args.get("wall_seconds"), rds_peer.DEFAULT_WALL_SECONDS),
            request_id=str(args.get("request_id") or ""),
            db_path=db_path,
            sync=False,
            runner=runner,
        )
    if name == "peer_reply":
        exp_rev_raw = args.get("expected_revision")
        exp_rev = _parse_int_arg("expected_revision", exp_rev_raw, 0) if exp_rev_raw is not None else None
        return rds_peer.peer_reply(
            str(args.get("thread_id") or ""),
            project_root=args.get("project_root"),
            question=str(args.get("question") or ""),
            expected_revision=exp_rev,
            purpose=args.get("purpose"),
            mode=args.get("mode"),
            context=args.get("context") if isinstance(args.get("context"), list) else None,
            wall_seconds=_parse_int_arg("wall_seconds", args.get("wall_seconds"), rds_peer.DEFAULT_WALL_SECONDS),
            request_id=str(args.get("request_id") or ""),
            db_path=db_path,
            sync=False,
            runner=runner,
        )
    if name == "peer_handoff":
        return rds_peer.peer_handoff(
            str(args.get("thread_id") or ""),
            project_root=args.get("project_root"),
            target_model=str(args.get("target_model") or ""),
            question=str(args.get("question") or ""),
            purpose=str(args.get("purpose") or "challenge"),
            mode=str(args.get("mode") or "pure"),
            independent_fork=bool(args.get("independent_fork", False)),
            wall_seconds=_parse_int_arg("wall_seconds", args.get("wall_seconds"), rds_peer.DEFAULT_WALL_SECONDS),
            request_id=str(args.get("request_id") or ""),
            db_path=db_path,
            sync=False,
            runner=runner,
        )
    if name == "peer_status":
        return rds_peer.peer_status(
            str(args.get("thread_id") or ""),
            project_root=args.get("project_root"),
            request_id=str(args.get("request_id") or ""),
            after_event=_parse_int_arg("after_event", args.get("after_event"), 0),
            db_path=db_path,
        )
    if name == "peer_cancel":
        return rds_peer.peer_cancel(
            str(args.get("thread_id") or ""),
            project_root=args.get("project_root"),
            request_id=str(args.get("request_id") or ""),
            db_path=db_path,
        )
    if name == "peer_close":
        return rds_peer.peer_close(str(args.get("thread_id") or ""), project_root=args.get("project_root"), db_path=db_path)
    return {"ok": False, "error_code": "UNKNOWN_TOOL", "error": "unknown tool"}


def handle_jsonrpc_message(
    msg: Any, *, db_path: Path | None = None, runner=None, include_swarm: bool = False
) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 request/notification; return response dict or None for notifications."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method = str(msg.get("method") or "")
    req_id = msg.get("id")
    is_notification = "id" not in msg

    if is_notification:
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        tools = [*TOOL_SPECS, *rds_swarm_mcp.TOOL_SPECS] if include_swarm else TOOL_SPECS
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}
    if method == "tools/call":
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        tname = str(params.get("name") or "")
        targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            payload = dispatch_tool(tname, targs, db_path=db_path, runner=runner)
            is_err = not bool(payload.get("ok", False))
        except _InvalidToolArgError as exc:
            payload = {"ok": False, "error_code": "INVALID_ARGUMENT", "error": str(exc)[:120]}
            is_err = True
        except Exception:
            payload = {"ok": False, "error_code": "INTERNAL_ERROR", "error": "internal peer tool error"}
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
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": "Method not found"},
    }


def _read_message(stream) -> tuple[dict[str, Any] | None, bool]:
    """Read either a Content-Length framed or newline-delimited JSON-RPC frame from binary stdin."""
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
    if framed:
        stream.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
    else:
        stream.write(raw + b"\n")
    stream.flush()


def serve_stdio(*, db_path: Path | None = None, include_swarm: bool = False) -> int:
    in_b = sys.stdin.buffer
    out_b = sys.stdout.buffer
    while True:
        try:
            msg, framed = _read_message(in_b)
        except Exception as exc:
            print(f"[rds-peer-mcp] parse error: {exc}", file=sys.stderr)
            continue
        if msg is None:
            if not framed:
                break
            continue
        try:
            resp = handle_jsonrpc_message(msg, db_path=db_path, include_swarm=include_swarm)
        except Exception as exc:
            print(f"[rds-peer-mcp] handler error: {type(exc).__name__}", file=sys.stderr)
            resp = {"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None, "error": {"code": -32603, "message": "Internal error"}}
        if resp is not None:
            _write_message(out_b, resp, framed=framed)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(argv or [])
    if any(tok in ("-h", "--help") for tok in args):
        print("rds-peer stdio MCP server (reads JSON-RPC 2.0 on stdin, writes exclusively to stdout).", file=sys.stderr)
        return 0
    return serve_stdio(include_swarm="--with-swarm" in args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
