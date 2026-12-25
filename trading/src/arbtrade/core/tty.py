"""Human-in-the-loop confirmation.

Reads from ``/dev/tty``, the physical terminal, not from standard input. A program that
pipes ``yes`` into this process, or an AI driving it, has no terminal, so the prompt
fails closed. Only a person at the keyboard can confirm.
"""
from __future__ import annotations


def confirm_at_keyboard(prompt: str) -> bool:
    try:
        with open("/dev/tty", "r+", encoding="utf-8") as tty:
            tty.write(f"\n{prompt}\nType yes to confirm: ")
            tty.flush()
            return tty.readline().strip().lower() == "yes"
    except OSError:
        return False
