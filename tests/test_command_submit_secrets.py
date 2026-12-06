"""A manifest with secrets, and the tenant's own choice about them.

The platform routes a job whose values it must never read, so the values cannot travel with the
submission: the tenant's own client seals them to the runner as it starts. A manifest that
declares secrets therefore cannot be run by a tenant who has gone home, and this CLI says so
here - where the sentence can explain itself - rather than letting the job die on a runner later.
"""

from __future__ import annotations

import json

from test_command_auth import serving as _serving
from typer.testing import CliRunner

from sosie.tenant_cli import app

serving = _serving
RUN = CliRunner()

WITH_SECRET = (
    "version: 0\nname: hello\nentry: hello.py\nsecrets: { API_TOKEN: secret:default/API_TOKEN }\n"
)
WITHOUT_SECRET = "version: 0\nname: hello\nentry: hello.py\n"


def _project(tmp_path, manifest: str):
    root = tmp_path / "project"
    root.mkdir(parents=True, exist_ok=True)
    (root / "hello.py").write_text("print(42)\n", encoding="utf-8")
    path = root / "job.yaml"
    path.write_text(manifest, encoding="utf-8")
    return path


def _fresh(tmp_path, monkeypatch, url: str) -> None:
    monkeypatch.setenv("SOSIE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SOSIE_TENANT_TOKEN", "tok-1")
    monkeypatch.setenv("SOSIE_SERVER_URL", url)


def test_a_manifest_with_secrets_is_refused_before_anything_is_sent(
    tmp_path, monkeypatch, serving
) -> None:
    """Failing here is far cheaper than failing on a runner."""
    server = serving(202, {"job_id": "JOB9"})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(
        app,
        ["submit", str(_project(tmp_path, WITH_SECRET)), "--server", server.start()],
    )

    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert "declares secrets" in result.stderr
    assert "API_TOKEN" in result.stderr, "the sentence names what it is talking about"
    assert "--wait" in result.stderr, "and says what would make it possible"
    assert server.seen == [], "nothing was submitted, so no job exists to be stuck"


def test_wait_says_plainly_that_it_cannot_help_yet(tmp_path, monkeypatch, serving) -> None:
    """A flag that pretends would be worse than one that refuses: the announcement has no route."""
    _fresh(tmp_path, monkeypatch, serving(202, {}).start())
    result = RUN.invoke(
        app,
        [
            "submit",
            str(_project(tmp_path, WITH_SECRET)),
            "--server",
            "http://127.0.0.1:1",
            "--wait",
        ],
    )

    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert "not wired yet" in result.stderr


def test_a_manifest_without_secrets_still_submits(tmp_path, monkeypatch, serving) -> None:
    """The control: the refusal must be about the secrets, not about the tenant path."""
    server = serving(202, {"job_id": "JOB9"})
    _fresh(tmp_path, monkeypatch, server.start())
    server.body["upload"] = server.start() + "/sosie/incoming/acme/JOB9.tar?X-Amz-Signature=x"
    result = RUN.invoke(
        app,
        ["submit", str(_project(tmp_path, WITHOUT_SECRET)), "--server", server.start()],
    )

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "JOB9"
    assert json.loads(json.dumps(server.seen[0]["body"]))["name"] == "hello"
