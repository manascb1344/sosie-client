"""The tenant's account on the platform: sign up, store the token, and prove it works.

A tenant has no GitHub account and no identity file: its credential is a token the server shows
once, so `sosie auth` stores, checks and drops it. The file lives in a 0700 home and is written
0600, and it is never printed: `whoami` reports the tenant and the principal id, which is what a
script needs to know which account it is speaking as.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from typing import NoReturn
from urllib.parse import urlsplit

import typer

from sosie.cli_context import SHORT_HELP
from sosie.client import LOOPBACK_HOSTS, ServerClient, ServerError, expect
from sosie.paths import ensure_home, tenant_token_path

SERVER_ENV = "SOSIE_SERVER_URL"
TOKEN_ENV = "SOSIE_TENANT_TOKEN"
TOKEN_FIELD = "token"
TENANT_FIELD = "tenant"
STDIN = "-"


def server_url(flag: str | None) -> str:
    """The deployment to talk to: the flag first, the environment second, and no guessed default.

    The shape is checked here rather than left to httpx, because an unparseable address raises
    `httpx.InvalidURL` - not an `HTTPError` - so it would escape as a traceback instead of a usage
    error. Cleartext is allowed only to this machine: the token travels on every call.
    """
    url = flag or os.environ.get(SERVER_ENV, "")
    if not url:
        raise typer.BadParameter("pass --server <url> or set " + SERVER_ENV)
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        # urlsplit raises for a bracketed host with no address ("https://[]"), which is a usage
        # error rather than a crash.
        raise typer.BadParameter("not an address: " + url) from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise typer.BadParameter("--server wants an address like https://host:port, got " + url)
    if parsed.scheme == "http" and parsed.hostname not in LOOPBACK_HOSTS:
        raise typer.BadParameter(
            "a cleartext http server would send your token in the open - use https, or a "
            "loopback address for a local one"
        )
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise typer.BadParameter("--server wants a bare address, with no credentials or query")
    return url


def _secret(value: str | None, what: str) -> str:
    """A credential the caller may pass, pipe, or be asked for - never required in argv.

    `-` reads one line from stdin, and an omitted option prompts without echo. The argv form
    stays for scripts, but it is the one that lands in shell history and the process list.
    """
    if value == STDIN:
        return sys.stdin.readline().rstrip("\r\n")
    if value is None:
        return typer.prompt(what, hide_input=True)
    return value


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
    """What `login` saved: the token and the tenant it belongs to, or an empty mapping.

    A file anyone else can read is refused rather than used - a token that leaked is worse than a
    missing one, because it keeps working.
    """
    path = tenant_token_path()
    if not path.exists():
        return {}
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return {}
    if mode & 0o077:
        raise ServerError(
            "the stored token at "
            + str(path)
            + " is readable by other users (mode "
            + oct(mode)
            + ") - fix it with `chmod 600` and try again"
        )
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def store(token: str, tenant: str) -> None:
    """Write the token where only its owner can read it, from the file's first byte.

    `write_text` then `chmod` leaves a window where the file exists under the umask (measured
    0666 with umask 0), and a crash inside it leaves the token exposed for good. The descriptor is
    opened 0600 and the mode forced, so there is no window and an existing loose file is tightened.
    """
    path = tenant_token_path()
    try:
        ensure_home()
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                descriptor = -1
                handle.write(json.dumps({TOKEN_FIELD: token, TENANT_FIELD: tenant}))
        finally:
            if descriptor != -1:
                os.close(descriptor)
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
            help="The invite code this deployment requires; omit to be prompted, or - for stdin.",
        ),
    ) -> None:
        """The token is shown once by the server; this is the only place it is kept."""
        url = server_url(server)
        code = _secret(invite, "Invite code") if invite is not None else None
        try:
            claimed, token = ServerClient(url).signup(tenant, invite=code)
        except ServerError as exc:
            _fail(exc)
        store(token, claimed)
        typer.echo(claimed)

    @auth.command("login", help="Store a token you already have, without signing up again.")
    def _login(
        token: str = typer.Option(
            None,
            "--token",
            help="The token the server showed you; omit to be prompted, or - for stdin.",
        ),
        tenant: str = typer.Option("", "--tenant", help="The tenant it belongs to."),
        server: str = typer.Option(None, "--server", help="The deployment's URL."),
    ) -> None:
        """Checked before it is stored: a token that does not work is not worth keeping."""
        url = server_url(server)
        value = _secret(token, "Token")
        try:
            principal = expect(ServerClient(url, token=value).whoami(), "principal")["principal"]
        except ServerError as exc:
            _fail(exc)
        if not isinstance(principal, dict):
            _fail(ServerError("the server's principal answer is not the documented object"))
        store(value, str(principal.get("tenant", tenant)))
        typer.echo(str(principal.get("tenant", tenant)))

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
            principal = expect(ServerClient(url, token=in_use).whoami(), "principal")["principal"]
        except ServerError as exc:
            _fail(exc)
        if not isinstance(principal, dict):
            _fail(ServerError("the server's principal answer is not the documented object"))
        if as_json:
            typer.echo(json.dumps(principal, sort_keys=True))
        else:
            typer.echo(str(principal.get("tenant", "")))

    @auth.command("logout", help="Drop the stored token.")
    def _logout() -> None:
        """Says which of the two states it was in, so a script can tell them apart."""
        typer.echo("token dropped" if forget() else "no token was stored")

    app.add_typer(auth, name="auth")
