"""A missing test dependency must never turn the push gate into a pass."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="POSIX push hook")
@pytest.mark.parametrize("python_state", ["absent", "no_pytest", "fails", "passes"])
def test_push_gate_requires_pytest_and_a_passing_run(tmp_path, python_state):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    source = Path(__file__).resolve().parents[1] / "scripts" / "pre-push.sh"
    shutil.copyfile(source, scripts / "pre-push.sh")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_perf_budget.py").touch()
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for command in ("dirname", "git", "grep"):
        (binaries / command).symlink_to(shutil.which(command))
    if python_state != "absent":
        python = binaries / "python3"
        python.write_text(
            "#!/bin/bash\n"
            'if [ "$1" = "-c" ]; then exit '
            + ("1" if python_state == "no_pytest" else "0")
            + '; fi\n'
            '[ "$1" = "-m" ] && [ "$2" = "pytest" ] || exit 0\n'
            'printf "%s\\n" "$*" > "$GATE_CALL"\n'
            + ("exit 1\n" if python_state == "fails" else "exit 0\n")
        )
        python.chmod(0o755)
    marker = tmp_path / "gate-call"
    env = dict(os.environ, PATH=str(binaries), GATE_CALL=str(marker))
    result = subprocess.run(
        [shutil.which("bash"), str(scripts / "pre-push.sh")],
        input="", capture_output=True, text=True, env=env, timeout=10,
    )
    assert (result.returncode == 0) == (python_state == "passes"), result.stderr
    if python_state in {"absent", "no_pytest"}:
        assert "push blocked" in result.stderr
        assert not marker.exists()
    else:
        assert "-m pytest" in marker.read_text()


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="POSIX push hook")
def test_push_gate_checks_the_plugin_bundle_in_the_pushed_commit(tmp_path):
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "scripts").mkdir()
    for name in ("pre-push.sh", "build-plugin.py"):
        shutil.copyfile(root / "scripts" / name, tmp_path / "scripts" / name)
    (tmp_path / "scripts" / "check-private-terms.py").touch()
    (tmp_path / "pyproject.toml").write_text('version = "1.0.0"\n')
    skill = tmp_path / "skills" / "demo.md"
    skill.parent.mkdir()
    skill.write_text("one\n")

    # Drop inherited GIT_* so the fixture commands stay in tmp_path.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def run(*cmd, **kw):
        return subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True,
                              text=True, timeout=30, **kw)

    def commit():
        run("git", "add", ".", check=True)
        run("git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "core.hooksPath=/dev/null", "commit", "-qm", "x", check=True)
        return run("git", "rev-parse", "HEAD", check=True).stdout.strip()

    def push(sha):
        return run("bash", "scripts/pre-push.sh",
                   input=f"refs/heads/main {sha} refs/heads/main {'0' * 40}\n")

    run("git", "init", "-q", check=True)
    run("python3", "scripts/build-plugin.py", check=True)
    fresh = commit()
    skill.write_text("two\n")
    # Uncommitted skill edits belong to someone else and must not block.
    result = push(fresh)
    assert result.returncode == 0, result.stdout + result.stderr

    result = push(commit())
    assert result.returncode == 1
    assert "plugin/ does not match skills/" in result.stdout


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="POSIX push hook")
@pytest.mark.parametrize("path, text, blocked", [
    ("ccc_server/addons.py", ("token-optimizer", "@x"), False),
    ("tests/test_addons.py", ("alexgreensh-", "token-optimizer"), False),
    ("server.py", ("token-optimizer", "@x"), True),
    ("static/addons.js", ("alexgreensh-", "token-optimizer"), True),
    ("other/ccc_server/addons.py", ("token-optimizer", "@x"), True),
    ("ccc_server/addons.py", ("total-", "recall/state"), True),
])
def test_only_the_addons_catalog_may_name_the_token_optimizer_plugin(tmp_path, path, text, blocked):
    # Text comes in halves so this file doesn't trip the check itself.
    source = Path(__file__).resolve().parents[1] / "scripts" / "pre-push.sh"
    (tmp_path / "scripts").mkdir()
    shutil.copyfile(source, tmp_path / "scripts" / "pre-push.sh")
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join(text) + "\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    for args in (["init", "-q"], ["add", "."]):
        subprocess.run(["git", *args], cwd=tmp_path, env=env, check=True, timeout=30)
    result = subprocess.run(["bash", "scripts/pre-push.sh"], cwd=tmp_path, env=env, input="",
                            capture_output=True, text=True, timeout=30)
    assert ("reintroduced" in result.stdout + result.stderr) == blocked
