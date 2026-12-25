"""Submit, warm-lease, and CLI entrypoint handlers for colab_hub.py."""

from __future__ import annotations

import types

_EXPORTED = ("_submit", "_warm", "main")


def bind_hub(hub_ns: dict) -> None:
    """Bind submit/warm/main handlers directly to colab_hub's live global namespace."""
    for name in _EXPORTED:
        fn = globals()[name]
        bound = types.FunctionType(fn.__code__, hub_ns, fn.__name__, fn.__defaults__, fn.__closure__)
        bound.__kwdefaults__ = fn.__kwdefaults__
        bound.__doc__ = fn.__doc__
        hub_ns[name] = bound


def _submit(args, hub_dir, vault):
    repo = args.repo_root.expanduser().resolve()
    raw_script = args.script
    if ".." in raw_script.parts:
        raise ValueError("--script must be relative to --repo-root")
    if raw_script.is_absolute() or raw_script.anchor:
        resolved_script = raw_script.expanduser().resolve()
        if not resolved_script.is_relative_to(repo):
            raise ValueError("--script must be relative to --repo-root")
        script = resolved_script.relative_to(repo).as_posix()
    else:
        script = raw_script.as_posix()
    script_path = (repo / script).resolve()
    if not script_path.is_file():
        print(f"script not found: {script_path}", file=sys.stderr)
        return 2
    eval_script = ""
    eval_sha256 = ""
    if getattr(args, "then_eval", None) is not None:
        raw_eval = args.then_eval
        if ".." in raw_eval.parts:
            raise ValueError("--then-eval must be relative to --repo-root")
        if raw_eval.is_absolute() or raw_eval.anchor:
            resolved_eval = raw_eval.expanduser().resolve()
            if not resolved_eval.is_relative_to(repo):
                raise ValueError("--then-eval must be relative to --repo-root")
            eval_script = resolved_eval.relative_to(repo).as_posix()
        else:
            eval_script = raw_eval.as_posix()
        eval_path = (repo / eval_script).resolve()
        if not eval_path.is_file():
            print(f"--then-eval script not found: {eval_path}", file=sys.stderr)
            return 2
        eval_sha256 = hashlib.sha256(eval_path.read_bytes()).hexdigest()
    pack = args.pack or script
    if os.name == "nt":
        pack, args.data_files = pack.replace("\\", "/"), args.data_files.replace("\\", "/")
    if getattr(args, "cpu", False):
        if args.gpus is None:
            tiers = ["CPU_HIGHMEM", "CPU"]
        else:
            tiers = [tier.strip().upper() for tier in args.gpus.split(",") if tier.strip()]
            if not tiers or any(t not in (CPU_TIERS | {"LOCAL"}) for t in tiers):
                raise ValueError("cannot combine --cpu with GPU tiers in --gpus")
    else:
        tiers = [tier.strip().upper() for tier in (args.gpus or "L4,T4").split(",") if tier.strip()]
    args.gpus = ",".join(tiers)
    max_pack_mb = float(getattr(args, "max_pack_mb", DEFAULT_MAX_PACK_MB))
    if not tiers or any(tier not in GPUS for tier in tiers) or args.timeout < 0 or max_pack_mb < 0:
        raise ValueError("invalid --gpus, --timeout, or --max-pack-mb")
    raw_plan = getattr(args, "table_plan", None)
    if getattr(args, "stage", "explore") == "stage2" or raw_plan is not None:
        plan_path = None
        if raw_plan is not None:
            plan_path = raw_plan.expanduser().resolve() if raw_plan.is_absolute() else (repo / raw_plan).resolve()
        checker = runpy.run_path(str(ops_common.GATE_SCRIPTS / "data_shortcut_probe.py"))["check_stage2_table_plan"]
        rep = checker(plan_path, stage="stage2", repo_root=repo)
        if not rep["ok"]:
            print(f"stage2 table-plan gate failed ({', '.join(rep['missing'])}): {rep['action']}", file=sys.stderr)
            return 2
    script_sha256 = hashlib.sha256(script_path.read_bytes()).hexdigest()
    if not getattr(args, "force", False):
        tripped, root_err, count = _check_repeat_crash_breaker(hub_dir, repo, script, args.script_args, script_sha256)
        if tripped:
            print(
                f"repeat-crash circuit breaker: {script} ({args.script_args or 'no args'}) failed {count}x "
                f"consecutively with identical sha256={script_sha256[:12]} and root error: {root_err}\n"
                f"Fix the script/args or pass --force to override.",
                file=sys.stderr,
            )
            return 2
    extra_pack_serialized = _serialize_extra_pack(args.extra_pack, repo)
    if any(tier != "LOCAL" for tier in tiers) and max_pack_mb > 0:
        pack_bytes, top_items = _estimate_pack_bytes(repo, pack, extra_pack_serialized, args.data_files)
        limit_bytes = int(max_pack_mb * 1024 * 1024)
        if pack_bytes > limit_bytes:
            top_hint = ", ".join(f"{name} ({sz / (1024 * 1024):.1f} MB)" for sz, name in top_items)
            print(
                f"bundle size {pack_bytes / (1024 * 1024):.1f} MB exceeds --max-pack-mb {max_pack_mb:g} MB"
                + (f" (largest: {top_hint})" if top_hint else "")
                + "; move large data/checkpoints out of --pack/--extra-pack or pass --max-pack-mb <MB> to override",
                file=sys.stderr,
            )
            return 2
    smoke_res = None
    if args.smoke:
        try:
            smoke_res = _run_preflight_smoke(
                script, repo, pack, extra_pack_serialized, args.data_files,
                shlex.split(args.smoke_args), expect_ckpt=args.expect_ckpt, expect_json=args.expect_json,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"smoke failed: {exc}", file=sys.stderr)
            return 2
    stage = getattr(args, "stage", "explore") or "explore"
    exclusive_val = 1 if (args.exclusive or stage == "stage2") else 0
    workload = build_workload_profile(args)
    workload["stage"] = stage
    eff_smoke_ms = getattr(args, "smoke_step_ms", None)
    if eff_smoke_ms is None and isinstance(smoke_res, dict):
        eff_smoke_ms = smoke_res.get("step_ms")
    if not getattr(args, "skip_efficiency_gate", False) and eff_smoke_ms is not None and workload.get("t_floor_ms"):
        eff_fn = runpy.run_path(str(ops_common.GATE_SCRIPTS / "formal_check.py"))["evaluate_efficiency_gate"]
        eff_rep = eff_fn(
            smoke_step_ms=float(eff_smoke_ms),
            floor_step_ms=float(workload["t_floor_ms"]),
            est_total_min=float(getattr(args, "est_total_min", 0.0) or 0.0),
            max_floor_ratio=float(getattr(args, "max_floor_ratio", 3.0) or 3.0),
            external_bottleneck=str(getattr(args, "external_bottleneck", "") or ""),
        )
        workload["efficiency_gate"] = eff_rep
        if not eff_rep["ok"]:
            recs = "\n  - ".join(eff_rep.get("recommendations") or [])
            print(
                f"efficiency gate blocked: step {eff_rep['smoke_step_ms']} ms is {eff_rep['ratio']}x Proofline floor "
                f"{eff_rep['floor_step_ms']} ms (> {eff_rep['max_floor_ratio']}x). Optimize before queueing:\n  - {recs}",
                file=sys.stderr,
            )
            return 2
    dep_tokens = [d.strip() for d in (args.after or "").split(",") if d.strip()]
    dep_tokens.extend(f"any:{d.strip()}" for d in (getattr(args, "after_any", "") or "").split(",") if d.strip())
    depends_on = ",".join(dep_tokens)
    if depends_on:
        with _db(hub_dir) as db:
            for _, dep_id in parse_depends_on(depends_on):
                if not db.execute("SELECT 1 FROM jobs WHERE id=?", (dep_id,)).fetchone():
                    raise ValueError(f"--after dependency job not found: {dep_id}")
    keep_session = -1 if args.keep_gpu is None else int(args.keep_gpu)
    if eval_script and args.keep_gpu is None:
        keep_session = 1
        workload["ephemeral_lease"] = True
    inputs_sha256 = _compute_inputs_sha256(repo, script, pack, extra_pack_serialized, args.data_files)
    job_id = f"job_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:6]}"
    eval_job_id = ""
    with _db(hub_dir) as db:
        db.execute(
            """INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
               script_args, out_dir, gpus, strategy, priority, timeout_sec, max_wait_sec, status, created_at,
               keep_session, idle_lease_sec, exclusive, workload_json, high_mem, extra_pack, setup_cmd,
               depends_on, script_sha256, inputs_sha256, stage)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                job_id, args.name or args.script.stem, args.project or repo.name, str(repo), script, pack,
                args.data_files, args.pip, args.script_args, str(args.out_dir.expanduser().resolve()),
                ",".join(tiers), args.strategy, args.priority, args.timeout, args.max_wait_sec, _now(),
                keep_session, args.idle_lease_sec, exclusive_val, json.dumps(workload), int(bool(args.high_mem)),
                extra_pack_serialized, args.setup_cmd, depends_on, script_sha256, inputs_sha256, stage,
            ),
        )
        if eval_script:
            eval_job_id = f"job_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:6]}"
            eval_pack_items = [p.strip() for p in pack.split(",") if p.strip()]
            if eval_script not in eval_pack_items:
                eval_pack_items.append(eval_script)
            eval_pack_csv = ",".join(eval_pack_items)
            eval_inputs_sha256 = _compute_inputs_sha256(
                repo, eval_script, eval_pack_csv, extra_pack_serialized, args.data_files
            )
            eval_out = (
                args.then_eval_out_dir.expanduser().resolve()
                if getattr(args, "then_eval_out_dir", None) is not None
                else (args.out_dir.expanduser().resolve() / "eval")
            )
            eval_name = (getattr(args, "then_eval_name", "") or f"{args.name or args.script.stem}_eval")
            eval_keep = -1 if args.keep_gpu is None else int(args.keep_gpu)
            eval_exclusive = 1 if stage == "stage2" else 0
            eval_workload = dict(workload, vram_gb=min(float(workload.get("vram_gb", 6.0)), 4.0), pack_high_gpu=True)
            eval_workload.pop("ephemeral_lease", None)
            db.execute(
                """INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages,
                   script_args, out_dir, gpus, strategy, priority, timeout_sec, max_wait_sec, status, created_at,
                   keep_session, idle_lease_sec, exclusive, workload_json, high_mem, extra_pack, setup_cmd,
                   depends_on, script_sha256, inputs_sha256, stage)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    eval_job_id, eval_name, args.project or repo.name, str(repo), eval_script, eval_pack_csv,
                    args.data_files, args.pip, getattr(args, "then_eval_args", ""), str(eval_out),
                    ",".join(tiers), args.strategy, args.priority, args.timeout, args.max_wait_sec, _now(),
                    eval_keep, args.idle_lease_sec, eval_exclusive, json.dumps(eval_workload), int(bool(args.high_mem)),
                    extra_pack_serialized, args.setup_cmd, job_id, eval_sha256, eval_inputs_sha256, stage,
                ),
            )
    if not args.no_dispatch:
        try:
            dispatch_tick(hub_dir, vault=vault)
        except HUB_ERRORS as exc:
            print(f"Queued {job_id}; initial dispatch failed: {exc}", file=sys.stderr)
        with _db(hub_dir) as db:
            pending = db.execute("SELECT 1 FROM jobs WHERE status='queued' UNION ALL SELECT 1 FROM leases LIMIT 1").fetchone()
        if pending and not args.no_daemon:
            if not _daemon_alive(hub_dir / "daemon.pid"):
                _spawn(hub_dir, vault, "daemon")
            else:
                wake_daemon(hub_dir)
    with _db(hub_dir) as db:
        job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    if eval_job_id:
        job["chained_eval_id"] = eval_job_id
    chain_note = f" + CHAINED_EVAL {eval_job_id} after={job_id}" if eval_job_id else ""
    print(
        json.dumps(job, ensure_ascii=False) if args.json else
        f"SUBMITTED {job_id} status={job['status']} account={job['account'] or '-'} "
        f"gpu={job['allocated_gpu'] or job['gpus']}{chain_note}"
    )
    return 0


