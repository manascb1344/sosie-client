"""The tenant's account on the platform: sign up, store the token, and prove it works.

A tenant has no GitHub account and no identity file: its credential is a token the server shows
once, so `sosie auth` stores, checks and drops it. The file lives in a 0700 home and is written
0600, and it is never printed: `whoami` reports the tenant and the principal id, which is what a
script needs to know which account it is speaking as.
"""

from __future__ import annotations

import json
import os
from typing import NoReturn
from urllib.parse import urlparse

import typer

from sosie.cli_context import SHORT_HELP
from sosie.client import ServerClient, ServerError
from sosie.paths import ensure_home, tenant_token_path

SERVER_ENV = "SOSIE_SERVER_URL"
TOKEN_ENV = "SOSIE_TENANT_TOKEN"
TOKEN_FIELD = "token"
TENANT_FIELD = "tenant"


def server_url(flag: str | None) -> str:
    """The deployment to talk to: the flag first, the environment second, and no guessed default.

    The shape is checked here rather than left to httpx, because an unparseable address raises
    `httpx.InvalidURL` - not an `HTTPError` - so it would escape as a traceback instead of a usage
    error.
    """
    url = flag or os.environ.get(SERVER_ENV, "")
    if not url:
        raise typer.BadParameter("pass --server <url> or set " + SERVER_ENV)
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        # urlsplit raises for a bracketed host with no address ("https://[]"), which is a usage
        # error rather than a crash.
        raise typer.BadParameter("not an address: " + url) from exc
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise typer.BadParameter("--server wants an address like https://host:port, got " + url)
    return url


def token_in_use() -> str | None:
    """The token to speak with: the environment's, then the stored one. A flag is the caller's."""
    return os.environ.get(TOKEN_ENV) or stored().get(TOKEN_FIELD)


def _fail(exc: ServerError) -> NoReturn:
    """A refusal, as one sentence on stderr and exit 1 - the shape `main` gives one that escapes.

    Converted here rather than left to `main` because a command's own failure is what a caller sees,
    and because stdout has to stay empty for whoever is piping it.
    """
    typer.echo("error: " + str(exc), err=True)
    raise typer.Exit(1) from None


def stored() -> dict[str, str]:
    """What `login` saved: the token and the tenant it belongs to, or an empty mapping."""
    path = tenant_token_path()
    if not path.exists():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def store(token: str, tenant: str) -> None:
    """Write the token where only its owner can read it."""
    path = tenant_token_path()
    try:
        ensure_home()
        path.write_text(json.dumps({TOKEN_FIELD: token, TENANT_FIELD: tenant}), encoding="utf-8")
        path.chmod(0o600)
    except OSError as exc:
        _fail(ServerError("could not write " + str(path) + ": " + str(exc)))


def forget() -> bool:
    """Drop the stored token, and say whether there was one."""
    path = tenant_token_path()
    if not path.exists():
        return False
    try:
        path.unlink()
    except OSError as exc:
        _fail(ServerError("could not drop " + str(path) + ": " + str(exc)))
    return True


def register(app: typer.Typer) -> None:
    auth = typer.Typer(
        context_settings=SHORT_HELP,
        help="Sign up to a server, store its token, and check it.",
        no_args_is_help=True,
    )

    @auth.command(
        "signup",
        help="Create an account on a server and store the token it hands back.",
    )
    def _signup(
        tenant: str = typer.Argument(..., help="The tenant name to claim."),
        server: str = typer.Option(None, "--server", help="The deployment's URL."),
        invite: str | None = typer.Option(
            None,
            "--invite",
            help="The invite code this deployment requires to sign up.",
        ),
    ) -> None:
        """The token is shown once by the server; this is the only place it is kept."""
        url = server_url(server)
        try:
            claimed, token = ServerClient(url).signup(tenant, invite=invite)
        except ServerError as exc:
            _fail(exc)
        store(token, claimed)
        typer.echo(claimed)

    @auth.command("login", help="Store a token you already have, without signing up again.")
    def _login(
        token: str = typer.Option(..., "--token", help="The token the server showed you."),
        tenant: str = typer.Option("", "--tenant", help="The tenant it belongs to."),
        server: str = typer.Option(None, "--server", help="The deployment's URL."),
    ) -> None:
        """Checked before it is stored: a token that does not work is not worth keeping."""
        url = server_url(server)
        try:
            who = ServerClient(url, token=token).whoami()["principal"]
        except ServerError as exc:
            _fail(exc)
        store(token, str(who.get("tenant", tenant)))
        typer.echo(str(who.get("tenant", tenant)))

    @auth.command("whoami", help="Say which tenant the token in use belongs to.")
    def _whoami(
        token: str = typer.Option(None, "--token", help="Check this instead of the stored token."),
        server: str = typer.Option(None, "--server", help="The deployment's URL."),
        as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    ) -> None:
        """Criterion 2's other half: a token that no longer works says so, in one sentence."""
        url = server_url(server)
        in_use = token or token_in_use()
        if not in_use:
            _fail(ServerError("no token stored: run `sosie auth signup <tenant>`"))
        try:
            principal = ServerClient(url, token=in_use).whoami()["principal"]
        except ServerError as exc:
            _fail(exc)
        if as_json:
            typer.echo(json.dumps(principal, sort_keys=True))
        else:
            typer.echo(str(principal.get("tenant", "")))

    @auth.command("logout", help="Drop the stored token.")
    def _logout() -> None:
        """Says which of the two states it was in, so a script can tell them apart."""
        typer.echo("token dropped" if forget() else "no token was stored")

    app.add_typer(auth, name="auth")
