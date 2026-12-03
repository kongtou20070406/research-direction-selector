"""Unified 0-token cross-project nightly refresh for Obsidian HTML dashboards (lives in rds-v7).

Replaces single-project nightly glue by driving every active registered project from 项目.json:
  1. Render interactive HTML proposition trees (研究树看板.html) for projects with program.json.
  2. Rebuild the cross-project knowledge vault browser (知识库/00-知识库浏览器.html + atomic .md notes).
  3. Refresh unified local GPU + Colab pool state (colab_hub.py status, best-effort if offline).
  4. Refresh the unified HTML research command center (00-科研指挥台.html).

    python nightly_vault.py --vault <vault> [--skip-colab] [--today YYYY-MM-DD]
"""

from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT_SCRIPTS = HERE.parents[2] / "scripts"
if str(ROOT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(ROOT_SCRIPTS))
import rds_profile  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"nv_{name}", HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_nightly(vault: Path, *, today: str | None = None, skip_colab: bool = False, html_only: bool = True) -> dict:
    vault = vault.resolve()
    today_str = today or _dt.date.today().isoformat()
    data_dir = vault / "知识库" / "_数据"
    reg_path = data_dir / "项目.json"
    projects = {}
    if reg_path.is_file():
        try:
            loaded = json.loads(reg_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                projects = loaded
        except (OSError, ValueError):
            projects = {}

    summary: dict = {"today": today_str, "trees": [], "knowledge": {}, "colab": "skipped", "dashboard": "", "errors": []}

    # 1. Interactive HTML proposition trees for active projects with program.json
    pb = _load("program_board")
    for name, cfg in projects.items():
        if not isinstance(cfg, dict):
            continue
        if str(cfg.get("role") or "research").lower() != "research":
            continue
        if str(cfg.get("status") or "active").lower() in {"paused", "archived"}:
            continue
        raw_root = cfg.get("root")
        lib = cfg.get("library")
        if not isinstance(raw_root, str) or not raw_root.strip() or not isinstance(lib, str) or not lib.strip():
            continue
        prog_path = (vault / raw_root) / "program.json"
        if not prog_path.is_file():
            continue
        out_html = vault / lib / "90-自动生成" / "研究树看板.html"
        try:
            out_html.parent.mkdir(parents=True, exist_ok=True)
            html_text = pb.build_html(
                prog_path, today=today_str, knowledge_dir=data_dir if data_dir.is_dir() else None,
                vault_name=vault.name,
            )
            out_html.write_text(html_text, encoding="utf-8", newline="\n")
            summary["trees"].append(str(out_html))
        except Exception as exc:
            summary["errors"].append(f"tree({name}): {exc}")

    # 2. Knowledge vault rebuild
    if data_dir.is_dir():
        kv = _load("knowledge_vault")
        kv_res = kv.build(data_dir, vault / "知识库", today=today_str, html_only=html_only)
        summary["knowledge"] = kv_res
        if kv_res.get("problems"):
            summary["errors"].extend(f"knowledge: {p}" for p in kv_res["problems"])

    # 3. Best-effort Colab + local GPU state refresh
    if not skip_colab:
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        try:
            proc = subprocess.run(
                [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(HERE / "colab_hub.py"),
                 "--vault", str(vault), "status", "--no-render-dashboard"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=35, env=env, check=False, **win_kw,
            )
            summary["colab"] = "ok" if proc.returncode == 0 else f"warn(rc={proc.returncode})"
        except (OSError, subprocess.TimeoutExpired) as exc:
            summary["colab"] = f"warn({exc})"

    # 4. Unified HTML command center
    cc = _load("command_center")
    out = cc.write_dashboard(vault, today=_dt.date.fromisoformat(today_str), html_only=html_only)
    summary["dashboard"] = str(out)
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", type=Path, default=None)
    ap.add_argument("--today", default=None)
    ap.add_argument("--skip-colab", action="store_true")
    ap.add_argument("--with-md", action="store_true", help="also emit legacy Markdown summary pages")
    args = ap.parse_args(argv)
    vault = args.vault
    if vault is None and (configured := rds_profile.profile_str("vault", "").strip()):
        vault = Path(configured).expanduser()
    if vault is None:
        ap.error("--vault is required when no profile vault is configured")
    res = run_nightly(vault, today=args.today, skip_colab=args.skip_colab, html_only=not args.with_md)
    print("NIGHTLY_VAULT " + json.dumps(res, ensure_ascii=False))
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
