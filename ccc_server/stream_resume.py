"""Resume a transcript stream at a line without parsing what came before.

A transcript can reach hundreds of megabytes. Reading it line by line to reach
the client's cursor outlasts the browser's patience: it reconnects, a second
read starts beside the first, and the pile-up starves the whole server.
"""
import socket
import selectors

_CHUNK = 1 << 20


class ClientGone(ConnectionResetError):
    """The reader left before the scan finished."""


def client_gone(conn):
    """True when the peer closed ``conn``; never blocks or consumes input."""
    if conn is None:
        return False
    try:
        # Not select.select(): a busy server has descriptors above FD_SETSIZE.
        with selectors.DefaultSelector() as selector:
            selector.register(conn, selectors.EVENT_READ)
            return bool(selector.select(0)) and not conn.recv(1, socket.MSG_PEEK)
    except (OSError, ValueError):
        return True


def skip_lines(path, count):
    """Return ``(offset, skipped)`` just past the first ``count`` lines.

    Only newline-terminated lines are skipped, so a half-written last line is
    left for the caller. A shorter file reports how many lines it has.
    """
    offset = skipped = 0
    if count <= 0:
        return offset, skipped
    with open(path, "rb") as handle:
        base = 0
        while True:
            chunk = handle.read(_CHUNK)
            if not chunk:
                return offset, skipped
            found = chunk.count(b"\n")
            if skipped + found < count:
                if found:
                    offset = base + chunk.rfind(b"\n") + 1
                    skipped += found
                base += len(chunk)
                continue
            at = -1
            for _ in range(count - skipped):
                at = chunk.find(b"\n", at + 1)
            return base + at + 1, count
