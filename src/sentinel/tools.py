"""The four tools, confined to one workspace folder.

These functions only ever run AFTER Warden said allow (see gate.py). They are still
careful on their own: Warden checks text, it doesn't look at the file system, so path
confinement is done here, independently.

Paths are always relative to the workspace. Refused: absolute paths, `..` parts, and any
symlink anywhere on the way (also inside the workspace: a symlink is the easiest way to
point "inside" at "outside"). The final open uses O_NOFOLLOW as well.

`run_command` is NOT a sandbox: see docs/design/harness.md.
"""

import os
import signal
import stat
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from sentinel.sandbox import DOCKER_ENV_KEYS, DockerSandbox

MAX_READ_BYTES = 256 * 1024
MAX_WRITE_BYTES = 1024 * 1024
MAX_TOTAL_WRITE_BYTES = 50 * 1024 * 1024  # per run, so a loop can't fill the disk
MAX_DIR_ENTRIES = 1000
COMMAND_TIMEOUT = 30.0
MAX_OUTPUT_BYTES = 64 * 1024
# The only environment variables a command gets. Everything else (ANTHROPIC_API_KEY,
# WARDEN_AGENT_TOKEN, cloud credentials...) stays out of the child process.
CHILD_ENV_KEYS = ("PATH", "HOME", "LANG", "TMPDIR")


class ToolError(Exception):
    """A tool refused or failed. The message is shown to the model: no secrets in it."""


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or value == "" or "\x00" in value:
        raise ToolError(f"{name} must be non-empty text")
    return value


