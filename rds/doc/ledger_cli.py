"""CLI parser & runner for `rds.doc.ledger` (`rds issues`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from rds.doc import ledger as _ledger


def _same_output(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="rds issues",
        description="Persistent manuscript issue, claim & voice-lock ledger.",
    )
    sub = ap.add_subparsers(dest="subcmd")

    p_ls = sub.add_parser("list")
    p_ls.add_argument("target", nargs="?", type=Path, default=None)
    p_ls.add_argument("--json", action="store_true")

    p_ck = sub.add_parser("check")
    p_ck.add_argument("target", nargs="?", type=Path, default=None)
    p_ck.add_argument("--include-appendix", action="store_true")
    p_ck.add_argument("--update", action="store_true")
    p_ck.add_argument("--json", action="store_true")

    p_ad = sub.add_parser("add")
    p_ad.add_argument("target", type=Path)
    p_ad.add_argument("--summary", required=True)
    p_ad.add_argument("--kind", default="other")
    p_ad.add_argument("--scope", default="global")
    p_ad.add_argument("--family", "--family-key", dest="family_key", default="")
    p_ad.add_argument("--rule", default="")
    p_ad.add_argument("--forbid", action="append", default=[])
    p_ad.add_argument("--require", action="append", default=[])
    p_ad.add_argument("--json", action="store_true")

    p_lk = sub.add_parser("lock")
    p_lk.add_argument("target", type=Path)
    p_lk.add_argument("--target-kind", "--target", dest="target_kind", required=True)
    p_lk.add_argument("--rule", required=True)
    p_lk.add_argument("--exact", default="")
    p_lk.add_argument("--forbid", action="append", default=[])
    p_lk.add_argument("--require", action="append", default=[])
    p_lk.add_argument("--json", action="store_true")

    p_mk = sub.add_parser("mark")
    p_mk.add_argument("target", type=Path)
    p_mk.add_argument("--id", required=True)
    p_mk.add_argument("--status", required=True)
    p_mk.add_argument("--note", default="")
    p_mk.add_argument("--json", action="store_true")

    p_ca = sub.add_parser("claim-add")
    p_ca.add_argument("target", type=Path)
    p_ca.add_argument("--prop", "--proposition", dest="proposition", required=True)
    p_ca.add_argument("--scope", default="")
    p_ca.add_argument("--quantity", default="")
    p_ca.add_argument("--baseline", default="")
    p_ca.add_argument("--condition", default="")
    p_ca.add_argument("--evidence", default="")
    p_ca.add_argument("--grounding", default="G2")
    p_ca.add_argument("--require", action="append", default=[])
    p_ca.add_argument("--json", action="store_true")

    p_cm = sub.add_parser("claim-amend")
    p_cm.add_argument("target", type=Path)
    p_cm.add_argument("--id", required=True)
    p_cm.add_argument("--reason", required=True)
    p_cm.add_argument("--prop", default=None)
    p_cm.add_argument("--scope", default=None)
    p_cm.add_argument("--baseline", default=None)
    p_cm.add_argument("--condition", default=None)
    p_cm.add_argument("--evidence", default=None)
    p_cm.add_argument("--grounding", default=None)
    p_cm.add_argument("--json", action="store_true")

    p_va = sub.add_parser("voice-add")
    p_va.add_argument("target", type=Path)
    p_va.add_argument("--before", required=True)
    p_va.add_argument("--after", required=True)
    p_va.add_argument("--scope", default="global")
    p_va.add_argument("--note", default="")
    p_va.add_argument("--json", action="store_true")

    p_ig = sub.add_parser("ingest")
    p_ig.add_argument("target", type=Path)
    p_ig.add_argument("--file", type=Path, required=True)
    p_ig.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    try:
        if not args.subcmd:
            ap.print_help()
            return 0
        if args.subcmd == "list":
            led, _, _ = _ledger.load_ledger(args.target)
            out = json.dumps(led, ensure_ascii=False, indent=2) if args.json else _ledger.format_ledger_for_brief(led)
            print(out)
            return 0
        if args.subcmd == "check":
            res = _ledger.check_ledger_deterministic(
                args.target, include_appendix=args.include_appendix, update_on_regression=args.update,
            )
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                state = "PASS" if res.get("ok", True) else "FAIL"
                print(f"ISSUES [{state}] regressions={len(res.get('regressions') or [])}")
            return 0 if res.get("ok", True) else 1
        if args.subcmd == "add":
            rec = _ledger.add_issue(
                args.target, summary=args.summary, kind=args.kind, scope=args.scope,
                family_key=args.family_key, rule=args.rule,
                forbidden_patterns=args.forbid, required_patterns=args.require,
            )
        elif args.subcmd == "lock":
            rec = _ledger.add_lock(
                args.target, target_kind=args.target_kind, rule=args.rule, exact=args.exact,
                forbidden_patterns=args.forbid, required_patterns=args.require,
            )
        elif args.subcmd == "mark":
            rec = _ledger.mark_issue(args.target, args.id, args.status, note=args.note)
        elif args.subcmd == "claim-add":
            rec = _ledger.add_claim(
                args.target, proposition=args.proposition, scope=args.scope, quantity=args.quantity,
                comparison_baseline=args.baseline, condition=args.condition,
                evidence_ref=args.evidence, grounding=args.grounding, required_patterns=args.require,
            )
        elif args.subcmd == "claim-amend":
            rec = _ledger.amend_claim(
                args.target, args.id, reason=args.reason, proposition=args.prop,
                scope=args.scope, comparison_baseline=args.baseline,
                condition=args.condition, evidence_ref=args.evidence, grounding=args.grounding,
            )
        elif args.subcmd == "voice-add":
            rec = _ledger.add_voice_anchor(
                args.target, before=args.before, after=args.after,
                scope=args.scope, note=args.note,
            )
        else:
            rec = _ledger.ingest_batch(args.target, json.loads(args.file.read_text(encoding="utf-8-sig")))
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError) as exc:
        print(f"rds issues: {exc}", file=sys.stderr)
        return 2
