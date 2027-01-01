"""Contract tests for RDS v8 Invariants I4 (Authority/Handoff v2) & I5 (Harness/MCP/Plugin).

Covers:
1. Handoff v2 `pack` & `verify` (`CLEAN=0`, `WARN_DRIFT=1`, `BLOCKING_DRIFT=2` on HEAD/dirty/PR/dead-PID drift).
2. 5-primitive `HarnessAdapter` (`pi` + Codex first-class, official-only exclusion of `agy-cli/gemini-*`,
   `AcpStdioAdapter`, `~/.rds/harnesses.json` `shell=False` / env-var auth / unsandboxed guard).
3. Slim 4-tool (`<=1,280B` schema each) + full 17-tool MCP server contract.
4. `SessionStart` 1-shot `rds memory wake` (`<=500` tok) + `{}` unchanged `PreInvocation`.
5. Declarative `plugins/rds/` contract validation (strictly whitelisted `plugin.json`, root `hooks.json`,
   zero `PreToolUse`, `rules/AGENTS.md <= 2,500B`, 5 core skills + 13 `disable-model-invocation: true` commands).
"""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
LOCAL_PATH_RE = re.compile(r"[A-Za-z]:[/\\](?:Users|Myfile|ALL IN AI)")
ALLOWED_PLUGIN_KEYS = {
    "name", "displayName", "version", "description", "logo",
    "suggestedPrompts", "author", "homepage", "repository", "disabled",
}
REQUIRED_HARNESS_PRIMITIVES = ("probe", "spawn", "resume", "stream_events", "quota")
SLIM_MCP_TOOLS = {"swarm_lifecycle", "swarm_dispatch", "swarm_inspect", "swarm_control"}


def validate_custom_harnesses_registry(cfg: dict[str, Any]) -> list[str]:
    """Validate `~/.rds/harnesses.json` (`rds.harnesses.v1`) security guardrails."""
    errs: list[str] = []
    if cfg.get("schema") != "rds.harnesses.v1":
        errs.append("invalid schema")
    harnesses = cfg.get("harnesses")
    if not isinstance(harnesses, dict):
        return [*errs, "harnesses must be a dict"]
    for name, spec in harnesses.items():
        if not isinstance(spec, dict):
            errs.append(f"{name}: spec must be dict")
            continue
        proto = spec.get("protocol")
        if proto not in {"acp", "cli-jsonl", "openai-compat"}:
            errs.append(f"{name}: unsupported protocol {proto!r}")
        if proto in {"acp", "cli-jsonl"}:
            cmd = spec.get("command")
            if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
                errs.append(f"{name}: command must be non-empty argv list (shell=False)")
        if spec.get("shell") is True:
            errs.append(f"{name}: shell=True is forbidden")
        # Plaintext secrets forbidden; only env-var names allowed
        for bad_secret_key in ("api_key", "token", "secret", "password", "auth_token"):
            if bad_secret_key in spec:
                errs.append(f"{name}: plaintext secret field {bad_secret_key!r} forbidden; use auth_env/api_key_env")
        for env_key in ("auth_env",):
            if env_key in spec and (not isinstance(spec[env_key], list) or not all(re.fullmatch(r"[A-Z][A-Z0-9_]*", v) for v in spec[env_key])):
                errs.append(f"{name}: {env_key} must list uppercase env var names")
        if "api_key_env" in spec and spec["api_key_env"] is not None:
            if not re.fullmatch(r"[A-Z][A-Z0-9_]*", str(spec["api_key_env"])):
                errs.append(f"{name}: api_key_env must be uppercase env var name")
        if proto == "cli-jsonl" and spec.get("sandboxed_readonly") is None:
            errs.append(f"{name}: sandboxed_readonly must be declared explicitly")
    return errs


