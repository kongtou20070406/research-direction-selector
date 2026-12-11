"""v7.13.0 tests: read-only Clash/Mihomo per-domain proxy-pool observer & route tracer."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

_TEST_HYP_TMP = tempfile.TemporaryDirectory(prefix="rds_v713_hyp_")
os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = _TEST_HYP_TMP.name
hypothesis = pytest.importorskip("hypothesis")
from hypothesis import configuration as _hc, given, settings, strategies as st  # noqa: E402

_hc.set_hypothesis_home_dir(Path(_TEST_HYP_TMP.name))

ROOT = Path(__file__).resolve().parents[1]
_PROP_SETTINGS = settings(max_examples=50, derandomize=True, database=None, deadline=None)


def _load(rel: str, name: str):
    path = ROOT / rel
    parent = str(path.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


pp = _load("extras/ops/proxy_probe.py", "v713_proxy_probe")
rds_cli = _load("scripts/rds_cli.py", "v713_rds_cli")


def _sample_snapshot(*, colab_delay: int = 120, github_delay: int = 160, claude_leaf: str = "us-node-1") -> dict:
    return {
        "ts": 9999999999.0,
        "controller": "http://127.0.0.1:9097",
        "version": {"meta": True, "version": "v1.19.0"},
        "configs": {"mode": "rule", "mixed-port": 7897},
        "proxies": {
            "GooglePool": {"type": "Selector", "now": "sg-node-1", "all": ["sg-node-1", "jp-node-1"]},
            "AIPool": {"type": "Fallback", "now": "sg-node-2", "all": ["sg-node-2", "us-node-1"]},
            "ClaudePool": {"type": "Fallback", "now": claude_leaf, "all": ["us-node-1", "REJECT"]},
            "CursorPool": {"type": "URLTest", "now": "jp-node-1", "all": ["jp-node-1", "sg-node-2"]},
            "DefaultAuto": {"type": "URLTest", "now": "hk-node-1", "all": ["hk-node-1", "sg-node-1"]},
            "sg-node-1": {"type": "Trojan", "alive": colab_delay > 0, "history": [{"delay": colab_delay}]},
            "sg-node-2": {"type": "Trojan", "alive": True, "history": [{"delay": 85}]},
            "us-node-1": {"type": "Trojan", "alive": True, "history": [{"delay": 220}]},
            "jp-node-1": {"type": "Trojan", "alive": True, "history": [{"delay": 140}]},
            "hk-node-1": {"type": "Trojan", "alive": github_delay > 0, "history": [{"delay": github_delay}]},
            "REJECT": {"type": "Reject"},
            "DIRECT": {"type": "Direct"},
        },
        "rules": [
            {"type": "DomainKeyword", "payload": "anthropic", "proxy": "ClaudePool"},
            {"type": "DomainSuffix", "payload": "cursor.sh", "proxy": "CursorPool"},
            {"type": "DomainSuffix", "payload": "google.com", "proxy": "GooglePool"},
            {"type": "DomainSuffix", "payload": "googleapis.com", "proxy": "GooglePool"},
            {"type": "DomainSuffix", "payload": "openai.com", "proxy": "AIPool"},
            {"type": "DomainSuffix", "payload": "huggingface.co", "proxy": "AIPool"},
            {"type": "Match", "payload": "", "proxy": "DefaultAuto"},
        ],
        "connections": [
            {"metadata": {"host": "colab.research.google.com"}, "rule": "DomainSuffix", "chains": ["sg-node-1", "GooglePool"]},
            {"metadata": {"host": "github.com"}, "rule": "Match", "chains": ["hk-node-1", "DefaultAuto"]},
        ],
    }


def test_rule_mode_traces_colab_separately_from_ipinfo_and_flags_selector_pin():
    rep = pp.build_proxy_report(snapshot=_sample_snapshot(), include_connections=True, allow_network=False)
    assert rep["controller_online"] is True
    assert rep["routes"]["colab"]["group"] == "GooglePool"
    assert rep["routes"]["colab"]["leaf"] == "sg-node-1"
    assert rep["routes"]["ipinfo"]["group"] == "DefaultAuto"
    assert rep["routes"]["ipinfo"]["leaf"] == "hk-node-1"
    assert rep["ipinfo_differs_from_colab"] is True
    assert "ipinfo.io" in rep["ipinfo_warning"]
    assert any("Selector" in n for n in rep["notes"])
    assert any("split-brain" in n for n in rep["notes"])
    assert rep["warnings"] == []
    # Healthy pools stay quiet in PreInvocation hook
    assert pp.brief_proxy_lines(snapshot=_sample_snapshot()) == []
    # Compact Colab hub tag works cleanly
    tag = pp.colab_route_tag(snapshot=_sample_snapshot())
    assert "GooglePool -> sg-node-1" in tag and "120ms" in tag
    # Active connections reversed cleanly from group -> leaf
    assert any(c["host"] == "colab.research.google.com" and c["chain"] == "GooglePool -> sg-node-1" for c in rep["active_connections"])


def test_dead_node_and_reject_pool_trigger_actionable_warnings():
    bad_snap = _sample_snapshot(colab_delay=0, claude_leaf="REJECT")
    rep = pp.build_proxy_report(snapshot=bad_snap, allow_network=False)
    assert any("delay=0ms" in w and "GooglePool" in w for w in rep["warnings"])
    assert any("REJECT" in w and "claude" in w for w in rep["warnings"])
    lines = pp.brief_proxy_lines(snapshot=bad_snap)
    assert len(lines) == 1 and "代理池告警" in lines[0]


def test_discover_controller_reads_yaml_and_never_leaks_secret_to_output(tmp_path, monkeypatch, capsys):
    secret_val = "ULTRA_SECRET_TOKEN_XYZ_998877"
    cfg = tmp_path / "clash-verge.yaml"
    cfg.write_text(f"mode: rule\nexternal-controller: 127.0.0.1:19097\nsecret: '{secret_val}'\n", encoding="utf-8")
    monkeypatch.setenv("RDS_CLASH_CONFIG", str(cfg))
    monkeypatch.delenv("RDS_CLASH_CONTROLLER", raising=False)
    monkeypatch.delenv("RDS_CLASH_SECRET", raising=False)

    ctrl, sec, src = pp.discover_controller(profile={})
    assert ctrl == "http://127.0.0.1:19097"
    assert sec == secret_val
    assert src == str(cfg)

    # CLI output must NEVER contain the controller secret
    assert rds_cli.main(["proxy", "--ai"]) == 0
    out = capsys.readouterr().out
    assert secret_val not in out
    parsed = json.loads(out)
    assert "policy" in parsed and "warnings" in parsed
    assert not (ROOT / ".hypothesis").exists()


@_PROP_SETTINGS
@given(
    sub=st.from_regex(r"[a-z]{2,8}", fullmatch=True),
    cycle_len=st.integers(min_value=2, max_value=5),
)
def test_prop_rule_precedence_and_cycle_safe_resolution(sub: str, cycle_len: int):
    """Invariant: exact DOMAIN precedes DOMAINSUFFIX precedes MATCH; cyclic proxy graphs always terminate."""
    host = f"{sub}.example.org"
    rules = [
        {"type": "Domain", "payload": f"exact.{host}", "proxy": "ExactGrp"},
        {"type": "DomainSuffix", "payload": "example.org", "proxy": "SuffixGrp"},
        {"type": "Match", "payload": "", "proxy": "MatchGrp"},
    ]
    g_exact, _ = pp.match_domain_rule(f"exact.{host}", rules)
    g_suffix, _ = pp.match_domain_rule(host, rules)
    g_other, _ = pp.match_domain_rule(f"{sub}.unrelated.net", rules)
    assert g_exact == "ExactGrp"
    assert g_suffix == "SuffixGrp"
    assert g_other == "MatchGrp"

    # Cyclic group references must terminate without infinite loop
    cyclic = {f"G{i}": {"type": "Selector", "now": f"G{(i + 1) % cycle_len}"} for i in range(cycle_len)}
    chain = pp.resolve_proxy_chain("G0", cyclic)
    assert len(chain) == cycle_len and len(set(chain)) == cycle_len


def test_opt_in_selector_switch_and_heal_enforces_guardrails():
    snap = _sample_snapshot(colab_delay=0)
    # Disabled by default -> refuses switching
    blocked = pp.switch_group_node("jp-node-1", group="GooglePool", profile={}, snapshot=snap, test_delay=False)
    assert blocked["ok"] is False and "disabled" in blocked["error"]

    # Group not in allowlist -> refuses switching
    prof_strict = {"allow_proxy_switch": True, "proxy_switch_groups": ["GooglePool"]}
    wrong_grp = pp.switch_group_node("sg-node-2", group="AIPool", profile=prof_strict, snapshot=snap, test_delay=False)
    assert wrong_grp["ok"] is False and "proxy_switch_groups" in wrong_grp["error"]

    # Dead node refused without --force
    dead_sw = pp.switch_group_node("jp-node-1", group="GooglePool", profile=prof_strict, snapshot=snap, probe_fn=lambda n: 0)
    assert dead_sw["ok"] is False and "failed delay probe" in dead_sw["error"]

    # Heal detects dead current leaf (sg-node-1 -> 0ms), probes candidates, and switches to alive jp-node-1 (140ms)
    puts: list[tuple[str, dict]] = []
    def fake_put(path, payload):
        puts.append((path, payload))
        return True, 204, ""

    delays = {"sg-node-1": 0, "jp-node-1": 140}
    healed = pp.heal_group_node(
        domain="colab.research.google.com",
        profile=prof_strict,
        snapshot=snap,
        probe_fn=lambda n: delays.get(n, 0),
        put_fn=fake_put,
    )
    assert healed["ok"] is True and healed["switched"] is True
    assert healed["previous"] == "sg-node-1" and healed["selected"] == "jp-node-1" and healed["delay_ms"] == 140
    assert puts == [("/proxies/GooglePool", {"name": "jp-node-1"})]

    # When current leaf is alive and force=False, heal does not flap
    puts.clear()
    kept = pp.heal_group_node(
        group="GooglePool",
        profile=prof_strict,
        snapshot=snap,
        probe_fn=lambda n: 95,
        put_fn=fake_put,
    )
    assert kept["ok"] is True and kept["switched"] is False and kept["reason"] == "current_node_alive" and not puts

    # With force=True (e.g. 503/412 congestion on alive node), heal rotates off current node
    rotated = pp.heal_group_node(
        group="GooglePool",
        force=True,
        profile=prof_strict,
        snapshot=snap,
        probe_fn=lambda n: 110,
        put_fn=fake_put,
    )
    assert rotated["ok"] is True and rotated["switched"] is True and rotated["selected"] == "jp-node-1"
