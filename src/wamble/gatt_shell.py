"""Helpers for the interactive GATT shell and the batch runner.

Payload parsing, command completion, and optional session logging live here so
:mod:`wamble.interactive` and :mod:`wamble.batch` stay in step. Readline is not
used: on macOS libedit swallows a typed Ctrl-C, which is the hang documented in
:mod:`wamble.interactive`. Tab completion is implemented with a small raw-mode
reader that treats byte ``0x03`` as interrupt and always restores the terminal.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - Windows
    termios = None
    tty = None

SHELL_COMMANDS = (
    "services",
    "characteristics",
    "descriptors",
    "read",
    "write-req",
    "write-cmd",
    "notify",
    "indicate",
    "unnotify",
    "reconnect",
    "profile",
    "help",
    "quit",
    "exit",
)


def looks_like_hex(text: str) -> bool:
    """True when *text* is a non-empty even-length hex payload."""
    if not text or len(text) % 2:
        return False
    try:
        bytes.fromhex(text)
    except ValueError:
        return False
    return True


def parse_payload(token: str, *, quoted: bool = False) -> bytes:
    """Decode a write payload: quoted ASCII, otherwise hex, otherwise ASCII.

    ``write-req 2a00 "text"`` arrives here as ``text`` with *quoted* true, so it
    is encoded as UTF-8 even if those letters could also be read as hex. An
    unquoted even-length hex string stays hex, matching the historical shell.
    """
    if quoted or not looks_like_hex(token):
        return token.encode("utf-8")
    return bytes.fromhex(token)


def split_command_line(line: str) -> list[tuple[str, bool]]:
    """Tokenise a GATT command line, recording whether each token was quoted.

    Comments start at an unquoted ``#``. Raises ``ValueError`` on an unclosed
    quote, matching :func:`shlex.split`.
    """
    tokens: list[tuple[str, bool]] = []
    buf: list[str] = []
    quote = ""
    quoted = False
    i = 0
    text = line.strip()
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == quote:
                quote = ""
            else:
                buf.append(ch)
            i += 1
            continue
        if ch in {'"', "'"}:
            quote = ch
            quoted = True
            i += 1
            continue
        if ch == "#" and not buf and not quoted:
            break
        if ch.isspace():
            if buf or quoted:
                tokens.append(("".join(buf), quoted))
                buf = []
                quoted = False
            i += 1
            continue
        buf.append(ch)
        i += 1
    if quote:
        raise ValueError("No closing quotation")
    if buf or quoted:
        tokens.append(("".join(buf), quoted))
    return tokens


def complete_token(buffer: str, commands: Iterable[str] = SHELL_COMMANDS) -> list[str]:
    """Return command-name completions for the current input *buffer*."""
    stripped = buffer.lstrip()
    if " " in stripped:
        return []
    prefix = stripped.casefold()
    return [cmd for cmd in commands if cmd.startswith(prefix)]


class SessionLog:
    """Optional transcript of shell commands and printed lines."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self._handle = None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Session-scoped handle: opened here, closed by :meth:`close`.
            self._handle = open(self.path, "a", encoding="utf-8")  # noqa: SIM115

    def write(self, text: str) -> None:
        if self._handle is None:
            return
        self._handle.write(text.rstrip("\n") + "\n")
        self._handle.flush()

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None


def _restore_term(fd: int, saved) -> None:
    if termios is None or saved is None:
        return
    try:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
    except Exception:
        pass


def read_line_posix(prompt: str, completer: Callable[[str], list[str]]) -> tuple[str, str | None]:
    """Read one line with Tab completion, without importing readline.

    Returns ``("line", text)``, ``("eof", None)`` or ``("int", None)``.
    """
    if termios is None or tty is None or not sys.stdin.isatty():
        try:
            return "line", input(prompt)
        except EOFError:
            return "eof", None
        except KeyboardInterrupt:
            return "int", None

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    buf: list[str] = []
    sys.stdout.write(prompt)
    sys.stdout.flush()
    try:
        tty.setcbreak(fd)
        while True:
            ch = sys.stdin.read(1)
            if ch == "":
                return "eof", None
            if ch == "\x03":
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "int", None
            if ch == "\x04" and not buf:
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "eof", None
            if ch in {"\n", "\r"}:
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "line", "".join(buf)
            if ch in {"\x7f", "\b"}:
                if buf:
                    buf.pop()
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
                continue
            if ch == "\t":
                matches = completer("".join(buf))
                if len(matches) == 1:
                    filled = matches[0]
                    extra = filled[len("".join(buf).lstrip()) :]
                    buf.extend(extra)
                    sys.stdout.write(extra)
                    sys.stdout.flush()
                elif len(matches) > 1:
                    sys.stdout.write("\n" + "  ".join(matches) + "\n" + prompt + "".join(buf))
                    sys.stdout.flush()
                continue
            if ch.isprintable():
                buf.append(ch)
                sys.stdout.write(ch)
                sys.stdout.flush()
    finally:
        _restore_term(fd, saved)


def read_line(
    prompt: str, completer: Callable[[str], list[str]] | None = None
) -> tuple[str, str | None]:
    """Read a shell line, using the POSIX completer when a TTY is available."""
    completer = completer or complete_token
    if os.name == "nt" or termios is None:
        try:
            return "line", input(prompt)
        except EOFError:
            return "eof", None
        except KeyboardInterrupt:
            return "int", None
    return read_line_posix(prompt, completer)
