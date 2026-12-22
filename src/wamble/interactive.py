import argparse
import asyncio
import signal
import sys
import threading

try:
    import termios  # POSIX only; used to guarantee the terminal is restored.
except ImportError:  # pragma: no cover - Windows
    termios = None

# NOTE: readline is deliberately NOT imported.
#
# On macOS, input()'s line editor is libedit, which puts the terminal into a raw
# mode where a *typed* Ctrl-C (byte 0x03) is read as an ordinary character
# instead of raising SIGINT. Because the prompt runs on a background thread (so
# keepalive can ping while we wait for a command), that input() call then never
# returns on Ctrl-C: the REPL cannot be interrupted and the terminal is left in
# raw mode, the "stuck, can't type anything" hang. Without readline, input()
# uses the kernel's canonical line discipline, where Ctrl-C raises SIGINT
# normally and the terminal is never left raw. The only cost is no in-line
# history/editing, an acceptable trade for a prompt that can always be
# interrupted. Paste still works: bracketed paste is disabled (see
# _set_bracketed_paste) so a Cmd-V arrives as ordinary typed characters.

#: Bracketed-paste wrappers a terminal puts around pasted text; stripped as a
#: safety net in case they reach input() anyway.
_PASTE_MARKERS = ("\x1b[200~", "\x1b[201~")


def _save_terminal():
    """Snapshot the stdin terminal attributes, or None if not applicable."""
    if termios is None or not sys.stdin.isatty():
        return None
    try:
        return termios.tcgetattr(sys.stdin.fileno())
    except Exception:
        return None


def _restore_terminal(saved) -> None:
    """Restore terminal attributes saved by :func:`_save_terminal`.

    A last-resort guarantee that the shell is usable after exit even if some
    library left the terminal in raw/no-echo mode.
    """
    if termios is None or saved is None or not sys.stdin.isatty():
        return
    try:
        termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, saved)
    except Exception:
        pass


def _set_bracketed_paste(enabled: bool) -> None:
    """Enable/disable the terminal's bracketed-paste mode (no-op if not a tty).

    Disabled for the REPL so a paste arrives as plain typed characters; restored
    to on (the normal shell default) when the client exits, so the terminal is
    not left in a modified state.
    """
    if not sys.stdout.isatty():
        return
    try:
        sys.stdout.write("\x1b[?2004h" if enabled else "\x1b[?2004l")
        sys.stdout.flush()
    except Exception:
        pass


from rich.console import Console

from wamble.common import (
    add_connection_args,
    connect,
    connection_kwargs,
    describe_gatt_error,
    find_characteristic,
    is_gatt_refusal,
    print_characteristics_table,
    print_descriptors_table,
    print_gatt_tables,
    print_services_table,
    short_uuid,
    show_value,
    uuid_name,
)
from wamble.gatt import (
    as_handle,
    is_descriptor,
    read_target,
    resolve_target,
    target_label,
    write_chunk_size,
    write_long,
    write_target,
)
from wamble.gatt_shell import SessionLog, parse_payload, read_line, split_command_line


def _not_found_hint(client, token: str) -> str:
    """Explain a miss when *token* is actually a service handle, not a char."""
    handle = as_handle(token)
    if handle is None:
        return ""
    for svc in client.services:
        if getattr(svc, "handle", None) == handle:
            return (
                f" Handle {handle} is service {short_uuid(svc.uuid)}; "
                "read/write take a characteristic handle or UUID."
            )
    return ""


console = Console()


def _print_gatt_error(exc: Exception, action: str) -> None:
    """Print a GATT read, write, or subscribe failure as a plain, calm reason.

    A device declining a request (it wants pairing, or the attribute is locked)
    is shown in muted text, since it is a normal answer. Anything else is a real
    fault and shown in red.
    """
    style = "dim" if is_gatt_refusal(exc) else "red"
    console.print(f"[{style}]Could not {action}: {describe_gatt_error(exc)}[/{style}]")


def _notification_callback(sender, data) -> None:
    """Print a GATT notification/indication. Shared so re-arming reuses it."""
    console.print(f"\n[cyan]Update from {sender.uuid} (handle {sender.handle}):[/cyan]")
    show_value(data)


