"""The tenant's account surface, driven as a command.

stdout is the data stream and stderr is the message stream, so every test here reads both: a
failure leaves stdout empty, one sentence on stderr, and the exit code says which kind of failure
it was. The signup and refusal paths run against a server on a real socket rather than a double,
because what is under test is what the tenant's own client does with what a server sends.
"""

from __future__ import annotations

import json
import os
import stat
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from sosie.client import ServerError
from sosie.commands.auth import server_url, store, stored
from sosie.paths import tenant_token_path
from sosie.tenant_cli import app

RUN = CliRunner()
REFUSAL = {"error": {"code": "unauthorized", "message": "a valid tenant token is required"}}
SIGNED_UP = {
    "account": {"id": "acc1", "tenant": "acme"},
    "tier": "free",
    "token": "tok-1",
}


class _Server:
    """A server on a real socket that answers one prepared status and body to any request.

    `/version` is answered on its own, because the client reads it once before its first real
    call: it is recorded in `versions` rather than `seen`, so a test that asserts on the calls a
    command made keeps its indices, and a test that cares about the preflight reads `versions`.
    """

    def __init__(self, status: int, body: dict[str, Any]):
        self.status = status
        self.body = body
        self.seen: list[dict[str, Any]] = []
        self.versions: list[dict[str, Any]] = []
        self.version_status = 200
        self.version_body: dict[str, Any] = {
            "version": "0.0.1",
            "api_version": 1,
            "min_client": 1,
            "manifest_versions": [0],
        }
        self.started = threading.Event()
        self.httpd: HTTPServer | None = None

    def start(self) -> str:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                outer._answer(self)

            def do_GET(self) -> None:
                if self.path == "/version":
                    outer._answer_version(self)
                else:
                    outer._answer(self)

            def do_PUT(self) -> None:
                outer._answer(self)

            def log_message(self, *args: Any, **kwargs: Any) -> None:
                return

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.started.set()
        return "http://127.0.0.1:" + str(self.httpd.server_port)

    def _answer(self, handler: BaseHTTPRequestHandler) -> None:
        length = int(handler.headers.get("Content-Length") or 0)
        raw = handler.rfile.read(length) if length else b""
        try:
            sent = json.loads(raw) if raw else None
        except ValueError:
            sent = raw[:64], "bytes"
        self.seen.append(
            {
                "path": handler.path,
                "method": handler.command,
                "auth": handler.headers.get("Authorization"),
                "invite": handler.headers.get("X-Sosie-Invite"),
                "client": handler.headers.get("X-Sosie-Client-Version"),
                "body": sent,
            }
        )
        payload = json.dumps(self.body).encode()
        handler.send_response(self.status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    def _answer_version(self, handler: BaseHTTPRequestHandler) -> None:
        self.versions.append({"path": handler.path, "method": handler.command})
        payload = json.dumps(self.version_body).encode()
        handler.send_response(self.version_status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    def stop(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()


@pytest.fixture()
def serving():
    """Start servers per test and stop every one of them, so no port outlives the test."""
    started: list[_Server] = []

    def _make(status: int, body: dict[str, Any]) -> _Server:
        server = _Server(status, body)
        started.append(server)
        return server

    yield _make
    for server in started:
        server.stop()


def _fresh(tmp_path, monkeypatch, url: str) -> None:
    """A home and a deployment, with no ambient token or CI to change what the messages say."""
    monkeypatch.setenv("SOSIE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SOSIE_SERVER_URL", url)
    monkeypatch.delenv("SOSIE_TENANT_TOKEN", raising=False)
    monkeypatch.delenv("CI", raising=False)


def test_signup_stores_what_the_server_handed_back_and_prints_the_tenant(
    tmp_path, monkeypatch, serving
) -> None:
    """A tenant's token exists and survives the command that got it."""
    url = serving(201, SIGNED_UP)
    _fresh(tmp_path, monkeypatch, url.start())
    result = RUN.invoke(app, ["auth", "signup", "acme"])

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "acme", "the tenant goes to stdout, where a script reads it"
    assert url.seen[0]["path"] == "/signup/acme"
    assert json.loads(tenant_token_path().read_text())["token"] == "tok-1"


def test_signup_carries_an_invite_header_only_when_one_was_given(
    tmp_path, monkeypatch, serving
) -> None:
    """The one path that sends the code; the stored credential stays the token alone."""
    url = serving(201, SIGNED_UP)
    _fresh(tmp_path, monkeypatch, url.start())
    result = RUN.invoke(
        app,
        ["auth", "signup", "acme", "--server", url.start(), "--invite", "friend-code"],
    )

    assert result.exit_code == 0, result.output
    assert url.seen[0]["path"] == "/signup/acme"
    assert url.seen[0]["invite"] == "friend-code"
    assert json.loads(tenant_token_path().read_text()) == {
        "token": "tok-1",
        "tenant": "acme",
    }

    plain = serving(201, SIGNED_UP)
    monkeypatch.setenv("SOSIE_SERVER_URL", plain.start())
    assert RUN.invoke(app, ["auth", "signup", "acme"]).exit_code == 0
    assert plain.seen[0]["invite"] is None, "no invite is sent on a plain signup"


def test_the_stored_token_is_readable_by_its_owner_alone(tmp_path, monkeypatch, serving) -> None:
    """A credential on disk is the reason the file mode is part of the contract, not a detail."""
    url = serving(201, {"account": {"tenant": "acme"}, "token": "tok-1"})
    _fresh(tmp_path, monkeypatch, url.start())
    RUN.invoke(app, ["auth", "signup", "acme"])

    assert oct(tenant_token_path().stat().st_mode & 0o777) == oct(0o600)


def test_a_refused_token_is_one_sentence_on_stderr_with_stdout_empty(
    tmp_path, monkeypatch, serving
) -> None:
    """The sentence names the remedy, and no half-document is written."""
    url = serving(401, REFUSAL)
    _fresh(tmp_path, monkeypatch, url.start())
    result = RUN.invoke(app, ["auth", "whoami", "--token", "wrong"])

    assert result.exit_code == 1
    assert result.stdout == "", "a script must never receive half a document"
    assert result.stderr.strip().startswith("error: not authorised: ")
    assert "sosie auth signup" in result.stderr, "the sentence says what to do about it"


def test_login_checks_the_token_before_it_keeps_it(tmp_path, monkeypatch, serving) -> None:
    """An unusable token is not kept, so the next command fails loudly."""
    url = serving(401, REFUSAL)
    _fresh(tmp_path, monkeypatch, url.start())
    result = RUN.invoke(app, ["auth", "login", "--token", "wrong"])

    assert result.exit_code == 1
    assert not tenant_token_path().exists(), "nothing was kept"
    assert result.stdout == ""


def test_whoami_reports_the_tenant_the_token_belongs_to(tmp_path, monkeypatch, serving) -> None:
    """What a script needs from `whoami`: which account it is speaking as, and nothing else."""
    signup = serving(201, {"account": {"tenant": "acme"}, "token": "tok-1"})
    _fresh(tmp_path, monkeypatch, signup.start())
    RUN.invoke(app, ["auth", "signup", "acme"])

    who = serving(200, {"principal": {"id": "acc1", "tenant": "acme"}})
    monkeypatch.setenv("SOSIE_SERVER_URL", who.start())
    result = RUN.invoke(app, ["auth", "whoami", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["tenant"] == "acme"
    assert who.seen[0]["auth"] == "Bearer tok-1", "the stored token is what travels"


def test_whoami_with_no_token_at_all_names_both_ways_to_get_one(
    tmp_path, monkeypatch, serving
) -> None:
    """A first-time tenant's most likely mistake, answered with a sentence that names both ways."""
    _fresh(tmp_path, monkeypatch, serving(200, {}).start())
    result = RUN.invoke(app, ["auth", "whoami"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "no token stored" in result.stderr
    assert "sosie auth signup" in result.stderr


def test_a_signup_the_server_refuses_is_a_sentence_and_stores_nothing(
    tmp_path, monkeypatch, serving
) -> None:
    """A claimed name is refused with the server's own code, and no half-written token is kept."""
    taken = {"error": {"code": "tenant_taken", "message": "use its token, or another name"}}
    _fresh(tmp_path, monkeypatch, serving(409, taken).start())
    result = RUN.invoke(app, ["auth", "signup", "acme"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "tenant_taken: " in result.stderr
    assert not tenant_token_path().exists()


def test_login_stores_what_the_server_confirms_not_what_was_passed(
    tmp_path, monkeypatch, serving
) -> None:
    """Only the refusal path was tested before, so a login storing nothing would have passed."""
    who = serving(200, {"principal": {"id": "acc1", "tenant": "acme"}})
    _fresh(tmp_path, monkeypatch, who.start())
    result = RUN.invoke(app, ["auth", "login", "--token", "tok-1", "--tenant", "wrong-name"])

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "acme", "the server's answer wins over the argument"
    kept = json.loads(tenant_token_path().read_text())
    assert kept == {"token": "tok-1", "tenant": "acme"}
    assert who.seen[0]["auth"] == "Bearer tok-1"


def test_a_malformed_server_address_is_a_usage_error_not_a_traceback(tmp_path, monkeypatch) -> None:
    """`httpx.InvalidURL` is not an `HTTPError`, so this is caught before it is raised.

    Which of the two messages fires depends on the Python that parses the address - `http://` is a
    missing host to some `urlsplit` versions and an unparsable one to others - so this asserts the
    *criterion* (exit 2, no traceback, the address echoed) rather than one wording, and the
    classification is pinned in the unit test below where nothing renders a panel.
    """
    _fresh(tmp_path, monkeypatch, "http://")
    result = RUN.invoke(app, ["auth", "whoami", "--token", "x"])

    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert "http://" in result.output, "the address the tenant typed is what comes back"
    assert "address" in result.output


def test_server_url_classifies_each_bad_address() -> None:
    """The check itself, with no panel in the way: both shapes are usage errors, not crashes."""
    from sosie.commands.auth import server_url

    for bad in ("http://", "https://[]", "localhost:8765", ""):
        with pytest.raises(typer.BadParameter):
            server_url(bad)
    assert server_url("https://api-sosie.zephop.com") == "https://api-sosie.zephop.com"


def test_an_unwritable_token_file_is_a_sentence(tmp_path, monkeypatch, serving) -> None:
    """Local I/O is a failure mode too, and a directory where the file goes is how it happens."""
    url = serving(201, SIGNED_UP)
    _fresh(tmp_path, monkeypatch, url.start())
    tenant_token_path().mkdir(parents=True)
    result = RUN.invoke(app, ["auth", "signup", "acme"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "could not write" in result.stderr


def test_a_bracketed_server_with_no_address_is_a_usage_error(tmp_path, monkeypatch) -> None:
    """`urlsplit` raises for this one, so the shape check has to sit inside its own try."""
    _fresh(tmp_path, monkeypatch, "https://[]")
    result = RUN.invoke(app, ["auth", "whoami", "--token", "x"])

    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert "address" in result.output


def test_a_non_ascii_token_is_one_sentence(tmp_path, monkeypatch, serving) -> None:
    """httpx encodes the header as ASCII, so a token it cannot encode is a sentence, not a crash."""
    _fresh(tmp_path, monkeypatch, serving(200, {"principal": {}}).start())
    result = RUN.invoke(app, ["auth", "whoami", "--token", "café"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "cannot be sent as written" in result.stderr


def test_a_token_file_that_is_not_json_reads_as_no_token(tmp_path, monkeypatch, serving) -> None:
    """A corrupt or half-written file is not a token, and the sentence says what fixes it."""
    _fresh(tmp_path, monkeypatch, serving(200, {}).start())
    tenant_token_path().parent.mkdir(parents=True, exist_ok=True)
    tenant_token_path().write_text("not json at all", encoding="utf-8")
    tenant_token_path().chmod(0o600)
    result = RUN.invoke(app, ["auth", "whoami"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "no token stored" in result.stderr


def test_a_token_file_that_cannot_be_dropped_is_a_sentence(tmp_path, monkeypatch, serving) -> None:
    """Local I/O on the other side too: forgetting must not raise where storing does not."""
    _fresh(tmp_path, monkeypatch, serving(201, SIGNED_UP).start())
    tenant_token_path().mkdir(parents=True)
    result = RUN.invoke(app, ["auth", "logout"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "could not drop" in result.stderr


def test_logout_says_which_of_the_two_states_it_was_in(tmp_path, monkeypatch, serving) -> None:
    """A script can tell 'dropped one' from 'there was none' without parsing a sentence."""
    url = serving(201, {"account": {"tenant": "acme"}, "token": "tok-1"})
    _fresh(tmp_path, monkeypatch, url.start())
    RUN.invoke(app, ["auth", "signup", "acme"])

    assert RUN.invoke(app, ["auth", "logout"]).stdout.strip() == "token dropped"
    assert RUN.invoke(app, ["auth", "logout"]).stdout.strip() == "no token was stored"
    assert not tenant_token_path().exists()


def test_a_missing_server_is_a_usage_error_not_a_traceback(tmp_path, monkeypatch) -> None:
    """The exit codes: 2 is a malformed invocation, and it stays 2."""
    _fresh(tmp_path, monkeypatch, "")
    monkeypatch.delenv("SOSIE_SERVER_URL", raising=False)
    result = RUN.invoke(app, ["auth", "whoami", "--token", "x"])

    assert result.exit_code == 2
    assert "SOSIE_SERVER_URL" in result.output or "--server" in result.output


def test_the_token_file_is_0600_from_its_first_byte(tmp_path, monkeypatch) -> None:
    """The mode is set at creation, not by a chmod after the write that could crash first."""
    _fresh(tmp_path, monkeypatch, "http://127.0.0.1:1")
    monkeypatch.setattr(
        "sosie.commands.auth.ensure_home",
        lambda: (
            tenant_token_path().parent.mkdir(parents=True, exist_ok=True)
            or tenant_token_path().parent
        ),
    )
    monkeypatch.setattr("sosie.commands.auth.tenant_token_path", tenant_token_path)
    real_chmod = os.chmod
    monkeypatch.setattr(os, "chmod", lambda *a, **k: None)
    old_umask = os.umask(0)
    try:
        store("tok-1", "acme")
    finally:
        os.umask(old_umask)
        monkeypatch.setattr(os, "chmod", real_chmod)

    assert stat.S_IMODE(tenant_token_path().stat().st_mode) == 0o600


def test_a_token_file_others_can_read_is_refused(tmp_path, monkeypatch) -> None:
    tenant_token_path().parent.mkdir(parents=True, exist_ok=True)
    tenant_token_path().write_text('{"token": "tok-1"}', encoding="utf-8")
    tenant_token_path().chmod(0o644)

    with pytest.raises(ServerError) as caught:
        stored()

    assert "readable by other users" in str(caught.value)
    assert "chmod 600" in str(caught.value)


def test_a_cleartext_server_is_refused_unless_it_is_loopback() -> None:
    with pytest.raises(typer.BadParameter):
        server_url("http://example.com")
    assert server_url("http://127.0.0.1:8765") == "http://127.0.0.1:8765"
    assert server_url("https://api.example.com") == "https://api.example.com"


def test_a_server_url_with_credentials_is_refused() -> None:
    with pytest.raises(typer.BadParameter):
        server_url("https://user:pass@api.example.com")


def test_login_reads_the_token_from_stdin_without_echoing_it(
    tmp_path, monkeypatch, serving
) -> None:
    url = serving(200, {"principal": {"id": "acc1", "tenant": "acme"}})
    _fresh(tmp_path, monkeypatch, url.start())
    result = RUN.invoke(
        app, ["auth", "login", "--token", "-", "--server", url.start()], input="tok-from-stdin\n"
    )

    assert result.exit_code == 0, result.output
    assert "tok-from-stdin" not in result.output
    assert json.loads(tenant_token_path().read_text())["token"] == "tok-from-stdin"
