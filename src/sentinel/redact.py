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


def terminal_safe(text: str) -> str:
    """Show control characters as visible escapes before printing model text.

    A file the model reads can make it output escape sequences (ESC [ ...) that move the
    cursor, erase lines or recolour the screen, for example to hide a line or to fake an
    "approved" message next to SENTINEL's real approval prompt. Only newline and tab are
    kept; every other control character (C0, DEL, C1, and the Unicode line/paragraph
    separators and bidi overrides) is printed as `\\xNN` / `\\uNNNN` instead.
    """
    out = []
    for char in text:
        code = ord(char)
        if char in "\n\t":
            out.append(char)
        elif code < 0x20 or 0x7F <= code < 0xA0:
            out.append(f"\\x{code:02x}")
        elif char in _INVISIBLE:
            out.append(f"\\u{code:04x}")
        else:
            out.append(char)
    return "".join(out)


# Characters that reorder or hide text on screen (bidi overrides and isolates, line and
# paragraph separators, zero-width characters).
_INVISIBLE = frozenset("​‌‍‎‏  ‪‫‬‭‮⁦⁧⁨⁩﻿")
