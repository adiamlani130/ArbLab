"""The kill switch.

A file, ``~/.arbtrade/KILL``. While it exists, no order that adds risk can be sent, by
any process. Anything can turn it ON: you (``arb kill on``), the engine when a limit is
breached or a hedge fails, or simply ``touch ~/.arbtrade/KILL``. Turning it OFF needs a
person typing ``yes`` at a real keyboard, so no script, strategy or AI can undo it.

A file is used on purpose: it survives crashes and restarts, it works across several
running processes, and you can see and change it without the software.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from ..core.tty import confirm_at_keyboard


class KillSwitch:
    def __init__(self, path: Path):
        self.path = path

    def is_on(self) -> bool:
        return self.path.exists()

    def reason(self) -> str:
        if not self.path.exists():
            return ""
        try:
            return json.loads(self.path.read_text() or "{}").get("reason", "")
        except ValueError:
            return "(manual)"

    def trip(self, reason: str, by: str = "system") -> None:
        """Turn it on. Idempotent; keeps the first reason."""
        if self.path.exists():
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"reason": reason, "by": by, "at": time.time()}))

    def reset(self, *, confirm=confirm_at_keyboard) -> bool:
        """Turn it off, only with a human confirmation at the keyboard."""
        if not self.path.exists():
            return True
        if not confirm(f"Kill switch is ON ({self.reason() or 'no reason given'}). Allow trading again?"):
            return False
        self.path.unlink(missing_ok=True)
        return True
