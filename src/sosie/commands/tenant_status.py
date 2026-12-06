"""The tenant's status: one job on the platform, with the verdict a watcher needs before it waits.

A leaf module: it reads a job from a platform server and nothing from the local store, so the
client can register it alone.
"""

import json
from datetime import UTC, datetime

import typer

STAMP = "%Y-%m-%dT%H:%M:%SZ"
STALE_AFTER_HOURS = 6
TERMINAL = ("lost", "stopped", "failed", "timeout", "done")
WAITING = ("queued", "created")
TENANT_HELP = "Read one job from a platform server instead of the local store."


def _age_hours(stamp: str | None) -> float | None:
    """How long ago a stored timestamp was, or None when it is absent or not this store's."""
    when = _parse(stamp)
    if when is None:
        return None
    return (datetime.now(UTC) - when).total_seconds() / 3600


def _stall_verdict(job: dict) -> str:
    """What a job's state means when it is not simply running, or '' when it says it itself.

    A stalled or lost job must say so rather than appearing to run forever. A dispatched job whose
    runner cap has passed is not running - the runner's limit is six hours - and a job the
    platform already recorded as `lost` or `stopped` is terminal, so it is reported as such rather
    than as a status to wait on.
    """
    status = str(job.get("status", ""))
    if status in TERMINAL:
        return "" if status == "done" else "this job is " + status + ", not running"
    if status in WAITING:
        # A job nothing has picked up is exactly the one that looks like it is running for ever,
        # and a deployment with no dispatch path leaves every job here.
        waited = _age_hours(job.get("created_at"))
        if waited is not None and waited > STALE_AFTER_HOURS:
            return "nothing has started this job in " + str(int(waited)) + "h"
        return ""
    if status != "dispatched":
        return ""
    age = _age_hours(job.get("dispatched_at"))
    if age is not None and age > STALE_AFTER_HOURS:
        return "dispatched " + str(int(age)) + "h ago and still not finished"
    return ""


def _tenant_status(job_id: str, server: str | None, as_json: bool) -> None:
    """One job on the platform, with the verdict a watcher needs before it waits on it."""
    from sosie.client import ServerClient, ServerError
    from sosie.commands.auth import server_url, token_in_use

    client = ServerClient(server_url(server), token=token_in_use())
    try:
        job = client.job(job_id)
    except ServerError as exc:
        typer.echo("error: " + str(exc), err=True)
        raise typer.Exit(code=1) from exc

    verdict = _stall_verdict(job)
    if as_json:
        typer.echo(json.dumps({**job, "note": verdict} if verdict else job, sort_keys=True))
        return
    typer.echo(str(job.get("status", "")) + (" - " + verdict if verdict else ""))


def _parse(stamp: str | None) -> datetime | None:
    """A timestamp from the store or from a platform, or None when it is neither shape.

    Two shapes reach this command and both are honest: this machine's store writes
    ``%Y-%m-%dT%H:%M:%SZ``, and a platform answers with ``datetime.isoformat()`` - which is what the
    server's own job body sends, and which this function must read for the verdict to work on the
    real surface.
    """
    if not stamp:
        return None
    try:
        when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        try:
            when = datetime.strptime(str(stamp), STAMP)
        except ValueError:
            return None
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def register(app: typer.Typer) -> None:
    @app.command("status", help="Report one job's state on a platform server.")
    def _cmd(
        job_id: str = typer.Argument(..., help="The job to report."),
        server: str = typer.Option(None, "--server", help=TENANT_HELP),
        as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    ) -> None:
        """One job in full, with the verdict the platform's own timestamps support."""
        _tenant_status(job_id, server, as_json)
