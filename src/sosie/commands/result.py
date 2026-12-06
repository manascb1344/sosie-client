"""Print a job's result: stdout, stderr, the exit code, and the files it declared.

The server stored the result and can serve it, so this is a read rather than a decryption. The
job's own output is the data and goes to stdout, everything this command says goes to stderr, and
`--json` carries the whole body including the base64 of each declared file.
"""

from __future__ import annotations

import base64
import json

import typer

from sosie import pager

TENANT_HELP = "Read the result from a platform server, where the platform stores it."
NO_SERVER = (
    "result needs --server <url>: this machine's own flow keeps its result in the run dir under "
    "~/.sosie/runs, and reads it there with `sosie logs`."
)


def register(app: typer.Typer) -> None:
    @app.command(
        "result",
        help="Print a job's result: stdout, stderr, exit code and the files it declared.",
    )
    def _result(
        job_id: str = typer.Argument(..., help="The job whose result to print."),
        server: str = typer.Option(None, "--server", help=TENANT_HELP),
        as_json: bool = typer.Option(False, "--json", help="The whole result body, as JSON."),
    ) -> None:
        """What the job wrote and what it left behind, from the platform that ran it."""
        from sosie.client import ServerClient, ServerError
        from sosie.commands.auth import server_url, token_in_use

        if not server:
            typer.echo(NO_SERVER, err=True)
            raise typer.Exit(code=2)
        try:
            body = ServerClient(server_url(server), token=token_in_use()).result(job_id)
        except ServerError as exc:
            typer.echo("error: " + str(exc), err=True)
            raise typer.Exit(code=1) from exc

        if as_json:
            typer.echo(json.dumps(body, indent=2, sort_keys=True))
            return
        pager.write(str(body.get("stdout", "")))
        typer.echo(str(body.get("stderr", "")), nl=False, err=True)
        typer.echo("exit " + str(body.get("exit_code", "-")), err=True)
        for name, payload in sorted((body.get("files") or {}).items()):
            try:
                size = str(len(base64.b64decode(payload))) + " bytes"
            except (ValueError, TypeError):
                size = "not decodable base64"
            typer.echo(str(name) + "\t" + size, err=True)
