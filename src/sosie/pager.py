"""Print long output through a pager, but only when a person is reading it.

stdout stays data: a script pipes it, so paging is a decision about *this* invocation rather than
about the command. The pager engages only when stdout is a terminal, the text is longer than a
screenful, and nothing has said not to - and it never touches stderr, which carries the messages.

It takes the whole text, so a command that streams its output line by line cannot hand it here.
Paging as such does **not** need the whole text - a pager can be fed incrementally through its
stdin - so wiring that path would mean changing this module, not contradicting what paging is.
Until then, every command that has the whole output hands its text to this module.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys

import typer

#: Below this, a pager costs a keypress to save a scroll.
PAGES_AFTER = 40
DISABLE = "SOSIE_NO_PAGER"


def wanted(text: str, *, stream=None) -> bool:
    """Whether this text should be paged. A pure decision, so it can be asserted on its own."""
    if os.environ.get(DISABLE):
        return False
    if text.count("\n") < PAGES_AFTER:
        return False
    out = sys.stdout if stream is None else stream
    return bool(getattr(out, "isatty", bool)())


def command() -> list[str]:
    """`$PAGER` when the reader has one, else `less` with the flags a log needs, else nothing.

    Split with `shlex` rather than on whitespace, so an argument that contains a space survives -
    `$PAGER` is a command line, not a list of words.
    """
    chosen = os.environ.get("PAGER")
    if chosen:
        return shlex.split(chosen)
    if shutil.which("less"):
        return ["less", "-R", "-F", "-X"]
    return []


def write(text: str, *, stream=None) -> None:
    """Print `text`, through the pager when one is wanted and one exists, else straight out.

    Everything a pager can go wrong with is caught here rather than escaping as a traceback: a
    `$PAGER` that cannot be parsed, a command that is not installed, and a pager that starts and
    then dies mid-write. The last of those re-prints the whole text, so a reader can see part of it
    twice - losing it would be worse than repeating it.
    """
    out = sys.stdout if stream is None else stream
    try:
        chosen = command() if wanted(text, stream=out) else []
        if not chosen:
            _print(text, out)
            return
        with subprocess.Popen(chosen, stdin=subprocess.PIPE, text=True) as proc:
            proc.communicate(text)
    except (OSError, ValueError):
        # OSError is a pager that is not installed; ValueError is a `$PAGER` that cannot be parsed,
        # an unbalanced quote among them. Neither is something the reader needs to hear about - the
        # output still has to arrive.
        _print(text, out)


def _print(text: str, out) -> None:
    """Write through the CLI's own echo, so the encoding handling is the one every call site had."""
    typer.echo(text, nl=False, file=out)
