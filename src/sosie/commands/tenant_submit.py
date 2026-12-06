"""The tenant's submit: compile references-only and post the manifest to a platform.

A leaf module on purpose: nothing here touches a control mirror, a channel or a local store, so the
client can register this command without any operator code.
"""

import json
from typing import Any

import typer

from sosie import verbosity

TENANT_HELP = (
    "Submit to a platform server instead: it compiles references-only, so no secret value leaves "
    "this machine, and posts the manifest to the deployment's own URL."
)


def refuse_dry_run_without_server() -> None:
    """A dry run describes a submission to a platform, so it needs a server to describe.

    Accepting the flag and doing nothing would be the same silence this CLI refuses elsewhere."""
    typer.echo(
        "--dry-run needs --server <url>: it describes a submission to a platform",
        err=True,
    )
    raise typer.Exit(code=2)


def refuse_wait() -> None:
    typer.echo(
        "--wait is not wired yet: the runner's announcement has no tenant route, so a "
        "job that needs secrets cannot run from here until it does",
        err=True,
    )
    raise typer.Exit(code=2)


def _tenant_submit(
    manifest_path: str,
    server: str | None,
    as_json: bool,
    dry_run: bool = False,
    wait: bool = False,
) -> None:
    """The tenant's submit: compile for the platform and post the manifest, nothing else.

    No control mirror, no channel credential, no identity - a tenant has none of them. The
    references-only compile is what makes that true: the manifest declares its references and the
    values file ships empty, so the platform routes a job whose secrets it cannot read. The sealed
    values arrive at the runner by the client's own injection.
    """
    from pathlib import Path

    from sosie.client import ServerClient, ServerError
    from sosie.commands.auth import server_url, token_in_use
    from sosie.compiler import CompileError, compile_job
    from sosie.manifest import ManifestError, load

    try:
        manifest = load(Path(manifest_path))
    except ManifestError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc

    root = Path(manifest_path).parent / manifest.input.get("root", ".")
    try:
        compiled = compile_job(manifest, root, None, references_only=True)
    except CompileError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc

    if dry_run:
        # What would go, and where. No client is built and no token is read, so "changes nothing"
        # holds even when the deployment is unreachable or the token is wrong.
        destination = server_url(server)
        report = {
            "server": destination,
            "manifest": json.loads(compiled.manifest_json),
            "files": compiled.file_count,
            "file_names": compiled.input_names,
            "secrets": compiled.secret_names,
        }
        if as_json:
            typer.echo(json.dumps(report, indent=2, sort_keys=True))
        else:
            # `--json` is for machines, so the default is what a person reads. A dry run that spoke
            # only JSON would be the one command in this CLI ignoring its own rule.
            typer.echo("would submit to " + destination)
            typer.echo(
                "  files (" + str(compiled.file_count) + "): " + ", ".join(compiled.input_names)
            )
            if compiled.secret_names:
                typer.echo(
                    "  secrets, names only - the values are sealed by you, and the platform"
                    " never sees them: " + ", ".join(compiled.secret_names)
                )
            typer.echo("  nothing was sent")
        return

    client = ServerClient(server_url(server), token=token_in_use())
    if compiled.secret_names and not wait:
        # A job that reaches a runner missing a secret fails far more expensively than one that
        # never left. The platform cannot seal these itself - it must never see the values - so the
        # tenant's own client has to.
        typer.echo(
            "this manifest declares secrets ("
            + ", ".join(compiled.secret_names)
            + "), and only you can seal them: pass --wait to stay and hand them to the runner as "
            "it starts",
            err=True,
        )
        raise typer.Exit(code=2)
    try:
        accepted = client.submit(json.loads(compiled.manifest_json))
    except ServerError as exc:
        typer.echo("error: " + str(exc), err=True)
        raise typer.Exit(code=1) from exc

    started: dict[str, Any] = {}
    if accepted.upload is not None:
        try:
            client.put_bundle(accepted.upload, compiled.payload)
            # The platform seals the tar and dispatches only once it has it: without this call the
            # job sits queued for ever while this command reports success.
            started = client.start(accepted.job_id)
        except ServerError as exc:
            # The job exists, so its id still goes to stdout for a script to act on - but the run
            # cannot start without its files, and saying otherwise would be the lie.
            typer.echo(accepted.job_id)
            typer.echo("error: " + str(exc), err=True)
            raise typer.Exit(code=1) from exc

    if accepted.upload is not None:
        # Commentary: the job exists either way, and this only says where it got to.
        verbosity.note("job " + accepted.job_id + " is " + str(started.get("status", "queued")))
    typer.echo(json.dumps({"job_id": accepted.job_id}) if as_json else accepted.job_id)


def register(app: typer.Typer) -> None:
    @app.command("submit", help="Submit a manifest to a platform server, references-only.")
    def _cmd(
        manifest: str = typer.Argument(..., help="Path to the manifest yaml."),
        server: str = typer.Option(None, "--server", help=TENANT_HELP),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Print what would be submitted, changing nothing."
        ),
        wait: bool = typer.Option(
            False,
            "--wait",
            help="Stay and seal this job's secret values to its runner.",
        ),
        as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    ) -> None:
        """Prints the job id once the platform accepted it (2 a bad manifest, 1 a refusal)."""
        if dry_run and not server:
            refuse_dry_run_without_server()
        if server and wait:
            refuse_wait()
        _tenant_submit(manifest, server, as_json, dry_run=dry_run)
