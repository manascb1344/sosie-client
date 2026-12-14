"""The tenant's side of the platform: one JSON client for what a tenant does.

Every refusal the server can send arrives here and leaves as a *sentence*: what happened, and
what to do about it. A traceback is a bug, not an error report, and the CLI's caller is as often a
script as a person, so both get the sentence.

The client knows only the routes a tenant is given: `POST /signup/<tenant>` - the route that
answers before a principal exists; `GET /v1/whoami`; `POST /v1/jobs`; and the reads of a job. It
holds no GitHub client, no channel credential and no identity: the server stores and serves the
result, so retrieve is a plain read.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from sosie.manifest import MANIFEST_VERSION

DEFAULT_TIMEOUT = 30.0
BEARER = "Bearer "
INVITE_HEADER = "X-Sosie-Invite"
#: This build's API contract version, sent on every call so a server can refuse one it cannot serve.
CLIENT_VERSION = 1
CLIENT_VERSION_HEADER = "X-Sosie-Client-Version"
#: The API contract this build speaks, checked against the server's `/version` first.
API_VERSION = 1
#: The one route that answers before a principal exists and without a token: what a server speaks.
VERSION_PATH = "/version"
#: Longest server text this client will print, so a hostile answer cannot flood a terminal.
MAX_SENTENCE = 500
#: Everything a terminal acts on: C0 and C1 controls, minus the newline and tab a message may keep.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")

UNAUTHORIZED_REMEDY = (
    "not authorised: the server did not accept that token - sign up with "
    "`sosie auth signup <tenant>` for a new one, or store an existing one with "
    "`sosie auth login --token`"
)


class ServerError(Exception):
    """A refusal, a transport failure or a local one, as one sentence naming the remedy."""


@dataclass(frozen=True)
class Submission:
    """What an accepted submission hands back: its id, and where to put its files.

    `upload` is a one-object presigned PUT the platform signs for this job alone, or None when the
    deployment keeps no channel. A tenant holds no channel credential and cannot seal a bundle for
    the runner - that key belongs to the operator of the deployment - so the compiled tar goes up
    through that URL and the platform seals it.
    """

    job_id: str
    upload: str | None = None


def sanitize(text: str) -> str:
    """Server text made safe to print: no control sequences, and a bounded length."""
    return _CONTROL.sub("", text)[:MAX_SENTENCE]


def redacted(url: str) -> str:
    """A URL with any userinfo and query removed - a presigned URL's signature is a credential."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<unparseable address>"
    host = parts.hostname or ""
    if parts.port is not None:
        host += ":" + str(parts.port)
    return (parts.scheme + "://" + host + parts.path) if parts.scheme else host


