"""Read-only stack health check (`rds doctor`): skills, routes, taste constitution, companions, and environment."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_routes  # noqa: E402
import rds_profile  # noqa: E402
import rds_taste  # noqa: E402
import sync_skills  # noqa: E402


def _check_skills() -> tuple[str, str]:
    try:
        old_argv = sys.argv
        try:
            sys.argv = ["sync_skills.py", "status"]
            rc = int(sync_skills.main() or 0)
        finally:
            sys.argv = old_argv
        return ("OK", "installed links and copies match") if rc == 0 else ("WARN", "skill mirrors out of sync; run `rds sync`")
    except SystemExit as exc:
        return ("OK", "installed links and copies match") if int(exc.code or 0) == 0 else ("WARN", "skill mirrors out of sync")
    except Exception as exc:
        return ("WARN", f"sync check error: {exc}")


def _check_routes() -> tuple[str, str]:
    try:
        rc = check_routes.main(["--repo-only"])
        return ("OK", "repo link and path checks passed") if rc == 0 else ("FAIL", "route/contract check failed")
    except Exception as exc:
        return ("FAIL", str(exc))


def _check_taste() -> tuple[str, str]:
    tp = rds_taste.resolve_taste_path()
    quotes = rds_taste.parse_aphorisms(rds_taste.load_taste_text())
    return ("OK", f"{len(quotes)} primary-source aphorisms ({tp.name})") if quotes else ("WARN", f"empty taste file: {tp}")


def _check_env() -> tuple[str, str]:
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    backend = rds_profile.detect_provider_backend()
    comps = ", ".join(f"{c}={'OK' if shutil.which(c) else 'missing'}" for c in ("proofline", "obelisk", "pi"))
    return ("OK", f"python {py_ver}, backend={backend}, tools: {comps}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check the local RDS research stack (0 LLM tokens, read-only).")
    ap.add_argument("--env", action="store_true")
    ap.add_argument("--no-tasks", action="store_true")
    ap.add_argument("--project", type=Path, default=None)
    ap.add_argument("--retro", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    rows = [
        ("skills", *_check_skills()),
        ("routes", *_check_routes()),
        ("taste", *_check_taste()),
        ("env", *_check_env()),
    ]
    if args.json:
        print(json.dumps([{"check": k, "status": s, "details": d} for k, s, d in rows], ensure_ascii=False, indent=2))
    else:
        print(f"{'CHECK':10s} {'STATUS':6s} DETAILS")
        for k, s, d in rows:
            print(f"{k:10s} {s:6s} {d}")
    return 1 if any(s == "FAIL" for _, s, _ in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
