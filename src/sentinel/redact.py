"""Keep SENTINEL's own secrets out of what the model and the terminal see.

The API key and the agent token should never be in a tool result. But an approved command
could print them (e.g. `cat ~/.zshrc` without --sandbox), or a file in the workspace could
contain one. Every tool result, and every text SENTINEL prints from the model, goes through
`Redactor` first: each exact secret value becomes `[redacted]`.

This is a last line of defence, not a filter for secrets in general: it only knows the
values it was given, and a changed spelling (base64, split across lines) gets through.
"""

from collections.abc import Iterable

MIN_LENGTH = 8  # shorter values would redact ordinary words


class Redactor:
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        # Longest first, so a secret that contains another is replaced as a whole.
        self.secrets = sorted({s for s in secrets if len(s) >= MIN_LENGTH}, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "[redacted]")
        return text
