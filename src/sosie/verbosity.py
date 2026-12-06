"""How much of the CLI's own commentary reaches stderr.

Most of what the commands write to stderr is an answer, a verdict or an error. A verbosity flag
must never suppress those - `result` puts the job's own stderr there as data, and `logs` puts its
exit code there as the answer - so this module exists only for the small set that is genuinely
commentary, and the commands keep writing the rest directly.
"""

from __future__ import annotations

import typer

QUIET = "quiet"
NORMAL = "normal"

_level = NORMAL


def set_level(level: str) -> None:
    global _level
    _level = level


def level() -> str:
    return _level


def note(message: str) -> None:
    """Progress the command reports about itself, not something it found."""
    if _level != QUIET:
        typer.echo(message, err=True)
