"""Terminal output for the command-line tools: colors, aligned fields, prompts.

Colors are on when stdout is a terminal. NO_COLOR or TERM=dumb turns them off,
FORCE_COLOR turns them on even when the output is piped.
"""

from __future__ import annotations

import os
import re
import shutil
import sys

try:
    import readline  # noqa: F401  (arrow keys and history in input())
except ImportError:  # not on every platform
    readline = None


def _color_enabled() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return sys.stdout.isatty() and os.environ.get("TERM") != "dumb"


COLOR = _color_enabled()
LIVE = COLOR and sys.stdout.isatty()  # a line can be rewritten in place

_CODES = {
    "bold": "1", "dim": "2", "italic": "3", "underline": "4",
    "red": "31", "green": "32", "yellow": "33", "blue": "34", "magenta": "35", "cyan": "36", "grey": "90",
}

# Rank text colors of the site (rankColors in looper.js).
RANK_RGB = {
    "S": "FF9900", "A+": "D94AFF", "A": "D760FF", "B+": "00FF00", "B": "66FF99",
    "C+": "99E6FF", "C": "A5DEFF", "D": "A6A6A6", "I": "A6A6A6",
}

_ESC = re.compile(r"\033\[[0-9;]*[A-Za-z]")


def paint(text: object, *styles: str) -> str:
    """``paint("done", "bold", "green")``. Plain text when colors are off."""
    if not COLOR or not styles:
        return str(text)
    return f"\033[{';'.join(_CODES[s] for s in styles)}m{text}\033[0m"


def rgb(text: object, hex_color: str, bold: bool = False) -> str:
    if not COLOR:
        return str(text)
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (0, 2, 4))
    return f"\033[{'1;' if bold else ''}38;2;{r};{g};{b}m{text}\033[0m"


def rank(r: str) -> str:
    """A rank in its site color."""
    return rgb(r, RANK_RGB[r], bold=True) if r in RANK_RGB else str(r)


def visible_len(text: str) -> int:
    return len(_ESC.sub("", text))


def width() -> int:
    return min(shutil.get_terminal_size((80, 24)).columns, 100)


def rule(title: str = "", color: str = "cyan") -> str:
    """━━ title ━━━━━━━━ across the terminal."""
    head = f"━━ {title} " if title else ""
    return paint(head + "━" * max(width() - len(head), 4), color, "bold")


def field(label: str, value: object, pad: int = 9) -> str:
    """An aligned 'label  value' line, label in grey."""
    return f"  {paint(label.ljust(pad), 'grey')}{value}"


def ok(text: str) -> str:
    return f"{paint('✓', 'green', 'bold')} {text}"


def warn(text: str) -> str:
    return f"{paint('!', 'yellow', 'bold')} {text}"


def fail(text: str) -> str:
    return f"{paint('✗', 'red', 'bold')} {text}"


def status(text: str) -> None:
    """A progress line that the next print() replaces (when the terminal allows it)."""
    if LIVE:
        print(f"\r\033[K{text}", end="", flush=True)


def done(text: str) -> None:
    """Replace the status line with a final one."""
    print(f"\r\033[K{text}" if LIVE else text, flush=True)


def ask(prompt: str) -> str:
    """input() with a colored prompt. Raises EOFError / KeyboardInterrupt like input()."""
    if readline is not None and COLOR:
        prompt = _ESC.sub(lambda m: f"\001{m.group(0)}\002", prompt)  # keep readline's cursor math right
    return input(prompt)