def validate_agy_plugin_bundle(plugin_dir: Path) -> list[str]:
    """Offline validator matching AGY `--strict` declarative plugin contract."""
    errs: list[str] = []
    pjson = plugin_dir / "plugin.json"
    if not pjson.is_file():
        return ["missing plugins/rds/plugin.json"]
    manifest = json.loads(pjson.read_text(encoding="utf-8"))
    unknown = sorted(set(manifest.keys()) - ALLOWED_PLUGIN_KEYS)
    if unknown:
        errs.append(f"plugin.json unknown keys: {unknown}")
    if len(manifest.get("suggestedPrompts") or []) > 3:
        errs.append("plugin.json suggestedPrompts exceeds 3")
    logo = manifest.get("logo")
    if logo and not (plugin_dir / str(logo)).is_file():
        errs.append(f"plugin.json logo missing: {logo}")

    hjson = plugin_dir / "hooks.json"
    if not hjson.is_file():
        errs.append("missing root plugins/rds/hooks.json")
    else:
        raw_hooks = hjson.read_text(encoding="utf-8")
        if LOCAL_PATH_RE.search(raw_hooks):
            errs.append("hooks.json leaks local machine path")
        hooks = json.loads(raw_hooks)
        for group_name, events in hooks.items():
            if not isinstance(events, dict):
                continue
            for ev_name, entries in events.items():
                if ev_name not in {"SessionStart", "PreInvocation"}:
                    errs.append(f"hooks.json group {group_name} defines disallowed event {ev_name}")
                for entry in entries if isinstance(entries, list) else []:
                    if int(entry.get("timeout", 0)) > 10:
                        errs.append(f"hooks.json {group_name}.{ev_name} timeout > 10s")

    rules_md = plugin_dir / "rules" / "AGENTS.md"
    if not rules_md.is_file():
        errs.append("missing plugins/rds/rules/AGENTS.md")
    else:
        raw_rules = rules_md.read_text(encoding="utf-8")
        if raw_rules.startswith("---"):
            errs.append("plugins/rds/rules/AGENTS.md must not have YAML frontmatter")
        if len(raw_rules.encode("utf-8")) > 2_500:
            errs.append(f"plugins/rds/rules/AGENTS.md exceeds 2,500B ({len(raw_rules.encode('utf-8'))}B)")

    skills_dir = plugin_dir / "skills"
    if not skills_dir.is_dir():
        errs.append("missing plugins/rds/skills/")
    else:
        cmd_count = 0
        core_count = 0
        for sm in sorted(skills_dir.glob("*/SKILL.md")):
            txt = sm.read_text(encoding="utf-8")
            if "disable-model-invocation: true" in txt:
                cmd_count += 1
            else:
                core_count += 1
        if core_count != 5:
            errs.append(f"expected 5 core skills in plugin, got {core_count}")
        if cmd_count != 13:
            errs.append(f"expected 13 command skills in plugin, got {cmd_count}")

    mcp_json = plugin_dir / "mcp_config.json"
    if mcp_json.is_file():
        mcp = json.loads(mcp_json.read_text(encoding="utf-8"))
        for srv, cfg in (mcp.get("mcpServers") or {}).items():
            if cfg.get("eager") is True:
                errs.append(f"mcp_config.json server {srv} must stay lazy (not eager:true)")
            if cfg.get("variables"):
                errs.append(f"mcp_config.json server {srv} must declare zero secret variables")
    return errs


def test_custom_harness_registry_security_guards() -> None:
    good = {
        "schema": "rds.harnesses.v1",
        "harnesses": {
            "my-acp": {
                "protocol": "acp",
                "command": ["my-agent", "acp", "--stdio"],
                "sandboxed_readonly": True,
                "auth_env": ["MY_AGENT_KEY"],
            },
            "local-vllm": {
                "protocol": "openai-compat",
                "base_url": "http://127.0.0.1:8000/v1",
                "api_key_env": "LOCAL_VLLM_KEY",
            },
        },
    }
    assert validate_custom_harnesses_registry(good) == []

    bad = {
        "schema": "rds.harnesses.v1",
        "harnesses": {
            "shell-bad": {
                "protocol": "cli-jsonl",
                "command": "bash -c bad",
                "shell": True,
                "api_key": "sk-plaintext-leak",
                "auth_env": ["bad_lower"],
            }
        },
    }
    errs = validate_custom_harnesses_registry(bad)
    assert any("argv list" in e for e in errs)
    assert any("shell=True" in e for e in errs)
    assert any("plaintext secret" in e for e in errs)
    assert any("uppercase env var" in e for e in errs)
    assert any("sandboxed_readonly" in e for e in errs)