async def try_reconnect(client, timeout: float, subscriptions: dict) -> bool:
    """Reconnect the client once, re-arming notifications on success.

    Shared by the automatic mid-session recovery and the manual ``reconnect``
    command. Notify subscriptions do not survive a dropped link, so each tracked
    characteristic (keyed by handle -> UUID) is re-resolved against the
    refreshed services and re-subscribed; its handle may change, so it is
    re-keyed. Subscriptions that can no longer be resolved are dropped.
    """
    try:
        await client.connect(timeout=timeout)
    except Exception as exc:
        console.print(f"[red]Reconnect failed: {exc!r}[/red]")
        return False
    if not client.is_connected:
        console.print("[red]Reconnect failed.[/red]")
        return False

    rearmed = 0
    for old_handle, uuid in list(subscriptions.items()):
        subscriptions.pop(old_handle, None)
        ch = find_characteristic(client, uuid)
        if ch is None:
            continue
        try:
            await client.start_notify(ch, _notification_callback)
            subscriptions[ch.handle] = str(ch.uuid)
            rearmed += 1
        except Exception:
            pass
    note = f" {rearmed} subscription(s) re-armed." if rearmed else ""
    console.print(f"[green]Reconnected.[/green]{note}")
    return True


class AsyncPrompt:
    """Read a line via input() on a daemon thread, awaitable from the loop.

    Running input() off the event loop lets the keepalive coroutine run while we
    wait for a command, and keeps readline (history, paste handling) intact. The
    worker is a daemon thread, so a line left unread at exit never blocks it.
    Returns (kind, value): kind is "line", "eof" (Ctrl-D) or "int" (Ctrl-C).
    """

    def __init__(self):
        self._prompt = ""
        self._loop = None
        self._fut = None
        self._go = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while True:
            self._go.wait()
            self._go.clear()
            try:
                result = read_line(self._prompt)
            except EOFError:
                result = ("eof", None)
            except KeyboardInterrupt:
                result = ("int", None)
            except Exception:
                result = ("eof", None)
            self._loop.call_soon_threadsafe(self._deliver, result)

    def _deliver(self, result):
        if self._fut is not None and not self._fut.done():
            self._fut.set_result(result)

    async def readline(self, prompt: str):
        self._loop = asyncio.get_running_loop()
        self._fut = self._loop.create_future()
        self._prompt = prompt
        self._go.set()
        return await self._fut

    def interrupt(self):
        """Resolve a pending readline as an interrupt (for the SIGINT handler).

        Lets Ctrl-C break the REPL loop cleanly on a healthy event loop, instead
        of cancelling the task mid-await (which can hang shutdown while a notify
        stream is firing). Runs on the loop thread, so touching the future is safe.
        """
        if self._fut is not None and not self._fut.done():
            self._fut.set_result(("int", None))


def _first_readable(client):
    """First characteristic with the read property, or None (for keepalive)."""
    for service in client.services:
        for ch in service.characteristics:
            if "read" in ch.properties:
                return ch
    return None


async def _keepalive(client, interval: float, lock: asyncio.Lock) -> None:
    """Keep the link alive during idle input by reading a characteristic.

    Many cheap peripherals drop a central that goes quiet for a second or two;
    the interactive REPL is idle whenever it waits for a command, so without
    this the link dies between commands. A light periodic read is enough to keep
    it up. The lock ensures a keepalive read never overlaps a user command.
    """
    while True:
        await asyncio.sleep(interval)
        if not client.is_connected or lock.locked():
            continue
        ch = _first_readable(client)
        if ch is None:
            continue
        async with lock:
            if not client.is_connected:
                continue
            try:
                await client.read_gatt_char(ch)
            except Exception:
                pass  # a failed ping just means the next command will reconnect


COMMANDS_HELP = (
    "Commands:\n"
    "  services         (list services)\n"
    "  characteristics  (list characteristics)\n"
    "  descriptors      (list descriptors)\n"
    "  read HANDLE_OR_UUID [OFFSET]\n"
    '  write-req HANDLE_OR_UUID HEX_OR_"ASCII"\n'
    '  write-cmd HANDLE_OR_UUID HEX_OR_"ASCII"\n'
    "  notify HANDLE_OR_UUID\n"
    "  indicate HANDLE_OR_UUID\n"
    "  unnotify HANDLE_OR_UUID\n"
    "  profile [FILE] [--whad]  (export the GATT profile, with values)\n"
    "  reconnect        (re-establish a dropped link)\n"
    "  help             (show this list)\n"
    "  quit"
)


def _normalize_parts(parts) -> tuple[list[str], list[bool]]:
    """Accept either bare tokens or ``(token, quoted)`` pairs."""
    if parts and isinstance(parts[0], tuple):
        return [p[0] for p in parts], [bool(p[1]) for p in parts]
    tokens = [str(p) for p in parts]
    return tokens, [False] * len(tokens)


def _slice_offset(value: bytes, offset: int) -> bytes:
    """Return *value* from *offset*, matching a GATT read-blob slice."""
    if offset < 0:
        raise ValueError("offset must be >= 0")
    if offset > len(value):
        raise ValueError("invalid offset")
    return value[offset:]


