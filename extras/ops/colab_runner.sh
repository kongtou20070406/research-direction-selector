#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
TORCH_GUARD="$SCRIPT_DIR/torch_guard.py"
if [[ ! -f "$TORCH_GUARD" ]]; then
  _CORE_SCRIPTS=$(cd -- "$SCRIPT_DIR/../../skills/research-gate/scripts" 2>/dev/null && pwd -P || true)
  if [[ -n "$_CORE_SCRIPTS" && -f "$_CORE_SCRIPTS/torch_guard.py" ]]; then TORCH_GUARD="$_CORE_SCRIPTS/torch_guard.py"; fi
fi
COLAB="${COLAB:-$HOME/.local/bin/colab}"
COLAB_POOL="${COLAB_POOL:-$HOME/.local/bin/colab-pool}"
COLAB_ACCOUNT_CLI="${COLAB_ACCOUNT_CLI:-$HOME/.local/bin/colab-account}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
if [[ ! -x "$COLAB" ]] && command -v colab >/dev/null 2>&1; then COLAB=$(command -v colab); fi
if [[ ! -x "$COLAB_POOL" ]] && command -v colab-pool >/dev/null 2>&1; then COLAB_POOL=$(command -v colab-pool); fi
if [[ ! -x "$COLAB_ACCOUNT_CLI" ]] && command -v colab-account >/dev/null 2>&1; then
  COLAB_ACCOUNT_CLI=$(command -v colab-account)
fi
if [[ "$PYTHON_BIN" == python3 ]] && ! command -v python3 >/dev/null 2>&1; then PYTHON_BIN=python; fi

REPO_ROOT=$PWD SCRIPT_REL="" SCRIPT_ARGS="" PACK_SPEC="" EXTRA_PACK="" DATA_FILES="" PIP_PACKAGES="" SETUP_CMD="" OUT_DIR=""
GPU=L4 SNIPE_GPUS="" SNIPE_WAIT=0 SNIPE_INTERVAL=45 STRICT_GPU=0 HIGH_MEM=0
DO_SMOKE=1 SMOKE_ARGS=--smoke EXPECT_CKPT=0 EXPECT_JSON=0 TIMEOUT=14400 POLL_SEC=45 MAX_POLL_FAILURES="${COLAB_RUNNER_MAX_POLL_FAILURES:-20}"
SESSION="colab_run_$(date +%H%M%S)_$$" TARGET_ACCOUNT="" USE_POOL=auto NOTIFY_LABEL="" NO_NOTIFY=0
KEEP_SESSION=0 REMOTE_DIR="" ADOPT_SESSION=0 REATTACH=0 STOP_ON_SIGNAL=0
HANDOFF_DIR="" TRAIN_OUT_REMOTE="" CLEANUP_HANDOFF=""

usage() {
  cat <<'USAGE'
Usage: colab_runner.sh --script <relative.py> --out-dir <dir> [options]
  --repo-root <dir> --script-args "<args>" --pack <csv> --extra-pack <src:dest,...>
  --data-files <csv> --pip "<packages>" --setup-cmd "<shell cmd>"
  --gpu <H100|A100|G4|L4|T4|CPU_HIGHMEM|CPU> --high-mem --strict-gpu --snipe-gpus <csv>
  --snipe-wait-sec <sec> --snipe-interval-sec <sec>
  --smoke | --no-smoke   --smoke-args "<args>" --expect-ckpt --expect-json
  --timeout <sec> --poll-sec <sec> --session <name>
  --keep-session --remote-dir <absolute /content path> --adopt-session
  --handoff-dir <absolute /content path> --train-out-remote <absolute /content path>
  --cleanup-handoff <absolute /content path>
  --reattach --stop-on-signal
  --account <alias> --use-pool | --no-pool   --notify-label <label> --no-notify
USAGE
}

fail() { printf '[colab_runner] %s\n' "$*" >&2; exit 1; }

while (( $# )); do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --strict-gpu) STRICT_GPU=1 ;;
    --high-mem) HIGH_MEM=1 ;;
    --smoke) DO_SMOKE=1 ;;
    --no-smoke) DO_SMOKE=0 ;;
    --expect-ckpt) EXPECT_CKPT=1 ;;
    --expect-json) EXPECT_JSON=1 ;;
    --use-pool) USE_POOL=1 ;;
    --no-pool) USE_POOL=0 ;;
    --no-notify) NO_NOTIFY=1 ;;
    --keep-session) KEEP_SESSION=1 ;;
    --adopt-session) ADOPT_SESSION=1 ;;
    --reattach) REATTACH=1 ;;
    --stop-on-signal) STOP_ON_SIGNAL=1 ;;
    *)
      (( $# >= 2 )) || fail "missing value for $1"
      case "$1" in
        --repo-root) REPO_ROOT=$2 ;;
        --script) SCRIPT_REL=$2 ;;
        --script-args) SCRIPT_ARGS=$2 ;;
        --pack) PACK_SPEC=$2 ;;
        --extra-pack) EXTRA_PACK=$2 ;;
        --data-files) DATA_FILES=$2 ;;
        --pip) PIP_PACKAGES=$2 ;;
        --setup-cmd) SETUP_CMD=$2 ;;
        --out-dir) OUT_DIR=$2 ;;
        --gpu) GPU=$2 ;;
        --snipe-gpus) SNIPE_GPUS=$2 ;;
        --snipe-wait-sec) SNIPE_WAIT=$2 ;;
        --snipe-interval-sec) SNIPE_INTERVAL=$2 ;;
        --smoke-args) SMOKE_ARGS=$2 ;;
        --timeout) TIMEOUT=$2 ;;
        --poll-sec) POLL_SEC=$2 ;;
        --session) SESSION=$2 ;;
        --remote-dir) REMOTE_DIR=$2 ;;
        --handoff-dir) HANDOFF_DIR=$2 ;;
        --train-out-remote) TRAIN_OUT_REMOTE=$2 ;;
        --cleanup-handoff) CLEANUP_HANDOFF=$2 ;;
        --account) TARGET_ACCOUNT=$2 ;;
        --notify-label) NOTIFY_LABEL=$2 ;;
        *) fail "unknown argument: $1" ;;
      esac
      shift ;;
  esac
  shift
