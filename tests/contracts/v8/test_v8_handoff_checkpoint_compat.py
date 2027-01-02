"""PR #557 contract tests: `rds handoff` over `ctx_bus` checkpoints and `rds memory wake` over `pack`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rds.memory import ctx_cli  # noqa: E402
from rds.memory import ctx_graph as cg  # noqa: E402
from rds.memory import taste as tst  # noqa: E402

_CLI = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(ROOT / "scripts" / "rds_cli.py")]
_ENV = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")


def test_handoff_pack_verify_and_status_over_ctx_bus_checkpoint(tmp_path: Path) -> None:
    proj = tmp_path / "proj_ho"
    proj.mkdir()
    subprocess.run(["git", "-C", str(proj), "init", "-q"], check=True)
    g = cg.ContextGraph(proj / ".rds" / "context_graph")
    c_pin = g.add_node(logical_id="c:pin", payload={"kind": "claim", "text": "Pinned invariant", "status": "pass"})

    pr_pack = subprocess.run(
        [*_CLI, "handoff", "pack", "--root", str(proj), "--goal", "verify pinned invariant", "--pinned", c_pin.id, "--json"],
        capture_output=True, text=True, encoding="utf-8", env=_ENV, check=False,
    )
    assert pr_pack.returncode == 0, (pr_pack.stdout, pr_pack.stderr)
    pk = json.loads(pr_pack.stdout)
    assert pk["ok"] is True
    assert (proj / ".rds" / "handoff" / "latest.json").is_file()

    ver_clean = ctx_cli.verify_handoff(proj)
    assert ver_clean["ok"] is True

    # Status reports latest handoff cleanly
    pr_st = subprocess.run(
        [*_CLI, "handoff", "status", "--root", str(proj), "--json"],
        capture_output=True, text=True, encoding="utf-8", env=_ENV, check=False,
    )
    assert pr_st.returncode == 0, (pr_st.stdout, pr_st.stderr)

    # Refuting the pinned node marks handoff stale/drifted
    rk = g.add_node(logical_id="r:kill", payload={"kind": "run", "text": "Counterexample", "status": "pass"})
    g.add_edge(rk.id, c_pin.id, "derived_from", role="refutes")
    ver_after = ctx_cli.verify_handoff(proj)
    assert ver_after["ok"] is False and ver_after.get("stale_pinned")


def test_wake_delegates_to_working_context_pack_and_keeps_clinical_core(tmp_path: Path) -> None:
    proj = tmp_path / "proj_wk"
    g = cg.ContextGraph(proj / ".rds" / "context_graph")
    g.add_node(logical_id="c:w", payload={"kind": "claim", "text": "Spectral contraction holds", "status": "pass"})
    wake = tst.build_wake_context(proj, max_tokens=450)
    assert "rds.ctx_line.v1 pack" in wake["text"]
    assert "Graph CLI: rds memory graph" in wake["text"]

    # Slim taste.py preserves compact Clinical Core + root-cause/physical-limit anchor
    blk = tst.build_taste_block(compact=True, anchor_limit=0)
    assert len(blk.encode("utf-8")) <= 1_400
    assert "root cause" in blk.lower() or "physical" in blk.lower()
