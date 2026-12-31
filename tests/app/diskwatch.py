"""One audit hook shared by the app tests: audit hooks can't be removed, so
there is one, switched on and off by each test."""

import os
import sys


class DiskWatch:
    """Fails on any temporary file, or any file opened for writing."""

    WRITE = ("w", "a", "x", "+")

    def __init__(self) -> None:
        self.on = False
        self.seen: list[str] = []
        sys.addaudithook(self.hook)

    def hook(self, event, args):
        if not self.on:
            return
        if event in ("tempfile.mkstemp", "tempfile.mkdtemp"):
            self.seen.append(event)
        elif event == "open" and len(args) >= 2:
            mode, flags = args[1], args[2] if len(args) > 2 else 0
            writes = (isinstance(mode, str) and any(c in mode for c in self.WRITE)) or (
                isinstance(flags, int)
                and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)
            )
            if writes:
                self.seen.append(f"open {args[0]!r}")


WATCH = DiskWatch()
