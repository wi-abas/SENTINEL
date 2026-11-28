"""`--sandbox docker`, tested with a fake `docker` program that records what it was asked
to do (no Docker needed). A real-Docker test runs only when a daemon is available."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from sentinel.cli import main
from sentinel.sandbox import DockerSandbox
from sentinel.tools import ToolError, Workspace
from tests.helpers import FakeModel, message, text

FAKE_DOCKER = """#!{python}
import json, os, sys, time
with open({log!r}, "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "env": sorted(os.environ)}}) + "\\n")
if sys.argv[1] == "run":
    command = sys.argv[sys.argv.index({image!r}) + 1:]
    print("ran:", command, flush=True)
    if command == ["sleep"]:
        time.sleep(60)
"""

IMAGE = "test-image:1"


@pytest.fixture
def fake(tmp_path: Path) -> tuple[DockerSandbox, Path]:
    log = tmp_path / "docker-calls.jsonl"
    script = tmp_path / "docker"
    script.write_text(FAKE_DOCKER.format(python=sys.executable, log=str(log), image=IMAGE))
    script.chmod(0o755)
    return DockerSandbox(image=IMAGE, docker=str(script)), log


def calls(log: Path) -> list[dict[str, list[str]]]:
    return [json.loads(line) for line in log.read_text().splitlines()]


def test_the_container_is_locked_down(tmp_path: Path) -> None:
    argv, name = DockerSandbox(image=IMAGE).command(["ls", "-la"], tmp_path)
    assert argv[:5] == ["docker", "run", "--rm", "--name", name]
    flags = " ".join(argv)
    for expected in (
        "--network none",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--pids-limit 128",
        "--memory 512m",
        f"--user {os.getuid()}:{os.getgid()}",
        f"--volume {tmp_path}:/workspace",
        "--workdir /workspace",
    ):
        assert expected in flags
    # The command comes after the image, where docker reads no options.
    assert argv[-3:] == [IMAGE, "ls", "-la"]
    assert "--privileged" not in argv and "--network host" not in flags


def test_container_names_are_unique(tmp_path: Path) -> None:
    sandbox = DockerSandbox()
    assert sandbox.command(["x"], tmp_path)[1] != sandbox.command(["x"], tmp_path)[1]


def test_argv_that_looks_like_docker_options_stays_the_command(tmp_path: Path) -> None:
    argv, _ = DockerSandbox(image=IMAGE).command(["--privileged", "-v", "/:/host"], tmp_path)
    image_at = argv.index(IMAGE)
    assert argv[image_at + 1 :] == ["--privileged", "-v", "/:/host"]
    assert "--privileged" not in argv[:image_at]


def test_command_runs_through_docker(
    fake: tuple[DockerSandbox, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox, log = fake
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-SECRET")
    monkeypatch.setenv("DOCKER_HOST", "unix:///fake.sock")
    ws = Workspace(tmp_path, sandbox=sandbox)
    out = ws.run_command(["python", "main.py"])
    assert out.startswith("exit code: 0\n") and "ran: ['python', 'main.py']" in out
    [call] = calls(log)
    assert call["argv"][0] == "run" and "--network" in call["argv"]
    assert "DOCKER_HOST" in call["env"] and "ANTHROPIC_API_KEY" not in call["env"]


def test_timeout_kills_the_container_by_name(
    fake: tuple[DockerSandbox, Path], tmp_path: Path
) -> None:
    sandbox, log = fake
    ws = Workspace(tmp_path, sandbox=sandbox, command_timeout=0.5)
    out = ws.run_command(["sleep"])
    assert "[killed: no result after 0.5 seconds]" in out
    run, kill = calls(log)
    name = run["argv"][run["argv"].index("--name") + 1]
    assert kill["argv"] == ["kill", name]


def test_missing_docker_is_a_clear_error(tmp_path: Path) -> None:
    ws = Workspace(tmp_path, sandbox=DockerSandbox(docker=str(tmp_path / "no-docker")))
    with pytest.raises(ToolError, match="docker not found"):
        ws.run_command(["ls"])


def test_kill_never_raises(tmp_path: Path) -> None:
    DockerSandbox(docker=str(tmp_path / "no-docker")).kill("sentinel-x", {})


def test_cli_accepts_sandbox_docker(tmp_path: Path) -> None:
    env = {"ANTHROPIC_API_KEY": "k", "WARDEN_AGENT_TOKEN": "t"}
    args = ["x", "--workspace", str(tmp_path), "--sandbox", "docker", "--sandbox-image", IMAGE]
    assert main(args, env=env, create=FakeModel(message(text("done")))) == 0


def _docker_running() -> bool:
    docker = shutil.which("docker")
    if docker is None:
        return False
    info = [docker, "info"]
    result = subprocess.run(info, capture_output=True, timeout=20, check=False)  # noqa: S603
    return result.returncode == 0


@pytest.mark.skipif(not _docker_running(), reason="needs a running Docker daemon")
def test_real_docker_has_no_network_and_sees_only_the_workspace(
    tmp_path: Path,
) -> None:  # pragma: no cover (only where Docker runs)
    (tmp_path / "inside.txt").write_text("inside")
    ws = Workspace(tmp_path, sandbox=DockerSandbox(), command_timeout=120)
    script = (
        "import os, socket\n"
        "print(sorted(os.listdir('.')))\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 53), timeout=3); print('NETWORK')\n"
        "except OSError: print('no network')\n"
    )
    out = ws.run_command(["python", "-c", script])
    assert "['inside.txt']" in out and "no network" in out and "NETWORK" not in out


def test_running_checks_docker_info(fake: tuple[DockerSandbox, Path], tmp_path: Path) -> None:
    sandbox, log = fake
    assert sandbox.running()
    assert calls(log)[0]["argv"] == ["info"]
    assert not DockerSandbox(docker=str(tmp_path / "no-docker")).running()
    failing = tmp_path / "failing-docker"
    failing.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n")
    failing.chmod(0o755)
    assert not DockerSandbox(docker=str(failing)).running()


def test_doctor_reports_docker(fake: tuple[DockerSandbox, Path], tmp_path: Path) -> None:
    from sentinel.doctor import doctor

    sandbox, _ = fake
    lines: list[str] = []
    doctor({}, "http://127.0.0.1:9", tmp_path, sandbox=sandbox, say=lines.append)
    assert any(line.startswith("✓ Docker is running") for line in lines)
    lines.clear()
    missing = DockerSandbox(docker=str(tmp_path / "no-docker"))
    assert doctor({}, "http://127.0.0.1:9", tmp_path, sandbox=missing, say=lines.append) == 1
    assert any("Docker isn't installed or isn't running" in line for line in lines)


def test_cli_doctor_with_sandbox(tmp_path: Path) -> None:
    args = ["--doctor", "--sandbox", "docker", "--workspace", str(tmp_path)]
    assert main(args, env={}) == 1  # no secrets; Docker state doesn't matter here
