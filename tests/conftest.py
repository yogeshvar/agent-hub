import subprocess
import sys
import time
from pathlib import Path

import pytest

FAKE = Path(__file__).with_name("fake_agent.py")


def write_config(path: Path, extra: str = "") -> None:
    py = sys.executable
    path.write_text(f"""
[defaults]
max_parallel = 2
preamble = "[{{branch}}] "

[agents.fake]
cmd = ["{py}", "{FAKE}", "{{prompt}}"]

[agents.slow]
cmd = ["{py}", "{FAKE}", "{{prompt}}"]
env = {{ FAKE_SLEEP = "3" }}
max_parallel = 2

[agents.failing]
cmd = ["{py}", "{FAKE}", "{{prompt}}"]
env = {{ FAKE_EXIT = "3" }}

[agents.iso]
cmd = ["{py}", "{FAKE}", "{{prompt}}"]
isolate = "home"

[agents.missing]
cmd = ["definitely-not-a-real-binary-xyz", "{{prompt}}"]
{extra}
""")


@pytest.fixture(autouse=True)
def hub_env(tmp_path, monkeypatch):
    home = tmp_path / "hubhome"
    cfg = tmp_path / "agents.toml"
    write_config(cfg)
    monkeypatch.setenv("HUB_HOME", str(home))
    monkeypatch.setenv("HUB_AGENTS_HOME", str(tmp_path / "agents"))
    monkeypatch.setenv("HUB_CONFIG", str(cfg))
    monkeypatch.setenv("HUB_BACKEND", "subprocess")
    monkeypatch.setenv("HUB_NO_NOTIFY", "1")
    monkeypatch.delenv("FAKE_SLEEP", raising=False)
    monkeypatch.delenv("FAKE_EXIT", raising=False)
    yield tmp_path


@pytest.fixture
def git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    run = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)  # noqa: E731
    run("init", "-q", "-b", "main")
    run("config", "user.email", "test@example.com")
    run("config", "user.name", "Test")
    (repo / "README.md").write_text("hi\n")
    run("add", ".")
    run("commit", "-qm", "init")
    return repo


def wait_final(job_id: str, timeout: float = 20.0) -> dict:
    from hub import jobs

    deadline = time.time() + timeout
    while time.time() < deadline:
        m = jobs.read(job_id)
        if m["state"] in jobs.FINAL and (jobs.job_dir(job_id) / "exit").exists() or m["state"] in ("cancelled", "lost"):
            return m
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} did not finish: {jobs.read(job_id)}")
