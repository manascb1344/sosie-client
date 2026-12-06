"""The pager engages for a person, never for a pipe.

The load-bearing half is the *not* paging: stdout is data, so a script that pipes it must receive
exactly what the command produced whatever `$PAGER` says. The engagements are asserted with a pager
that leaves the text behind (`tee`), so the bytes can be shown to have arrived *through* it rather
than merely to have left the stream.
"""

from __future__ import annotations

import io
import shlex

from sosie import pager

LONG = "line\n" * (pager.PAGES_AFTER + 5)
SHORT = "line\n"


class Tty(io.StringIO):
    """A stream that looks like a terminal, which is the only thing the decision turns on."""

    def isatty(self) -> bool:
        return True


def test_a_pipe_is_never_paged(monkeypatch) -> None:
    """A StringIO's `isatty()` is False, which is exactly what a pipe looks like."""
    monkeypatch.delenv(pager.DISABLE, raising=False)
    out = io.StringIO()

    pager.write(LONG, stream=out)

    assert out.getvalue() == LONG


def test_a_short_text_is_not_paged_even_on_a_terminal(monkeypatch) -> None:
    monkeypatch.delenv(pager.DISABLE, raising=False)
    out = Tty()

    pager.write(SHORT, stream=out)

    assert out.getvalue() == SHORT


def test_the_switch_turns_it_off_on_a_terminal_too(monkeypatch) -> None:
    monkeypatch.setenv(pager.DISABLE, "1")
    out = Tty()

    pager.write(LONG, stream=out)

    assert out.getvalue() == LONG


def test_a_long_text_on_a_terminal_arrives_through_the_pager(monkeypatch, tmp_path) -> None:
    """A control first - the text is one the pager engages for - then the bytes, at the far side."""
    monkeypatch.delenv(pager.DISABLE, raising=False)
    out = Tty()
    assert pager.wanted(LONG, stream=out)
    landed = tmp_path / "through-the-pager"
    monkeypatch.setenv("PAGER", "tee " + str(landed))

    pager.write(LONG, stream=out)

    assert landed.read_text(encoding="utf-8") == LONG, "the pager received exactly the text"
    assert out.getvalue() == "", "and the stream did not, so the text went through it"


def test_without_a_pager_installed_the_text_still_arrives(monkeypatch) -> None:
    monkeypatch.delenv(pager.DISABLE, raising=False)
    monkeypatch.delenv("PAGER", raising=False)
    monkeypatch.setattr(pager.shutil, "which", lambda name: None)
    out = Tty()

    pager.write(LONG, stream=out)

    assert out.getvalue() == LONG


def test_a_pager_path_with_a_space_survives(monkeypatch, tmp_path) -> None:
    """`$PAGER` is a command line: a path containing a space is one argument, not two."""
    monkeypatch.delenv(pager.DISABLE, raising=False)
    landed = tmp_path / "a directory with spaces"
    landed.mkdir()
    target = landed / "through-the-pager"
    monkeypatch.setenv("PAGER", "tee " + shlex.quote(str(target)))
    out = Tty()

    pager.write(LONG, stream=out)

    assert target.read_text(encoding="utf-8") == LONG


def test_a_pager_that_cannot_be_parsed_still_prints_the_text(monkeypatch) -> None:
    """An unbalanced quote in `$PAGER` must not become a traceback with no output at all.

    `shlex.split` raises `ValueError` on it, and the call that parses has to be inside the guard:
    the CLI's rule is one-line errors, no traceback.
    """
    monkeypatch.delenv(pager.DISABLE, raising=False)
    monkeypatch.setenv("PAGER", 'less "')
    out = Tty()

    pager.write(LONG, stream=out)

    assert out.getvalue() == LONG


def test_a_pager_that_cannot_start_still_prints_the_text(monkeypatch) -> None:
    """`write` must not lose the output to a broken `$PAGER` - the reader loses twice otherwise."""
    monkeypatch.delenv(pager.DISABLE, raising=False)
    monkeypatch.setenv("PAGER", "sosie-no-such-pager-anywhere")
    out = Tty()

    pager.write(LONG, stream=out)

    assert out.getvalue() == LONG
