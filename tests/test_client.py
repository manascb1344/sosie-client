"""The tenant client against a server on a real socket.

The `auth` commands cover half of it; these cover the contract itself - the calls the command
modules need, the sentence a non-authorisation failure carries, and the two ways a server can
answer without a body this client can use.
"""

from __future__ import annotations

import httpx
import pytest
from test_command_auth import REFUSAL, _Server
from test_command_auth import serving as _serving

from sosie.client import UNAUTHORIZED_REMEDY, ServerClient, ServerError, _sentence

serving = _serving

MANIFEST = {"name": "hello", "entry": "hello.py", "env": {}}
JOB = {"job_id": "J1", "status": "done", "exit_code": 0}


def _client(server: _Server) -> ServerClient:
    return ServerClient(server.start(), token="tok-1")


def test_signup_carries_the_invite_header_when_one_is_given(serving) -> None:
    """The client adds the header only for signup, and never keeps the code as state."""
    server = serving(201, {"account": {"tenant": "acme"}, "token": "tok-1"})
    client = ServerClient(server.start())

    assert client.signup("acme", invite="friend-code")[1] == "tok-1"
    assert server.seen[0]["invite"] == "friend-code"
    assert not hasattr(client, "invite"), "the code is not stored on the client"


def test_submit_posts_the_manifest_and_returns_the_job_id(serving) -> None:
    """The id the platform assigned, and proof the manifest travelled."""
    server = serving(202, {"job_id": "J1", "status": "queued"})
    accepted = _client(server).submit(MANIFEST)

    assert accepted.job_id == "J1"
    assert accepted.upload is None, "a deployment with no channel offers nowhere to put files"
    assert server.seen[0]["body"] == MANIFEST
    assert server.seen[0]["auth"] == "Bearer tok-1"
    assert server.seen[0]["client"] == "1", "the server is told which contract this build speaks"
    assert server.seen[0]["path"] == "/v1/jobs"


def test_submit_carries_the_upload_the_platform_signed(serving) -> None:
    """The one-object PUT a tenant cannot mint itself: the sealing key is not the tenant's."""
    url = "https://channel.example/sosie/incoming/acme/J1.tar?X-Amz-Signature=x"
    server = serving(202, {"job_id": "J1", "upload": url})

    accepted = _client(server).submit(MANIFEST)

    assert accepted.upload == url


def test_put_bundle_sends_the_bytes_without_an_authorization_header(serving) -> None:
    """A presigned URL carries its signature in the query; another header changes the signature."""
    server = serving(200, {})
    where = server.start() + "/sosie/incoming/acme/J1.tar?X-Amz-Signature=x"

    _client(server).put_bundle(where, b"a tar, not json")

    assert server.seen[-1]["method"] == "PUT"
    assert server.seen[-1]["auth"] is None, "a header here would be refused by the channel"
    assert server.seen[-1]["path"].endswith("J1.tar?X-Amz-Signature=x")
    assert server.seen[-1]["body"][0].startswith(b"a tar")


def test_job_result_and_logs_read_what_the_server_returns(serving) -> None:
    """Three reads, each unwrapping the key the handler documents."""
    job = serving(200, {"job": JOB})
    assert _client(job).job("J1")["status"] == "done"

    result = serving(200, {"result": {"stdout": "hello\n", "exit_code": 0}})
    assert _client(result).result("J1")["stdout"] == "hello\n"

    logs = serving(200, {"logs": "line one\nline two\n"})
    assert _client(logs).logs("J1") == "line one\nline two\n"


def test_a_failure_carries_the_servers_own_sentence(serving) -> None:
    """A refusal a tenant can act on: the code and the message the handler chose, not a status."""
    server = serving(400, {"error": {"code": "manifest_invalid", "message": "entry is not a file"}})
    try:
        _client(server).submit(MANIFEST)
    except ServerError as exc:
        assert str(exc) == "manifest_invalid: entry is not a file"
    else:
        raise AssertionError("a 400 was accepted")


def test_a_failure_without_a_message_falls_back_to_the_status(serving) -> None:
    """The body shape is a convention, so a body that ignores it is still refused."""
    server = serving(400, {"detail": "no error envelope here"})
    try:
        _client(server).submit(MANIFEST)
    except ServerError as exc:
        assert "400" in str(exc)
    else:
        raise AssertionError("a body without an error envelope was accepted")


