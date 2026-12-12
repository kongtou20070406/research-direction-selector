"""Lightweight parallel-session & file-scope lock board (0 LLM tokens)."""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True

_BOARD_REL = Path(".rds") / "sessions.json"


def _board_path(repo: Path) -> Path:
    return repo.resolve() / _BOARD_REL


def _load(repo: Path) -> dict[str, dict]:
    p = _board_path(repo)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(repo: Path, data: dict[str, dict]) -> None:
    p = _board_path(repo)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def claim(
    repo: Path,
    session_id: str,
    *,
    scopes: list[str] | None = None,
    gpu: str = "",
    note: str = "",
    project: str = "",
    task: str = "",
    owner: str = "",
) -> dict:
    data = _load(repo)
    want = {s.replace("\\", "/").strip("/") for s in (scopes or []) if s.strip()}
    conflicts: list[str] = []
    for sid, rec in data.items():
        if sid == session_id:
            continue
        other = {s.replace("\\", "/").strip("/") for s in (rec.get("scopes") or [])}
        overlap = sorted(want & other)
        if overlap:
            conflicts.append(f"{sid}: overlap on {overlap}")
        if gpu and rec.get("gpu") == gpu:
            conflicts.append(f"{sid}: GPU {gpu} already claimed")
    if conflicts:
        return {"ok": False, "session": session_id, "conflicts": conflicts}
    rec_out = {
        "scopes": sorted(want),
        "gpu": gpu,
        "note": note,
        "updated_at": _dt.datetime.now().isoformat(timespec="seconds"),
    }
    if project:
        rec_out["project"] = project
    if task:
        rec_out["task"] = task
    if owner:
        rec_out["owner"] = owner
    data[session_id] = rec_out
    _save(repo, data)
    return {"ok": True, "session": session_id, "record": data[session_id]}


def release(repo: Path, session_id: str, *, cascade: bool = False) -> dict:
    data = _load(repo)
    existed = session_id in data
    released_ids: list[str] = []
    if existed:
        data.pop(session_id, None)
        released_ids.append(session_id)
    if cascade:
        prefix = f"{session_id}:"
        children = [sid for sid, rec in list(data.items()) if sid.startswith(prefix) or rec.get("owner") == session_id]
        for cid in sorted(children):
            data.pop(cid, None)
            released_ids.append(cid)
    _save(repo, data)
    return {"ok": True, "session": session_id, "released": bool(released_ids), "released_ids": released_ids}


def list_sessions(repo: Path) -> list[dict]:
    return [{"session": sid, **rec} for sid, rec in sorted(_load(repo).items())]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Lightweight parallel session & GPU scope board.")
    ap.add_argument("--repo", type=Path, default=Path("."))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_c = sub.add_parser("claim")
    p_c.add_argument("session_id")
    p_c.add_argument("--project", default="")
    p_c.add_argument("--task", default="")
    p_c.add_argument("--owner", default="")
    p_c.add_argument("--scope", action="append", default=[])
    p_c.add_argument("--gpu", default="")
    p_c.add_argument("--note", default="")
    p_r = sub.add_parser("release")
    p_r.add_argument("session_id")
    p_r.add_argument("--cascade", action="store_true")
    args = ap.parse_args(argv)

    if args.cmd == "list":
        res = {"ok": True, "sessions": list_sessions(args.repo)}
    elif args.cmd == "claim":
        res = claim(
            args.repo, args.session_id, scopes=args.scope, gpu=args.gpu, note=args.note,
            project=args.project, task=args.task, owner=args.owner,
        )
    else:
        res = release(args.repo, args.session_id, cascade=bool(args.cascade))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
