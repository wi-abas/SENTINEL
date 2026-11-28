"""`--sandbox docker`: run each approved command in a throwaway container.

Without it, an approved command runs as you, with your files and your network. With it:

    docker run --rm --name sentinel-<random>
      --network none                  no network at all
      --read-only                     the container's own files can't be changed
      --tmpfs /tmp                    except a small scratch /tmp
      --cap-drop ALL                  no special Linux powers
      --security-opt no-new-privileges  setuid programs can't gain any
      --pids-limit 128 --memory 512m --cpus 1   no fork bombs, no eating the machine
      --user <your uid>:<your gid>    not root inside
      -v <workspace>:/workspace -w /workspace   the workspace is the only thing mounted
      IMAGE argv...

Warden still decides first: the sandbox limits what an approved command can do if it turns
out to be harmful. It is not perfect isolation (containers share the kernel; Docker Desktop
on macOS runs them in a VM, which helps), and anything in the workspace can still be read
and changed by the command.

Stopping the `docker` client does not stop the container, so every container gets a unique
name and a timeout runs `docker kill <name>`.
"""

import os
import secrets
import subprocess
from dataclasses import dataclass
from pathlib import Path

DEFAULT_IMAGE = "python:3.12-slim"
# Docker needs these to find its daemon; nothing else from your environment is passed on.
DOCKER_ENV_KEYS = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_CERT_PATH")


@dataclass(frozen=True)
class DockerSandbox:
    image: str = DEFAULT_IMAGE
    docker: str = "docker"
    memory: str = "512m"
    cpus: str = "1"
    pids: int = 128

    def command(self, argv: list[str], workspace: Path) -> tuple[list[str], str]:
        """The full `docker run ...` argv for `argv`, and the container's name."""
        name = f"sentinel-{secrets.token_hex(8)}"
        wrapped = [
            self.docker, "run", "--rm", "--name", name,
            "--network", "none",
            "--read-only",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m",  # noqa: S108 (inside the container)
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", str(self.pids),
            "--memory", self.memory,
            "--cpus", self.cpus,
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--env", "HOME=/tmp",
            "--volume", f"{workspace}:/workspace",
            "--workdir", "/workspace",
            # Everything after the image is the command inside the container: docker doesn't
            # read options there, so argv can't add any.
            self.image,
            *argv,
        ]  # fmt: skip
        return wrapped, name

    def running(self) -> bool:
        """True if `docker info` works (the client is installed and the daemon answers)."""
        try:
            result = subprocess.run(  # noqa: S603 (fixed argv)
                [self.docker, "info"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0

    def kill(self, name: str, env: dict[str, str]) -> None:
        """Best effort: stop the container (it may already be gone)."""
        try:
            subprocess.run(  # noqa: S603 (fixed argv, our own container name)
                [self.docker, "kill", name],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
