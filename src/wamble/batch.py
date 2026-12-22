"""Run a script of GATT commands against a device, non-interactively.

This is the scriptable counterpart to `wamble-gatt`: instead of typing commands
at the prompt, you put them in a file (or pipe them in) and WAMBLE runs them in
order against one connection, then disconnects. It uses exactly the same commands
as the interactive client, plus a `wait <seconds>` line for holding the
connection open (handy after `notify` to capture a few updates).

```
# blink.txt
services
write-cmd 00010203-0405-0607-0809-0a0b0c0d2b11 3305020000000a...
notify 2a37
wait 5
quit
```

```
wamble-batch "Device" blink.txt
cat blink.txt | wamble-batch "Device" -       # read the script from stdin
```

Lines are tokenised like a shell (quotes work), blank lines are skipped, and
anything after `#` is a comment. ``set NAME value`` stores a variable,
``env NAME`` copies an environment variable, and ``$NAME`` / ``${NAME}`` are
substituted before a command runs.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys

from wamble.common import add_connection_args, connect, connection_kwargs, console
from wamble.gatt_shell import split_command_line
from wamble.interactive import _dispatch

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def substitute(text: str, variables: dict[str, str]) -> str:
    """Replace ``$NAME`` / ``${NAME}`` using *variables*, then the environment."""

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        if name in variables:
            return variables[name]
        return os.environ.get(name, match.group(0))

    return _VAR.sub(_replace, text)


def iter_commands(text: str, variables: dict[str, str] | None = None) -> list[list[str]]:
    """Tokenise script *text* into commands, skipping blanks/comments."""
    variables = variables if variables is not None else {}
    commands = []
    for line in text.splitlines():
        parts = split_command_line(substitute(line, variables))
        if parts:
            commands.append([token for token, _quoted in parts])
    return commands


def parse_wait(parts: list[str]) -> float:
    """Parse a ``wait <seconds>`` command into a positive float."""
    if len(parts) != 2:
        raise ValueError("wait takes one argument: the number of seconds")
    seconds = float(parts[1])
    if seconds <= 0:
        raise ValueError("wait seconds must be positive")
    return seconds


def read_script(path: str) -> str:
    """Read the script from *path*, or from stdin when *path* is ``-``."""
    if path == "-":
        return sys.stdin.read()
    with open(path, encoding="utf-8") as f:
        return f.read()


def _plain_tokens(parts: list) -> list[str]:
    if parts and isinstance(parts[0], tuple):
        return [p[0] for p in parts]
    return [str(p) for p in parts]


async def _run_batch_command(cmd, tokens, parts, variables, client, subscriptions, args) -> str:
    """Run one batch command. Returns ``ok``, ``error``, or ``break``."""
    if cmd == "set":
        if len(tokens) < 3:
            console.print("[red]set takes NAME and a value[/red]")
            return "error"
        variables[tokens[1]] = " ".join(tokens[2:])
        return "ok"
    if cmd == "env":
        if len(tokens) != 2:
            console.print("[red]env takes one variable name[/red]")
            return "error"
        variables[tokens[1]] = os.environ.get(tokens[1], "")
        return "ok"
    if cmd in {"wait", "sleep"}:
        try:
            await asyncio.sleep(parse_wait(tokens))
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            return "error"
        return "ok"
    try:
        action = await _dispatch(client, parts, subscriptions, args)
    except Exception as exc:
        console.print(f"[red]Command failed: {exc}[/red]")
        return "error"
    if action == "break":
        return "break"
    if action == "error":
        return "error"
    return "ok"


async def run_batch(args: argparse.Namespace) -> int:
    """Connect and run each command in the script in order. Returns an exit code."""
    variables: dict[str, str] = {}
    raw_lines = read_script(args.script).splitlines()
    client = await connect(
        args.device,
        args.scan_timeout,
        args.connect_timeout,
        **connection_kwargs(args),
    )
    if client is None:
        return 1

    subscriptions: dict = {}
    failed = False
    delay = float(getattr(args, "delay", 0) or 0)
    stop_on_error = bool(getattr(args, "stop_on_error", False))
    try:
        for line in raw_lines:
            try:
                parts = split_command_line(substitute(line, variables))
            except ValueError as exc:
                console.print(f"[red]Could not parse input: {exc}[/red]")
                failed = True
                if stop_on_error:
                    break
                continue
            if not parts:
                continue
            tokens = _plain_tokens(parts)
            console.print(f"[dim][batch][/dim] {' '.join(tokens)}")
            cmd = tokens[0].lower()
            outcome = await _run_batch_command(
                cmd, tokens, parts, variables, client, subscriptions, args
            )
            if outcome == "error":
                failed = True
                if stop_on_error:
                    break
                continue
            if outcome == "break":
                break
            if delay > 0:
                await asyncio.sleep(delay)
    finally:
        if client.is_connected:
            await client.disconnect()
            console.print("[dim]Disconnected.[/dim]")
    return 1 if failed else 0


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run a script of GATT commands against a device (see wamble-gatt)."
    )
    parser.add_argument("device", help="Device address or name")
    parser.add_argument("script", help="Path to a command script, or - to read from stdin")
    parser.add_argument(
        "--stop-on-error",
        action="store_true",
        help="Stop at the first failed command instead of continuing",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="Seconds to wait between commands (default: 0)",
    )
    add_connection_args(parser)
    args = parser.parse_args()
    if args.delay < 0:
        parser.error("--delay must be >= 0")
    code = await run_batch(args)
    if code:
        sys.exit(code)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        console.print("\n[yellow]Cancelled.[/yellow]")
