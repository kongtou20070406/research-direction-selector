"""Thin compatibility shim forwarding `scripts/dispatch_gpt.py` to `rds.compute.dispatch`."""

from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rds.compute import dispatch as _impl  # noqa: E402
from rds.compute.dispatch import (  # noqa: E402,F401
    DEFAULT_CONTEXT_FILE_CAP,
    DEFAULT_CONTEXT_TOTAL_CAP,
    _pack_context_files,
    _resolve_default_worker_model,
    cmd_ask,
    git_changed_files,
    hash_paths,
    main,
    register_deliverable_gate,
    register_offload_recorder,
    register_taste_provider,
    resolve_context_tokens,
    snapshot_dirty_hashes,
    verify_workspace_gate,
)

awd = types.SimpleNamespace(
    git_changed_files=_impl.git_changed_files,
    hash_paths=_impl.hash_paths,
    snapshot_dirty_hashes=_impl.snapshot_dirty_hashes,
    accept_deliverable=_impl.verify_workspace_gate,
)


def dispatch_worker(*args: Any, **kwargs: Any) -> dict[str, Any]:
    prev_git, prev_sub = _impl.git_changed_files, _impl.subprocess.run
    custom_gate = awd.accept_deliverable is not _impl.verify_workspace_gate
    if awd.git_changed_files is not _impl.git_changed_files:
        _impl.git_changed_files = awd.git_changed_files
    if subprocess.run is not prev_sub:
        _impl.subprocess.run = subprocess.run
    if custom_gate:
        _impl.register_deliverable_gate(awd.accept_deliverable)
    try:
        return _impl.dispatch_worker(*args, **kwargs)
    finally:
        _impl.git_changed_files = prev_git
        _impl.subprocess.run = prev_sub
        if custom_gate:
            _impl.register_deliverable_gate(None)


if __name__ == "__main__":
    raise SystemExit(main())
