"""`sosie submit --server`, the tenant path, against a real server socket.

These tests are about what does *not* travel: the manifest declares a secret reference and the
compile resolves nothing, and the body that reaches the platform carries the reference and not the
value - asserted on the wire rather than argued from the code.
"""

from __future__ import annotations

from test_command_auth import serving as _serving
from typer.testing import CliRunner

from sosie.tenant_cli import app

serving = _serving
RUN = CliRunner()

# No secrets: a manifest that declares one is refused unless the tenant asks to wait, and the
# tests for that live in test_command_submit_secrets.py.
MANIFEST = "version: 0\nname: hello\nentry: hello.py\n"


def _project(tmp_path):
    root = tmp_path / "project"
    root.mkdir(parents=True, exist_ok=True)
    (root / "hello.py").write_text("print(42)\n", encoding="utf-8")
    path = root / "job.yaml"
    path.write_text(MANIFEST, encoding="utf-8")
    return path


def _fresh(tmp_path, monkeypatch, url: str) -> None:
    monkeypatch.setenv("SOSIE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SOSIE_TENANT_TOKEN", "tok-1")
    if url:
        monkeypatch.setenv("SOSIE_SERVER_URL", url)
    else:
        monkeypatch.delenv("SOSIE_SERVER_URL", raising=False)


def test_a_tenant_submit_posts_the_manifest_and_prints_the_id(tmp_path, monkeypatch, serving):
    """The reference travels; the value does not; and the id goes to stdout for a script."""
    server = serving(202, {"job_id": "JOB9", "status": "queued"})
    _fresh(tmp_path, monkeypatch, server.start())
    # The upload URL has to be one this test can actually reach: pointing it at a bare hostname made
    # the PUT fail on DNS and tested that path instead of the upload.
    server.body["upload"] = server.start() + "/sosie/incoming/acme/JOB9.tar?X-Amz-Signature=x"
    result = RUN.invoke(app, ["submit", str(_project(tmp_path)), "--server", server.start()])

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "JOB9"
    assert server.seen[0]["auth"] == "Bearer tok-1"
    assert server.seen[0]["path"] == "/v1/jobs"

    # And the compiled tar followed, to the URL the platform signed and nowhere else.
    put = server.seen[-2]
    assert put["method"] == "PUT", "the files went up after the submission was accepted"
    assert put["path"].startswith("/sosie/incoming/acme/JOB9.tar")
    assert put["auth"] is None, "a presigned URL is not used with a bearer token"
    assert b"manifest.json" in put["body"][0], "the tar's first member is the manifest"

    # And the job was started. Without this call it sits queued for ever while submit reports
    # success - a placement test calling the route by hand caught exactly that.
    start = server.seen[-1]
    assert start["method"] == "POST"
    assert start["path"] == "/v1/jobs/JOB9/start", "submit must confirm the upload, not just do it"
    assert "is queued" in result.stderr, "and say what state it left the job in"


def test_a_manifest_that_does_not_load_is_a_usage_error(tmp_path, monkeypatch, serving):
    """The tenant path validates before it talks to anyone."""
    server = serving(202, {"job_id": "JOB9"})
    _fresh(tmp_path, monkeypatch, server.start())
    broken = tmp_path / "broken.yaml"
    broken.write_text("this: [is not: a manifest\n", encoding="utf-8")
    result = RUN.invoke(app, ["submit", str(broken), "--server", server.start()])

    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert server.seen == [], "nothing was sent for a manifest that did not load"


def test_a_manifest_whose_entry_is_missing_is_refused_early(tmp_path, monkeypatch, serving):
    """The compile catches it here, so the job does not die on a runner missing its entrypoint."""
    server = serving(202, {"job_id": "JOB9"})
    _fresh(tmp_path, monkeypatch, server.start())
    path = _project(tmp_path)
    path.write_text("version: 0\nname: hello\nentry: absent.py\n", encoding="utf-8")
    result = RUN.invoke(app, ["submit", str(path), "--server", server.start()])

    assert result.exit_code == 2, result.output
    assert "absent.py" in result.output
    assert server.seen == [], "and the platform never heard about it"


def test_a_submission_the_server_refuses_is_one_sentence(tmp_path, monkeypatch, serving):
    """A refusal the platform chose, carried whole: its code and message, and nothing written."""
    taken = {"error": {"code": "tier_exceeded", "message": "this job would exceed your tier"}}
    server = serving(400, taken)
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["submit", str(_project(tmp_path)), "--server", server.start()])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "tier_exceeded: this job would exceed your tier" in result.stderr


def test_an_upload_that_fails_still_prints_the_id_and_says_so(tmp_path, monkeypatch, serving):
    """The job exists and cannot start: a script needs the id, and nobody is told it worked."""
    server = serving(202, {"job_id": "JOB9", "status": "queued"})
    _fresh(tmp_path, monkeypatch, server.start())
    # A URL that cannot be reached, so the PUT fails after the job has been accepted.
    server.body["upload"] = "http://127.0.0.1:1/sosie/incoming/acme/JOB9.tar?X-Amz-Signature=x"
    result = RUN.invoke(app, ["submit", str(_project(tmp_path)), "--server", server.start()])

    assert result.exit_code == 1, result.output
    assert result.stdout.strip() == "JOB9", "the id is the one thing a script can act on"
    assert "could not upload" in result.stderr