def _warm(args, hub_dir, vault):
    if getattr(args, "cpu", False):
        if args.gpus is None:
            tiers = ["CPU_HIGHMEM", "CPU"]
        else:
            tiers = [t.strip().upper() for t in args.gpus.split(",") if t.strip()]
            if not tiers or any(t not in CPU_TIERS for t in tiers):
                raise ValueError("cannot combine --cpu with GPU tiers in --gpus")
    else:
        tiers = [t.strip().upper() for t in (args.gpus or "H100,A100,G4").split(",") if t.strip()]
    if not tiers or any(t not in (GPUS - {"LOCAL"}) for t in tiers):
        raise ValueError(f"invalid --gpus for warm lease: {args.gpus}")
    if args.idle_lease_sec <= 0:
        raise ValueError("--idle-lease-sec must be positive")
    with _db(hub_dir) as db, _lock(hub_dir / "dispatch.lock", wait=True):
        pool = fetch_pool_state(hub_dir)
        running = _vm_counts(db)
        cap = int((pool.get("limits") or {}).get("max_sessions") or 16)
        if _total_vms(pool, running) >= cap:
            raise RuntimeError(f"global session cap {cap} reached")
        candidates = rank_accounts(pool, hub_running_counts=running, strategy=args.strategy)
        if args.account:
            candidates = [a for a in candidates if a == args.account]
        session = args.session or f"hub_warm_{tiers[0].lower()}_{uuid4().hex[:6]}"
        pseudo_job = {"gpus": ",".join(tiers), "high_mem": int(bool(args.high_mem))}
        account, gpu, note = _allocate(pseudo_job, candidates, session, db=db)
        if not account:
            print(
                json.dumps({"status": "unavailable", "note": note}, ensure_ascii=False)
                if args.json else f"WARM UNAVAILABLE: {note}"
            )
            return 1
        now_ts = time.time()
        with db:
            db.execute(
                """INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, idle_since, last_heartbeat)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(session) DO UPDATE SET account=excluded.account, gpu=excluded.gpu,
                   idle_lease_sec=excluded.idle_lease_sec, idle_since=excluded.idle_since,
                   last_heartbeat=excluded.last_heartbeat""",
                (session, account, gpu, args.idle_lease_sec, _now(), now_ts, now_ts),
            )
        if not args.no_daemon and not _daemon_alive(hub_dir / "daemon.pid"):
            _spawn(hub_dir, vault, "daemon")
        payload = {
            "status": "warm", "session": session, "account": account, "gpu": gpu,
            "idle_lease_sec": args.idle_lease_sec, "note": note,
        }
    if vault:
        _status(hub_dir, vault)
    print(
        json.dumps(payload, ensure_ascii=False) if args.json else
        f"WARMED {session} account={account} gpu={gpu} idle_lease={args.idle_lease_sec}s"
    )
    return 0


