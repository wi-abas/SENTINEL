"""The checkpoint: every tool call goes through `Gate.run`, which asks Warden first.

    frozen = freeze(arguments)       one deep JSON copy: what is checked is what runs
    answer = Warden(tool, frozen)    through warden.client.WardenClient (identity proven)
    answer is exactly allow  →  fn(**frozen)
    anything else            →  the tool does not run

require_approval: the human is told the approval id and the command to approve it, and
SENTINEL re-asks Warden with that id until it says something else or the wait times out.
SENTINEL never approves anything itself.

Never logged: arguments, tool output, keys. Logged: tool name and decision.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import JsonValue
from warden.client import Answer, WardenClient
from warden.models import Decision
from warden.sdk import freeze

from sentinel.tools import ToolError

log = logging.getLogger("sentinel")

APPROVAL_TIMEOUT = 300.0
POLL_SECONDS = 2.0
REMINDER_SECONDS = 60.0  # a line while waiting, so a long wait doesn't look frozen


@dataclass(frozen=True)
class Outcome:
    """What the model is told about one tool call."""

    ran: bool  # True only if the tool function was called
    text: str
    is_error: bool
    # For the run log: Warden's decision ("not_asked" if refused before asking, "error" if
    # the check failed) and Warden's action_hash (a keyed hash; arguments can't be read back).
    decision: str = "not_asked"
    action_hash: str | None = None


def _refused(reason: str, answer: Answer | None = None, decision: str = "not_asked") -> Outcome:
    return Outcome(
        ran=False,
        text=f"Not allowed: {reason}. The tool did not run.",
        is_error=True,
        decision=answer.decision.value if answer else decision,
        action_hash=answer.action_hash if answer else None,
    )


class Gate:
    def __init__(
        self,
        client: WardenClient,
        *,
        approval_timeout: float = APPROVAL_TIMEOUT,
        poll_seconds: float = POLL_SECONDS,
        notify: Callable[[str], None] = print,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        dry_run: bool = False,
        record: Callable[[str, Outcome], None] | None = None,
    ) -> None:
        self.client = client
        self.record = record  # called once per tool call, e.g. RunLog.write
        # Dry run: ask Warden once per call, report its answer, never run anything and
        # never wait for a human.
        self.dry_run = dry_run
        self.approval_timeout = approval_timeout
        self.poll_seconds = poll_seconds
        self.notify = notify
        self.sleep = sleep
        self.clock = clock

    def run(self, tool: str, arguments: object, fn: Callable[..., str]) -> Outcome:
        """Ask Warden about `tool` with `arguments`; call fn(**frozen copy) only on allow."""
        outcome = self._run(tool, arguments, fn)
        if self.record is not None:
            self.record(tool, outcome)
        return outcome

    def _run(self, tool: str, arguments: object, fn: Callable[..., str]) -> Outcome:
        try:
            if not isinstance(arguments, dict):
                return _refused("tool arguments must be an object")
            frozen = freeze(arguments)
            if frozen is None:
                return _refused("tool arguments are not plain JSON values")
            answer = (
                self.client.evaluate(tool, frozen) if self.dry_run else self.decide(tool, frozen)
            )
        except Exception:  # fail closed; the error text could quote arguments
            log.warning("tool=%s decision=deny (the check failed)", tool)
            return _refused("the Warden check failed", decision="error")
        log.info("tool=%s decision=%s", tool, answer.decision.value)
        if self.dry_run:
            return Outcome(
                ran=False,
                text=f"Dry run: Warden said {answer.decision.value} ({answer.reason}). "
                "Nothing was run.",
                is_error=False,
                decision=answer.decision.value,
                action_hash=answer.action_hash,
            )
        if answer.decision is not Decision.ALLOW:  # only an exact allow runs a tool
            return _refused(f"Warden said {answer.decision.value} ({answer.reason})", answer)
        try:
            text, is_error = fn(**frozen), False
        except ToolError as exc:
            text, is_error = f"Error: {exc}", True
        except TypeError:
            text, is_error = "Error: wrong arguments for this tool", True
        except Exception as exc:  # the tool broke; tell the model what kind, not the details
            text, is_error = f"Error: the tool failed ({type(exc).__name__})", True
        return Outcome(True, text, is_error, answer.decision.value, answer.action_hash)

    def decide(self, tool: str, frozen: dict[str, JsonValue]) -> Answer:
        """Warden's final answer for this call, waiting for a human if needed."""
        answer = self.client.evaluate(tool, frozen)
        if answer.decision is not Decision.REQUIRE_APPROVAL:
            return answer
        approval_id = answer.approval_id
        if approval_id is None:
            return Answer(Decision.DENY, "approval needed, but Warden gave no approval id")
        self.notify(
            f"\n⏳ {tool} needs a human to approve it ({answer.reason}).\n"
            f"   Approval id: {approval_id}\n"
            f"   Review the full action and approve it from another terminal:\n"
            f"     WARDEN_ADMIN_KEY=... uv run warden approvals approve {approval_id} "
            f"--warden-url {self.client.url}\n"
            f"   Waiting up to {self.approval_timeout:g} seconds...\n"
        )
        deadline = self.clock() + self.approval_timeout
        remind_at = self.clock() + REMINDER_SECONDS
        while True:
            # The first re-ask is immediate: someone may already have approved.
            answer = self.client.evaluate(tool, frozen, approval_id)
            if not _still_waiting(answer):
                return answer
            left = deadline - self.clock()
            if left <= 0:
                return Answer(Decision.DENY, "timed out waiting for a human to approve")
            if self.clock() >= remind_at:
                self.notify(f"   still waiting for approval {approval_id} ({left:.0f} s left)")
                remind_at += REMINDER_SECONDS
            self.sleep(min(max(self.poll_seconds, answer.retry_after or 0.0), left))


def _still_waiting(answer: Answer) -> bool:
    """Not decided yet: still pending, rate limited, or Warden briefly unreachable (it may be
    restarting; approvals survive restarts). Each is a refusal if the time runs out. A failed
    identity proof is NOT `unreachable`, so it ends the wait at once."""
    return (
        answer.decision is Decision.REQUIRE_APPROVAL
        or answer.retry_after is not None
        or answer.unreachable
    )