def test_a_response_that_is_not_json_is_refused_rather_than_half_read(serving) -> None:
    """A proxy's HTML error page must not reach a caller as a dictionary."""
    server = serving(502, {})
    server.body = "<html>bad gateway</html>"
    try:
        _client(server).submit(MANIFEST)
    except ServerError as exc:
        assert "502" in str(exc) or "JSON" in str(exc)
    else:
        raise AssertionError("a non-JSON body was accepted")


def test_an_unreachable_server_is_one_sentence_naming_the_address() -> None:
    """The client's failure shape: no traceback, and the address it could not reach."""
    try:
        ServerClient("http://127.0.0.1:1", token="tok-1").whoami()
    except ServerError as exc:
        assert str(exc).startswith("could not reach http://127.0.0.1:1: ")
    else:
        raise AssertionError("a dead address answered")


def test_a_malformed_address_is_one_sentence_not_an_invalid_url_traceback() -> None:
    """`httpx.InvalidURL` does not inherit `HTTPError`, so it needs its own clause and its own test.

    A hostless `http://` loses its slashes to `rstrip` and raises `UnsupportedProtocol` instead - an
    `HTTPError` - so the input that reaches this clause is an address httpx cannot even parse.
    """
    try:
        ServerClient("https://[]", token="tok-1").whoami()
    except ServerError as exc:
        assert str(exc).startswith("that request cannot be sent as written: ")
    else:
        raise AssertionError("an unparseable address was accepted")


def test_a_put_to_an_unreachable_store_is_one_sentence() -> None:
    """The upload path has its own failures, and they must read like the rest."""
    try:
        ServerClient("http://127.0.0.1:1").put_bundle(
            "http://127.0.0.1:1/sosie/incoming/acme/J1.tar", b"tar"
        )
    except ServerError as exc:
        assert str(exc).startswith("could not upload this job's files to http://127.0.0.1:1/")
    else:
        raise AssertionError("a dead store accepted an upload")


def test_a_put_the_store_refuses_carries_its_status(serving) -> None:
    """A refused upload is a sentence with the status in it, not a silent success."""
    server = serving(403, {})
    try:
        _client(server).put_bundle(server.start() + "/sosie/incoming/acme/J1.tar", b"tar")
    except ServerError as exc:
        assert "403" in str(exc)
    else:
        raise AssertionError("a refused upload was treated as accepted")


def test_an_unauthorised_answer_is_the_same_sentence_whatever_it_said(serving) -> None:
    """The server's refusals are constant, and so is the sentence the client gives."""
    server = serving(401, REFUSAL)
    try:
        _client(server).whoami()
    except ServerError as exc:
        assert str(exc) == UNAUTHORIZED_REMEDY
    else:
        raise AssertionError("a 401 was accepted")


def test_a_servers_message_cannot_drive_the_terminal() -> None:
    """A refusal is text we print, so the server must not be able to send escape sequences."""
    hostile = {"error": {"code": "x", "message": "\x1b[2J\x1b]0;pwned\x07hello"}}
    sentence = _sentence(hostile, 400)

    assert "\x1b" not in sentence and "\x07" not in sentence
    assert "hello" in sentence


def test_a_malformed_answer_is_a_sentence_not_a_key_error(serving) -> None:
    """Every documented key is required by the client before it reads one."""
    for answer, call in (
        ({}, lambda client: client.submit(MANIFEST)),
        ({}, lambda client: client.job("J1")),
        ({}, lambda client: client.result("J1")),
        ({}, lambda client: client.logs("J1")),
        ({"job": "not an object"}, lambda client: client.job("J1")),
    ):
        server = serving(200, answer)
        with pytest.raises(ServerError):
            call(_client(server))


def test_a_cleartext_upload_url_is_refused_before_anything_is_sent(monkeypatch) -> None:
    sent = []
    monkeypatch.setattr(httpx, "put", lambda *a, **k: sent.append(a))
    with pytest.raises(ServerError):
        ServerClient("https://api.example").put_bundle("http://evil.example/x", b"tar")
    assert sent == []


def test_a_url_with_userinfo_is_redacted_from_the_error() -> None:
    with pytest.raises(ServerError) as caught:
        ServerClient("http://user:hunter2@127.0.0.1:1").whoami()

    assert "hunter2" not in str(caught.value)
    assert "127.0.0.1:1" in str(caught.value)


def test_a_forbidden_answer_carries_the_servers_own_sentence(serving) -> None:
    server = serving(403, {"error": {"code": "invite_invalid", "message": "an invite is required"}})
    with pytest.raises(ServerError) as caught:
        _client(server).signup("acme")

    assert "invite_invalid" in str(caught.value)
    assert "token" not in str(caught.value)
