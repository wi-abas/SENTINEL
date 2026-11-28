"""`--log-file`: one JSON line per tool call, for your own records.

    {"time": "2026-11-28T01:30:00Z", "tool": "write_file", "decision": "allow",
     "ran": true, "error": false, "dry_run": false, "action_hash": "3f9a..."}

Never written: arguments, tool output, Warden's reason, keys. `action_hash` is Warden's
keyed fingerprint of the action: it matches the row in Warden's own audit log
(`sqlite3 warden-audit.db "SELECT * FROM decisions WHERE action_hash = '...'"`), and without
Warden's hash key nobody can work out the arguments from it.

The file is opened for appending with mode 600 (only you can read it).
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from sentinel.gate import Outcome


class RunLog:
    def __init__(self, path: Path, *, dry_run: bool = False) -> None:
        self.path = path
        self.dry_run = dry_run
        # Create it (or check we can append) now, so a bad path fails before any work.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.close(fd)

    def write(self, tool: str, outcome: Outcome) -> None:
        entry = {
            "time": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tool": tool,
            "decision": outcome.decision,
            "ran": outcome.ran,
            "error": outcome.is_error,
            "dry_run": self.dry_run,
            "action_hash": outcome.action_hash,
        }
        with open(self.path, "a", encoding="utf-8") as file:
            file.write(json.dumps(entry) + "\n")