# A command router: one branch per REPL command. The branching is the point, so
# the complexity cap is relaxed rather than hiding the dispatch behind a table.
async def _dispatch(client, parts, subscriptions, args) -> str | None:  # noqa: C901
    """Run one REPL command.

    Returns ``"break"`` to end the session, ``"error"`` when the command failed
    (GATT error, missing attribute, or invalid syntax), else ``None``. The
    interactive shell keeps going after ``"error"``; ``wamble-batch`` treats it
    as a failed command.

    Always called while holding the command lock, so its GATT operations never
    overlap the keepalive ping.
    """
    parts, quoted = _normalize_parts(parts)
    args._quoted = quoted
    cmd = parts[0].lower()
    if cmd in {"quit", "exit"}:
        return "break"
    if cmd in {"help", "?"}:
        console.print(COMMANDS_HELP)
        return None

    # Manual reconnect: force a fresh link even when still connected.
    if cmd == "reconnect":
        if client.is_connected:
            try:
                await client.disconnect()
            except Exception:
                pass
        console.print("[yellow]Reconnecting...[/yellow]")
        await try_reconnect(client, args.connect_timeout, subscriptions)
        return None

    # The link can drop between commands; reconnect once before using a dead
    # handle rather than failing with "Service Discovery has not been performed".
    if not client.is_connected:
        console.print("[yellow]Device disconnected, reconnecting...[/yellow]")
        if not await try_reconnect(client, args.connect_timeout, subscriptions):
            console.print("[red]Ending session.[/red]")
            return "break"

    if cmd == "services":
        print_services_table(client)
        return None
    if cmd == "characteristics":
        print_characteristics_table(client)
        return None
    if cmd == "descriptors":
        print_descriptors_table(client)
        return None

    if cmd == "read" and len(parts) in {2, 3}:
        target = resolve_target(client, parts[1])
        if target is None:
            console.print(f"[red]Attribute not found.[/red]{_not_found_hint(client, parts[1])}")
            return "error"
        if not is_descriptor(target) and "read" not in target.properties:
            console.print("[red]Not readable.[/red]")
            return "error"
        try:
            offset = int(parts[2], 0) if len(parts) == 3 else 0
            value = bytes(await read_target(client, target))
            value = _slice_offset(value, offset)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            return "error"
        except Exception as exc:
            _print_gatt_error(exc, "read that attribute")
            return "error"
        name = uuid_name(target.uuid)
        label = f" ({name})" if name else ""
        kind = "descriptor" if is_descriptor(target) else "characteristic"
        console.print(f"[cyan]Read {kind} {target.uuid}{label} (handle {target.handle})[/cyan]")
        show_value(value)
        return None

    if cmd in {"write-req", "write-cmd"} and len(parts) == 3:
        quoted_flags = getattr(args, "_quoted", None) or [False] * len(parts)
        target = resolve_target(client, parts[1])
        if target is None:
            console.print(f"[red]Attribute not found.[/red]{_not_found_hint(client, parts[1])}")
            return "error"
        response = cmd == "write-req"
        if not is_descriptor(target):
            required = "write" if response else "write-without-response"
            if required not in target.properties:
                console.print(f"[red]Characteristic lacks {required}.[/red]")
                return "error"
        try:
            payload = parse_payload(
                parts[2], quoted=quoted_flags[2] if len(quoted_flags) > 2 else False
            )
            if is_descriptor(target):
                await write_target(client, target, payload, response=True)
            else:
                chunk = write_chunk_size(client, target, response=response)
                if len(payload) > chunk:
                    await write_long(client, target, payload, response=response)
                else:
                    await write_target(client, target, payload, response=response)
            console.print(f"[green]Sent {len(payload)} byte(s) to {target_label(target)}.[/green]")
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            return "error"
        except Exception as exc:
            _print_gatt_error(exc, "write that attribute")
            return "error"
        return None

    if cmd == "profile":
        from wamble.export import build_tree_with_values, dump_tree, wamble_to_whad

        flags = [p for p in parts[1:] if p.startswith("-")]
        files = [p for p in parts[1:] if not p.startswith("-")]
        if any(flag != "--whad" for flag in flags) or len(files) > 1:
            console.print("[yellow]Usage: profile [FILE] [--whad][/yellow]")
            return "error"
        tree = await build_tree_with_values(client)
        if "--whad" in flags:
            tree = wamble_to_whad(tree)
        text = dump_tree(tree)
        if files:
            try:
                with open(files[0], "w", encoding="utf-8") as handle:
                    handle.write(text + "\n")
            except OSError as exc:
                console.print(f"[red]Could not write profile: {exc}[/red]")
                return "error"
            console.print(f"[green]Profile written to {files[0]}[/green]")
        else:
            print(text)
        return None

    if cmd in {"notify", "indicate", "unnotify"} and len(parts) == 2:
        char = find_characteristic(client, parts[1])
        if char is None:
            console.print(
                f"[red]Characteristic not found.[/red]{_not_found_hint(client, parts[1])}"
            )
            return "error"
        key = char.handle
        if cmd == "unnotify":
            if key not in subscriptions:
                console.print("[yellow]No active subscription for that handle.[/yellow]")
            else:
                await client.stop_notify(char)
                subscriptions.pop(key, None)
                console.print("[green]Subscription stopped.[/green]")
            return None
        acceptable = "notify" if cmd == "notify" else "indicate"
        if acceptable not in char.properties:
            console.print(f"[red]Characteristic lacks {acceptable} property.[/red]")
            return "error"
        if key in subscriptions:
            console.print("[yellow]Already subscribed.[/yellow]")
            return None
        try:
            await client.start_notify(char, _notification_callback)
            subscriptions[key] = str(char.uuid)
            console.print(
                "[green]Subscribed; use unnotify to stop.[/green] "
                "[dim](re-armed automatically after reconnects)[/dim]"
            )
        except Exception as exc:
            _print_gatt_error(exc, f"subscribe to {acceptable}")
            return "error"
        return None

    console.print("[yellow]Invalid command or arguments.[/yellow]")
    return "error"