def checked_transfer_url(url: str) -> str:
    """An upload URL this client will send job files to, or a refusal naming why not.

    https anywhere, plain http only to this machine: a presigned URL is a bearer capability, and
    cleartext would hand it, and the files, to anyone on the path.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        raise ServerError("the server offered an upload address that cannot be parsed") from None
    if parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS):
        return url
    raise ServerError(
        "refusing to upload over "
        + (parts.scheme or "no scheme")
        + ": the files would travel in the open - the server must offer https"
    )


def expect(payload: Any, *keys: str) -> dict[str, Any]:
    """The answer, if it carries every key this client reads; one sentence otherwise.

    A server from another version, a proxy's error page or a truncated body all arrive here as
    something that is not the documented shape, and a KeyError is not an error report.
    """
    if not isinstance(payload, dict):
        raise ServerError("the server's answer is not the documented object")
    missing = [key for key in keys if key not in payload]
    if missing:
        raise ServerError(
            "the server's answer is missing "
            + ", ".join(missing)
            + " - it may be running a different version"
        )
    return payload


def _sentence(payload: Any, status: int) -> str:
    """The server's own message when it sent one, and the status when it did not.

    The refusal bodies are `{"error": {"code": ..., "message": ...}}` in the server's handlers, so
    this reads that shape instead of stringifying a body: a tenant needs the sentence, not a dump.
    Both halves are sanitized - the server is not trusted with the terminal.
    """
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        code = error.get("code", "refused")
        return sanitize(str(code)) + ": " + sanitize(error["message"])
    return "refused with status " + str(status)


class ServerClient:
    """The tenant API, and the one place a status code becomes something a person can act on."""

    def __init__(self, base_url: str, token: str | None = None, timeout: float = DEFAULT_TIMEOUT):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        #: Set once the server's contract has been read, so the check is one request per client.
        self._contract_checked = False

    def contract(self) -> dict[str, Any]:
        """The server's `/version`, read once per client and checked against what this build speaks.

        A server that speaks a newer API than this client, or a manifest version this build does not
        know, is refused here - before any job, token or manifest is sent. A server that cannot be
        reached, or answers something unreadable, is a sentence and not a traceback, like `_call`.
        """
        if self._contract_checked:
            return {}
        answer = expect(self._call("GET", VERSION_PATH, preflight=False), "api_version")
        server_api = answer.get("api_version")
        if server_api != API_VERSION:
            raise ServerError(
                "this server speaks API version "
                + str(server_api)
                + ", and this sosie speaks "
                + str(API_VERSION)
                + " - update whichever is older"
            )
        versions = expect(answer, "manifest_versions").get("manifest_versions")
        if not isinstance(versions, list):
            raise ServerError(
                "the server's /version did not list the manifest versions it accepts - "
                "it may be running a different version; update whichever is older"
            )
        if MANIFEST_VERSION not in versions:
            raise ServerError(
                "this server does not accept manifest version "
                + str(MANIFEST_VERSION)
                + " - it accepts "
                + ", ".join(str(one) for one in versions)
                + "; update whichever is older"
            )
        self._contract_checked = True
        return answer

    def signup(self, tenant: str, *, invite: str | None = None) -> tuple[str, str]:
        """Create an account and hand back its token - the only time the server shows it.

        The invite belongs to this one call: it is sent as a header only here, and never kept as
        client state beside the token.
        """
        headers = {INVITE_HEADER: invite} if invite is not None else None
        answer = expect(self._call("POST", "/signup/" + tenant, headers=headers), "token")
        account = answer.get("account")
        named = account.get("tenant", tenant) if isinstance(account, dict) else tenant
        return str(named), str(answer["token"])

    def whoami(self) -> dict[str, Any]:
        """The principal this token is, which is what makes it worth storing."""
        return expect(self._call("GET", "/v1/whoami"), "principal")

    def submit(self, manifest: dict[str, Any]) -> Submission:
        """Post a compiled manifest; the platform assigns the job id and offers its upload URL."""
        answer = expect(self._call("POST", "/v1/jobs", body=manifest), "job_id")
        upload = answer.get("upload")
        return Submission(
            job_id=str(answer["job_id"]),
            upload=str(upload) if isinstance(upload, str) else None,
        )

    def put_bundle(self, url: str, payload: bytes) -> None:
        """Put the compiled tar where a presigned URL points, and nowhere else.

        No Authorization header: a presigned URL carries its own signature in the query string, and
        sending another header changes the signed request, so the channel would refuse it.
        """
        target = checked_transfer_url(url)
        try:
            answer = httpx.put(target, content=payload, timeout=self.timeout)
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
            raise ServerError(
                "could not upload this job's files to " + redacted(url) + ": " + str(exc)
            ) from None
        if not 200 <= answer.status_code < 300:
            # Any 2xx is an accepted object: the store may answer 200, 201 or 204.
            raise ServerError("the upload was refused with status " + str(answer.status_code))

    def start(self, job_id: str) -> dict[str, Any]:
        """Tell the platform this job's files are up, so it seals them and dispatches the job.

        The submission cannot dispatch on its own when it offered an upload: the pipeline's
        contract is that the bundle is on the channel *before* the dispatch exists, and the tar
        can only go up once the answer carrying the upload URL has arrived. Without this call a
        tenant's job sits queued for ever while the command reports success.
        """
        return self._call("POST", "/v1/jobs/" + job_id + "/start")

    def job(self, job_id: str) -> dict[str, Any]:
        """One job's own state, read through the tenant's scope."""
        job = expect(self._call("GET", "/v1/jobs/" + job_id), "job")["job"]
        if not isinstance(job, dict):
            raise ServerError("the server's job answer is not the documented object")
        return job

    def result(self, job_id: str) -> dict[str, Any]:
        """The result's body - stdout, stderr, exit code and declared files."""
        result = expect(self._call("GET", "/v1/jobs/" + job_id + "/result"), "result")["result"]
        if not isinstance(result, dict):
            raise ServerError("the server's result answer is not the documented object")
        return result

    def logs(self, job_id: str) -> str:
        """The run's log, as the platform stored it."""
        return str(expect(self._call("GET", "/v1/jobs/" + job_id + "/logs"), "logs")["logs"])

    def _call(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        headers: Mapping[str, str] | None = None,
        preflight: bool = True,
    ) -> dict[str, Any]:
        if preflight:
            self.contract()
        sent = {CLIENT_VERSION_HEADER: str(CLIENT_VERSION)}
        if self.token:
            sent["Authorization"] = BEARER + self.token
        if headers:
            sent.update(headers)
        try:
            answer = httpx.request(
                method,
                self.base_url + path,
                json=body,
                headers=sent,
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            raise ServerError(
                "could not reach " + redacted(self.base_url) + ": " + str(exc)
            ) from None
        except (httpx.InvalidURL, UnicodeError) as exc:
            # Neither is an HTTPError, so both would otherwise escape as a traceback - past this
            # client and past the CLI's own handler. The UnicodeError comes from httpx encoding a
            # header, which a non-ASCII token makes it do.
            raise ServerError("that request cannot be sent as written: " + str(exc)) from None

        try:
            payload: Any = answer.json()
        except ValueError:
            payload = None

        if answer.status_code == 401:
            raise ServerError(UNAUTHORIZED_REMEDY)
        if answer.status_code >= 400:
            raise ServerError(_sentence(payload, answer.status_code))
        if not isinstance(payload, dict):
            raise ServerError(
                self.base_url + " answered " + str(answer.status_code) + " without a JSON body"
            )
        return payload
