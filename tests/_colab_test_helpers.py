"""Shared mock-pool & bash helpers for Colab hub & runner tests."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from textwrap import dedent


def _bash_command():
    if os.name != "nt":
        bash = shutil.which("bash")
        return [bash] if bash else None
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        if env in os.environ:
            bash = Path(os.environ[env]) / "Git/bin/bash.exe"
            if bash.is_file():
                return [str(bash)]
    bash = shutil.which("bash")
    if bash and "windowsapps" not in bash.lower():
        return [bash]
    wsl = shutil.which("wsl.exe")
    if wsl:
        cmd = [wsl, "--exec", "bash"]
        try:
            probe = subprocess.run([*cmd, "-c", "command -v python3 && command -v timeout"], capture_output=True, check=False, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if probe.returncode == 0:
            return cmd
    return None


def _write(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dedent(source).lstrip("\n"), encoding="utf-8", newline="\n")
    return path


def make_colab_hub_view():
    """Dict-like proxy forwarding reads/writes/monkeypatches to extras.ops.colab.{cli,jobs,plan,state,runtime}."""
    from extras.ops.colab import cli, jobs, plan, runtime, state

    mods = (state, plan, jobs, cli, runtime)

    class _HubView:
        def _owners(self, key: str):
            return [m for m in mods if hasattr(m, key)]

        def __getitem__(self, key: str):
            owners = self._owners(key)
            if not owners:
                raise KeyError(key)
            return getattr(owners[0], key)

        def __setitem__(self, key: str, value) -> None:
            owners = self._owners(key)
            if not owners:
                setattr(state, key, value)
                return
            setattr(owners[0], key, value)

        def __delitem__(self, key: str) -> None:
            owners = self._owners(key)
            if not owners:
                raise KeyError(key)
            for m in owners:
                delattr(m, key)

        def __contains__(self, key: object) -> bool:
            return isinstance(key, str) and bool(self._owners(key))

        def get(self, key: str, default=None):
            return self[key] if key in self else default

    return _HubView()


def _mock_pool(repo: Path) -> Path:
    shim = _write(repo / "shim" / "colab-pool.sh", """
        #!/usr/bin/env bash
        exec "$PYTHON_BIN" "$MOCK_POOL" "$@"
        """)
    shim.chmod(0o755)
    _write(shim.with_name("pool.py"), """
        from pathlib import Path
        import shutil
        import subprocess
        import sys

        base = Path(__file__).resolve().parents[1]
        content, events = base / "remote_content", base / "events.log"
        args = sys.argv[1:]
        if args[:1] == ["--colab-command"]:
            args = args[2:]
        action, session, *extra = args

        def log(event):
            with events.open("a", encoding="utf-8") as out:
                out.write(event + "\\n")

        if action == "new":
            log("new")
            content.mkdir(exist_ok=True)
        elif action == "upload":
            source, remote = extra
            log("upload:" + Path(remote).name)
            shutil.copyfile(source, content / Path(remote).name)
        elif action == "exec":
            log("exec")
            source = Path(extra[extra.index("-f") + 1]).read_text(encoding="utf-8")
            source = source.replace("/content", content.as_posix())
            sys.exit(subprocess.run([sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", source]).returncode)
        elif action == "download":
            remote, dest = extra
            assert "stop" not in events.read_text(encoding="utf-8").splitlines()
            path = content / Path(remote).name
            log("download:" + path.name)
            if not path.is_file():
                sys.exit(1)
            shutil.copyfile(path, dest)
        elif action == "stop":
            log("stop")
            shutil.rmtree(content)
        else:
            raise SystemExit(f"unexpected mock pool command: {args}")
        """)
    return shim
