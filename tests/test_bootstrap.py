"""bootstrap.py links skills into existing agent folders and never replaces a folder already there."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bootstrap", ROOT / "scripts" / "bootstrap.py")
boot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boot)


def test_plan_and_apply_without_magpie(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    for name in ("alpha", "beta"):
        (repo / "skills" / name).mkdir(parents=True)
        (repo / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")
    (repo / ".git" / "hooks").mkdir(parents=True)
    home = tmp_path / "home"
    (home / ".claude" / "skills" / "beta").mkdir(parents=True)          # someone's own beta: must survive
    (home / ".claude" / "skills" / "beta" / "SKILL.md").write_text("mine\n", encoding="utf-8")

    steps = boot.plan(home, repo, magpie=None)
    actions = {(a, l.parent.parent.name, l.name) for a, l, _ in steps}
    assert actions == {("link", ".claude", "alpha"), ("skip-existing", ".claude", "beta")}   # only existing agent dirs

    assert boot.apply(steps, None, repo) == 0
    sync = boot._sync()
    assert sync.link_state(home / ".claude/skills/alpha", repo / "skills/alpha") == "linked"
    assert (home / ".claude/skills/beta/SKILL.md").read_text(encoding="utf-8") == "mine\n"
    assert (repo / ".git/hooks/pre-push").is_file()
    assert {a for a, _, _ in boot.plan(home, repo, magpie=None)} == {"ok", "skip-existing"}   # idempotent


def test_setup_wizard_writes_profile_and_preserves_existing(tmp_path):
    repo = tmp_path / "repo"
    (repo / "skills" / "demo").mkdir(parents=True)
    (repo / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")
    (repo / ".git" / "hooks").mkdir(parents=True)
    home = tmp_path / "home"
    (home / ".claude" / "skills").mkdir(parents=True)
    vault = tmp_path / "notes"
    vault.mkdir()
    ptr = home / ".config" / "rds" / "profile_path"

    res1 = boot.run_setup(
        home=home, repo=repo, preset="standard", vault=vault, worker_model="gpt-worker",
        pointer_path=ptr, non_interactive=True,
    )
    assert res1["ok"] and res1["profile_state"] == "written"
    prof = Path(res1["profile_path"])
    assert prof.is_file() and ptr.read_text(encoding="utf-8").strip() == str(prof)
    data = __import__("json").loads(prof.read_text(encoding="utf-8"))
    assert data["dashboard_format"] == "html"
    assert data["models"]["engineering-worker"] == "gpt-worker"
    assert data["vault"] == vault.resolve().as_posix()

    # Second run must not clobber an existing profile unless forced.
    res2 = boot.run_setup(
        home=home, repo=repo, preset="standard", worker_model="other-model",
        pointer_path=ptr, non_interactive=True,
    )
    assert res2["profile_state"] == "kept"
    data2 = __import__("json").loads(prof.read_text(encoding="utf-8"))
    assert data2["models"]["engineering-worker"] == "gpt-worker"


def test_init_project_standalone_without_vault_and_tool_role(tmp_path):
    standalone = tmp_path / "probe_repo"
    res = boot.init_project(standalone, name="quick_probe", mode="probe", vault=None)
    assert res["ok"] and res["issues"] == [] and res["registry"] is None
    assert (standalone / "NOTEBOOK.md").is_file()
    cfg = __import__("json").loads((standalone / ".agents/brief.json").read_text(encoding="utf-8"))
    assert cfg["mode"] == "probe" and cfg["knowledge"] == []

    vault = tmp_path / "vault"
    tool_repo = tmp_path / "my_tool"
    res_tool = boot.init_project(tool_repo, name="my_tool", mode="program", vault=vault, role="tool")
    assert res_tool["ok"]
    reg = __import__("json").loads((vault / "知识库/_数据/项目.json").read_text(encoding="utf-8"))
    assert reg["my_tool"]["role"] == "tool" and "library" not in reg["my_tool"]
    assert not (vault / "my_tool成果库").exists()
