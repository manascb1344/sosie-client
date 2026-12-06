"""The CLI shell: the root callback and the entry point.

An app is assembled from command modules, and this module holds the shape they share: one root
callback with the global flags, and the handler that turns a typed error into one sentence.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from types import ModuleType

import typer

from sosie import __version__, verbosity
from sosie.cli_context import SHORT_HELP

HELP = "Submit declared jobs, run them locally, and read the encrypted results back."


def build(modules: Iterable[ModuleType], help_text: str = HELP) -> typer.Typer:
    """The app: one command module each, plus the root callback both apps share."""
    application = typer.Typer(
        name="sosie",
        help=help_text,
        no_args_is_help=True,
        add_completion=True,
        context_settings=SHORT_HELP,
    )
    for module in modules:
        module.register(application)

    @application.callback(invoke_without_command=True)
    def _root(
        version: bool = typer.Option(False, "--version", help="Show the version and exit."),
        quiet: bool = typer.Option(
            False,
            "--quiet",
            help="Drop the CLI's own progress messages, not its answers.",
        ),
    ) -> None:
        # Set on every invocation, so the level cannot leak from one command to the next.
        verbosity.set_level(verbosity.QUIET if quiet else verbosity.NORMAL)
        if version:
            typer.echo("sosie " + __version__)
            raise typer.Exit()

    return application


def main(
    modules: Iterable[ModuleType], errors: tuple[type[Exception], ...], help_text: str = HELP
) -> None:
    """Typed errors are sentences; the traceback is one environment variable away.

    A failure the app knows how to explain should read as a diagnosis, not as a rich traceback
    panel. `SOSIE_TRACEBACK=1` keeps the traceback available for when it is what you want.
    """
    try:
        build(modules, help_text)()
    except errors as exc:
        if os.environ.get("SOSIE_TRACEBACK"):
            raise
        # SystemExit, not typer.Exit: this raise happens OUTSIDE the app's standalone handling, so a
        # click Exit would escape it and Python would print a traceback after the sentence.
        typer.echo("error: " + str(exc), err=True)
        raise SystemExit(1) from None