async def main():  # noqa: C901
    parser = argparse.ArgumentParser(description="Interactive BLE GATT client.")
    parser.add_argument("device")
    add_connection_args(parser)
    parser.add_argument(
        "--keepalive",
        type=float,
        default=2.0,
        metavar="SECONDS",
        help="Ping the device every SECONDS of idle to hold the link (0 = off, default: 2)",
    )
    parser.add_argument(
        "--log",
        metavar="FILE",
        help="Append a transcript of session commands and output to FILE",
    )
    args = parser.parse_args()
    session_log = SessionLog(args.log)
    session_log.attach(console)
    from wamble.common import console as common_console

    if common_console is not console:
        session_log.attach(common_console)

    client = None
    subscriptions = {}  # handle -> characteristic UUID, for re-arming on reconnect
    lock = asyncio.Lock()
    keepalive_task = None
    saved_term = _save_terminal()  # restored on exit so the shell stays usable

    try:
        client = await connect(
            args.device,
            args.scan_timeout,
            args.connect_timeout,
            **connection_kwargs(args),
        )
        if client is None:
            return
        print_gatt_tables(client)
        console.print("\n" + COMMANDS_HELP)
        if args.keepalive > 0:
            console.print(
                f"[dim]Keepalive: pinging every {args.keepalive:g}s to hold the link "
                "(disable with --keepalive 0).[/dim]"
            )

        # Paste arrives as plain keystrokes for the whole REPL (restored on exit).
        _set_bracketed_paste(False)

        prompt = AsyncPrompt()
        # Handle Ctrl-C on the loop so it breaks the REPL cleanly instead of
        # cancelling mid-await (which can hang teardown during a notify stream).
        try:
            asyncio.get_running_loop().add_signal_handler(signal.SIGINT, prompt.interrupt)
        except (NotImplementedError, RuntimeError):
            pass  # not supported on this platform/loop; top-level handler covers it
        if args.keepalive > 0:
            keepalive_task = asyncio.create_task(_keepalive(client, args.keepalive, lock))

        while True:
            kind, line = await prompt.readline("[gatt] ")
            if kind != "line":
                console.print()
                break

            for marker in _PASTE_MARKERS:
                line = line.replace(marker, "")
            try:
                # Quoted tokens stay marked so write-req can accept ASCII
                # payloads such as "text" alongside unquoted hex.
                parts = split_command_line(line)
            except ValueError as exc:
                console.print(f"[yellow]Could not parse input: {exc}[/yellow]")
                continue

            if not parts:
                continue

            session_log.write("[gatt] " + line.strip())
            # Hold the lock for the whole command so keepalive never overlaps it.
            async with lock:
                action = await _dispatch(client, parts, subscriptions, args)
            if action == "break":
                break

    except Exception as exc:
        console.print(f"[red]{type(exc).__name__}: {exc!r}[/red]")
    finally:
        if keepalive_task is not None:
            keepalive_task.cancel()
            try:
                await keepalive_task
            except BaseException:
                pass
        _set_bracketed_paste(True)  # restore the terminal's normal paste mode
        _restore_terminal(saved_term)  # guarantee a usable shell after exit
        # Bound the disconnect so a wedged BLE stack (e.g. mid notify-stream)
        # can't hang exit; disconnecting also drops any notify subscriptions.
        session_log.close()
        if client is not None:
            try:
                if client.is_connected:
                    await asyncio.wait_for(client.disconnect(), timeout=5)
            except Exception:
                pass


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        console.print("\n[yellow]Cancelled.[/yellow]")
