#!/usr/bin/env python3
"""Ultra-thin compatibility shim for RDS Swarm MCP stdio server -> `rds.compute.swarm_iface`."""

from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True
_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from rds.compute.swarm_iface import (  # noqa: E402
    MAX_MESSAGE_BYTES, PROTOCOL_VERSION, SERVER_INFO, SLIM_TOOL_SPECS, TOOL_SPECS,
    _InvalidToolArgError, _read_message, _validate_args, _write_message,
    dispatch_tool, handle_jsonrpc_message, mcp_main as main, serve_stdio,
)

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
