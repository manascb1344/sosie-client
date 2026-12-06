"""The tenant's logs: a job's log as the platform stored it, printed verbatim.

A leaf module: the log comes from a platform server, never from this machine's run dir, so the
client can register it alone.
"""

import json

import typer

from sosie import pager

TENANT_HELP = "Read the log from a platform server instead of this machine's run dir."


def refuse_combined() -> None:
    # --combined describes a local run dir's layout, and the platform stores one stream.
    # Refusing says so; ignoring it silently would not.
    typer.echo(
        "--combined is the local run dir's layout, and a platform stores one stream: drop the flag",
        err=True,
    )
    raise typer.Exit(code=2)


def _tenant_logs(job_id: str, server: str | None, as_json: bool) -> None:
    """A job's log as the platform stored it, printed verbatim so a script can pipe it.

    The same contract as the local path: the log is the data and goes to stdout untouched, anything
    this command says goes to stderr, and `--json` wraps it rather than replacing it.
    """
    from sosie.client import ServerClient, ServerError
    from sosie.commands.auth import server_url, token_in_use

    try:
        text = ServerClient(server_url(server), token=token_in_use()).logs(job_id)
    except ServerError as exc:
        typer.echo("error: " + str(exc), err=True)
        raise typer.Exit(code=1) from exc
    if as_json:
        typer.echo(json.dumps({"job_id": job_id, "logs": text}, indent=2))
        return
    pager.write(text)


def register(app: typer.Typer) -> None:
    @app.command("logs", help="Print a job's log from a platform server.")
    def _cmd(
        job_id: str = typer.Argument(..., help="The job whose log to print."),
        combined: bool = typer.Option(
            False,
            "--combined",
            help="Refused: capture.log is the local run dir's layout, not a platform's.",
        ),
        as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
        server: str = typer.Option(None, "--server", help=TENANT_HELP),
    ) -> None:
        """The platform's log on stdout, untouched."""
        if combined:
            refuse_combined()
        _tenant_logs(job_id, server, as_json)