done

if [[ "$REATTACH" == 1 ]]; then
  [[ -n "$OUT_DIR" ]] || { usage >&2; exit 2; }
else
  [[ -n "$SCRIPT_REL" && -n "$OUT_DIR" ]] || { usage >&2; exit 2; }
fi
[[ "$SESSION" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*$ ]] || fail "invalid session name: $SESSION"
for _rpath in "$REMOTE_DIR" "$HANDOFF_DIR" "$TRAIN_OUT_REMOTE" "$CLEANUP_HANDOFF"; do
  if [[ -n "$_rpath" ]]; then
    [[ "$_rpath" =~ ^/content/[-A-Za-z0-9_.]+(/[-A-Za-z0-9_.]+)*$ &&
       "$_rpath" != *..* && "$_rpath/" != */./* ]] || fail "invalid remote /content path: $_rpath"
  fi
done
[[ "$ADOPT_SESSION" == 0 || "$KEEP_SESSION" == 1 ]] || fail "--adopt-session requires --keep-session"
for number in "$SNIPE_WAIT" "$SNIPE_INTERVAL" "$TIMEOUT" "$POLL_SEC"; do
  [[ "$number" =~ ^(0|[1-9][0-9]*)$ ]] || fail "seconds must be non-negative integers: $number"
done
(( POLL_SEC > 0 && SNIPE_INTERVAL > 0 )) || fail "poll and snipe intervals must be positive"
[[ "$MAX_POLL_FAILURES" =~ ^[1-9][0-9]*$ ]] || fail "MAX_POLL_FAILURES must be a positive integer: $MAX_POLL_FAILURES"
if [[ "$USE_POOL" == auto ]]; then
  USE_POOL=0
  if command -v "$COLAB_POOL" >/dev/null 2>&1; then USE_POOL=1; fi
fi
[[ -z "$TARGET_ACCOUNT" || "$USE_POOL" == 1 ]] || fail "--account requires colab-pool"
REPO_ROOT=$(cd -- "$REPO_ROOT" && pwd -P)
mkdir -p -- "$OUT_DIR"
OUT_ABS=$(cd -- "$OUT_DIR" && pwd -P)
TMP_WORK=$(mktemp -d)
STAGE="$TMP_WORK/stage"
TAR_PATH="$TMP_WORK/bundle.tar.gz"
PACK_SPEC="${PACK_SPEC:-$SCRIPT_REL}"
REMOTE="${REMOTE_DIR:-/content/$SESSION}"
SESSION_ALLOCATED=0 SESSION_STOPPED=0 RESULTS_FETCHED=0 SALVAGE_DONE=0 DETACHED_BY_SIGNAL=0 DETACHED_POLL_LOSS=0 AWAITING_RECOVERY=0 WORKER_LAUNCHED=0

run_session_cmd() {
  local action=$1 rc retries=3
  shift
  if [[ "$USE_POOL" == 0 ]]; then
    "$COLAB" "$action" -s "$SESSION" "$@"
    return
  fi
  while true; do
    if "$COLAB_POOL" --colab-command "$COLAB" "$action" "$SESSION" "$@"; then
      return 0
    else
      rc=$?
    fi
    if [[ "$rc" != 75 || "$retries" == 0 ]]; then return "$rc"; fi
    printf '[colab_runner] Pool lock busy during %s, retrying in 5s\n' "$action" >&2
    sleep 5
    retries=$((retries - 1))
  done
}

export COLAB COLAB_POOL USE_POOL SESSION
export -f run_session_cmd
run_session_with_timeout() {
  local seconds=$1
  shift
  timeout "$seconds" bash -c 'run_session_cmd "$@"' bash "$@" </dev/null
}

remote_control() {
  local limit=$1 action=$2 offset=${3:-0}
  cat > "$TMP_WORK/control.py" <<PY
import pathlib, runpy
root = pathlib.Path("$REMOTE")
module = runpy.run_path(str(root / "_worker_wrapper.py"))
module["control"]("$action", $offset)
PY
  run_session_with_timeout "$limit" exec --timeout "$limit" -f "$TMP_WORK/control.py"
}

download_resilient() {
  local remote_path=$1 local_path=$2
  local runtime_py="$SCRIPT_DIR/colab_runtime.py"
  if [[ -f "$runtime_py" && "${COLAB_RUNNER_DIRECT_HTTP:-1}" != "0" ]]; then
    local acct_flags=()
    if [[ -n "$TARGET_ACCOUNT" ]]; then acct_flags=(--account "$TARGET_ACCOUNT"); fi
    if "$PYTHON_BIN" -E -s -X utf8 -B "$runtime_py" download --session "$SESSION" "${acct_flags[@]}" \
         --remote "$remote_path" --local "$local_path" --timeout 60 --retries 3 >/dev/null 2>&1 && [[ -s "$local_path" ]]; then
      return 0
    fi
  fi
  run_session_with_timeout 180 download "$remote_path" "$local_path"
}

salvage_before_stop() {
  [[ "$SESSION_ALLOCATED" == 1 && "$RESULTS_FETCHED" == 0 && "$SALVAGE_DONE" == 0 ]] || return 0
  SALVAGE_DONE=1
  local archive="$TMP_WORK/salvage.tar.gz" rel_file
  mkdir -p "$OUT_ABS/_salvaged" || return 1
  if ! run_session_with_timeout 180 download "${REMOTE}_salvage.tar.gz" "$archive" || [[ ! -s "$archive" ]]; then
    # On timeout or a dead wrapper, the terminal archive may not exist yet.
    remote_control 180 snapshot || return 1
    run_session_with_timeout 180 download "${REMOTE}_snapshot.tar.gz" "$archive" || return 1
  fi
  [[ -s "$archive" ]] || return 1
  tar -xzf "$archive" -C "$OUT_ABS/_salvaged" || return 1
  while IFS= read -r -d '' rel_file; do
    printf '[SALVAGED] %s\n' "$OUT_ABS/_salvaged/${rel_file#./}"
  done < <(cd -- "$OUT_ABS/_salvaged" && find . -type f -size +0c -print0)
}

stop_session_quiet() { run_session_with_timeout 60 stop >/dev/null; }

cleanup_remote_workdir() {
  cat > "$TMP_WORK/clean_remote.py" <<PY
import os
from pathlib import Path
import shutil
import signal

root = Path("$REMOTE")
handoff_dir = "$HANDOFF_DIR"
cleanup_handoff = "$CLEANUP_HANDOFF"
pid_path = root / "worker.pid"
rc_path = root / "run.rc"
if pid_path.is_file() and not rc_path.is_file():
    pid = int(pid_path.read_text(encoding="utf-8"))
    if pid <= 1:
        raise ValueError(f"invalid worker PID: {pid}")
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        print(f"Worker group {pid} already exited")
if handoff_dir and rc_path.is_file() and rc_path.read_text(encoding="utf-8").strip() == "0" and (root / "runs").is_dir():
    handoff = Path(handoff_dir)
    if handoff.exists():
        shutil.rmtree(handoff, ignore_errors=True)
    handoff.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(root / "runs"), str(handoff))
shutil.rmtree(root, ignore_errors=True)
if root.exists() or root.is_symlink():
    raise RuntimeError(f"remote workdir could not be removed: {root}")
for kind in ("bundle", "salvage", "runs_out", "checkpoints", "snapshot"):
    archive = root.with_name(f"{root.name}_{kind}.tar.gz")
    archive.unlink(missing_ok=True)
    for partial in root.parent.glob(f"{archive.name}.*.tmp"):
        partial.unlink(missing_ok=True)
if cleanup_handoff:
    shutil.rmtree(Path(cleanup_handoff), ignore_errors=True)
PY
  run_session_with_timeout 60 exec --timeout 45 -f "$TMP_WORK/clean_remote.py"
}

cleanup() {
  local rc=$? status=fail
  trap - EXIT
  if [[ "$DETACHED_BY_SIGNAL" == 1 && "$STOP_ON_SIGNAL" == 0 ]]; then
    printf '[colab_runner] Detached by local signal (%d); leaving remote session %s running for --reattach\n' "$rc" "$SESSION" >&2
    rm -rf -- "$TMP_WORK"
    exit "$rc"
  fi
  if [[ "$DETACHED_POLL_LOSS" == 1 ]]; then
    printf '[colab_runner] Detached after persistent poll loss (%d); leaving remote session %s running for --reattach\n' "$rc" "$SESSION" >&2
    rm -rf -- "$TMP_WORK"
    exit "$rc"
  fi
  if [[ "$AWAITING_RECOVERY" == 1 ]]; then
    printf '[colab_runner] Preserving remote artifacts on %s (%s) for recovery retry (rc=%d)\n' "$SESSION" "$REMOTE" "$rc" >&2
    rm -rf -- "$TMP_WORK"
    exit "$rc"
  fi
  if [[ "$SESSION_ALLOCATED" == 1 && "$RESULTS_FETCHED" == 0 && "$WORKER_LAUNCHED" == 1 ]]; then
    if ! salvage_before_stop; then
      printf '[colab_runner] Artifact recovery failed for %s\n' "$SESSION" >&2
      printf '[colab_runner] Keeping remote workdir/session %s intact so artifacts can be recovered via --reattach\n' "$SESSION" >&2
      rm -rf -- "$TMP_WORK"
      exit 76
    fi
  fi
  if [[ "$SESSION_ALLOCATED" == 1 && "$SESSION_STOPPED" == 0 ]]; then
    if [[ "$KEEP_SESSION" == 1 ]]; then
      if [[ "$WORKER_LAUNCHED" == 1 ]] && ! cleanup_remote_workdir; then
        printf '[colab_runner] Remote cleanup failed for %s\n' "$REMOTE" >&2
        if (( rc < 125 )); then rc=125; fi
      fi
    elif ! stop_session_quiet; then
      printf '[colab_runner] Stop failed for %s\n' "$SESSION" >&2
      if [[ "$rc" == 0 ]]; then rc=1; fi
    fi
    SESSION_STOPPED=1
  fi
  local notify_script=""
  if [[ -f "$SCRIPT_DIR/research_hub.py" ]]; then
    notify_script="$SCRIPT_DIR/research_hub.py"
  elif [[ -f "$SCRIPT_DIR/command_center.py" ]]; then
    notify_script="$SCRIPT_DIR/command_center.py"
  fi
  if [[ "$NO_NOTIFY" != 1 && -n "$notify_script" ]]; then
    if [[ "$rc" == 0 ]]; then status=ok; fi
    "$PYTHON_BIN" -E -s -X utf8 -B "$notify_script" --notify-run "${NOTIFY_LABEL:-$SESSION}" \
      --run-source colab --run-status "$status" --run-summary "colab_runner exit $rc ($OUT_DIR)" >/dev/null 2>&1 || true
  fi
  rm -rf -- "$TMP_WORK"
  exit "$rc"
}
on_signal() {
  DETACHED_BY_SIGNAL=1
  exit "$1"
}
trap cleanup EXIT
trap 'on_signal 129' HUP
trap 'on_signal 130' INT
trap 'on_signal 143' TERM

if [[ "$REATTACH" == 0 ]]; then
mkdir -- "$STAGE"
"$PYTHON_BIN" -E -s -X utf8 -B - "$TORCH_GUARD" "$REPO_ROOT" "$STAGE" "$PACK_SPEC" "$EXTRA_PACK" "$DATA_FILES" "$SCRIPT_REL" <<'PY'
from pathlib import Path
import runpy
import shutil
import sys

guard, repo, stage, pack, extra_pack, data, script = sys.argv[1:]
repo, stage = Path(repo).resolve(), Path(stage).resolve()
runpy.run_path(guard)["_copy_pack"](repo, stage, [pack])
if extra_pack:
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".git", ".pytest_cache", ".mypy_cache")
    for raw in extra_pack.split(","):
        item = raw.strip()
        if not item:
            continue
        if "::" in item:
            src_s, dest_s = item.split("::", 1)
        elif ":" in item and not (len(item) >= 2 and item[1] == ":" and item.count(":") == 1):
            src_s, dest_s = item.rsplit(":", 1)
        else:
            src_s, dest_s = item, Path(item).name
        src_p = Path(src_s.strip()).expanduser()
        if not src_p.is_absolute():
            src_p = (repo / src_p).resolve()
        else:
            src_p = src_p.resolve()
        if not src_p.exists():
            raise SystemExit(f"extra-pack source not found: {src_s}")
        dest_rel = Path(dest_s.strip())
        if dest_rel.anchor or ".." in dest_rel.parts or not str(dest_rel).strip():
            raise SystemExit(f"invalid extra-pack destination: {dest_s}")
        dst = stage / dest_rel
        if src_p.is_dir():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src_p, dst, dirs_exist_ok=True, ignore=ignore)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_p, dst)
entry = Path(script)
if entry.anchor or ".." in entry.parts or not (stage / entry).is_file():
    raise SystemExit(f"entry script not in packed stage: {script}")
reserved = {"_worker_wrapper.py", "_runner_config.json", "_artifact_baseline.json", "_artifact_baseline.tmp",
            "_checkpoint_state", "worker.pid", "run.log", "run.rc", "run.rc.tmp"}
if conflict := reserved.intersection(path.name for path in stage.iterdir()):
    raise SystemExit("packed paths conflict with runner files: " + ", ".join(sorted(conflict)))
if data:
    (stage / "data").mkdir(exist_ok=True)
    for item in data.split(","):
        rel = Path(item.strip())
        src = (repo / rel).resolve()
        if rel.anchor or ".." in rel.parts or not src.is_relative_to(repo) or not src.is_file():
            raise SystemExit(f"data file must be a repo-relative file: {item}")
        dst = stage / "data" / rel.name
        if dst.exists() and rel != Path("data") / rel.name:
            raise SystemExit(f"duplicate packed data basename: {rel.name}")
        shutil.copy2(src, dst)
PY
tar -czf "$TAR_PATH" -C "$STAGE" .
if [[ "$DO_SMOKE" == 1 ]]; then
  SMOKE_STAGE="$TMP_WORK/smoke_stage"
  SMOKE_OUT="$TMP_WORK/smoke_out"
  mkdir -- "$SMOKE_STAGE" "$SMOKE_OUT"
  tar -xzf "$TAR_PATH" -C "$SMOKE_STAGE"
  CUDA_VISIBLE_DEVICES="" "$PYTHON_BIN" -E -s -X utf8 -B - "$TORCH_GUARD" "$SMOKE_STAGE" "$SMOKE_OUT" \
    "$SCRIPT_REL" "$SMOKE_ARGS" "$EXPECT_CKPT" "$EXPECT_JSON" <<'PY'
import json
from pathlib import Path
import runpy
import shlex
import sys

guard, stage, out, script, args, ckpt, report = sys.argv[1:]
stage = Path(stage).resolve()
try:
    smoke = runpy.run_path(guard)["_run_smoke"]
    result = smoke(stage / script, stage, Path(out).resolve(), isolated=True,
                   smoke_args=shlex.split(args), expect_ckpt=ckpt == "1",
                   expect_json=report == "1", python_exe=sys.executable, timeout=300)
except (RuntimeError, OSError, ValueError) as exc:
    raise SystemExit(str(exc)) from exc
print(json.dumps(result))
PY
fi

select_overflow_accounts() {
  "$PYTHON_BIN" -E -s -X utf8 -B - "$1" <<'PY'
import json
import sys

pool = json.loads(sys.argv[1])
threshold = float(pool.get("threshold", 5))
candidates = []
for account in pool.get("accounts") or []:
    if account.get("primary") or account.get("disabled") or account.get("stored") is False:
        continue
    balance = account.get("balance")
    assignments = int(account.get("assignments") or 0)
    count = max(assignments, int(account.get("pool_sessions") or 0))
    if balance is not None and float(balance) >= threshold and count < 5:
        candidates.append((-float(balance), assignments, account["name"]))
for _, _, name in sorted(candidates):
    print(name)
PY
}

alloc_gpu_tier() {
  local tier=$1 rc pool_json accounts acct err_file detail
  local gpu_flags=()
  if [[ "$tier" == "CPU_HIGHMEM" ]]; then
    gpu_flags=(--high-mem)
  elif [[ "$tier" == "CPU" ]]; then
    if [[ "$HIGH_MEM" == 1 ]]; then gpu_flags=(--high-mem); fi
  else
    gpu_flags=(--gpu "$tier")
    if [[ "$HIGH_MEM" == 1 ]]; then gpu_flags+=(--high-mem); fi
  fi
  local tail_args=()
  if (( ${#gpu_flags[@]} )); then tail_args=(-- "${gpu_flags[@]}"); fi
  if [[ "$USE_POOL" == 0 ]]; then
    run_session_with_timeout 120 new "${gpu_flags[@]}"
    return
  fi
  if [[ -n "$TARGET_ACCOUNT" ]]; then
    run_session_with_timeout 120 new --if-missing --account "$TARGET_ACCOUNT" --allow-other-account "${tail_args[@]}"
    return
  fi
  err_file="$TMP_WORK/alloc_err.log"
  if run_session_with_timeout 120 new --if-missing "${tail_args[@]}" 2>"$err_file"; then
    rm -f "$err_file"
    return 0
  else
    rc=$?
  fi
  detail=""
  if [[ -f "$err_file" ]]; then
    detail=$(cat "$err_file")
    [[ -n "$detail" ]] && printf '%s\n' "$detail" >&2
    rm -f "$err_file"
  fi
  # Overflow to backup accounts on capacity (69), timeout (124), 412/429, or Google frontend 502/503/504 congestion.
  local _ovf_re='\b(502|503|504|412|429)\b|service unavailable|bad gateway|gateway timeout'
  _ovf_re="${_ovf_re}|timed out|deadline exceeded|overloaded|allocation refused|precondition failed|resource exhausted|too many requests|capacity"
  if [[ "$rc" != 69 && "$rc" != 124 ]] && ! printf '%s' "$detail" | grep -Eiq "$_ovf_re"; then
    return "$rc"
  fi
  if command -v "$COLAB_ACCOUNT_CLI" >/dev/null 2>&1; then
    timeout 30 "$COLAB_ACCOUNT_CLI" list --usage </dev/null >/dev/null || true
  fi
  pool_json=$(timeout 30 "$COLAB_POOL" --colab-command "$COLAB" list --cached --json </dev/null) || return "$rc"
  accounts=$(select_overflow_accounts "$pool_json") || return "$rc"
  while IFS= read -r acct; do
    [[ -n "$acct" ]] || continue
    if run_session_with_timeout 120 new --if-missing --account "$acct" --allow-other-account "${tail_args[@]}"; then
      return 0
    fi
  done <<< "$accounts"
  return "$rc"
}

case "$GPU" in
  H100) tiers=(H100 A100 G4 L4 T4) ;;
  A100) tiers=(A100 G4 L4 T4) ;;
  G4) tiers=(G4 L4 T4) ;;
  L4) tiers=(L4 T4) ;;
  T4) tiers=(T4) ;;
  CPU_HIGHMEM) tiers=(CPU_HIGHMEM CPU) ;;
  CPU) tiers=(CPU) ;;
  *) fail "invalid GPU tier: $GPU" ;;
esac
if [[ -n "$SNIPE_GPUS" ]]; then
  IFS=, read -r -a tiers <<< "$SNIPE_GPUS"
elif [[ "$STRICT_GPU" == 1 ]]; then
  tiers=("$GPU")
fi
(( ${#tiers[@]} )) || fail "no GPU tiers specified"
for tier in "${tiers[@]}"; do
  case "$tier" in H100|A100|G4|L4|T4|CPU_HIGHMEM|CPU) ;; *) fail "invalid GPU tier: $tier" ;; esac
done
if [[ "$USE_POOL" == 1 ]]; then command -v "$COLAB_POOL" >/dev/null || fail "colab-pool not found"
else command -v "$COLAB" >/dev/null || fail "colab not found"; fi

cat > "$TMP_WORK/worker.py" <<'PY'
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import traceback

root = Path(__file__).resolve().parent
runs = root / "runs"
log_path = root / "run.log"
rc_path = root / "run.rc"
baseline_path = root / "_artifact_baseline.json"
checkpoint_exts = {".pth", ".pt", ".safetensors", ".ckpt", ".npz"}
artifact_exts = checkpoint_exts | {".json", ".csv"}


def nonempty_files(folder):
    for path in sorted(folder.rglob("*")):
        if path.is_file() and not path.is_symlink() and path.stat().st_size:
            yield path


def outside_artifacts():
    return {path.relative_to(root).as_posix(): path for path in nonempty_files(root)
            if not path.is_relative_to(runs) and path.suffix.lower() in artifact_exts
            and path != baseline_path}


def signature(path):
    info = path.stat()
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def archive(kind, entries, *, verify=None):
    dest = root.with_name(f"{root.name}_{kind}.tar.gz")
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
    try:
        with tarfile.open(tmp, "w:gz", compresslevel=1) as bundle:
            for path, name in entries:
                bundle.add(path, arcname=name, recursive=False)
                if verify is not None and signature(path) != verify[name]:
                    raise RuntimeError(f"checkpoint changed during sync: {name}")
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def run_entries(*, include_empty=False):
    files = (p for p in sorted(runs.rglob("*")) if p.is_file() and not p.is_symlink()) if include_empty else nonempty_files(runs)
    for path in files:
        rel = path.relative_to(runs).as_posix()
        yield path, "_work/runs/run.log" if rel == "run.log" else rel
    if log_path.is_file() and log_path.stat().st_size:
        yield log_path, "run.log"


def recovery_entries():
    yield from run_entries()
    baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.is_file() else {}
    for rel, path in outside_artifacts().items():
        if baseline.get(rel) != signature(path):
            yield path, "_work/" + rel


def run():
    rc = 1
    try:
        runs.mkdir(parents=True, exist_ok=True)
        baseline = baseline_path.with_suffix(".tmp")
        baseline.write_text(json.dumps({rel: signature(p) for rel, p in outside_artifacts().items()}),
                            encoding="utf-8")
        baseline.replace(baseline_path)
        cfg = json.loads((root / "_runner_config.json").read_text(encoding="utf-8"))
        script, extra, packages = cfg[0], cfg[1], cfg[2]
        setup_cmd = cfg[3] if len(cfg) > 3 else ""
        cache_dir = Path("/content/_cache") if str(root).startswith("/content/") else (root.parent / "_cache")
        cache_dir.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab", buffering=0) as log:
            env = dict(os.environ, COLAB_OUT_DIR=str(runs), COLAB_DATA_DIR=str(root / "data"),
                       COLAB_CACHE_DIR=str(cache_dir), PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(root))
            train_out = root / "train_out"
            if train_out.exists():
                env["COLAB_TRAIN_OUT_DIR"] = str(train_out)
                env["RDS_TRAIN_OUT_DIR"] = str(train_out)
            if packages:
                subprocess.run([sys.executable, "-m", "pip", "install", *packages], cwd=root, env=env,
                               stdout=log, stderr=subprocess.STDOUT, check=True)
            if setup_cmd:
                if os.name == "nt":
                    subprocess.run(setup_cmd, shell=True, cwd=root, env=env,
                                   stdout=log, stderr=subprocess.STDOUT, check=True)
                else:
                    subprocess.run(["bash", "-lc", setup_cmd], cwd=root, env=env,
                                   stdout=log, stderr=subprocess.STDOUT, check=True)
            output_args = [] if any(a == "--out-dir" or a.startswith("--out-dir=") for a in extra) else ["--out-dir", str(runs)]
            rc = subprocess.run([sys.executable, "-u", "-B", str(root / script), *output_args, *extra],
                                cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT, check=False).returncode
    except (OSError, subprocess.SubprocessError, ValueError):
        with log_path.open("a", encoding="utf-8") as log:
            traceback.print_exc(file=log)
    finally:
        archive("salvage", recovery_entries())
        if rc == 0:
            archive("runs_out", run_entries(include_empty=True))
        rc_tmp = rc_path.with_suffix(".rc.tmp")
        rc_tmp.write_text(str(rc), encoding="utf-8")
        rc_tmp.replace(rc_path)


def control(action, offset):
    if action == "snapshot":
        archive("snapshot", recovery_entries())
        return
    if log_path.is_file():
        with log_path.open("rb") as log:
            log.seek(offset)
            chunk = log.read(131072)
            offset = log.tell()
        for line in chunk.decode("utf-8", errors="replace").splitlines():
            print("[worker] " + line)
    if rc_path.is_file():
        print(f"__COLAB_STATE__:{offset}:EXIT:{rc_path.read_text(encoding='utf-8').strip()}")
        return
    pid_path = root / "worker.pid"
    if Path("/proc").is_dir() and pid_path.is_file():
        proc = Path("/proc") / pid_path.read_text(encoding="utf-8").strip() / "stat"
        if not proc.is_file() or ") Z " in proc.read_text(encoding="utf-8"):
            if rc_path.is_file():
                print(f"__COLAB_STATE__:{offset}:EXIT:{rc_path.read_text(encoding='utf-8').strip()}")
            else:
                print(f"__COLAB_STATE__:{offset}:DIED")
            return
    print(f"__COLAB_STATE__:{offset}:RUNNING", flush=True)
    checkpoints = {rel: p for p, rel in recovery_entries() if p.suffix.lower() in checkpoint_exts}
    if checkpoints:
        state = root / "_checkpoint_state"
        signatures = {name: signature(p) for name, p in checkpoints.items()}
        fingerprint = json.dumps(signatures, sort_keys=True)
        if not state.is_file() or state.read_text(encoding="utf-8") != fingerprint:
            archive("checkpoints", ((p, name) for name, p in checkpoints.items()), verify=signatures)
            state.write_text(fingerprint, encoding="utf-8")
        print(f"__COLAB_SYNC__:{state.stat().st_mtime_ns}")


if __name__ == "__main__":
    run()
PY

build_start_script() {
  local bundle_path=$1
  "$PYTHON_BIN" -E -s -X utf8 -B - "$TMP_WORK/worker.py" "$REMOTE" "$SCRIPT_REL" \
    "$SCRIPT_ARGS" "$PIP_PACKAGES" "$SETUP_CMD" "$TRAIN_OUT_REMOTE" "$bundle_path" \
    > "$TMP_WORK/start.py" <<'PY'
import json
from pathlib import Path
import shlex
import sys

worker, remote, script, extra, packages, setup_cmd, train_out_remote, bundle_path = sys.argv[1:]
print(f"remote = {remote!r}")
print(f"bundle_path = {bundle_path!r}")
print(f"train_out_remote = {train_out_remote!r}")
print(f"worker_source = {Path(worker).read_text(encoding='utf-8')!r}")
print(f"config = {json.dumps([script, shlex.split(extra), shlex.split(packages), setup_cmd])!r}")
PY
  cat >> "$TMP_WORK/start.py" <<'PY'
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

root = Path(remote)
root.mkdir(parents=True, exist_ok=True)
with tarfile.open(bundle_path) as bundle:
    bundle.extractall(root, filter="data")
if train_out_remote and Path(train_out_remote).is_dir() and not (root / "train_out").exists():
    try:
        (root / "train_out").symlink_to(Path(train_out_remote), target_is_directory=True)
    except OSError:
        shutil.copytree(train_out_remote, root / "train_out", dirs_exist_ok=True)
worker = root / "_worker_wrapper.py"
worker.write_text(worker_source, encoding="utf-8")
(root / "_runner_config.json").write_text(config, encoding="utf-8")
with (root / "run.log").open("ab") as log:
    proc = subprocess.Popen([sys.executable, "-u", "-B", str(worker)], stdin=subprocess.DEVNULL,
                            stdout=log, stderr=subprocess.STDOUT, cwd=root, start_new_session=True)
(root / "worker.pid").write_text(str(proc.pid), encoding="utf-8")
print(f"Started worker {proc.pid}", flush=True)
PY
}

upload_bundle_resilient() {
  local local_tar=$1 default_remote=$2 bundle_sha=$3
  local runtime_py="$SCRIPT_DIR/colab_runtime.py" out_json resolved="" attempt=1
  if [[ -f "$runtime_py" && "${COLAB_RUNNER_DIRECT_HTTP:-1}" != "0" ]]; then
    local acct_flags=()
    if [[ -n "$TARGET_ACCOUNT" ]]; then acct_flags=(--account "$TARGET_ACCOUNT"); fi
    if out_json=$("$PYTHON_BIN" -E -s -X utf8 -B "$runtime_py" upload --session "$SESSION" "${acct_flags[@]}" \
         --local "$local_tar" --remote "$default_remote" --cache-sha "$bundle_sha" --timeout 45 --retries 3 2>/dev/null); then
      resolved=$("$PYTHON_BIN" -E -s -X utf8 -B -c "import json,sys; d=json.loads(sys.argv[1]); print(d.get('remote_path',''))" "$out_json" 2>/dev/null || true)
      if [[ -n "$resolved" ]]; then
        printf '%s' "$resolved"
        return 0
      fi
    fi
  fi
  for attempt in 1 2 3; do
    if run_session_with_timeout 60 upload "$local_tar" "$default_remote"; then
      printf '%s' "$default_remote"
      return 0
    fi
    if (( attempt < 3 )); then
      printf '[colab_runner] Upload attempt %d failed for %s; retrying...\n' "$attempt" "$SESSION" >&2
      sleep "$((attempt * 3))"
    fi
  done
  local tar_bytes
  tar_bytes=$(wc -c < "$local_tar" 2>/dev/null || echo 99999999)
  if (( tar_bytes <= 2097152 )); then
    printf '[colab_runner] Direct/CLI upload failed; trying inline exec base64 fallback (%d bytes)\n' "$tar_bytes" >&2
    "$PYTHON_BIN" -E -s -X utf8 -B - "$local_tar" "$default_remote" > "$TMP_WORK/upload_b64.py" <<'PY'
import base64, pathlib, sys
src, dst = sys.argv[1], sys.argv[2]
b64 = base64.b64encode(pathlib.Path(src).read_bytes()).decode("ascii")
print(
    f"import base64, pathlib\np = pathlib.Path({dst!r})\n"
    f"p.parent.mkdir(parents=True, exist_ok=True)\n"
    f"p.write_bytes(base64.b64decode({b64!r}))\nprint('UPLOAD_OK', p.stat().st_size)"
)
PY
    if run_session_with_timeout 60 exec --timeout 45 -f "$TMP_WORK/upload_b64.py"; then
      printf '%s' "$default_remote"
      return 0
    fi
  fi
  return 1
}

alloc_start=$SECONDS
if [[ "$ADOPT_SESSION" == 1 ]]; then SESSION_ALLOCATED=1; fi
while [[ "$SESSION_ALLOCATED" == 0 ]]; do
  for tier in "${tiers[@]}"; do
    if alloc_gpu_tier "$tier"; then
      SESSION_ALLOCATED=1
      printf '[colab_runner] Allocated %s on %s\n' "$tier" "$SESSION"
      break
    fi
  done
  [[ "$SESSION_ALLOCATED" == 0 ]] || break
  remaining=$((SNIPE_WAIT - (SECONDS - alloc_start)))
  [[ -n "$SNIPE_GPUS" && "$remaining" -gt 0 ]] || fail "allocation failed for: ${tiers[*]}"
  sleep "$((remaining < SNIPE_INTERVAL ? remaining : SNIPE_INTERVAL))"
  (( SECONDS - alloc_start < SNIPE_WAIT )) || fail "GPU snipe wait expired for: ${tiers[*]}"
done

if [[ -n "$REMOTE_DIR" ]]; then
  cat > "$TMP_WORK/prepare.py" <<PY
from pathlib import Path
Path("$REMOTE").parent.mkdir(parents=True, exist_ok=True)
PY
  if ! run_session_with_timeout 60 exec --timeout 45 -f "$TMP_WORK/prepare.py"; then
    printf '[colab_runner] Pre-launch remote directory prepare failed on %s\n' "$SESSION" >&2
    exit 74
  fi
fi
BUNDLE_SHA=$("$PYTHON_BIN" -E -s -X utf8 -B -c "import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" "$TAR_PATH")
if ! REMOTE_BUNDLE=$(upload_bundle_resilient "$TAR_PATH" "${REMOTE}_bundle.tar.gz" "$BUNDLE_SHA"); then
  printf '[colab_runner] Pre-launch bundle upload failed after retries on %s\n' "$SESSION" >&2
  exit 74
fi
build_start_script "$REMOTE_BUNDLE"
if ! run_session_with_timeout 90 exec --timeout 75 -f "$TMP_WORK/start.py"; then
  printf '[colab_runner] Pre-launch worker start failed on %s\n' "$SESSION" >&2
  exit 74
fi
WORKER_LAUNCHED=1
else
  if [[ "$USE_POOL" == 1 ]]; then command -v "$COLAB_POOL" >/dev/null || fail "colab-pool not found"
  else command -v "$COLAB" >/dev/null || fail "colab not found"; fi
  SESSION_ALLOCATED=1
  WORKER_LAUNCHED=1
  printf '[colab_runner] Reattaching to %s (%s)\n' "$SESSION" "$REMOTE"
fi

offset=0 last_sync="" poll_failures=0 started=$SECONDS
while true; do
  limit=90
  if (( TIMEOUT > 0 )); then
    remaining=$((TIMEOUT - (SECONDS - started)))
    (( remaining > 0 )) || fail "worker timed out after ${TIMEOUT}s"
    if (( remaining < limit )); then limit=$remaining; fi
  fi
  state="" sync=""
  output=$(remote_control "$limit" poll "$offset" 2>&1) || printf '[colab_runner] Poll command failed\n' >&2
  while IFS= read -r line; do
    clean_line=$line
    if [[ "$clean_line" == *$'\x1b'* && ( "$clean_line" == *__COLAB_STATE__:* || "$clean_line" == *__COLAB_SYNC__:* ) ]]; then
      clean_line=$(printf '%s' "$clean_line" | sed $'s/\x1b\\[[0-9;?]*[A-Za-z]//g')
    fi
    case "$clean_line" in
      __COLAB_STATE__:*) IFS=: read -r _ offset state status <<< "$clean_line" ;;
      __COLAB_SYNC__:*) sync=${clean_line#*:} ;;
      "") ;;
      *) printf '%s\n' "$line" ;;
    esac
  done <<< "${output//$'\r'/}"
  case "$state" in
    EXIT) [[ "$status" == 0 ]] || fail "remote worker exited $status"; break ;;
    DIED) fail "remote worker stopped before publishing run.rc" ;;
    RUNNING) poll_failures=0 ;;
    *) poll_failures=$((poll_failures + 1)) ;;
  esac
  if ! (( poll_failures < MAX_POLL_FAILURES )); then
    DETACHED_POLL_LOSS=1
    printf '[colab_runner] worker status unavailable after %d attempts; detaching for --reattach\n' "$poll_failures" >&2
    exit 75
  fi
  if [[ -n "$sync" && "$sync" != "$last_sync" ]]; then
    mkdir -p "$OUT_ABS/_checkpoints"
    if download_resilient "${REMOTE}_checkpoints.tar.gz" "$TMP_WORK/checkpoints.tar.gz" &&
      tar -xzf "$TMP_WORK/checkpoints.tar.gz" -C "$OUT_ABS/_checkpoints"; then
      last_sync=$sync
    else
      printf '[colab_runner] Checkpoint sync failed, will retry\n' >&2
    fi
  fi
  delay=$POLL_SEC
  if (( poll_failures > 0 )); then
    shift_exp=$(( poll_failures > 3 ? 2 : poll_failures - 1 ))
    delay=$(( POLL_SEC << shift_exp ))
    max_delay=$(( POLL_SEC * 4 ))
    if (( max_delay > 180 )); then max_delay=180; fi
    if (( delay > max_delay )); then delay=$max_delay; fi
  fi
  if (( TIMEOUT > 0 )); then
    remaining=$((TIMEOUT - (SECONDS - started)))
    (( remaining > 0 )) || fail "worker timed out after ${TIMEOUT}s"
    if (( remaining < delay )); then delay=$remaining; fi
  fi
  sleep "$delay"
done

if download_resilient "${REMOTE}_runs_out.tar.gz" "$TMP_WORK/runs_out.tar.gz" &&
   [[ -s "$TMP_WORK/runs_out.tar.gz" ]] &&
   tar -xzf "$TMP_WORK/runs_out.tar.gz" -C "$OUT_ABS"; then
  RESULTS_FETCHED=1
else
  printf '[colab_runner] Final archive download or extract failed for %s; attempting salvage\n' "$SESSION" >&2
  if salvage_before_stop; then
    exit 1
  fi
  AWAITING_RECOVERY=1
  exit 76
fi
