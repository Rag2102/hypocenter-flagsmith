"""scripts/git-hooks/pre-commit (make hooks): no secret gets into git, in a file or in a line."""
import shutil
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "scripts" / "git-hooks" / "pre-commit"
pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")


def _repo(tmp_path):
    run = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    run("config", "user.email", "test@example.com")
    run("config", "user.name", "test")
    return run


def _commit_check(tmp_path, name, text):
    run = _repo(tmp_path)
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_text(text)
    run("add", name)
    return subprocess.run(["sh", str(HOOK)], cwd=tmp_path, capture_output=True, text=True)


@pytest.mark.parametrize("name,text", [
    ("connect.env", "FLAGSMITH_URL=https://api.flagsmith.com\n"),
    ("flagsmith/local-credentials.env", "FS_PASSWORD=x\n"),
    ("flagsmith/state.json.cache", "{}"),
    ("app.py", 'KEY = "ser.' + "A" * 24 + '"\n'),
    ("notes.md", "FLAGSMITH_API_KEY=" + "b" * 40 + "\n"),
    ("deploy.sh", "export ANTHROPIC_API_KEY=sk-ant-" + "c" * 30 + "\n"),
])
def test_a_secret_is_refused(tmp_path, name, text):
    r = _commit_check(tmp_path, name, text)
    assert r.returncode == 1 and "pre-commit" in r.stderr
    assert "A" * 24 not in r.stderr and "b" * 40 not in r.stderr          # the key itself isn't echoed back


@pytest.mark.parametrize("name,text", [
    ("services.example.yml", "name: Northwind\n"),
    ("README.md", "Put FLAGSMITH_API_KEY=<your organisation API key> in connect.env\n"),
    ("docs/how.md", 'export FLAGSMITH_API_KEY_localhost_8000="$FLAGSMITH_API_KEY"\n'),
])
def test_ordinary_files_pass(tmp_path, name, text):
    assert _commit_check(tmp_path, name, text).returncode == 0