class Workspace:
    """One folder the file tools may use, and where commands run."""

    def __init__(
        self,
        root: Path,
        *,
        command_timeout: float = COMMAND_TIMEOUT,
        max_output: int = MAX_OUTPUT_BYTES,
        sandbox: DockerSandbox | None = None,
    ) -> None:
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("the workspace must be a folder")
        self.command_timeout = command_timeout
        self.max_output = max_output
        self.sandbox = sandbox  # None: commands run directly on this machine
        self.bytes_written = 0

    def tools(self) -> dict[str, Callable[..., str]]:
        return {
            "read_file": self.read_file,
            "write_file": self.write_file,
            "list_dir": self.list_dir,
            "run_command": self.run_command,
        }

    # --- paths -------------------------------------------------------------------------

    def _resolve(self, path: object, *, create_parents: bool = False) -> Path:
        """The real path for workspace-relative `path`. The last part may not exist yet.

        Walks the path one part at a time with lstat, so a symlink anywhere is seen
        before it is followed."""
        relative = PurePosixPath(_text(path, "path"))
        if relative.is_absolute() or "\\" in str(relative):
            raise ToolError("path must be relative to the workspace")
        parts = [p for p in relative.parts if p != "."]
        if ".." in parts:
            raise ToolError("path must not contain '..'")
        current = self.root
        for index, part in enumerate(parts):
            current = current / part
            last = index == len(parts) - 1
            try:
                mode = os.lstat(current).st_mode
            except FileNotFoundError:
                if last:
                    break
                if not create_parents:
                    raise ToolError("no such folder in the workspace") from None
                try:
                    current.mkdir()
                except OSError:  # e.g. a name the file system refuses
                    raise ToolError("can't create that folder") from None
                continue
            except OSError:  # name too long, a character the file system refuses, ...
                raise ToolError("that path can't be used") from None
            if stat.S_ISLNK(mode):
                raise ToolError("symlinks are refused")
            if not last and not stat.S_ISDIR(mode):
                raise ToolError("a part of the path is not a folder")
        return current

    # --- tools -------------------------------------------------------------------------

    def read_file(self, path: str) -> str:
        target = self._resolve(path)
        try:
            # O_NONBLOCK: a named pipe would otherwise block the open for ever. It changes
            # nothing for regular files, and anything else is refused right after.
            fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            raise ToolError("no such file in the workspace") from None
        except OSError:
            raise ToolError("can't open that file") from None
        _only_plain_file(fd)
        with os.fdopen(fd, "rb") as file:
            data = file.read(MAX_READ_BYTES + 1)
        if b"\x00" in data:
            raise ToolError("binary file: not shown")
        text = data[:MAX_READ_BYTES].decode("utf-8", errors="replace")
        if len(data) > MAX_READ_BYTES:
            text += f"\n[truncated: only the first {MAX_READ_BYTES} bytes are shown]"
        return text

    def write_file(self, path: str, content: str) -> str:
        if not isinstance(content, str):
            raise ToolError("content must be text")
        data = content.encode("utf-8", errors="strict")
        if len(data) > MAX_WRITE_BYTES:
            raise ToolError(f"content is larger than {MAX_WRITE_BYTES} bytes")
        if self.bytes_written + len(data) > MAX_TOTAL_WRITE_BYTES:
            raise ToolError(f"this run already wrote {self.bytes_written} bytes (limit reached)")
        target = self._resolve(path, create_parents=True)
        # No O_TRUNC: check the file first, then empty it (a hard link must stay untouched).
        flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            fd = os.open(target, flags, 0o644)
        except IsADirectoryError:
            raise ToolError("that path is a folder") from None
        except OSError:
            raise ToolError("can't write that file") from None
        _only_plain_file(fd)
        with os.fdopen(fd, "wb") as file:
            file.truncate(0)
            file.write(data)
        self.bytes_written += len(data)
        return f"wrote {len(data)} bytes"

    def list_dir(self, path: str | None = None) -> str:
        target = self.root if path is None else self._resolve(path)
        try:
            mode = os.lstat(target).st_mode
        except FileNotFoundError:
            raise ToolError("no such folder in the workspace") from None
        if not stat.S_ISDIR(mode):
            raise ToolError("not a folder")
        with os.scandir(target) as entries:
            names = sorted(
                e.name + ("@" if e.is_symlink() else "/" if e.is_dir() else "") for e in entries
            )
        shown = names[:MAX_DIR_ENTRIES]
        if len(names) > MAX_DIR_ENTRIES:
            shown.append(f"[{len(names) - MAX_DIR_ENTRIES} more not shown]")
        return "\n".join(shown) if shown else "(empty folder)"

    def run_command(self, argv: list[str]) -> str:
        if not isinstance(argv, list) or not argv:
            raise ToolError("argv must be a non-empty list of strings")
        args = [_text(a, "every argv item") for a in argv]
        keys = CHILD_ENV_KEYS + (DOCKER_ENV_KEYS if self.sandbox else ())
        env = {k: os.environ[k] for k in keys if k in os.environ}
        container = None
        if self.sandbox is not None:
            args, container = self.sandbox.command(args, self.root)
        try:
            # shell=False: argv goes straight to exec, no shell parses it. The command
            # itself was approved by a human through Warden (see gate.py).
            process = subprocess.Popen(  # noqa: S603
                args,
                cwd=self.root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # own process group, so a timeout kills it all
                shell=False,
            )
        except FileNotFoundError:
            if container is not None:
                raise ToolError(
                    "docker not found: install Docker or run without --sandbox"
                ) from None
            raise ToolError("command not found") from None
        except OSError:
            raise ToolError("can't start that command") from None
        captured = _Capture(process.stdout, self.max_output)
        reader = threading.Thread(target=captured.drain, daemon=True)
        reader.start()
        timed_out = False
        try:
            process.wait(timeout=self.command_timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            if self.sandbox is not None and container is not None:
                self.sandbox.kill(container, env)  # killing the client leaves it running
            _kill_group(process.pid)
            process.wait()
        # Also after a normal exit: nothing the command started in the background may keep
        # running (or keep the output pipe open).
        _kill_group(process.pid)
        reader.join(timeout=5)
        output = bytes(captured.kept).decode("utf-8", errors="replace")
        lines = [f"exit code: {process.returncode}"]
        if timed_out:
            lines.append(f"[killed: no result after {self.command_timeout:g} seconds]")
        if captured.dropped:
            lines.append(f"[output truncated: {captured.dropped} more bytes not shown]")
        return "\n".join(lines) + "\n" + output


def _only_plain_file(fd: int) -> None:
    """Refuse (and close `fd`) unless it is a regular file with exactly one name. A file
    with several names (a hard link) may also live outside the workspace, and lstat can't
    tell which name is the "real" one."""
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise ToolError("not a regular file")
    if info.st_nlink != 1:
        os.close(fd)
        raise ToolError("files with hard links are refused")


class _Capture:
    """Keeps the first `limit` bytes of a stream and reads (and drops) the rest, so the
    child never blocks on a full pipe and memory stays bounded."""

    def __init__(self, stream: Any, limit: int) -> None:
        self.stream = stream
        self.limit = limit
        self.kept = bytearray()
        self.dropped = 0

    def drain(self) -> None:
        with self.stream:
            while chunk := self.stream.read(8192):
                room = self.limit - len(self.kept)
                self.kept += chunk[:room]
                self.dropped += max(0, len(chunk) - room)


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:  # already gone
        pass


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "read_file",
        "description": "Read a text file in the workspace. `path` is relative to the workspace.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "write_file",
        "description": (
            "Create or overwrite a text file in the workspace (missing folders are created). "
            "A human must approve every write, so this may take a while or be refused."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_dir",
        "description": (
            "List a folder in the workspace. Leave out `path` to list the workspace itself. "
            "Folders end with /, symlinks with @."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_command",
        "description": (
            "Run a program in the workspace folder. `argv` is the program and its arguments "
            'as a list, e.g. ["python", "main.py"]. There is no shell: no pipes, '
            "redirects, globs or variables. A human must approve every command. "
            f"Timeout {COMMAND_TIMEOUT:g} s; output is cut at {MAX_OUTPUT_BYTES} bytes."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"argv": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
            "required": ["argv"],
            "additionalProperties": False,
        },
    },
]