def test_live_handoff_v2_pack_and_verify_drift_codes(tmp_path: Path) -> None:
    pop = importlib.import_module("rds.solve.program_ops")
    for fn in ("pack_handoff", "verify_handoff"):
        assert hasattr(pop, fn), f"rds.solve.program_ops missing {fn}"

    repo = tmp_path / "ho_repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    tracked = repo / "main.py"
    tracked.write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "main.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    # Pack clean snapshot
    packed = pop.pack_handoff(
        repo,
        verified_facts=[{"claim": "Baseline x=1 verified", "pointer": "main.py#L1"}],
        exact_next_step="Verify x=2 transition",
    )
    snap_path = repo / ".rds" / "handoff" / "latest.json"
    assert snap_path.is_file()
    assert packed["schema"] == "rds.handoff.v2"

    # CLEAN -> exit_code 0
    v_clean = pop.verify_handoff(snap_path, root=repo)
    assert v_clean["exit_code"] == 0, v_clean

    # Untracked file -> WARN_DRIFT (1)
    (repo / "scratch_note.txt").write_text("note\n", encoding="utf-8")
    v_warn = pop.verify_handoff(snap_path, root=repo)
    assert v_warn["exit_code"] == 1, v_warn

    # Modified tracked file or new HEAD commit -> BLOCKING_DRIFT (2)
    tracked.write_text("x = 2\n", encoding="utf-8")
    v_dirty = pop.verify_handoff(snap_path, root=repo)
    assert v_dirty["exit_code"] == 2, v_dirty
    subprocess.run(["git", "-C", str(repo), "add", "main.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "diverge"], check=True)
    v_head = pop.verify_handoff(snap_path, root=repo)
    assert v_head["exit_code"] == 2, v_head

    # Dead PID without expected artifact -> BLOCKING_DRIFT (2)
    snap_data = json.loads(snap_path.read_text(encoding="utf-8"))
    snap_data["live_snapshot"]["active_jobs"] = [
        {"kind": "local_pid", "id": "dead_1", "pid": 999999999, "status": "RUNNING", "expected_artifact": "missing.json"}
    ]
    dead_snap = tmp_path / "dead_snap.json"
    dead_snap.write_text(json.dumps(snap_data), encoding="utf-8")
    v_dead = pop.verify_handoff(dead_snap, root=repo)
    assert v_dead["exit_code"] == 2, v_dead


def test_live_harness_adapter_acp_official_only_and_slim_mcp() -> None:
    harness = importlib.import_module("rds.compute.harness")
    swarm_iface = importlib.import_module("rds.compute.swarm_iface")

    # 1. 5-primitive protocol & AcpStdioAdapter present
    assert hasattr(harness, "HarnessAdapter")
    assert hasattr(harness, "AcpStdioAdapter")
    for prim in REQUIRED_HARNESS_PRIMITIVES:
        assert hasattr(harness.HarnessAdapter, prim), f"HarnessAdapter missing {prim}"

    # 2. Built-in first-class harnesses include pi & codex; official-only policy excludes agy-cli/gemini-* from pi
    builtin = getattr(harness, "BUILTIN_HARNESSES", None) or getattr(harness, "list_builtin_harnesses", lambda: {})()
    names = set(builtin.keys()) if isinstance(builtin, dict) else set(builtin)
    assert {"pi", "codex"}.issubset(names), f"Missing pi/codex in {names}"
    src = Path(harness.__file__).read_text(encoding="utf-8")
    assert "agy-cli/gemini-" not in src, "Official-only policy: agy-cli/gemini-* must not be routed on pi"

    # 3. Slim 4-tool MCP (<= 1,280B serialized each) + full 17-tool MCP
    assert hasattr(swarm_iface, "SLIM_TOOL_SPECS")
    assert hasattr(swarm_iface, "TOOL_SPECS")
    slim_names = {t["name"] for t in swarm_iface.SLIM_TOOL_SPECS}
    assert slim_names == SLIM_MCP_TOOLS, slim_names
    for tool in swarm_iface.SLIM_TOOL_SPECS:
        raw_b = len(json.dumps(tool, ensure_ascii=False).encode("utf-8"))
        assert raw_b <= 1_280, f"Slim MCP tool {tool['name']} schema {raw_b}B > 1,280B"
    assert len(swarm_iface.TOOL_SPECS) == 17


def test_live_session_start_wake_and_pre_invocation_noop() -> None:
    taste = importlib.import_module("rds.memory.taste")
    router = importlib.import_module("rds.kernel.router")

    # 1. SessionStart 1-shot wake stays <= 1,800 chars (~500 tokens)
    assert hasattr(taste, "build_memory_wake")
    wake = taste.build_memory_wake(ROOT)
    wake_txt = wake if isinstance(wake, str) else str(wake.get("text") or wake.get("message") or "")
    assert len(wake_txt) <= 1_800, f"wake exceeds 1,800 chars: {len(wake_txt)}"

    # 2. PreInvocation returns {} on invocationNum > 0 (preserving 99.1% KV-cache prefix alignment)
    assert hasattr(router, "handle_pre_invocation") or hasattr(router, "build_pre_invocation_hook")
    fn = getattr(router, "handle_pre_invocation", None) or getattr(router, "build_pre_invocation_hook")
    out = fn({"invocationNum": 1, "cwd": str(ROOT), "lastUserInput": "continue"})
    assert out == {} or out == "{}"


def test_live_declarative_agy_plugin_bundle() -> None:
    plugin_dir = ROOT / "plugins" / "rds"
    errs = validate_agy_plugin_bundle(plugin_dir)
    assert errs == [], f"plugins/rds validation errors: {errs}"
    assert os.name in {"nt", "posix"}