def main(argv=None):
    args = _parser().parse_args(argv)
    hub_dir = rds_profile.resolve_colab_hub_dir(getattr(args, "hub_dir", None))
    _redirect_log_file(hub_dir, args)
    vault = _resolve_vault(getattr(args, "vault", None))
    try:
        if args.command == "submit":
            return _submit(args, hub_dir, vault)
        if args.command == "attach":
            return _attach(args, hub_dir, vault)
        if args.command == "warm":
            return _warm(args, hub_dir, vault)
        if args.command == "estimate":
            return _estimate(args, hub_dir)
        if args.command == "install-daemon":
            return _install_daemon(args, hub_dir, vault)
        if args.command == "daemon":
            return _daemon(hub_dir, vault, args.tick_sec, args.idle_exit)
        if args.command == "release":
            return _release(hub_dir, vault, args.session, force=args.force)
        if args.command in {"logs", "cancel", "_run-job"}:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", args.job_id):
                raise ValueError("invalid job id")
            if args.command == "cancel":
                return _cancel(hub_dir, vault, args.job_id)
            if args.command == "_run-job":
                return _run_job(hub_dir, vault, args.job_id, reattach=args.reattach)
            with (hub_dir / "logs" / f"{args.job_id}.log").open(encoding="utf-8", errors="replace") as log:
                print("".join(deque(log, maxlen=max(0, args.tail))), end="")
            return 0
        if args.command == "tick":
            state = dispatch_tick(hub_dir, vault=vault, spawn_workers=not args.no_spawn)
        else:
            state = _status(
                hub_dir, vault, refresh=args.refresh_usage,
                render_dashboard=not getattr(args, "no_render_dashboard", False),
            )
            state["jobs"] = [
                j for j in state["jobs"] if not args.project or j["project"] == args.project
            ][:max(0, args.limit)]
        print_status(state, as_json=args.json)
        return 0
    except HUB_ERRORS as exc:
        print(f"Colab hub: {exc}", file=sys.stderr)
        return 1
