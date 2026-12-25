"""CLI entrypoints (`main_frontier`, `main_timeline`) extracted from `rds_frontier.py`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))


def _fr():
    import rds_frontier  # noqa: E402

    return rds_frontier


def main_frontier(argv: list[str] | None = None) -> int:
    fr = _fr()
    ap = argparse.ArgumentParser(prog="rds frontier", description="External Frontier Timeline & anti-reinvention radar.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ls = sub.add_parser("list", help="Show reverse-chronological external frontier timeline.")
    p_ls.add_argument("--root", type=Path, default=None)
    p_ls.add_argument("--track", default="")
    p_ls.add_argument("--limit", type=int, default=12)
    p_ls.add_argument("--json", action="store_true")

    p_add = sub.add_parser("add", help="Record an external paper/preprint finding into frontier.jsonl.")
    p_add.add_argument("--id", required=True, dest="paper_id")
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--finding", required=True)
    p_add.add_argument("--date", default="")
    p_add.add_argument("--track", default="global")
    p_add.add_argument("--mechanism", default="")
    p_add.add_argument("--impact", choices=fr.VALID_IMPACTS, default="anchor")
    p_add.add_argument("--url", default="")
    p_add.add_argument("--scope", choices=("auto", "vault", "project"), default="auto")
    p_add.add_argument("--root", type=Path, default=None)

    p_scan = sub.add_parser("scan", help="Query recent arXiv/OpenAlex/S2 papers and report unseen frontier items.")
    p_scan.add_argument("--query", required=True)
    p_scan.add_argument("--days", type=int, default=90)
    p_scan.add_argument("--max-papers", type=int, default=10)
    p_scan.add_argument("--toolkit", default="", help="Optional toolkit lens(es), e.g. math, systems, or math,systems")
    p_scan.add_argument("--root", type=Path, default=None)
    p_scan.add_argument("--json", action="store_true")

    p_chk = sub.add_parser("check", help="Pre-design anti-reinvention check across external frontier, internal KB & repo scripts.")
    p_chk.add_argument("--query", required=True)
    p_chk.add_argument("--root", type=Path, default=None)
    p_chk.add_argument("--json", action="store_true")

    p_dig = sub.add_parser("digest", help="Scan & digest unseen papers into frontier.jsonl via portable configured frontier-worker.")
    p_dig.add_argument("--query", default="")
    p_dig.add_argument("--days", type=int, default=90)
    p_dig.add_argument("--max-papers", type=int, default=8)
    p_dig.add_argument("--track", default="")
    p_dig.add_argument("--model", default="")
    p_dig.add_argument("--scope", choices=("auto", "vault", "project"), default="auto")
    p_dig.add_argument("--async", dest="run_async", action="store_true")
    p_dig.add_argument("--status", action="store_true")
    p_dig.add_argument("--dry-run", action="store_true")
    p_dig.add_argument("--root", type=Path, default=None)
    p_dig.add_argument("--json", action="store_true")

    p_pulse = sub.add_parser("pulse", help="Run scheduled morning/evening frontier + 72h timeline digest + Hub rebuild.")
    p_pulse.add_argument("--vault", type=Path, default=None)
    p_pulse.add_argument("--root", type=Path, default=None)
    p_pulse.add_argument("--topic", action="append", default=[], help="Optional 'track:query' topic (repeatable; defaults to profile.frontier_topics)")
    p_pulse.add_argument("--days", type=int, default=30)
    p_pulse.add_argument("--max-papers", type=int, default=6)
    p_pulse.add_argument("--hours", type=int, default=72)
    p_pulse.add_argument("--model", default="")
    p_pulse.add_argument("--no-hub", action="store_true")
    p_pulse.add_argument("--dry-run", action="store_true")
    p_pulse.add_argument("--json", action="store_true")

    p_align = sub.add_parser("align", help="External Frontier Brain: cross-subfield query expansion + live scan + anti-silo academic alignment.")
    p_align.add_argument("query", nargs="?", default="", help="Research proposal, bottleneck, or originality claim to align against SOTA")
    p_align.add_argument("--days", type=int, default=365)
    p_align.add_argument("--max-papers", type=int, default=10)
    p_align.add_argument("--model", default="")
    p_align.add_argument("--async", dest="run_async", action="store_true", help="Launch detached background alignment")
    p_align.add_argument("--latest", action="store_true", help="Print the latest saved alignment brief for this project")
    p_align.add_argument("--status", action="store_true", help="Check background alignment worker status")
    p_align.add_argument("--no-save", action="store_true", help="Do not auto-save newly discovered verified papers into frontier.jsonl")
    p_align.add_argument("--toolkit", default="", help="Optional toolkit lens(es), e.g. math, systems, or math,systems")
    p_align.add_argument("--dry-run", action="store_true")
    p_align.add_argument("--root", type=Path, default=None)
    p_align.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "list":
        rows = fr.load_frontier(args.root, track=args.track)[: args.limit]
        fresh = fr.frontier_freshness(args.root)
        if args.json:
            print(json.dumps({"freshness": fresh, "entries": rows}, ensure_ascii=False, indent=2))
            return 0
        print(f"FRONTIER TIMELINE ({len(rows)}/{fresh['total']}, latest={fresh['latest_date'] or 'none'}, stale={fresh['stale']})")
        for r in rows:
            print(f"  - [{r.get('date')}] ({r.get('track')}/{r.get('impact')}) {r.get('id')} {r.get('title')} — {r.get('finding')}")
        return 0
    if args.cmd == "add":
        tgt = fr.default_write_target("frontier", project_root=args.root, scope=args.scope)
        ent = fr.add_frontier_entry(
            tgt, paper_id=args.paper_id, title=args.title, finding=args.finding,
            date=args.date, track=args.track, mechanism=args.mechanism, impact=args.impact, url=args.url,
        )
        print(f"FRONTIER SAVED -> {tgt} ({ent['id']})")
        return 0
    if args.cmd == "scan":
        res = fr.scan_external_frontier(
            args.query, days=args.days, max_papers=args.max_papers,
            project_root=args.root, toolkits=(args.toolkit or None),
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        print(f"FRONTIER SCAN [{res['backend']}] query={res['query']!r} days={res['days']} fetched={res['fetched_total']} new={res['new_count']}")
        for p in res["new_papers"]:
            print(f"  + [{p.get('date') or '?'}] {p.get('id')} {p.get('title')} ({p.get('url')})")
        if res["error"]:
            print(f"  WARN: {res['error']}", file=sys.stderr)
        return 0
    if args.cmd == "digest":
        import rds_frontier_worker as fw

        if args.status:
            st = fw.read_digest_status(args.root, "frontier")
            if args.json:
                print(json.dumps(st, ensure_ascii=False, indent=2))
            else:
                saved = st.get("saved_count", (st.get("last") or {}).get("saved_count", 0))
                print(f"FRONTIER DIGEST status={st.get('status')} model={st.get('model', '?')} saved={saved}")
            return 0
        if not args.query.strip():
            print("error: --query is required unless --status is set", file=sys.stderr)
            return 2
        if args.run_async:
            fwd = [
                f"--query={args.query}",
                "--days", str(args.days),
                "--max-papers", str(args.max_papers),
                "--scope", args.scope,
            ]
            if args.track:
                fwd += ["--track", args.track]
            if args.model:
                fwd += ["--model", args.model]
            if args.dry_run:
                fwd.append("--dry-run")
            if args.root is not None:
                fwd += ["--root", str(args.root)]
            info = fw.spawn_async_digest("frontier", fwd, project_root=args.root, model=args.model)
            msg = json.dumps(info, ensure_ascii=False, indent=2) if args.json else f"FRONTIER DIGEST LAUNCHED (pid={info['pid']}, log={info['log_path']})"
            print(msg)
            return 0
        res = fw.digest_frontier(
            args.query, days=args.days, max_papers=args.max_papers, track=args.track,
            scope=args.scope, model=args.model, project_root=args.root, dry_run=args.dry_run,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        print(f"FRONTIER DIGEST [{res['worker_model']}/{res['worker_transport']}] fetched={res['fetched_total']} unseen={res['unseen_count']} saved={res['saved_count']}")
        for e in res["entries"]:
            print(f"  + [{e['impact']}] {e['id']} {e['title']} — {e['finding']}")
        return 0
    if args.cmd == "pulse":
        import rds_frontier_worker as fw

        res = fw.run_frontier_pulse(
            vault=args.vault, project_root=args.root, topics=args.topic, days=args.days,
            max_papers=args.max_papers, hours=args.hours, model=args.model,
            rebuild_hub=not args.no_hub, dry_run=args.dry_run,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        print(f"FRONTIER PULSE [{res['worker_model']}] topics={res['topics_run']} saved={res['papers_saved']} hub={'ok' if res['hub_html'] else 'skip'}")
        if res["timeline_headline"]:
            print(f"  HEADLINE: {res['timeline_headline']}")
        return 0
    if args.cmd == "align":
        import rds_frontier_align as fa

        root = (args.root or Path.cwd()).resolve()
        if args.status:
            st = fa._read_json(fa._align_status_path(root)) or {"status": "idle"}
            msg = (
                json.dumps(st, ensure_ascii=False, indent=2)
                if args.json
                else f"FRONTIER ALIGN status={st.get('status', 'idle')} model={st.get('model', '?')} pid={st.get('pid', '-')}"
            )
            print(msg)
            return 0
        if args.latest:
            rec = fa._read_json(fa._align_latest_path(root))
            if not rec:
                print("FRONTIER ALIGN: no saved alignment yet for this project.")
                return 0
            print(json.dumps(rec, ensure_ascii=False, indent=2) if args.json else fa.format_compact_brief(rec, max_chars=3600))
            return 0
        if not (args.query or "").strip():
            print("rds frontier align: provide a query or pass --latest / --status", file=sys.stderr)
            return 2
        if args.run_async:
            info = fa.spawn_async_align(
                args.query, project_root=root, days=args.days,
                max_papers=args.max_papers, model=args.model, auto_save=not args.no_save,
            )
            msg = json.dumps(info, ensure_ascii=False, indent=2) if args.json else f"FRONTIER ALIGN LAUNCHED (pid={info['pid']}, log={info['log_path']})"
            print(msg)
            return 0
        rec = fa.align_frontier(
            args.query, project_root=root, days=args.days, max_papers=args.max_papers,
            model=args.model, auto_save=not args.no_save, dry_run=args.dry_run, toolkits=(args.toolkit or None),
        )
        if args.json:
            print(json.dumps(rec, ensure_ascii=False, indent=2))
            return 0
        print(fa.format_compact_brief(rec, max_chars=3600))
        if rec.get("saved_ids"):
            print(f"  AUTO-SAVED -> frontier.jsonl: {', '.join(rec['saved_ids'])}")
        return 0
    res = fr.check_anti_reinvention(args.query, project_root=args.root)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    print(
        f"ANTI-REINVENTION CHECK query={res['query']!r} ext={len(res['external_matches'])} "
        f"kb={len(res['internal_kb_matches'])} scripts={len(res['existing_scripts'])}"
    )
    for a in res["advisories"]:
        print(f"  WARN: {a}")
    for m in res["external_matches"]:
        print(f"  [EXT {m.get('date')} {m.get('impact')}] {m.get('id')} {m.get('title')} — {m.get('finding')}")
    for k in res["internal_kb_matches"]:
        print(f"  [KB  {k.get('id')} {k.get('kind')}] {k.get('statement')[:140]}")
    for s in res["existing_scripts"]:
        print(f"  [REUSE] {s}")
    return 0


def main_timeline(argv: list[str] | None = None) -> int:
    fr = _fr()
    ap = argparse.ArgumentParser(prog="rds timeline", description="Rolling 72h dual-track frontier + internal timeline.")
    sub = ap.add_subparsers(dest="cmd")

    p_show = sub.add_parser("show", help="Show rolling chronological timeline (default).")
    p_show.add_argument("--root", type=Path, default=None)
    p_show.add_argument("--hours", type=int, default=72)
    p_show.add_argument("--limit", type=int, default=12)
    p_show.add_argument("--json", action="store_true")

    p_add = sub.add_parser("add", help="Append a 1-line internal pivot/milestone/verdict.")
    p_add.add_argument("summary")
    p_add.add_argument("--track", default="global")
    p_add.add_argument("--kind", choices=fr.VALID_KINDS, default="milestone")
    p_add.add_argument("--ref", default="")
    p_add.add_argument("--ts", default="")
    p_add.add_argument("--scope", choices=("auto", "vault", "project"), default="auto")
    p_add.add_argument("--root", type=Path, default=None)

    p_tdig = sub.add_parser("digest", help="Synthesize 72h dual-track timeline & anti-reinvention alerts via portable frontier-worker.")
    p_tdig.add_argument("--hours", type=int, default=72)
    p_tdig.add_argument("--limit", type=int, default=18)
    p_tdig.add_argument("--model", default="")
    p_tdig.add_argument("--async", dest="run_async", action="store_true")
    p_tdig.add_argument("--status", action="store_true")
    p_tdig.add_argument("--dry-run", action="store_true")
    p_tdig.add_argument("--root", type=Path, default=None)
    p_tdig.add_argument("--json", action="store_true")

    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw or raw[0].startswith("-"):
        raw = ["show", *raw]
    args = ap.parse_args(raw)
    if args.cmd == "digest":
        import rds_frontier_worker as fw

        if args.status:
            st = fw.read_digest_status(args.root, "timeline")
            msg = json.dumps(st, ensure_ascii=False, indent=2) if args.json else f"TIMELINE DIGEST status={st.get('status')} model={st.get('model', '?')}"
            print(msg)
            return 0
        if args.run_async:
            fwd = ["--hours", str(args.hours), "--limit", str(args.limit)]
            if args.model:
                fwd += ["--model", args.model]
            if args.dry_run:
                fwd.append("--dry-run")
            if args.root is not None:
                fwd += ["--root", str(args.root)]
            info = fw.spawn_async_digest("timeline", fwd, project_root=args.root, model=args.model)
            msg = json.dumps(info, ensure_ascii=False, indent=2) if args.json else f"TIMELINE DIGEST LAUNCHED (pid={info['pid']}, log={info['log_path']})"
            print(msg)
            return 0
        res = fw.digest_timeline(hours=args.hours, limit=args.limit, model=args.model, project_root=args.root, dry_run=args.dry_run)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        print(f"TIMELINE DIGEST [{res['worker_model']}/{res['worker_transport']}] events={res['event_count']}: {res['digest'].get('headline', '')}")
        for c in res["digest"].get("collisions") or []:
            print(f"  ! {c}")
        return 0
    if args.cmd == "add":
        tgt = fr.default_write_target("timeline", project_root=args.root, scope=args.scope)
        ent = fr.add_timeline_entry(tgt, summary=args.summary, track=args.track, kind=args.kind, ref=args.ref, ts=args.ts)
        print(f"TIMELINE SAVED -> {tgt} ({ent['ts']} {ent['track']})")
        return 0
    res = fr.build_timeline(args.root or Path.cwd(), hours=args.hours, limit=args.limit)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    print(f"RDS TIMELINE (last {args.hours}h · {len(res['events'])} events)")
    for ev in res["events"]:
        print(f"  - [{ev['ts']}] ({ev['source']}/{ev['track']}) {ev['summary']}")
    return 0
