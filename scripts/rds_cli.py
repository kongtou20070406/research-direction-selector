"""Unified CLI entrypoint (`rds`) wrapping bootstrap, project init, doctor, and route checks."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

USAGE = """Usage: rds <command> [args...]

Commands:
  setup [args...]              Guided first-time setup (`--report-json`, `--yes`, `--extras`, `--install-companions`)
  env                          Print 0-token JSON environment & companion capability report
  init <project_dir> [args...] Initialize a research project (`--mode probe|paper|program`, `--vault <dir>`)
  doctor [args...]             Verify skill links, routes, project briefs, and environment (`--env`)
  check [args...]              Run deterministic repository & skill routing checks (`--repo-only`)
"""


def _load_script(stem: str):
    spec = importlib.util.spec_from_file_location(f"rds_{stem}", SCRIPTS_DIR / f"{stem}.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(USAGE.rstrip())
        return 0
    cmd, rest = args[0], args[1:]
    if cmd == "setup":
        return _load_script("bootstrap").main(["setup", *rest])
    if cmd == "env":
        return _load_script("bootstrap").main(["setup", "--report-json", *rest])
    if cmd == "init":
        if not rest or rest[0] in ("-h", "--help"):
            return _load_script("bootstrap").main(["--help"])
        if rest[0].startswith("-"):
            return _load_script("bootstrap").main(rest)
        return _load_script("bootstrap").main(["--init-project", rest[0], *rest[1:]])
    if cmd == "doctor":
        return _load_script("doctor").main(rest)
    if cmd == "check":
        return _load_script("check_routes").main(rest or ["--repo-only"])
    print(f"rds: unknown command {cmd!r}\n\n{USAGE.rstrip()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
