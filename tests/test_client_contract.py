"""The contract preflight: the client reads `/version` once and refuses a server it cannot speak.

The client sends its own version on every call, but that only lets the *server* refuse the client.
CLT-11 also asks the client to refuse a server it cannot understand *before* sending a job, a token
or a manifest - so these tests drive that direction, with a server whose `/version` is wrong in each
way a real one can be.
"""

from __future__ import annotations

import pytest
from test_command_auth import serving as _serving

from sosie.client import ServerClient, ServerError

serving = _serving
MANIFEST = {"name": "hello", "entry": "hello.py", "env": {}}


def test_a_compatible_server_is_read_once_and_then_the_call_goes_through(serving) -> None:
    """One `/version` per client, not one per call - and the real call still happens."""
    server = serving(200, {"job": {"job_id": "J1", "status": "done"}})
    client = ServerClient(server.start(), token="tok-1")

    client.job("J1")
    client.job("J1")

    assert len(server.versions) == 1, "the contract is read once per client"
    assert [seen["path"] for seen in server.seen] == ["/v1/jobs/J1", "/v1/jobs/J1"]


def test_a_server_with_a_newer_api_is_refused_before_anything_is_sent(serving) -> None:
    """The client half of CLT-11: a server it cannot speak is refused, not half-used."""
    server = serving(200, {"job": {"job_id": "J1"}})
    server.version_body = {"api_version": 2, "manifest_versions": [0]}

    with pytest.raises(ServerError) as caught:
        ServerClient(server.start(), token="tok-1").job("J1")

    assert "API version 2" in str(caught.value)
    assert server.seen == [], "nothing past the preflight was sent"


def test_a_server_that_rejects_this_manifest_version_is_refused(serving) -> None:
    """A manifest version this build writes, but the server does not accept, is a refusal too."""
    server = serving(200, {"job": {"job_id": "J1"}})
    server.version_body = {"api_version": 1, "manifest_versions": [1, 2]}

    with pytest.raises(ServerError) as caught:
        ServerClient(server.start(), token="tok-1").job("J1")

    assert "manifest version 0" in str(caught.value)
    assert server.seen == []


def test_a_version_answer_missing_its_fields_is_a_sentence(serving) -> None:
    """An old server, or a proxy page, is a sentence - never a KeyError."""
    for answer in (
        {"version": "0.0.1"},
        {"api_version": 1},
        {"api_version": 1, "manifest_versions": "0"},
    ):
        server = serving(200, {})
        server.version_body = answer

        with pytest.raises(ServerError):
            ServerClient(server.start(), token="tok-1").job("J1")

        assert server.seen == [], "a malformed contract is refused before the real call"


def test_the_contract_probe_is_the_only_call_that_does_not_preflight_itself(serving) -> None:
    """A control: the guard really is the preflight, so a broken `/version` stops the next call."""
    server = serving(200, {"job": {"job_id": "J1"}})
    server.version_status = 500
    server.version_body = {}

    with pytest.raises(ServerError):
        ServerClient(server.start(), token="tok-1").job("J1")

    assert server.seen == []
